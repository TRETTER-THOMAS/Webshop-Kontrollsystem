"""SEO-Wächter (stündlich, ohne Systemzugang): Indexierbarkeit wichtiger Seiten + Änderungen an robots.txt/Sitemap.

1. Indexierbarkeit von Startseiten, Testkategorien (inkl. Seite 2) und Topseller-PDPs:
   noindex (Meta + X-Robots-Tag), Canonical (fehlt, zeigt woanders hin, kaputt), hreflang
   (nur wenn seo.hreflang aktiv: doppelte Sprachcodes, erwartete Codes fehlen, Ziele nicht erreichbar).
   Produktdaten für Google aus JSON-LD (OXID gibt kein Microdata aus).
2. robots.txt und die Sitemaps aus seo.sitemaps (OXID: Sitemap-Index + Filter-Sitemap) werden als Referenz
   gespeichert (Tab „Referenz“).
   Ändert sich etwas, entsteht ein Befund mit den geänderten Zeilen.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urljoin, urlparse

from .core import Result, Shop, jsonld_objects, soup

LOC_RE = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.S)


def _norm(u: str) -> str:
    p = urlparse(u)
    return (p.netloc.replace("www.", "") + p.path.rstrip("/") + ("?" + p.query if p.query else "")).lower()


PRODUKT_FELDER = (("name", "Name"), ("image", "Bild"), ("price", "Preis"), ("priceCurrency", "Währung"),
                  ("availability", "Verfügbarkeit"), ("brand", "Marke"), ("sku", "Artikelnummer"))


def _produktdaten(doc):
    """(ist_produktseite, fehlende Angaben) aus JSON-LD `Product` (OXID), ersatzweise Microdata."""
    for o in jsonld_objects(doc):
        typ = o.get("@type")
        if typ != "Product" and not (isinstance(typ, list) and "Product" in typ):
            continue
        offers = o.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        if offers.get("@type") == "AggregateOffer" and "price" not in offers:
            offers = {**offers, "price": offers.get("lowPrice")}
        fehlt = [lbl for k, lbl in PRODUKT_FELDER if offers.get(k) in (None, "", []) and o.get(k) in (None, "", [])]
        if not any(k.startswith("gtin") and (o.get(k) or offers.get(k)) for k in set(o) | set(offers)):
            fehlt.append("GTIN/EAN")
        return True, fehlt
    prod = doc.select_one('[itemtype$="/Product"]')
    if prod is None:
        return False, []
    fehlt = [lbl for k, lbl in PRODUKT_FELDER if prod.find(attrs={"itemprop": k}) is None]
    if not prod.find(attrs={"itemprop": re.compile(r"^gtin")}):
        fehlt.append("GTIN/EAN")
    return True, fehlt


def _page_checks(shop: Shop, sess, res: Result, name: str, path: str, sev_noindex: str, cache: dict, sc: dict, sammel: dict):
    url = shop.url(path)
    r, _, err = shop.get(sess, path)
    if r is None or r.status_code >= 400:
        return None  # Erreichbarkeit meldet smoke/journey
    if "?" not in path and urlparse(r.url).path.rstrip("/") != path.rstrip("/"):
        return None  # leitet weiter (z. B. /eu-de/ → /de-de): kein eigener Index-Kandidat
    doc = soup(r.text)
    xr = (r.headers.get("X-Robots-Tag") or "").lower()
    meta = doc.find("meta", attrs={"name": "robots"})
    robots = (meta.get("content") or "").lower() if meta else ""
    if "noindex" in robots or "noindex" in xr:
        res.add(sev_noindex, "SEO", f"{name} steht auf noindex", url,
                f"meta robots: {robots or '–'} · X-Robots-Tag: {xr or '–'}",
                "Sofort prüfen: Seite fliegt aus dem Google-Index. SEO-Einstellung bzw. Theme-Deploy zurückdrehen.")
    can = doc.find("link", rel="canonical")
    href = (can.get("href") or "").strip() if can else ""
    expected = urljoin(r.url, path) if "?" in path else r.url
    if not href:
        res.add("MITTEL", "SEO", f"{name}: kein Canonical", url, "", "Canonical-Tag im Theme ergänzen.")
    elif href.count("?") > 1 or " " in href:
        res.add("HOCH", "SEO", f"{name}: Canonical ist fehlerhaft", url, f"Canonical: {href}",
                "Canonical-Ausgabe im Theme/SEO-Plugin korrigieren (Parameter doppelt angehängt).")
    elif _norm(href) != _norm(expected):
        res.add("HOCH", "SEO", f"{name}: Canonical zeigt auf eine andere URL", url, f"Canonical: {href}",
                "Prüfen, ob gewollt. Sonst rankt Google die falsche URL.")
    # hreflang
    alts = [(l.get("hreflang", ""), l.get("href", "")) for l in doc.find_all("link", rel="alternate") if l.get("hreflang")]
    if sc.get("hreflang", True):
        codes = {}
        for c, h in alts:
            codes.setdefault(c.lower(), []).append(h)
        dup = {c: hs for c, hs in codes.items() if len(set(hs)) > 1 and c != "x-default"}
        if dup:  # gesammelt, am Ende ein Befund für alle Seiten (eine Ursache = ein Befund)
            sammel.setdefault("dup", []).append((name, url, {c: sorted(set(hs)) for c, hs in dup.items()}))
        missing = [c for c in sc.get("hreflang_erwartet", []) if c.lower() not in codes]
        if alts and missing:
            sammel.setdefault("fehlt:" + ", ".join(missing), []).append((name, url, sorted(codes)))
        if sc.get("hreflang_ziele_pruefen", False):
            for c, h in alts:
                k = _norm(h)
                if k not in cache:
                    rr, _, _ = shop.get(sess, h, allow_redirects=False)
                    cache[k] = rr.status_code if rr is not None else None
                st = cache[k]
                if st is None or st >= 300:
                    res.add("NIEDRIG", "SEO", f"{name}: hreflang-Ziel antwortet nicht mit 200 ({st})", url,
                            f"{c} → {h}", "hreflang muss auf die finale, indexierbare URL zeigen (keine Weiterleitung).")
    # Onpage-Daten sammeln (Auswertung gebündelt in run)
    h1 = [" ".join(h.get_text(" ", strip=True).split()) for h in doc.find_all("h1")]
    md = doc.find("meta", attrs={"name": "description"})
    main = doc.select_one("main, #content") or doc
    imgs = [i for i in main.find_all("img") if (i.get("src") or i.get("data-src") or i.get("srcset"))]
    prod, pfehlt = _produktdaten(doc)
    sammel.setdefault("onpage", []).append({
        "name": name, "url": url, "title": " ".join((doc.title.get_text() if doc.title else "").split()),
        "desc": " ".join(((md.get("content") if md else "") or "").split()), "h1": h1,
        "imgs": len(imgs), "noalt": sum(1 for i in imgs if not (i.get("alt") or "").strip()),
        "og": bool(doc.find("meta", attrs={"property": "og:image"}) and doc.find("meta", attrs={"property": "og:title"})),
        "ist_pdp": prod, "pfehlt": pfehlt})
    return {"robots": robots, "canonical": href, "hreflang": len(alts)}


def run(shop: Shop) -> Result:
    res = Result("seo")
    sc = shop.cfg.get("seo") or {}
    from .categories import besucher_session
    sess = besucher_session(shop)
    cache = {}
    pages = []
    # Startseiten: OXID ohne Storefront-Präfix → nur „/“ (weitere Startseiten über technik.storefronts)
    roots = {(sf or "").rstrip("/") for sf in (shop.cfg.get("technik") or {}).get("storefronts", [""])} | \
        {shop.locale.rstrip("/")}
    for p in shop.cfg.get("key_pages", []):
        if p["path"].split("?")[0].rstrip("/") in roots:
            pages.append((p["name"], p["path"], "KRITISCH"))
    jc = shop.cfg.get("journey", {})
    for c in jc.get("categories", [])[:3]:
        path = c["path"] if isinstance(c, dict) else c
        pages.append((f"Kategorie {path.rstrip('/').rsplit('/', 1)[-1]}", path, "KRITISCH"))
    if jc.get("categories"):
        # Seite 2 nur prüfen, wenn sie auch als Link verlinkt ist (Pagination-Link oder rel=next).
        # OXID-Theme lädt per „Weitere Produkte laden“ (?pgNr=1&loadpartial=1) nach: dann gibt es keine
        # Seite 2, die Google sieht, und die Prüfung entfällt.
        kp = [c["path"] if isinstance(c, dict) else c for c in jc["categories"]]
        # eine Listing-Kategorie nehmen (Oberkategorien wie /damen/ sind Landingpages ohne Produktliste)
        c0 = next((c for c in kp if c.strip("/").count("/") >= 1), kp[0])
        r0, _, _ = shop.get(sess, c0)
        if r0 is not None and r0.ok:
            d0 = soup(r0.text)
            nxt = d0.find("link", rel="next") or next(
                (a for a in d0.select('a[href*="pgNr=1"]') if "loadpartial" not in a.get("href", "")
                 and "sortlink" not in (a.get("class") or [])), None)
            if nxt is not None and nxt.get("href"):
                pages.append((f"Kategorie {c0.rstrip('/').rsplit('/', 1)[-1]} Seite 2", nxt.get("href"), "HOCH"))
    try:
        from .journey import testartikel
        artikel = [t for t in testartikel(shop, sess) if not t.get("fehler")][:3]
    except Exception:  # noqa: BLE001
        artikel = []
    for t in artikel:
        pages.append((t["name"], t["path"], "HOCH"))
    ok = 0
    sammel = {}
    for name, path, sev in pages:
        if _page_checks(shop, sess, res, name, path, sev, cache, sc, sammel) is not None:
            ok += 1
    _onpage(res, sammel.pop("onpage", []), sc)
    for key, liste in sammel.items():
        seiten = "; ".join(f"{n}" for n, _, _ in liste)
        if key == "dup":
            bsp = liste[0][2]
            det = "Beispiel " + liste[0][0] + ": " + " | ".join(f"{c} → " + ", ".join(h.replace(shop.base, "") or "/" for h in hs)
                                                                   for c, hs in sorted(bsp.items()))
            res.add("MITTEL", "SEO", f"hreflang: Sprachcode mehrfach vergeben ({len(liste)} von {ok} Seiten)", liste[0][1],
                    (det + " · betroffen: " + seiten)[:1500],
                    "Hreflang-Zuordnung korrigieren: jeder Sprachcode zeigt auf genau eine URL.",
                    seiten=[(n, u, "") for n, u, _ in liste])
        else:
            fehlt = key.split(":", 1)[1]
            res.add("MITTEL", "SEO", f"hreflang fehlt für {fehlt} ({len(liste)} von {ok} Seiten)", liste[0][1],
                    ("vorhanden: " + ", ".join(liste[0][2]) + " · betroffen: " + seiten)[:1500],
                    "Sprach-/Regionscodes im Theme korrekt ausgeben (siehe seo.hreflang_erwartet).",
                    seiten=[(n, u, "") for n, u, _ in liste])
    res.stats["seo_seiten_geprueft"] = ok
    res.stats["seo_noindex"] = sum(1 for f in res.findings if "noindex" in f.title)
    if not sc.get("hreflang", True):
        res.check("S05", None, "nicht geprüft: Shop nutzt kein hreflang (nur ein deutschsprachiger Onlineshop)")

    # --- Referenzen: robots.txt + Sitemaps ---------------------------------
    ref = {}
    r, _, err = shop.get(sess, "/robots.txt")
    if r is not None and r.ok:
        ref["robots.txt"] = r.text.strip()
    if sc.get("sitemaps"):
        # OXID: Sitemap-Index (Teil-Sitemaps products_/categories_/manufacturers_shop_N_page_X.xml) + Filter-Sitemap
        for sm in sc["sitemaps"]:
            r, _, err = shop.get(sess, sm)
            if r is None or not r.ok:
                continue
            locs = [l.replace("&amp;", "&") for l in LOC_RE.findall(r.text)]
            if "<sitemapindex" in r.text:
                # Seitenzahl ignorieren, sonst meldet jedes neue 1000er-Paket eine „Änderung“
                kids = sorted(set(re.sub(r"(_page)?[_-]\d+\.xml(\.gz)?$", "", urlparse(u).path.rsplit("/", 1)[-1])
                                  for u in locs))
                ref["sitemap-index " + sm] = "\n".join(kids)
            else:
                pfade = sorted(set(urlparse(u).path + (("?" + urlparse(u).query) if urlparse(u).query else "")
                                   for u in locs))
                wert = "\n".join(pfade)
                if len(wert) <= int(sc.get("sitemap_referenz_max_zeichen", 40000)):
                    ref["sitemap " + sm] = wert
    else:
        for loc in sc.get("sitemap_storefronts", [""]):
            r, _, err = shop.get(sess, loc.rstrip("/") + "/sitemap.xml")
            if r is not None and r.ok:
                kids = sorted(re.sub(r"-\d+\.xml(\.gz)?$", "", urlparse(u).path.rsplit("/", 1)[-1])
                              for u in LOC_RE.findall(r.text))
                ref["sitemap-index " + loc] = "\n".join(kids)
    res.stats["referenz"] = ref
    return res


def _onpage(res: Result, seiten: list, sc: dict):
    """Title, Meta-Beschreibung, H1, Produktdaten, Alt-Texte, Social-Vorschau: je Thema ein gebündelter Befund."""
    if not seiten:
        return
    n = len(seiten)
    tmin, tmax = sc.get("title_min", 15), sc.get("title_max", 65)
    dmin, dmax = sc.get("desc_min", 70), sc.get("desc_max", 165)

    def melde(cid, sev, titel, probleme, todo, hinweis=False):
        if not probleme:
            res.check(cid, True, f"{n} Seiten geprüft")
            return
        res.check(cid, "hinweis" if hinweis else False, f"{len(probleme)} von {n} Seiten: " + "; ".join(p[1] for p in probleme[:3]))
        res.add(sev, "SEO", f"{titel} ({len(probleme)} von {n} Seiten)", probleme[0][0],
                "; ".join(p[1] for p in probleme)[:1500], todo, seiten=probleme)

    # Title
    titel = {}
    for s in seiten:
        titel.setdefault(s["title"].lower(), []).append(s["name"])
    p = []
    for s in seiten:
        t = s["title"]
        if not t:
            p.append((s["url"], f"{s['name']}: kein Titel"))
        elif len(t) > tmax:
            p.append((s["url"], f"{s['name']}: {len(t)} Zeichen (wird bei Google abgeschnitten): „{t[:60]}…“"))
        elif len(t) < tmin:
            p.append((s["url"], f"{s['name']}: nur {len(t)} Zeichen: „{t}“"))
        elif len(titel[t.lower()]) > 1 and not _gleiche_seite(titel[t.lower()]):
            p.append((s["url"], f"{s['name']}: gleicher Titel wie {', '.join(x for x in titel[t.lower()] if x != s['name'])[:60]}"))
    melde("S06", "MITTEL", "Seitentitel fehlt, ist doppelt oder unpassend lang", p,
          f"Titel je Seite individuell, ca. {tmin}–{tmax} Zeichen, wichtigstes Suchwort vorn (OXID: SEO-Reiter der Kategorie/des Artikels bzw. Titel-Template).")
    # Meta-Beschreibung
    p = []
    for s in seiten:
        d = s["desc"]
        if not d:
            p.append((s["url"], f"{s['name']}: keine Beschreibung"))
        elif len(d) > dmax:
            p.append((s["url"], f"{s['name']}: {len(d)} Zeichen (zu lang)"))
        elif len(d) < dmin:
            p.append((s["url"], f"{s['name']}: nur {len(d)} Zeichen"))
    melde("S07", "NIEDRIG", "Meta-Beschreibung fehlt oder ist unpassend lang", p,
          f"Beschreibung je Seite ca. {dmin}–{dmax} Zeichen mit Nutzen und Handlungsaufruf: verbessert die Klickrate bei Google.", hinweis=True)
    # H1
    p = []
    for s in seiten:
        if len(s["h1"]) == 0:
            p.append((s["url"], f"{s['name']}: keine H1"))
        elif len(s["h1"]) > 1:
            p.append((s["url"], f"{s['name']}: {len(s['h1'])} H1 („" + "“, „".join(h[:25] for h in s["h1"][:4]) + "“)"))
    melde("S08", "MITTEL", "Nicht genau eine H1-Überschrift", p,
          "Agentur: je Seite genau eine H1. Doppelte Blöcke für Mobil/Desktop und Newsletter-Überschrift als H2 bzw. div auszeichnen.")
    # Produktdaten
    pdps = [s for s in seiten if s["ist_pdp"]]
    if pdps:
        p = [(s["url"], f"{s['name']}: fehlt {', '.join(s['pfehlt'])}") for s in pdps if s["pfehlt"]]
        if p:
            res.check("S09", False, "; ".join(x[1] for x in p[:3]))
            res.add("MITTEL", "SEO", f"Produktdaten für Google unvollständig ({len(p)} von {len(pdps)} Produktseiten)", p[0][0],
                    "; ".join(x[1] for x in p)[:1000],
                    seiten=p, todo="Fehlende Angaben in den strukturierten Daten ergänzen: Voraussetzung für Preis/Verfügbarkeit im Google-Suchergebnis und fürs Merchant Center.")
        else:
            res.check("S09", True, f"{len(pdps)} Produktseiten: Name, Bild, Preis, Währung, Verfügbarkeit, Marke, Artikelnummer, GTIN vorhanden")
    # Alt-Texte
    bilder = sum(s["imgs"] for s in seiten)
    ohne = sum(s["noalt"] for s in seiten)
    quote = round(100 * ohne / bilder) if bilder else 0
    if bilder and quote > sc.get("alt_fehlt_max_prozent", 10):
        schlimm = sorted(seiten, key=lambda s: -s["noalt"])[:3]
        res.check("S10", "hinweis", f"{ohne} von {bilder} Bildern ohne Alt-Text ({quote} %)")
        res.add("NIEDRIG", "SEO", f"{ohne} von {bilder} Bildern ohne Alt-Text ({quote} %)", schlimm[0]["url"],
                "; ".join(f"{s['name']}: {s['noalt']} von {s['imgs']}" for s in schlimm),
                "Alt-Texte für Produkt- und Kampagnenbilder pflegen (Bildersuche, Barrierefreiheit).",
                seiten=[(s["name"], s["url"], f"{s['noalt']} von {s['imgs']} Bildern ohne Alt-Text")
                        for s in sorted(seiten, key=lambda s: -s["noalt"]) if s["noalt"]])
    else:
        res.check("S10", True, f"{bilder - ohne} von {bilder} Bildern mit Alt-Text")
    # Social-Vorschau
    p = [(s["url"], s["name"]) for s in seiten if not s["og"]]
    melde("S11", "NIEDRIG", "Vorschaubild/Titel für Social Media fehlt", p,
          "og:title und og:image im Theme ausgeben (Vorschau bei WhatsApp, Facebook, LinkedIn).", hinweis=True)


def _gleiche_seite(namen: list) -> bool:
    """Startseite DE/AT/CH dürfen denselben Titel haben."""
    return all(n.startswith("Startseite") for n in namen)


def compare(res: Result, old_rows, base_url: str):
    """Vergleicht die neuen Referenzen (res.stats['referenz']) mit den gespeicherten Zeilen [Schlüssel, Wert, Hash, Stand]."""
    new = res.stats.get("referenz") or {}
    old = {str(r[0]): str(r[1]) for r in old_rows if len(r) >= 2}
    for key, val in new.items():
        if key not in old:
            continue  # erster Lauf: Referenz anlegen
        if old[key].strip() == val.strip():
            continue
        a, b = old[key].splitlines(), val.splitlines()
        weg = [x for x in a if x not in b]
        neu = [x for x in b if x not in a]
        det = "; ".join([f"− {x}" for x in weg][:10] + [f"+ {x}" for x in neu][:10])
        if key == "robots.txt":
            hart = any(re.match(r"(?i)^disallow:\s*/\s*$", x.strip()) for x in neu) or \
                any(x.lower().startswith("sitemap:") for x in weg)
            res.add("KRITISCH" if hart else "HOCH", "SEO", "robots.txt wurde geändert", base_url + "/robots.txt", det,
                    "Änderung mit Agentur abgleichen. Ungewollte Sperren sofort zurücknehmen.")
        elif key.startswith("dns "):
            res.add("HOCH", "Technik", f"DNS-Eintrag geändert: {key[4:]}", "", det,
                    "Mit Agentur/IT abgleichen. Ungewollte Änderungen gefährden Mailzustellung.")
        elif key.startswith("recht "):
            res.add("NIEDRIG", "Recht", f"Rechtstext geändert: {key[6:]}", "", f"vorher {old[key]}, jetzt {val}",
                    "Info: Änderung bewusst? Kurz gegenlesen.")
        elif key.startswith("sitemap "):
            loc = key.split(" ", 1)[1]
            res.add("MITTEL" if weg else "NIEDRIG", "SEO",
                    f"Sitemap {loc} wurde geändert ({len(weg)} URLs weg, {len(neu)} neu)", base_url + loc, det,
                    "Weggefallene Landingpages prüfen: gewollt? Sonst 301 einrichten bzw. wieder aufnehmen; Search Console beobachten.")
        else:
            loc = key.split(" ", 1)[1]
            res.add("HOCH" if weg else "MITTEL", "SEO", f"Sitemap-Index {loc} wurde geändert",
                    base_url + (loc if loc.endswith(".xml") else loc + "/sitemap.xml"), det,
                    "Prüfen, ob Teil-Sitemaps gewollt weggefallen sind; Search Console beobachten.")
    stored = {k: v for k, v in old.items()}
    stored.update(new)
    return [[k, v, hashlib.sha1(v.encode()).hexdigest()[:10]] for k, v in sorted(stored.items())]
