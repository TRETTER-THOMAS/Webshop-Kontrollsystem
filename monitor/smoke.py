"""Stündlicher Schnelltest: Erreichbarkeit, Antwortzeit, robots, Sitemap, SSL, Rechtsseiten."""
from __future__ import annotations

import socket
import ssl
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlparse

from .core import Result, Shop, meta_robots, soup, status_label

MAINTENANCE_HINTS = ("wartungsmodus", "maintenance mode", "wir sind gleich zurück", "under maintenance")


def run(shop: Shop) -> Result:
    res = Result("smoke")
    from .categories import besucher_session
    sess = besucher_session(shop)
    th = shop.th

    # --- Kernseiten parallel prüfen -----------------------------------
    pages = shop.cfg.get("key_pages", [])
    with ThreadPoolExecutor(max_workers=6) as ex:
        results = list(ex.map(lambda p: (p, *shop.get(sess, p["path"])), pages))

    ok_pages = 0
    erreich = []   # Zeilen für den Tab "Erreichbarkeit"
    jc = shop.cfg.get("journey") or {}
    kat_pfade = {(c["path"] if isinstance(c, dict) else c) for c in jc.get("categories", [])} | \
        {t["path"] for t in jc.get("testartikel", []) if isinstance(t, dict) and t.get("path")}
    for p, r, secs, err in results:
        url = shop.url(p["path"])
        gruppe = _gruppe(shop, p, kat_pfade)
        if gruppe != "Kategorien":
            ok_ = not err and r.status_code < 400
            erreich.append({"gruppe": gruppe, "name": p["name"], "url": url,
                            "http": "" if err else r.status_code, "ok": ok_,
                            "detail": f"{secs:.1f} s" if ok_ else status_label(r, err)})
        if p["path"].rstrip("/") == shop.locale.rstrip("/"):
            if not err and r is not None:
                res.stats["startseite_s"] = round(secs, 2)
            ok_home = not err and r.status_code < 400
            res.step("01", "Startseite lädt", ok_home, f"{secs:.1f} s" if ok_home else status_label(r, err))
        sev = p.get("severity", "HOCH")
        if r is None and str(err).startswith("übersprungen"):
            continue   # Lauf wegen Bot-Schutz gestoppt
        if err or r.status_code >= 500:
            res.add(sev, "Erreichbarkeit", f"{p['name']} nicht erreichbar ({status_label(r, err)})", url,
                    f"Antwortzeit {secs:.1f}s",
                    "Sofort Hosting/Agentur informieren, Server- und OXID-Logs (EXCEPTION_LOG) prüfen.")
            continue
        if r.status_code in (403, 429):
            res.add("MITTEL", "Erreichbarkeit", f"{p['name']} blockiert den Monitor (HTTP {r.status_code})", url,
                    "Vermutlich Firewall/Bot-Schutz.",
                    f"Hosting bitten, den User-Agent '{shop.ua}' freizugeben.")
            continue
        if r.status_code >= 400:
            res.add(sev, "Erreichbarkeit", f"{p['name']} liefert HTTP {r.status_code}", url, "",
                    "URL prüfen: Seite gelöscht/umbenannt? 301-Weiterleitung einrichten.")
            continue
        low = r.text[:20000].lower()
        if any(h in low for h in MAINTENANCE_HINTS) and r.status_code == 503:
            res.add("KRITISCH", "Erreichbarkeit", f"{p['name']}: Shop im Wartungsmodus", url)
            continue
        if secs > th.get("slow_high_s", 6):
            res.add("HOCH" if sev == "KRITISCH" else "MITTEL", "Performance",
                    f"{p['name']} sehr langsam ({secs:.1f}s)", url, "",
                    "Server-Last/Cache prüfen (smoxy-Cache, OXID-Module). Bei Dauerzustand Agentur einbinden.")
        elif secs > th.get("slow_warn_s", 3):
            res.add("NIEDRIG", "Performance", f"{p['name']} langsam ({secs:.1f}s)", url)
        # Startseite versehentlich auf noindex? (Warenkorb/Konto dürfen noindex sein)
        if gruppe == "Startseiten" and "noindex" in meta_robots(soup(r.text)):
            res.add("KRITISCH", "SEO", f"{p['name']} steht auf noindex", url, "",
                    "Meta-Robots im OXID-Theme/SEO-Einstellungen sofort korrigieren.")
        res.ok("Erreichbarkeit & Technik", f"{p['name']} erreichbar ({secs:.1f}s)")
        ok_pages += 1
    res.stats["key_pages"] = len(pages)
    res.stats["kernseiten_gesamt"] = len(pages)
    res.stats["kernseiten_ok"] = ok_pages

    # --- Rechtsseiten ---------------------------------------------------
    legal_bad = []
    for p in shop.cfg.get("legal_pages", []):
        r, secs, err = shop.get(sess, p["path"])
        erreich.append({"gruppe": "Service & Recht", "name": p["name"], "url": shop.url(p["path"]),
                        "http": "" if err else r.status_code, "ok": not err and r.status_code < 400,
                        "detail": status_label(r, err) if (err or r.status_code >= 400) else f"{secs:.1f} s"})
        if err or r.status_code >= 400:
            legal_bad.append(p["name"])
            res.add("HOCH", "Recht", f"Rechtsseite '{p['name']}' nicht erreichbar ({status_label(r, err)})",
                    shop.url(p["path"]), "Fehlende Pflichtseiten sind abmahnfähig.",
                    "Seite wiederherstellen bzw. Footer-Link korrigieren.")
        else:
            res.ok("Recht", f"Rechtsseite {p['name']}")
    for gs, key in ((("Startseiten",), "startseiten"), (("Service & Recht",), "service"), (("Stores", "Boutiquen"), "stores")):
        rows = [e for e in erreich if e["gruppe"] in gs]
        res.stats[key + "_gesamt"] = len(rows)
        res.stats[key + "_ok"] = sum(e["ok"] for e in rows)
    res.stats.setdefault("erreichbarkeit", []).extend(erreich)
    if shop.cfg.get("legal_pages"):
        res.step("13", "Rechtsseiten erreichbar (Impressum, AGB, Datenschutz, Widerruf)", not legal_bad,
                 "fehlt: " + ", ".join(legal_bad) if legal_bad else f"{len(shop.cfg['legal_pages'])} Seiten ok")

    # Footer-Links auf der Startseite vorhanden?
    r, _, err = shop.get(sess, shop.locale + "/")
    if r is not None and r.ok:
        txt = soup(r.text).get_text(" ").lower()
        for word in ("impressum", "agb", "datenschutz", "widerruf"):
            if word not in txt:
                res.add("HOCH", "Recht", f"Kein '{word}'-Link auf der Startseite gefunden", shop.url(shop.locale + "/"),
                        "", "Footer prüfen: Pflichtlink muss von jeder Seite erreichbar sein.")

    # --- robots.txt -----------------------------------------------------
    r, _, err = shop.get(sess, "/robots.txt")
    if err or r.status_code != 200:
        res.add("MITTEL", "SEO", f"robots.txt nicht abrufbar ({status_label(r, err)})", shop.url("/robots.txt"))
    else:
        if _blocks_everything(r.text):
            res.add("KRITISCH", "SEO", "robots.txt sperrt den kompletten Shop für Google (Disallow: /)",
                    shop.url("/robots.txt"), "",
                    "Sofort korrigieren – sonst fliegt der Shop aus dem Google-Index.")
        else:
            res.ok("SEO", "robots.txt ok")

    # --- Sitemap-Index --------------------------------------------------
    sm_path = (shop.cfg.get("crawl") or {}).get("sitemap_url") or \
        ((shop.cfg.get("seo") or {}).get("sitemaps") or ["/sitemap.xml"])[0]
    r, _, err = shop.get(sess, sm_path)
    if r is None and str(err).startswith("übersprungen"):
        pass
    elif err or r.status_code != 200 or "<sitemap" not in r.text and "<urlset" not in r.text:
        res.add("HOCH", "SEO", f"Sitemap nicht abrufbar oder leer ({status_label(r, err)})", shop.url(sm_path), "",
                "OXID: Sitemap-Erzeugung (Modul/Cronjob) prüfen und Sitemap neu generieren lassen.")
    else:
        res.ok("SEO", "Sitemap erreichbar")

    # --- SSL-Zertifikat --------------------------------------------------
    host = urlparse(shop.base).hostname
    if shop.base.startswith("https"):
        try:
            days = _ssl_days_left(host)
            res.stats["ssl_days_left"] = days
            res.stats["ssl_tage"] = days
            if days < shop.th.get("ssl_critical_days", 7):
                res.add("KRITISCH", "Technik", f"SSL-Zertifikat läuft in {days} Tagen ab", shop.base, "",
                        "Hosting/Agentur: Zertifikat sofort erneuern.")
            elif days < shop.th.get("ssl_warn_days", 21):
                res.add("MITTEL", "Technik", f"SSL-Zertifikat läuft in {days} Tagen ab", shop.base, "",
                        "Prüfen, ob die automatische Verlängerung aktiv ist.")
            else:
                res.ok("Erreichbarkeit & Technik", f"SSL gültig ({days} Tage)")
        except Exception as e:  # noqa: BLE001
            res.add("HOCH", "Technik", "SSL-Zertifikat konnte nicht geprüft werden", shop.base, str(e)[:200])

    return res


def _ist_startseite(shop: Shop, path: str) -> bool:
    """OXID: eine Startseite „/“ (kein Storefront-Präfix). Weitere Startseiten über technik.storefronts."""
    roots = {(sf or "").rstrip("/") for sf in (shop.cfg.get("technik") or {}).get("storefronts", [""])}
    return path.split("?")[0].rstrip("/") in roots | {shop.locale.rstrip("/")}


def _gruppe(shop: Shop, p: dict, kat_pfade: set) -> str:
    """Gruppe im Tab „Erreichbarkeit“: key_pages[].gruppe, sonst Startseite / Kategorie / Service & Recht."""
    if p.get("gruppe"):
        return p["gruppe"]
    if _ist_startseite(shop, p["path"]):
        return "Startseiten"
    if p["path"] in kat_pfade or str(p.get("name", "")).startswith("Kategorie"):
        return "Kategorien"
    return "Service & Recht"


def _blocks_everything(robots: str) -> bool:
    agent_all = False
    for line in robots.splitlines():
        line = line.split("#")[0].strip()
        if not line:
            continue
        k, _, v = line.partition(":")
        k, v = k.strip().lower(), v.strip()
        if k == "user-agent":
            agent_all = v == "*"
        elif k == "disallow" and agent_all and v == "/":
            return True
    return False


def _ssl_days_left(host: str, port: int = 443) -> int:
    ctx = ssl.create_default_context()
    with socket.create_connection((host, port), timeout=15) as sock:
        with ctx.wrap_socket(sock, server_hostname=host) as s:
            cert = s.getpeercert()
    exp = datetime.strptime(cert["notAfter"], "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    return (exp - datetime.now(timezone.utc)).days
