"""Stöbern-Prüfungen (stündlich, ohne Browser):
- 18 Alle Links im Hauptmenü erreichbar
- 19 „Mehr laden“ liefert weitere Artikel (OXID: `.js-load-next[data-link]` → ?pgNr=1&loadpartial=1)
- 20 SEO-Text auf Kategorieseiten vorhanden (OXID: `.categoryDescription`)
- 21 Breadcrumbs vorhanden, verlinkt, erreichbar und korrekt ausgezeichnet (HTML `.breadcrumb` + JSON-LD BreadcrumbList)
Alle Kategorieseiten aus dem Menü werden dabei genau einmal abgerufen.
"""
from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

from .core import Result, Shop, jsonld_objects, soup, status_label

# OXID-Theme TRE/THO: komplettes Hauptmenü inkl. Flyouts (Kategorien, Marken, Inspiration, Service-Links)
NAV_SELECTORS = "nav.navbar a[href]"
# Fallback für SEO-Text, falls `.categoryDescription` fehlt: redaktioneller Text ohne Liste, Menü, Footer …
ENTFERNEN = ("style, script, noscript, header, footer, nav, .productBox, .boxwrapper, [id^=boxwrapper], .offcanvas, "
             ".modal, #usercentrics-root, .filter-wrapper, .breadcrumb, [class*=breadcrumb], .subcategory-row, "
             "[class*=newsletter], .page-header, .list-header, .refineParams, form")
OHNE = ("/mein-konto", "/warenkorb", "/mein-merkzettel", "/index.php", "/inspiration", "/marken", "/storefinder",
        "/kontakt", "/haeufige-fragen", "/en/")
LISTING_MARKER = ".js-count-max, .list-title-count, [id^=boxwrapper_productList], #productList, .productBox"


def _sel(shop: Shop, key: str, default: str) -> str:
    return ((shop.cfg.get("journey") or {}).get("selectors") or {}).get(key, default)


def _nav_links(shop: Shop, sess, sel: str) -> tuple[list[tuple[str, str]], str]:
    r, _, err = shop.get(sess, shop.locale + "/")
    if r is None or not r.ok:
        return [], status_label(r, err)
    base = shop.url(shop.locale + "/")
    seen, out = set(), []
    for a in soup(r.text).select(sel):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        u = urljoin(base, href).split("#")[0]
        if not shop.is_internal(u) or u in seen:
            continue
        seen.add(u)
        name = " ".join(a.get_text(" ", strip=True).split()) or a.get("title") or a.get("aria-label") or urlparse(u).path
        out.append((name[:60], u))
    return out, ""


def seo_woerter(doc, sel: str = ".categoryDescription") -> int:
    """Wörter redaktionellen Texts auf einer Kategorieseite. OXID: Inhalt von `.categoryDescription`
    (doppelte Zeilen, z. B. Mobil/Desktop, nur einmal gezählt). Fehlt der Block, zählt der Text im
    Inhaltsbereich ohne Produktliste, Menü, Footer, Breadcrumb."""
    bloecke = doc.select(sel) if sel else []
    if not bloecke:
        main = doc.select_one("main, #content") or doc.body
        if main is None:
            return 0
        m = copy.copy(main)
        for x in m.select(ENTFERNEN):
            x.decompose()
        bloecke = [m]
    zeilen = []
    for b in bloecke:
        for z in b.get_text("\n").split("\n"):
            z = " ".join(z.split())
            if z and z not in zeilen:
                zeilen.append(z)
    return len(" ".join(zeilen).split())


def breadcrumb(doc, sel: str = ".breadcrumb") -> list[dict] | None:
    """Sichtbare Breadcrumb (OXID: `ol.breadcrumb > li > a`). [{name, href, pos}] oder None.
    pos stammt aus der JSON-LD-BreadcrumbList (gleicher Name), sonst leer."""
    lst = doc.select_one(sel)
    if lst is None:
        return None
    ld = {}
    for o in jsonld_objects(doc):
        if o.get("@type") == "BreadcrumbList":
            for it in o.get("itemListElement") or []:
                if isinstance(it, dict):
                    ld.setdefault(" ".join(str(it.get("name", "")).split()).lower(), str(it.get("position", "")))
    out = []
    for li in lst.select("li"):
        a = li.select_one("a[href]")
        name = " ".join(li.get_text(" ", strip=True).split())
        if not name and a is None:
            continue
        out.append({"name": name, "href": a["href"] if a else "", "pos": ld.get(name.lower(), "")})
    return out or None


def breadcrumb_markup(doc) -> list[str]:
    """Probleme der strukturierten BreadcrumbList (JSON-LD bzw. Microdata) laut Google-Vorgabe."""
    listen = [o for o in jsonld_objects(doc) if o.get("@type") == "BreadcrumbList"]
    if not listen:
        if doc.select_one('[itemtype*="BreadcrumbList"]') is not None:
            return []
        return ["keine BreadcrumbList (JSON-LD)"]
    probleme = []
    items = [it for it in (listen[0].get("itemListElement") or []) if isinstance(it, dict)]
    pos = [str(it.get("position", "")) for it in items]
    if pos and pos[0] == "0":
        probleme.append("Positionen beginnen bei 0 statt 1")
    ohne = [str(it.get("name", "?")) for it in items[:-1] if not it.get("item")]
    if ohne:
        probleme.append("Einträge ohne Link: " + ", ".join(dict.fromkeys(ohne)))
    return probleme


def run(shop: Shop) -> Result:
    res = Result("navigation")
    nc = shop.cfg.get("navigation") or {}
    from .categories import besucher_session
    sess = besucher_session(shop)
    workers = int((shop.cfg.get("crawl") or {}).get("workers", 2))
    home = shop.url(shop.locale + "/")
    box = _sel(shop, "product_box", ".productBox")
    link_sel = _sel(shop, "product_link", "a.listDetails[href], .product-image a[href]")
    bc_sel = _sel(shop, "breadcrumb", ".breadcrumb")

    # --- 18: alle Menü-Links ------------------------------------------------
    links, err = _nav_links(shop, sess, nc.get("selector", NAV_SELECTORS))
    if not links:
        res.step("18", "Alle Links im Menü erreichbar", False, f"Menü nicht lesbar {err}".strip())
        return res
    # Kategorie-Links (ohne Parameter) zuerst, damit sie bei max_links sicher geprüft werden
    links.sort(key=lambda x: ("?" in x[1], any(o in urlparse(x[1]).path.lower() for o in OHNE)))
    links = links[: int(nc.get("max_links", 150))]

    def hole(item):
        name, u = item
        r, secs, e = shop.get(sess, u)
        if r is not None and r.status_code in (403, 429) and not shop.gesperrt:  # Bot-Schutz: langsam nochmal
            import time
            time.sleep(3)
            r, secs, e = shop.get(sess, u)
        return name, u, r, e

    with ThreadPoolExecutor(max_workers=workers) as ex:
        seiten = list(ex.map(hole, links))
    kaputt, blockiert = [], 0
    for name, u, r, e in seiten:
        if (r is not None and r.status_code in (403, 429)) or (r is None and str(e).startswith("übersprungen")):
            blockiert += 1
        elif r is None or r.status_code >= 400:
            kaputt.append((name, u, status_label(r, e)))
            res.add("HOCH", "Navigation", f"Kaputter Link „{name}“ im Menü ({status_label(r, e)})", u,
                    f"gefunden auf: {urlparse(home).path} · Bereich „Hauptmenü“",
                    "Menüpunkt im OXID-Backend (Kategorie bzw. VCMS-Flyout) korrigieren oder 301 einrichten.")
    geprueft = len(seiten) - blockiert
    res.stats["nav_links_gesamt"] = geprueft
    res.stats["nav_links_ok"] = geprueft - len(kaputt)
    res.step("18", "Alle Links im Menü erreichbar", not kaputt,
             (f"{len(kaputt)} kaputt: " + ", ".join(n for n, _, _ in kaputt[:4])) if kaputt
             else f"{geprueft} Menü-Links geprüft" + (f", {blockiert} vom Bot-Schutz blockiert" if blockiert else ""))

    # Kategorieseiten mit Produktliste (Pfad endet auf /, keine Parameter, kein Service-Bereich) für 19–21
    status_cache = {u.split("#")[0]: (r.status_code if r is not None else None) for _, u, r, _ in seiten}
    kats = []
    for name, u, r, e in seiten:
        p = urlparse(u).path
        if r is None or not r.ok or "?" in u or not p.endswith("/") or p.rstrip("/") == shop.locale.rstrip("/"):
            continue
        if any(x in p.lower() for x in OHNE):
            continue
        doc = soup(r.text)
        if doc.select_one(LISTING_MARKER) is None:
            continue   # Inhaltsseite (z. B. Ratgeber) statt Kategorie-Listing
        kats.append((name, u, doc))

    # --- 19: „Mehr laden“ ---------------------------------------------------
    lm_ok, lm_bad, lm_detail = 0, [], ""
    soll = int(nc.get("mehr_laden_kategorien", 3))
    lm_sel = _sel(shop, "load_more", ".js-load-next[data-link]")
    for name, u, doc in kats[: soll * 4]:
        btn = doc.select_one(lm_sel)
        if btn is None or not btn.get("data-link"):
            continue   # nur eine Seite (OXID blendet den Knopf dann aus)
        url2 = urljoin(u, btn["data-link"])
        r2, _, e2 = shop.get(sess, url2)
        seite1 = {urljoin(u, a.get("href", "")).split("?")[0] for b in doc.select(box) for a in b.select(link_sel)[:1]}
        neu = []
        if r2 is not None and r2.ok:
            neu = [urljoin(u, a.get("href", "")).split("?")[0]
                   for b in soup(r2.text).select(box) for a in b.select(link_sel)[:1]]
            neu = [h for h in neu if h and h not in seite1]
        if neu:
            lm_ok += 1
            lm_detail = f"„{name}“: +{len(set(neu))} Artikel auf Seite 2"
        else:
            lm_bad.append(name)
            res.add("HOCH", "Kaufprozess", f"„Mehr laden“ liefert keine weiteren Artikel in „{name}“", u,
                    f"{urlparse(url2).path}?{urlparse(url2).query} → {status_label(r2, e2)}, {len(neu)} neue Artikel",
                    "Kategorie im Browser öffnen und „Weitere Produkte laden“ klicken. Agentur: Listing/loadpartial prüfen.")
        if lm_ok + len(lm_bad) >= soll:
            break
    if lm_ok or lm_bad:
        res.step("19", "„Mehr laden“ funktioniert", not lm_bad,
                 ("ohne Nachladen: " + ", ".join(lm_bad)) if lm_bad else f"{lm_ok} Kategorien geprüft, {lm_detail}")
    else:
        res.step("19", "„Mehr laden“ funktioniert", None, "keine Kategorie mit mehr als einer Seite gefunden")

    # --- 20: SEO-Text -------------------------------------------------------
    min_w = int(nc.get("seo_text_min_woerter", 80))
    seo_sel = _sel(shop, "seo_text", ".categoryDescription")
    ohne = []
    for name, u, doc in kats:
        w = seo_woerter(doc, seo_sel)
        if w < min_w:
            ohne.append((name, u, w))
    res.stats["seo_text_kategorien_gesamt"] = len(kats)
    res.stats["seo_text_kategorien_ok"] = len(kats) - len(ohne)
    if kats:
        if ohne:
            res.add("MITTEL", "SEO", f"{len(ohne)} von {len(kats)} Kategorien ohne SEO-Text (unter {min_w} Wörter)",
                    ohne[0][1], "; ".join(f"{n} ({w} Wörter)" for n, _, w in ohne)[:1500],
                    "SEO-Texte für die umsatzstärksten Kategorien schreiben (ca. 150–300 Wörter, Kategorie-Beschreibung im OXID-Backend).",
                    seiten=[(n, u, f"{w} Wörter") for n, u, w in ohne])
        res.step("20", "SEO-Texte auf Kategorieseiten", "hinweis" if ohne else True,
                 f"{len(kats) - len(ohne)} von {len(kats)} Kategorien mit Text (ab {min_w} Wörtern)")
    else:
        res.step("20", "SEO-Texte auf Kategorieseiten", None, "keine Kategorieseite mit Produktliste im Menü gefunden")

    # --- 21: Breadcrumbs ----------------------------------------------------
    pruef = [(n, u, d, "Kategorie") for n, u, d in kats]
    try:
        from .journey import testartikel
        pruef += [(t["name"], t["url"], t["doc"], "Produktseite") for t in testartikel(shop, sess)
                  if not t.get("fehler") and t.get("doc") is not None]
    except Exception:  # noqa: BLE001 – Testartikel fehlen: Breadcrumbs nur auf Kategorien prüfen
        pass
    fehlt, falsch, markup, ziele = [], [], set(), {}
    for name, u, doc, art in pruef:
        bc = breadcrumb(doc, bc_sel)
        if not bc:
            fehlt.append((name, u, art))
            continue
        for b in bc:
            if b["href"]:
                ziele.setdefault(urljoin(u, b["href"]).split("#")[0], set()).add(urlparse(u).path)
        letzte = urljoin(u, bc[-1]["href"]).split("?")[0].rstrip("/") if bc[-1]["href"] else ""
        if art == "Kategorie" and letzte and letzte != u.split("?")[0].rstrip("/"):
            falsch.append((name, u, f"letzter Eintrag „{bc[-1]['name']}“ zeigt auf {urlparse(letzte).path}"))
        markup.update(breadcrumb_markup(doc))
    tot = []
    if ziele:
        offen = [z for z in ziele if z not in status_cache][: int(nc.get("breadcrumb_ziele_max", 60))]
        with ThreadPoolExecutor(max_workers=workers) as ex:
            erg = list(ex.map(lambda z: (z, shop.get(sess, z)), offen))
        for z, (r, _, e) in erg:
            status_cache[z] = r.status_code if r is not None else (None if not str(e).startswith("übersprungen") else 0)
        for z in ziele:
            st = status_cache.get(z, 0)
            if st == 0 or st in (403, 429):
                continue   # nicht geprüft (Grenze erreicht bzw. Bot-Schutz)
            if st is None or st >= 400:
                tot.append(z)
                res.add("HOCH", "Navigation", f"Kaputter Breadcrumb-Link (HTTP {st})" if st else "Kaputter Breadcrumb-Link",
                        z, "gefunden auf: " + ", ".join(sorted(ziele[z])[:3]) + " · Bereich „Breadcrumb“",
                        "Kategorie-Zuordnung bzw. Kategorie-URL im OXID-Backend prüfen.")
    for name, u, art in fehlt:
        res.add("MITTEL", "Navigation", f"Keine Breadcrumb auf {art} „{name}“", u, "",
                "Breadcrumb hilft Kunden zurück zur Kategorie und Google beim Verständnis. Theme/Template prüfen.")
    for name, u, d in falsch:
        res.add("MITTEL", "Navigation", f"Breadcrumb passt nicht zur Seite „{name}“", u, d,
                "Kategorie-Zuordnung (Hauptkategorie) im OXID-Backend prüfen.")
    if markup:
        res.add("NIEDRIG", "SEO", "Breadcrumb-Auszeichnung (schema.org) unvollständig", pruef[0][1] if pruef else home,
                "; ".join(sorted(markup)),
                "Agentur: BreadcrumbList als JSON-LD laut Google-Vorgabe auszeichnen (position ab 1, jedes Element außer dem letzten mit item-URL).")
    if pruef:
        probleme = len(fehlt) + len(falsch) + len(tot)
        res.step("21", "Breadcrumbs stimmen und funktionieren", not probleme,
                 (f"{len(fehlt)} ohne, {len(falsch)} falsch, {len(tot)} kaputte Links" if probleme
                  else f"{len(pruef)} Seiten geprüft, {len(ziele)} Links erreichbar")
                 + (" · Auszeichnung unvollständig" if markup else ""))
    res.ok("Kaufprozess & Usability", f"{geprueft} Menü-Links, {len(kats)} Kategorieseiten geprüft")
    return res
