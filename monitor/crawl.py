"""Täglicher Crawl: Sitemap-URLs + interne Links auf Statuscodes, noindex, Lieferbarkeit.

OXID: Sitemap-Index (/sitemaps/sitemapIndex_shop_N.xml) mit Teil-Sitemaps à 1000 URLs, Produkt-URLs zusätzlich
je Variante mit ?varID=. Mit crawl.ohne_varianten wird jeder Artikel nur einmal (ohne ?varID=) geprüft. Teil-Sitemaps
werden nur so weit geladen, wie für crawl.max_urls nötig (mit crawl.rotieren jeden Tag ab einer anderen Teil-Sitemap).
"""
from __future__ import annotations

import csv
import gzip
import io
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from .core import Result, Shop, abs_links, ist_soft404, meta_robots, microdata_offer, soup

LOC_RE = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S)
SKIP_EXT = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".svg", ".pdf", ".zip", ".css", ".js", ".ico")
# OXID: Konto, Warenkorb, Merkzettel & Co. (per robots.txt gesperrt, leiten ohne Login um) und Funktions-URLs
SKIP_PATH = ("/warenkorb/", "/mein-konto/", "/mein-merkzettel/", "/mein-wunschzettel/", "/konto-eroeffnen/",
             "/passwort-vergessen/", "/index.php", "cl=", "fnc=", "/dynamicpage/", "/widget.php")


def _xml_text(resp) -> str:
    raw = resp.content
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
    return raw.decode("utf-8", "replace")


def _locs(shop: Shop, sess, path: str) -> tuple[list[str], bool]:
    """(<loc>-Einträge, ist_index) einer Sitemap-Datei."""
    r, _, err = shop.get(sess, path)
    if err or r is None or r.status_code != 200:
        return [], False
    xml = _xml_text(r)
    return [l.replace("&amp;", "&") for l in LOC_RE.findall(xml)], "<sitemapindex" in xml


def load_sitemap(shop: Shop, sess, path: str, depth=0) -> list[str]:
    """Alle URLs einer Sitemap bzw. eines Sitemap-Index (lädt alle Teil-Sitemaps)."""
    locs, ist_index = _locs(shop, sess, path)
    if ist_index and depth < 2:
        urls = []
        for child in locs:
            urls += load_sitemap(shop, sess, child, depth + 1)
        return urls
    return locs


def ohne_variante(url: str) -> str:
    """OXID-Varianten-URL …/artikel.html?varID=… → …/artikel.html (übrige Parameter bleiben)."""
    p = urlparse(url)
    if "varid=" not in p.query.lower():
        return url
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k.lower() != "varid"]
    return urlunparse(p._replace(query=urlencode(q)))


def sitemap_quellen(shop: Shop) -> list[str]:
    """Sitemaps für den Crawl: crawl.sitemaps, sonst crawl.sitemap_url + seo.sitemaps (ohne Doppelte)."""
    cc = shop.cfg.get("crawl") or {}
    if cc.get("sitemaps"):
        return list(dict.fromkeys(cc["sitemaps"]))
    quellen = ([cc["sitemap_url"]] if cc.get("sitemap_url") else []) + list((shop.cfg.get("seo") or {}).get("sitemaps") or [])
    return list(dict.fromkeys(quellen)) or ["/sitemap.xml"]


def load_urls(shop: Shop, sess, n: int, rotieren: bool, varianten_weg: bool):
    """Lädt Teil-Sitemaps nur so weit, bis n (eindeutige) URLs zusammen sind.
    -> (urls, info) mit info = {teile, geladen, start, url_schaetzung}"""
    dateien = []          # [(teil-sitemap-url | None, [locs falls schon geladen])]
    for q in sitemap_quellen(shop):
        locs, ist_index = _locs(shop, sess, q)
        if ist_index:
            dateien += [(c, None) for c in locs]
        elif locs:
            dateien.append((q, locs))
    info = {"teile": len(dateien), "geladen": 0, "start": 0, "url_schaetzung": 0}
    if not dateien:
        return [], info
    start = 0
    if rotieren and len(dateien) > 1:
        import datetime as _dt
        start = _dt.date.today().toordinal() % len(dateien)
    info["start"] = start
    urls, seen, groessen = [], set(), []
    for i in range(len(dateien)):
        pfad, locs = dateien[(start + i) % len(dateien)]
        if locs is None:
            locs, _ = _locs(shop, sess, pfad)
        info["geladen"] += 1
        groessen.append(len(locs))
        for u in locs:
            u = ohne_variante(u) if varianten_weg else u
            if u not in seen:
                seen.add(u)
                urls.append(u)
        if len(urls) >= n:
            break
    info["url_schaetzung"] = round(sum(groessen) / len(groessen) * len(dateien)) if groessen else 0
    return urls[:n], info


def _check(shop: Shop, sess, url: str, parse: bool):
    r, secs, err = shop.get(sess, url, allow_redirects=False)
    row = {"url": url, "status": None, "secs": round(secs, 2), "error": err or "", "location": "",
           "noindex": False, "availability": "", "links": set()}
    if r is None:
        return row
    row["status"] = r.status_code
    if 300 <= r.status_code < 400:
        row["location"] = r.headers.get("Location", "")
    elif r.status_code == 200 and parse and "html" in r.headers.get("content-type", ""):
        doc = soup(r.text)
        row["noindex"] = "noindex" in meta_robots(doc)
        # Verfügbarkeit nur auf Produktseiten werten (OXID: Kaufformular form.js-oxProductForm + JSON-LD Product)
        buy = ((shop.cfg.get("journey") or {}).get("selectors") or {}).get("buy_form", "form.js-oxProductForm")
        if doc.select_one(buy):
            row["availability"] = microdata_offer(doc).get("availability", "").rsplit("/", 1)[-1]
        row["links"] = {u for u in abs_links(doc, url) if shop.is_internal(u)}
    return row


def run(shop: Shop) -> Result:
    res = Result("crawl")
    cc = shop.cfg.get("crawl", {})
    from .categories import besucher_session
    sess = besucher_session(shop)
    cap = cc.get("max_findings_per_type", 25)
    t0 = time.time()

    n = int(cc.get("max_urls", 6000))
    urls, info = load_urls(shop, sess, n, bool(cc.get("rotieren")), bool(cc.get("ohne_varianten", True)))
    if not urls:
        if shop.gesperrt:
            return res
        quelle = sitemap_quellen(shop)[0]
        res.add("HOCH", "Crawl", "Sitemap enthält keine URLs – Crawl nicht möglich", shop.url(quelle),
                "", "OXID: Sitemap-Erzeugung (Modul/Cronjob) prüfen und Sitemap neu generieren lassen.")
        return res
    if info["geladen"] < info["teile"]:
        # Stichprobe: jeden Tag ab einer anderen Teil-Sitemap, nach „teile“ Tagen ist alles einmal geprüft
        res.stats["crawl_stichprobe"] = (f"{len(urls)} URLs aus {info['geladen']} von {info['teile']} Teil-Sitemaps "
                                         f"(ab Nr. {info['start'] + 1}, insgesamt ca. {info['url_schaetzung']} Einträge)")
    sitemap_set = set(urls)
    parse_links = cc.get("check_internal_links", True)

    with ThreadPoolExecutor(max_workers=cc.get("workers", 6)) as ex:
        rows = list(ex.map(lambda u: _check(shop, sess, u, True), urls))

    # interne Links, die nicht in der Sitemap sind, zusätzlich prüfen
    link_sources = defaultdict(set)
    if parse_links:
        for row in rows:
            for l in row["links"]:
                link_sources[l].add(row["url"])
        skip = tuple(SKIP_PATH) + tuple(cc.get("skip_pfade") or ())
        extra = [u for u in link_sources
                 if u not in sitemap_set and "?" not in u
                 and not u.lower().endswith(SKIP_EXT) and not any(s in u for s in skip)]
        extra = extra[: cc.get("max_extra_links", 1500)]
        with ThreadPoolExecutor(max_workers=cc.get("workers", 6)) as ex:
            extra_rows = list(ex.map(lambda u: _check(shop, sess, u, False), extra))
    else:
        extra_rows = []

    # --- Auswertung -----------------------------------------------------
    groups = defaultdict(list)
    for row in rows:
        s = row["status"]
        if s is None or s >= 500:
            groups["sm_5xx"].append(row)
        elif s in (404, 410):
            groups["sm_404"].append(row)
        elif 300 <= s < 400:
            groups["sm_soft" if ist_soft404(urljoin(row["url"], row["location"]), row["url"]) else "sm_redirect"].append(row)
        elif s in (403, 429):
            groups["blocked"].append(row)
        elif s == 200:
            if row["noindex"]:
                groups["sm_noindex"].append(row)
            if row["availability"] and row["availability"].lower() != "instock":
                groups["oos"].append(row)
            if row["secs"] > shop.th.get("slow_warn_s", 3):
                groups["slow"].append(row)
    for row in extra_rows:
        s = row["status"]
        row["found_on"] = sorted(link_sources[row["url"]])[:3]
        if s is None or s >= 500 or s in (404, 410):
            groups["link_broken"].append(row)
        elif 300 <= s < 400 and ist_soft404(urljoin(row["url"], row["location"]), row["url"]):
            row["soft"] = "leitet auf " + (urlparse(urljoin(row["url"], row["location"])).path or "/") + " um"
            groups["link_broken"].append(row)
        elif 300 <= s < 400:
            groups["link_redirect"].append(row)
    # Sitemap-URLs mit Fehler: zeigen, wo sie intern verlinkt sind
    for row in groups.get("sm_404", []) + groups.get("sm_5xx", []):
        row["found_on"] = sorted(link_sources.get(row["url"], []))[:3]

    def kurz(u):
        return str(u).replace(shop.base, "") or "/"

    def emit(key, sev, check, titel_eins, titel_viele, todo, detail_fn=lambda r: "", theme=None, seite_fn=None):
        """Eine Ursache = ein Befund: bei einer Seite der Einzelbefund, sonst ein Sammelbefund mit allen Seiten
        (im Dashboard aufklappbar). Sammelbefunde ohne URL, damit der Fingerprint stabil bleibt."""
        items = groups.get(key, [])
        if not items:
            return
        if len(items) == 1:
            r = items[0]
            res.add(sev, check, titel_eins(r), r["url"], detail_fn(r), todo, theme)
            return
        seiten = [seite_fn(r) if seite_fn else ("", r["url"], detail_fn(r)) for r in items]
        res.add(sev, check, titel_viele(len(items)), "",
                "Beispiele: " + ", ".join(kurz(r["url"]) for r in items[:5]), todo, theme, seiten=seiten)

    def quelle(r):
        q = r.get("found_on") or []
        return q[0] if q else ""

    emit("sm_5xx", "HOCH", "Crawl", lambda r: f"Serverfehler/Timeout ({r['status'] or r['error'][:60]})",
         lambda n: f"{n} Seiten mit Serverfehler/Timeout im Crawl",
         "Seite manuell aufrufen, OXID-Log (EXCEPTION_LOG) prüfen lassen, Agentur informieren.",
         lambda r: f"{r['status'] or r['error'][:60]}")
    n404 = len(groups.get("sm_404", []))
    alle_kat = all(not urlparse(r["url"]).path.endswith(".html") for r in groups.get("sm_404", []))
    emit("sm_404", "HOCH" if n404 >= shop.th.get("sitemap_404_high", 10) else "MITTEL", "Crawl",
         lambda r: f"URL aus Sitemap liefert {r['status']}",
         lambda n: f"{n} URLs aus der Sitemap liefern 404",
         ("Kategorie gelöscht/umbenannt? 301 auf passende Kategorie einrichten und aus der Sitemap entfernen." if alle_kat else
          "Produkt/Kategorie gelöscht? 301 auf Nachfolger bzw. passende Kategorie einrichten und aus der Sitemap entfernen."),
         lambda r: ("intern verlinkt auf: " + ", ".join(kurz(x) for x in r.get("found_on", []))) if r.get("found_on") else f"HTTP {r['status']}",
         theme="SEO")
    emit("link_broken", "MITTEL", "Interne Links",
         lambda r: f"Toter Link auf {kurz(quelle(r))} → {kurz(r['url'])} ({r.get('soft') or r['status'] or 'Timeout'})",
         lambda n: f"{n} tote interne Links",
         "Link auf der Quellseite (VCMS-Inhalt, Menü, Teaser) korrigieren oder 301 für das alte Ziel einrichten.",
         lambda r: "gefunden auf: " + ", ".join(r.get("found_on", [])),
         seite_fn=lambda r: ("Quelle: " + ", ".join(kurz(x) for x in r.get("found_on", [])), quelle(r) or r["url"],
                             f"toter Link → {kurz(r['url'])} ({r.get('soft') or r['status'] or 'Timeout'})"))
    emit("sm_noindex", "MITTEL", "SEO", lambda r: "URL in Sitemap, aber noindex",
         lambda n: f"{n} URLs in der Sitemap stehen auf noindex",
         "Widerspruch auflösen: entweder indexierbar machen oder aus Sitemap nehmen.")
    emit("sm_soft", "MITTEL", "SEO", lambda r: "URL aus Sitemap leitet auf Start-/Übersichtsseite (Seite gibt es nicht mehr)",
         lambda n: f"{n} URLs aus der Sitemap leiten auf Start-/Übersichtsseite (Seite gibt es nicht mehr)",
         "Deaktivierte Kategorien/Marken aus der Sitemap nehmen und 301 auf eine passende Seite einrichten.",
         lambda r: f"→ {kurz(r.get('location', ''))}", theme="SEO")
    if groups.get("link_redirect"):
        ex_ = "; ".join(kurz(r["url"]) + " → " + kurz(r["location"]) for r in groups["link_redirect"][:5])
        res.add("NIEDRIG", "Interne Links", f"{len(groups['link_redirect'])} interne Links über Weiterleitung", "",
                ex_, "Links direkt auf die Ziel-URL setzen.",
                seiten=[("Quelle: " + ", ".join(kurz(x) for x in r.get("found_on", [])), quelle(r) or r["url"],
                         f"{kurz(r['url'])} → {kurz(r['location'])}") for r in groups["link_redirect"]])
    if groups.get("blocked"):
        res.add("MITTEL", "Crawl", f"{len(groups['blocked'])} URLs vom Bot-Schutz blockiert (403/429)", "",
                "Ergebnisse unvollständig.", "Hosting bitten, den Monitor-User-Agent freizugeben oder workers senken.",
                seiten=[("", r["url"], f"HTTP {r['status']}") for r in groups["blocked"]])
    if groups.get("sm_redirect"):
        res.add("NIEDRIG", "SEO", f"{len(groups['sm_redirect'])} Weiterleitungen in der Sitemap", "",
                "Sitemap sollte nur finale 200-URLs enthalten.", "Sitemap-Generierung prüfen: nur finale 200-URLs ausgeben.",
                seiten=[("", r["url"], f"{r['status']} → {r.get('location') or ''}") for r in groups["sm_redirect"]])
    if groups.get("slow"):
        res.add("NIEDRIG", "Performance", f"{len(groups['slow'])} Seiten langsamer als "
                f"{shop.th.get('slow_warn_s', 3)}s", "", "", "Cache-Trefferquote und schwere Seiten prüfen.",
                seiten=[("", r["url"], f"{r['secs']:.1f} s") for r in sorted(groups["slow"], key=lambda r: -r["secs"])])
    oos = groups.get("oos", [])
    if oos:
        res.add("INFO", "Bestand", f"{len(oos)} Produkt-URLs nicht lieferbar (OutOfStock)", "",
                "Liste in crawl.csv (Spalte availability).",
                "Mit Topseller-Liste abgleichen. Dauerhaft weg? 301 statt 404, Seiten mit Rankings nicht löschen.")

    ok200 = sum(1 for r in rows if r["status"] == 200)
    # Produktseiten im Crawl (OXID: Artikel-URLs enden auf .html, Kategorien auf /)
    pdp_rows = [r for r in rows if urlparse(r["url"]).path.endswith(".html")]
    res.stats["crawl_pdp_gesamt"] = len(pdp_rows)
    res.stats["crawl_pdp_ok"] = sum(1 for r in pdp_rows if r["status"] is not None and r["status"] < 400)
    n_kaputt = len(groups.get("link_broken", [])) + len(groups.get("sm_404", [])) + len(groups.get("sm_5xx", []))
    res.step("26", "Links auf allen Seiten funktionieren", n_kaputt == 0,
             (f"{n_kaputt} kaputte Ziele" if n_kaputt else "keine kaputten Links")
             + f" · {len(rows)} Seiten aus der Sitemap und {len(extra_rows)} weitere interne Links geprüft")
    res.ok("Erreichbarkeit & Technik", f"{ok200} von {len(rows)} Sitemap-URLs mit HTTP 200")
    if extra_rows:
        res.ok("Kaufprozess & Usability", f"{len(extra_rows)} zusätzliche interne Links geprüft")
    res.stats.update({"crawl_urls": len(rows), "crawl_extra_links": len(extra_rows),
                      "crawl_ok": ok200, "crawl_oos": len(oos), "crawl_duration_s": round(time.time() - t0),
                      "crawl_ok_quote": round(100 * ok200 / len(rows), 1) if rows else 0,
                      "crawl_404": len(groups.get("sm_404", [])), "crawl_5xx": len(groups.get("sm_5xx", [])),
                      "crawl_links_kaputt": len(groups.get("link_broken", [])),
                      "crawl_blockiert": len(groups.get("blocked", [])), "crawl_langsam": len(groups.get("slow", [])),
                      "crawl_nicht_lieferbar": len(oos)})

    # CSV-Anhang
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["quelle", "url", "status", "sekunden", "weiterleitung_nach", "noindex", "availability", "fehler", "gefunden_auf"])
    for row in rows:
        w.writerow(["sitemap", row["url"], row["status"], row["secs"], row["location"], row["noindex"],
                    row["availability"], row["error"], ""])
    for row in extra_rows:
        w.writerow(["link", row["url"], row["status"], row["secs"], row["location"], "", "", row["error"],
                    " ".join(sorted(link_sources[row["url"]])[:3])])
    res.attachments["crawl.csv"] = buf.getvalue()
    return res
