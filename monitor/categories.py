"""Artikel je Kategorie: liest alle Kategorien aus der Hauptnavigation (OXID: Flyout-Menü `.navbar-nav`)
und liest die Produktanzahl je Kategorie aus der Listing-Kopfzeile (`.js-count-max`, „862 Produkte“):
ein Abruf je Kategorie statt Blättern durch alle Seiten. Ergebnis landet als Kennzahl je Kategorie im
Status und Verlauf, ein Einbruch (z. B. -50 %) löst über metrics.py einen Alarm aus.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from http.cookiejar import DefaultCookiePolicy
from urllib.parse import urljoin, urlparse

from .core import Result, Shop, soup

# Verfügbarkeit aus JSON-LD ("availability": "https://schema.org/InStock") oder Microdata
AVAIL_RE = re.compile(r'"availability"\s*:\s*"([^"]+)"|itemprop="availability"[^>]*(?:href|content)="([^"]+)"')

# OXID-Theme TRE/THO: Kategorie-Links im Flyout des Hauptmenüs (Oberpunkte „Neuheiten“, „Schuhe“ … haben keinen Link)
NAV_SELECTORS = ".navbar-nav a[href]"
# Bereiche, die keine Produktkategorien sind (zusätzlich zu kategorien.ignorieren)
OHNE = ("/mein-konto", "/warenkorb", "/mein-merkzettel", "/konto-eroeffnen", "/index.php", "/en/")
# Ein Listing erkennt man an der Anzahl-Anzeige bzw. am Produkt-Container (Landingpages wie /damen/ haben keins)
LISTING_MARKER = ".js-count-max, .list-title-count, [id^=boxwrapper_productList], #productList"


class _OhneMerker(DefaultCookiePolicy):
    """Cookie-Regel: bestimmte Shop-Cookies nicht speichern."""
    ignorieren: set = set()

    def set_ok(self, cookie, request):
        if cookie.name in self.ignorieren:
            return False
        return super().set_ok(cookie, request)


def besucher_session(shop: Shop):
    """HTTP-Session wie ein neuer Besucher: OXID-Theme setzt nach dem Besuch von /damen/… das Cookie
    gender=Damen und leitet „/“ dann per 302 auf /damen/ um. Damit Startseite, Canonical, Footer-Links und
    Weiterleitungs-Prüfungen nicht von der Reihenfolge der Abrufe abhängen, werden diese Cookies verworfen
    (shop.cookies_ignorieren, Standard: gender)."""
    sess = shop.session()
    pol = _OhneMerker()
    pol.ignorieren = set((shop.cfg.get("shop") or {}).get("cookies_ignorieren", ["gender"]))
    sess.cookies.set_policy(pol)
    return sess


def _sel(shop: Shop, key: str, default: str) -> str:
    return ((shop.cfg.get("journey") or {}).get("selectors") or {}).get(key, default)


def _ignoriert(path: str, ignorieren: list) -> bool:
    p = path.lower()
    return any(p == x.lower() or p.startswith(x.lower().rstrip("/") + "/") for x in ignorieren)



def _name_aus_pfad(path: str) -> str:
    """/damen/schuhe/flache-schuhe/loafer/ -> „Loafer“ (Bereich kommt später in discover() davor)."""
    teil = [t for t in path.strip("/").split("/") if t][-1]
    name = teil.replace("-", " ").strip().title()
    # häufige Umschreibungen zurückverwandeln (nicht bei Wörtern wie „Mauer“, darum nur bekannte Endungen)
    for alt, neu in (("Schnuer", "Schnür"), ("Fuess", "Füß"), ("Fuss", "Fuß"), ("Gefuettert", "Gefüttert"),
                     ("Umhaenge", "Umhänge"), ("Maedchen", "Mädchen"), ("Haus Schuhe", "Hausschuhe")):
        name = name.replace(alt, neu)
    return name


def _aus_sitemap(shop: Shop, sess, ignorieren: list) -> list[tuple[str, str]]:
    """[(name, pfad)] aller Kategorie-URLs aus den Kategorie-Teil-Sitemaps des Sitemap-Index."""
    from .crawl import _locs
    cc = shop.cfg.get("crawl") or {}
    index = cc.get("sitemap_url")
    if not index:
        return []
    try:
        locs, ist_index = _locs(shop, sess, index)
    except Exception as e:  # noqa: BLE001
        print(f"⚠️  Kategorie-Sitemap nicht lesbar: {e}")
        return []
    teile = [u for u in locs if "categor" in urlparse(u).path.lower()] if ist_index else []
    out = []
    for t in teile:
        try:
            urls, _ = _locs(shop, sess, t)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Kategorie-Sitemap {t} nicht lesbar: {e}")
            continue
        for u in urls:
            p = urlparse(u)
            if p.query or not shop.is_internal(u) or not p.path.endswith("/"):
                continue
            if any(x in p.path.lower() for x in OHNE) or _ignoriert(p.path, ignorieren):
                continue
            out.append((_name_aus_pfad(p.path), p.path))
    return out


def discover(shop: Shop, sess) -> list[tuple[str, str]]:
    """[(name, pfad)] aller Kategorie-Links aus dem Hauptmenü der Startseite (ohne #-Links,
    ohne Links mit Parametern wie Marken-Filter ?gender= oder Teaser-Tracking)."""
    cc = shop.cfg.get("kategorien") or {}
    ignorieren = cc.get("ignorieren", [])
    fixed = [(c["name"], c["path"]) for c in cc.get("immer", [])]
    r, _, err = shop.get(sess, shop.locale + "/")
    found = []
    if r is not None and r.ok:
        doc = soup(r.text)
        sel = cc.get("nav_selector", NAV_SELECTORS)
        for a in doc.select(sel):
            href = a.get("href", "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
                continue
            u = urljoin(shop.url(shop.locale + "/"), href)
            if not shop.is_internal(u) or urlparse(u).query:
                continue
            path = urlparse(u).path
            if not path.endswith("/") or path.rstrip("/") == shop.locale.rstrip("/"):
                continue
            if any(x in path.lower() for x in OHNE) or _ignoriert(path, ignorieren):
                continue
            text = " ".join(a.get_text(" ", strip=True).split()) or path.strip("/").split("/")[-1]
            found.append((text, path))
    # Zusätzlich alle Kategorien aus der Kategorie-Sitemap (OXID: categories_shop_N_page_M.xml),
    # damit auch Kategorien ohne Menüpunkt (Unterkategorien, Sale, Neuheiten …) geprüft werden.
    if cc.get("aus_sitemap", True):
        found += _aus_sitemap(shop, sess, ignorieren)
    seen, out = set(), []
    for name, path in fixed + found:
        if path in seen:
            continue
        seen.add(path)
        out.append((name, path))
    # Namen eindeutig machen: Bereich (Damen/Herren/Kinder) voranstellen, bei Gleichstand den Zwischenpfad
    named = []
    for n, p in out:
        teile = [t for t in p.strip("/").split("/") if t]
        if len(teile) > 1 and not n.lower().startswith(teile[0].lower()):
            n = f"{teile[0].replace('-', ' ').title()} › {n}"
        named.append((n, p))
    zaehl = {}
    for n, _ in named:
        zaehl[n] = zaehl.get(n, 0) + 1
    final = []
    for n, p in named:
        teile = [t for t in p.strip("/").split("/") if t]
        if zaehl[n] > 1 and len(teile) > 2:
            zw = {"maedchen": "Mädchen"}.get(teile[1], teile[1].replace("-", " ").title())
            n = f"{n} ({zw})"
        final.append((n, p))
    return final[: int(cc.get("max", 150))]


def _sammle(shop: Shop, doc, box: str, link_sel: str, name_sel: str, pdps: dict | None, label: str):
    boxes = doc.select(box)
    if pdps is None:
        return boxes
    for b in boxes:
        a = b.select_one(link_sel) or b.select_one("a[href]")
        if not a:
            continue
        u = urljoin(shop.base + "/", a["href"]).split("?")[0].split("#")[0]
        if not u.startswith(shop.base):
            continue
        name_el = b.select_one(name_sel) or a
        marke = b.select_one(".manufacturer")
        nm = " ".join(((marke.get_text(" ", strip=True) + " ") if marke else "").split()
                      + name_el.get_text(" ", strip=True).split())
        e = pdps.setdefault(u, {"name": nm[:60], "kats": []})
        if label and label not in e["kats"] and len(e["kats"]) < 3:
            e["kats"].append(label)
    return boxes


def _anzahl(doc, count_sel: str) -> int | None:
    el = doc.select_one(count_sel)
    if el is None:
        el = doc.select_one(".list-title-count")
    if el is None:
        return None
    m = re.search(r"\d[\d.]*", el.get_text(" ", strip=True))
    return int(m.group(0).replace(".", "")) if m else None


def count_products(shop: Shop, sess, path: str, box: str, max_pages: int, pdps: dict | None = None,
                   label: str = "") -> tuple[int | None, str]:
    """Produktanzahl einer Kategorie. (anzahl|None, fehler); anzahl -1 = Inhaltsseite ohne Produktliste.
    Liest die Gesamtzahl aus `.js-count-max`. Fehlt sie, wird über „Mehr laden“ (?pgNr=N&loadpartial=1) geblättert.
    Sammelt nebenbei die Produkt-URLs der ersten Seite(n) in `pdps`."""
    link_sel = _sel(shop, "product_link", "a.listDetails[href], .product-image a[href]")
    name_sel = ".title"
    count_sel = _sel(shop, "count_max", ".js-count-max")
    extra_seiten = int((shop.cfg.get("kategorien") or {}).get("pdp_seiten", 1) or 1)
    r, _, err = shop.get(sess, path)
    if err or r is None or r.status_code >= 400:
        return None, err or f"HTTP {r.status_code}"
    doc = soup(r.text)
    boxes = _sammle(shop, doc, box, link_sel, name_sel, pdps, label)
    total = _anzahl(doc, count_sel)
    if total is None and not boxes and doc.select_one(LISTING_MARKER) is None:
        return -1, ""   # Landingpage/Inhaltsseite (z. B. Ratgeber im Menü): keine Produktliste zu zählen
    if total is not None and extra_seiten <= 1:
        return total, ""
    # ohne Anzahl-Anzeige (oder mehr PDPs gewünscht): weitere Seiten über „Mehr laden“ holen
    gezaehlt, first_prev = len(boxes), (str(boxes[0])[:300] if boxes else None)
    seiten = max_pages if total is None else min(max_pages, extra_seiten)
    sep = "&" if "?" in path else "?"
    for p in range(1, seiten):
        if total is not None and gezaehlt >= total:
            break
        r2, _, err2 = shop.get(sess, f"{path}{sep}pgNr={p}&loadpartial=1")
        if err2 or r2 is None or r2.status_code >= 400:
            break
        b2 = _sammle(shop, soup(r2.text), box, link_sel, name_sel, pdps, label)
        if not b2 or str(b2[0])[:300] == first_prev:
            break
        first_prev = str(b2[0])[:300]
        gezaehlt += len(b2)
    return (total if total is not None else gezaehlt), ""


def check_pdps(shop: Shop, sess, pdps: dict, workers: int, limit: int):
    """Ruft jede Produktseite einmal auf. -> [(url, status|None, fehler, lieferbar|None)]"""
    urls = list(pdps)[:limit]

    def one(u):
        r, _, err = shop.get(sess, u)
        if r is None:
            return u, None, err, None
        lief = None
        if r.status_code == 200:
            m = AVAIL_RE.search(r.text[:400000])
            if m:
                lief = bool(re.search("instock", m.group(1) or m.group(2) or "", re.I))
        return u, r.status_code, "", lief
    with ThreadPoolExecutor(max_workers=workers) as ex:
        out = list(ex.map(one, urls))
    # 403/429 = Bot-Schutz hat gebremst, nicht die Seite kaputt: langsam einzeln nachprüfen
    import time as _t
    for i, (u, st, err, lief) in enumerate(out):
        if st in (403, 429) and not shop.gesperrt:
            _t.sleep(1.0)
            out[i] = one(u)
    return out


def run(shop: Shop) -> Result:
    res = Result("kategorien")
    cc = shop.cfg.get("kategorien") or {}
    # spart GitHub-Minuten: geplante Läufe zählen nur alle X Stunden
    import os
    from datetime import datetime, timedelta, timezone
    every = int(cc.get("alle_x_stunden", 1) or 1)
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule" and (datetime.now(timezone.utc) - timedelta(minutes=17)).hour % every:  # GitHub startet oft verspätet
        res.stats["uebersprungen"] = True
        return res
    box = _sel(shop, "product_box", ".productBox")
    sess = besucher_session(shop)
    cats = discover(shop, sess)
    if not cats:
        res.add("MITTEL", "Kategorie", "Keine Kategorien in der Navigation gefunden", shop.url(shop.locale + "/"), "",
                "Navigation/Theme geändert? Selektor in config.yaml (kategorien.nav_selector) prüfen.")
        return res
    max_pages = int(cc.get("max_seiten", 15))
    pdps = {}
    with ThreadPoolExecutor(max_workers=(shop.cfg.get("crawl") or {}).get("workers", 2)) as ex:
        counts = list(ex.map(lambda c: (c, *count_products(shop, sess, c[1], box, max_pages, pdps, c[0])), cats))
    result = {}
    erreich = []
    inhaltsseiten = 0
    for (name, path), n, err in counts:
        if n == -1:
            inhaltsseiten += 1
            erreich.append({"gruppe": "Kategorien", "name": name, "url": shop.url(path), "http": 200,
                            "ok": True, "detail": "Inhaltsseite ohne Produktliste"})
            continue
        erreich.append({"gruppe": "Kategorien", "name": name, "url": shop.url(path), "http": "" if n is None else 200,
                        "ok": n is not None, "detail": (err if n is None else f"{n} Artikel")})
        if n is None:
            if err.startswith("übersprungen"):
                continue   # Lauf wegen Bot-Schutz gestoppt
            res.add("HOCH", "Kategorie", f"Kategorie „{name}“ nicht erreichbar ({err})", shop.url(path), "",
                    "Kategorie deaktiviert oder URL geändert? Menü (VCMS-Flyout) und 301-Weiterleitungen im OXID-Backend prüfen.")
            continue
        result[path] = {"name": name, "anzahl": n}
        if n == 0:
            res.add("HOCH", "Kategorie", f"Kategorie „{name}“ zeigt keine Produkte", shop.url(path), "",
                    "Artikelzuordnung, Bestand und Aktiv-Status der Artikel im OXID-Backend prüfen.")
    res.stats["kategorien"] = result
    res.stats["kategorien_gesamt"] = len(counts) - inhaltsseiten
    res.stats["kategorien_ok"] = len(result)

    # --- Produktseiten (PDPs): jede in den Kategorien verlinkte Produktseite einmal aufrufen
    pc = cc.get("produktseiten") or {}
    if pc.get("pruefen", True) and pdps:
        checked = check_pdps(shop, sess, pdps, int(pc.get("workers", 2)), int(pc.get("max", 3000)))
        checked = [c for c in checked if not (c[1] is None and str(c[2]).startswith("übersprungen"))]
        blockiert = [u for u, st, _, _ in checked if st in (403, 429)]
        bad = [(u, st, err) for u, st, err, _ in checked if (st is None or st >= 400) and st not in (403, 429)]
        res.stats["pdp_gesamt"] = len(checked) - len(blockiert)
        res.stats["pdp_ok"] = len(checked) - len(blockiert) - len(bad)
        res.stats["pdp_blockiert"] = len(blockiert)
        if blockiert:
            res.add("MITTEL", "Erreichbarkeit", f"{len(blockiert)} Produktseiten vom Bot-Schutz blockiert (403/429)",
                    blockiert[0], "Nicht geprüft, Ergebnis unvollständig.",
                    f"Hosting bitten, den User-Agent '{shop.ua}' freizugeben, oder workers in config.yaml senken.")
        res.stats["pdp_nicht_lieferbar"] = sum(1 for *_, l in checked if l is False)
        for u, st, err in bad:
            info = pdps[u]
            erreich.append({"gruppe": "Produktseiten", "name": info["name"], "url": u, "http": st or "",
                            "ok": False, "detail": "verlinkt in: " + ", ".join(info["kats"])})
            res.add("HOCH", "Produktseite", f"Produktseite „{info['name']}“ nicht erreichbar ({st or err})", u,
                    "verlinkt in: " + ", ".join(info["kats"]),
                    "Artikel deaktiviert oder SEO-URL geändert? Aus Kategorie entfernen oder 301 auf Nachfolger einrichten.",
                    theme="Erreichbarkeit & Technik")
    res.stats["erreichbarkeit"] = erreich
    leer = sum(1 for v in result.values() if v["anzahl"] == 0)
    res.ok("Sortiment & Bestand", f"{len(result)} Kategorien gezählt, {leer} leer"
           + (f", {inhaltsseiten} Inhaltsseiten übersprungen" if inhaltsseiten else ""))
    return res
