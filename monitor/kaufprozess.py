"""Weitere Schritte des Kaufwegs (stündlich, ohne Browser, legt nichts im Shop an), OXID eShop:
27 Filter · 28 Sortierung · 29 Suche ohne Treffer · 30 Suchvorschläge · 31 Variantenwechsel ·
32 Beschreibung/Lieferzeit/Größentabelle · 36 Kasse (zurückgestellt) · 37 Formulare ·
38/39 Kaufweg in weiteren Ländern (nur wenn kaufprozess.laender gepflegt ist).
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, quote_plus, urljoin, urlparse

from .core import Result, Shop, microdata_offer, oxid_url, soup, status_label
from .journey import formdaten, groessen, selektoren, such_pfad, testartikel, variante_url

PREIS_RE = re.compile(r"(\d{1,3}(?:[.’']\d{3})*[.,]\d{2})")
SUGGEST_STD = "/modules/TRE/didFind_Extensions/autoSuggest.php?shp={shp}&lang=0&terms={q}"


def _zahl(txt: str):
    m = PREIS_RE.findall(txt or "")
    if not m:
        return None
    s = m[-1].replace("’", "").replace("'", "")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


def _anzahl(doc, sel) -> int | None:
    """Trefferzahl des Listings (.js-count-max, z. B. 862)."""
    el = doc.select_one(sel.get("count_max", ".js-count-max"))
    m = re.search(r"\d+", el.get_text(" ", strip=True).replace(".", "")) if el is not None else None
    return int(m.group(0)) if m else None


def _hrefs(doc, sel):
    out = []
    for b in doc.select(sel["product_box"]):
        a = b.select_one(sel["product_link"]) or b.select_one("a[href]")
        if a is not None:
            out.append(a["href"].split("?")[0])
    return out


def _txt(el, n=40):
    return " ".join(el.get_text(" ", strip=True).split())[:n] if el is not None else ""


def run(shop: Shop) -> Result:
    res = Result("kaufprozess")
    jc = shop.cfg.get("journey", {})
    kc = shop.cfg.get("kaufprozess") or {}
    sel = selektoren(shop)
    box = sel["product_box"]
    sess = shop.session()
    kats = [k["path"] for k in (jc.get("testartikel") or [])] or [c if isinstance(c, str) else c["path"] for c in jc.get("categories", [])]
    kat = kats[0] if kats else None

    # --- 27 Filter -------------------------------------------------------
    _filter(shop, res, kc, sel, kat)
    # --- 28 Sortierung ---------------------------------------------------
    _sortierung(shop, res, kc, sel, kat)

    # --- 29 Suche ohne Treffer -------------------------------------------
    unsinn = kc.get("unsinn_suchbegriff", "xqzvk7391")
    pfad = such_pfad(shop, unsinn)
    r, _, err = shop.get(sess, pfad)
    sdoc = None
    if r is None or r.status_code >= 400:
        res.step("29", "Suche ohne Treffer zeigt eine saubere Seite", False, status_label(r, err))
        res.add("HOCH", "Suche", f"Suche ohne Treffer liefert Fehlerseite ({status_label(r, err)})", shop.url(pfad), "",
                "Suchseite für unbekannte Begriffe prüfen (Agentur).")
    else:
        sdoc = soup(r.text)
        n = len(sdoc.select(box))
        hat_feld = sdoc.select_one("input[name=searchparam]") is not None
        hinweis = sel.get("no_results", "Leider keine Artikel gefunden") in r.text
        ok = n == 0 and hat_feld
        res.step("29", "Suche ohne Treffer zeigt eine saubere Seite", ok,
                 ("Seite lädt, 0 Treffer" + (", Hinweis „Leider keine Artikel gefunden“" if hinweis else "") + ", Suchfeld bleibt nutzbar")
                 if ok else (f"{n} Treffer für Unsinn-Begriff „{unsinn}“" if n else "Suchfeld fehlt auf der Ergebnisseite"))
        if not ok:
            res.add("MITTEL", "Suche", "Suche ohne Treffer zeigt keine saubere Seite", shop.url(pfad),
                    f"{n} Treffer für „{unsinn}“" if n else "kein Suchfeld auf der Ergebnisseite",
                    "Suche mit einem Fantasiebegriff im Browser testen. Agentur: Sucheinstellungen (didFind) prüfen.")

    # --- 30 Suchvorschläge (didFind-Autosuggest) -------------------------
    term = (jc.get("search_terms") or ["sneaker"])[0]
    shp = "1"
    if sdoc is not None:
        c = sdoc.select_one("[data-shopid]")
        shp = (c.get("data-shopid") if c is not None else "") or shp
    sug = kc.get("suggest_url", SUGGEST_STD).format(shp=shp, q=quote_plus(term))
    r, _, err = shop.get(sess, sug, headers={"X-Requested-With": "XMLHttpRequest", "Referer": shop.url("/")})
    sd = soup(r.text) if r is not None and r.ok else None
    n = len(sd.select(kc.get("suggest_produkt", ".autosuggest-product"))) if sd is not None else 0
    n_begriffe = len(sd.select(".autosuggest-item")) if sd is not None else 0
    res.step("30", "Suchvorschläge beim Tippen", n > 0,
             f"{n} Produktvorschläge und {n_begriffe} Begriffe/Marken für „{term}“" if n
             else f"keine Vorschläge für „{term}“ ({status_label(r, err) if sd is None else 'Antwort leer'})")
    if not n:
        res.add("MITTEL", "Suche", f"Suchvorschläge liefern nichts für „{term}“", shop.url(sug), "",
                "Suchvorschläge im Browser testen (Suchfeld, ein paar Buchstaben tippen). Agentur: didFind-Autosuggest prüfen.")

    # --- 31 Variantenwechsel + 32 PDP-Inhalte ----------------------------
    artikel = [t for t in testartikel(shop, sess) if not t.get("fehler")]
    if artikel:
        t = next((a for a in artikel if a.get("groessen")), artikel[0])
        doc = t["doc"]
        vdoc = None
        gr = t.get("groessen") or groessen(doc, sel)
        form = doc.select_one(sel["buy_form"])
        if form is None or not gr:
            res.step("31", "Variante wechseln (andere Größe/Farbe)", None, f"{t['name']}: keine lieferbare Größe wählbar")
        else:
            sid, lbl = gr[1] if len(gr) > 1 else gr[0]   # nicht dieselbe Größe wie der Warenkorb-Test
            alt = dict(formdaten(form))
            vurl = variante_url(t["url"].split("?")[0], sid)
            r, _, err = shop.get(sess, vurl)
            neu, preis = {}, None
            if r is not None and r.ok:
                vdoc = soup(r.text)
                vf = vdoc.select_one(sel["buy_form"])
                neu = dict(formdaten(vf)) if vf is not None else {}
                preis = microdata_offer(vdoc).get("price")
            ok = bool(neu.get("aid")) and neu.get("aid") != alt.get("aid") and bool(preis)
            res.step("31", "Variante wechseln (andere Größe/Farbe)", ok,
                     f"Größe {lbl} gewählt: Kaufformular enthält die Variante, Preis {preis}" if ok
                     else f"Größe {lbl}: " + (status_label(r, err) if r is None or not r.ok
                                              else "Variante nicht übernommen" if neu.get("aid") == alt.get("aid") else "kein Preis/Kaufformular"))
            if not ok:
                res.add("HOCH", "Kaufprozess", f"Größenwahl funktioniert nicht bei {t['name']}", t["url"],
                        f"gewählt: Größe {lbl}", "Größe auf der Produktseite im Browser wählen. Agentur: Variantenauswahl (varselid) prüfen.")
        # 32: Inhalte der Produktseite (Lieferzeit steht erst nach der Größenwahl in .stockFlag)
        desc = doc.select_one(kc.get("beschreibung_selektor", "#description, .description"))
        dlen = len(re.sub(r"^Beschreibung\s*", "", " ".join(desc.get_text(" ", strip=True).split()))) if desc else 0
        liefer = ""
        for d in (vdoc, doc):
            if d is None:
                continue
            for el in d.select(kc.get("lieferzeit_selektor", ".stockFlag, .deliverytime")):
                tx = _txt(el, 200)
                m = re.search(r"Lieferzeit[^|]*", tx)
                if m:
                    liefer = m.group(0).strip()[:40]
                    break
            if liefer:
                break
        groesse_tab = doc.select_one(".js-opensizetable") is not None or any(
            re.search(r"größentabelle|groessentabelle|size.?guide", (a.get_text(" ") + " " + (a.get("href") or "")), re.I)
            for a in doc.select("a, button"))
        fehlt = [n for n, v in (("Beschreibung", dlen >= 100), ("Lieferzeit", bool(liefer)),
                                ("Größentabelle auf der Produktseite", groesse_tab)) if not v]
        res.step("32", "Beschreibung, Lieferzeit und Größentabelle", "hinweis" if fehlt else True,
                 ("fehlt: " + ", ".join(fehlt)) if fehlt else f"Beschreibung {dlen} Zeichen · „{liefer}“ · Größentabelle verlinkt")
        if fehlt:
            res.add("NIEDRIG", "Kaufprozess", f"Produktseite ohne {', '.join(fehlt)} ({t['name']})", t["url"], "",
                    "Größentabelle direkt bei der Größenauswahl verlinken, Lieferzeit nach der Größenwahl anzeigen: "
                    "weniger Unsicherheit, weniger Retouren. Artikeldaten bzw. Template ergänzen (Agentur).")

    # --- 36 Kasse: bewusst zurückgestellt --------------------------------
    res.step("36", "Kasse: Adresse, Versand- und Zahlarten", None,
             "zurückgestellt bis Januar: der Test müsste bei jedem Lauf einen Gast-Kunden im Shop anlegen")

    # --- 37 Formulare vorhanden (nichts abschicken) ----------------------
    _formulare(shop, res, sess)

    # --- 38/39 Kaufweg in weiteren Ländern -------------------------------
    laender = kc.get("laender") or {}
    marke = (shop.cfg.get("marke") or {}).get("name", "diesem Onlineshop")
    for nr, key, std in (("38", "at", "Österreich"), ("39", "ch", "Schweiz")):
        land = laender.get(key)
        if not land:
            res.step(nr, f"Kaufweg {std}", None, f"bei {marke} nicht vorhanden (kein eigener Länder-Shop)")
            continue
        name = f"Kaufweg {land.get('name', std)}"
        try:
            ok, det = _kaufweg(shop, land, kat, sel)
        except Exception as e:  # noqa: BLE001
            ok, det = None, f"Test abgebrochen: {type(e).__name__}: {e}"[:150]
        res.step(nr, name, ok, det)
        if ok is False:
            res.add("KRITISCH", "Kaufprozess", f"{name}: {det}", shop.url(land.get("locale", "") + "/"), "",
                    f"Im Onlineshop {land.get('name', std)} selbst testen (Produkt in den Warenkorb). Länder-Einstellungen/Währung/Preise prüfen.")
    return res


def _filterform(doc):
    for f in doc.select("form"):
        if f.select_one("input[name=fnc][value=executefilter]") is not None and f.get("id") == "filterList":
            return f
    for f in doc.select("form"):
        if f.select_one("input[name=fnc][value=executefilter]") is not None:
            return f
    return None


def _filter(shop: Shop, res: Result, kc: dict, sel: dict, kat: str | None):
    ft = kc.get("filter_test") or {}
    pfad = ft.get("kategorie") or kat
    if not pfad:
        return
    fsess = shop.session()   # eigene Session: OXID merkt sich Filter je Session
    r, _, err = shop.get(fsess, pfad)
    if r is None or not r.ok:
        res.step("27", "Filter grenzt die Produktliste ein", None, f"Kategorie nicht abrufbar ({status_label(r, err)})")
        return
    doc = soup(r.text)
    form = _filterform(doc)
    gruppen = {}
    if form is not None:
        for i in form.select("input[name^=attrfilter]"):
            if i.get("value"):
                gruppen.setdefault(i["name"], []).append(i)
    attr_gruppen = [g for g in gruppen if "[categories]" not in g]
    if form is None or not attr_gruppen:
        res.step("27", "Filter grenzt die Produktliste ein", False, "kein Filter auf der Kategorieseite gefunden")
        res.add("HOCH", "Kaufprozess", "Kategorie hat keine Filter", shop.url(pfad), "",
                "Filter (Größe, Farbe …) im Listing prüfen: ohne Filter finden Kunden ihre Größe nicht. Agentur informieren.")
        return
    feld = f"attrfilter[{ft['attribut']}][]" if ft.get("attribut") else attr_gruppen[0]
    werte = [i.get("value") for i in gruppen.get(feld, [])]
    wert = str(ft.get("wert", "")) if ft.get("wert") is not None else ""
    if not werte:
        res.step("27", "Filter grenzt die Produktliste ein", False, f"Filter {feld} fehlt auf der Kategorieseite")
        res.add("HOCH", "Kaufprozess", "Größenfilter fehlt in der Kategorie", shop.url(pfad), f"erwartet: {feld}",
                "Filter im Listing prüfen. Agentur: Filter-Attribute der Kategorie prüfen.")
        return
    if wert not in werte:
        wert = werte[min(1, len(werte) - 1)]
    label = ft.get("name") or ("Größe" if "eusize" in feld else "Filter")
    basis_n = _anzahl(doc, sel)
    basis = _hrefs(doc, sel)
    # Grundfelder des Filterformulars + bereits gesetzte Filter (Kategorie) + Testfilter
    daten = [(k, v) for k, v in formdaten(form) if not k.startswith("attrfilter")]
    daten += [(i["name"], i["value"]) for i in form.select("input[name^=attrfilter][checked]") if i.get("value")]
    daten.append((feld, wert))
    ziel = urljoin(r.url, (form.get("action") or pfad).split("#")[0])
    r2, _, e2 = shop.get(fsess, ziel, params=daten)
    if r2 is None or not r2.ok:
        det = f"„{label}: {wert}“ → {status_label(r2, e2)}"
        ok = False
    else:
        d2 = soup(r2.text)
        n2, gef = _anzahl(d2, sel), _hrefs(d2, sel)
        gesetzt = any(i.get("value") == wert for i in d2.select(f'input[name="{feld}"][checked]'))
        if n2 is not None and basis_n is not None:
            ok = 0 < n2 < basis_n
        else:
            ok = bool(gef) and gef != basis
        det = (f"{len(attr_gruppen)} Filter vorhanden · „{label}: {wert}“ zeigt "
               + (f"{n2} von {basis_n} Artikeln" if n2 is not None and basis_n is not None else f"{len(gef)} Artikel auf Seite 1")
               + ("" if gesetzt else " (Filter danach nicht als gewählt markiert)"))
        if not ok and not gef:
            det = f"„{label}: {wert}“ → keine Artikel mehr"
    res.step("27", "Filter grenzt die Produktliste ein", ok, det)
    if not ok:
        res.add("HOCH", "Kaufprozess", "Filter ändert die Produktliste nicht", shop.url(pfad), det,
                "Filter im Browser testen. Agentur: Listing-Filter (executefilter) prüfen.")


def _sortierung(shop: Shop, res: Result, kc: dict, sel: dict, kat: str | None):
    pfad = kc.get("sortierung_test") or kat
    if not pfad:
        return
    ssess = shop.session()   # eigene Session: OXID merkt sich die Sortierung je Session
    r, _, err = shop.get(ssess, pfad)
    if r is None or not r.ok:
        res.step("28", "Sortierung nach Preis stimmt", None, f"Kategorie nicht abrufbar ({status_label(r, err)})")
        return
    doc = soup(r.text)
    links = doc.select(sel.get("sort_link", "a.sortlink"))
    ziel = None
    for a in links:
        q = parse_qs(urlparse(a.get("href", "")).query)
        if "price" in (q.get("listorderby", [""])[0]).lower() and q.get("listorder", [""])[0] == "asc":
            ziel = urljoin(r.url, a["href"].split("#")[0])
            break
    anzahl = len({_txt(a) for a in links})
    if not ziel:
        res.step("28", "Sortierung nach Preis stimmt", None, "keine Sortierung „Niedrigster Preis“ gefunden")
        return
    r3, _, e3 = shop.get(ssess, ziel)
    preise = []
    if r3 is not None and r3.ok:
        for b in soup(r3.text).select(sel["product_box"])[:16]:
            p = b.select_one(".price .lead") or b.select_one(".price")
            if p is None:
                continue
            # Verkaufspreis = kleinster Betrag (Streichpreis .oldprice ist höher)
            ws = [x for x in (_zahl(t) for t in PREIS_RE.findall(p.get_text(" "))) if x is not None]
            if ws:
                preise.append(min(ws))
    sortiert = len(preise) >= 3 and all(a <= b + 0.001 for a, b in zip(preise, preise[1:]))
    res.step("28", "Sortierung nach Preis stimmt", sortiert if len(preise) >= 3 else None,
             (f"{anzahl} Sortierungen · aufsteigend: " + " ≤ ".join(f"{p:.0f}" for p in preise[:6]))
             if len(preise) >= 3 else f"Preise nicht lesbar ({status_label(r3, e3)})")
    if len(preise) >= 3 and not sortiert:
        res.add("MITTEL", "Kaufprozess", "Sortierung „Niedrigster Preis“ sortiert nicht richtig", ziel,
                "Reihenfolge: " + ", ".join(f"{p:.2f}" for p in preise[:10]), "Sortierung im Listing prüfen (Agentur).")


def _formulare(shop: Shop, res: Result, sess):
    """Login, Registrierung, Passwort vergessen, Newsletter: Formular vorhanden (Kopfzeilen-Login zählt nicht)."""
    pruef = (
        ("Login", oxid_url(shop, "konto") or "/mein-konto/", lambda f: f.select_one("input[name=lgn_pwd]") is not None),
        ("Registrierung", oxid_url(shop, "registrierung") or "/konto-eroeffnen/",
         lambda f: f.select_one("input[name=fnc][value=registeruser], input[name^='invadr[']") is not None),
        ("Passwort vergessen", oxid_url(shop, "passwort") or "/passwort-vergessen/",
         lambda f: f.select_one("input[name=fnc][value=forgotpassword]") is not None),
        ("Newsletter-Anmeldung", oxid_url(shop, "newsletter") or "/newsletter/",
         lambda f: f.select_one("input[type=email], input[name=EMAIL], input[name*=oxusername]") is not None),
    )
    fehlt, erste, notiz = [], "", ""
    for name, pfad, test in pruef:
        r, _, err = shop.get(sess, pfad)
        if name == "Login" and r is not None and r.status_code == 404:
            # SEO-Adresse des Kontos weicht ab (THOMAS): OXID-Standardadresse versuchen
            notiz = f" · Konto-Adresse {pfad} liefert 404 (Config oxid.urls.konto prüfen), Login über cl=account geprüft"
            pfad = "/index.php?cl=account"
            r, _, err = shop.get(sess, pfad)
        if r is None or not r.ok:
            fehlt.append(f"{name} ({status_label(r, err)})")
            erste = erste or pfad
            continue
        forms = [f for f in soup(r.text).select("form")
                 if f.get("id") not in ("login", "notification_form") and "search" not in (f.get("class") or [])]
        if not any(test(f) for f in forms):
            fehlt.append(name)
            erste = erste or pfad
    res.step("37", "Login, Registrierung, Passwort, Newsletter: Formulare da", not fehlt,
             (("fehlt: " + ", ".join(fehlt)) if fehlt else "alle 4 Formulare vorhanden (nicht abgeschickt)") + notiz)
    if fehlt:
        res.add("HOCH", "Kaufprozess", "Formular fehlt: " + ", ".join(fehlt), shop.url(erste), "",
                "Seite im Browser öffnen; Theme-/Modul-Update prüfen (Agentur).")


def _kaufweg(shop: Shop, land: dict, kat: str | None, sel: dict):
    """Weiterer Länder-Shop (nur wenn in kaufprozess.laender gepflegt): Kategorie → erster lieferbarer Artikel
    → Preis in der richtigen Währung. Liest nur, legt nichts in den Warenkorb.
    land: {name, locale (Pfad-Präfix) oder base_url, waehrung}"""
    sess = shop.session()
    basis = (land.get("base_url") or shop.base + land.get("locale", "")).rstrip("/")
    pfad = basis + (kat or "/")
    r, _, err = shop.get(sess, pfad)
    if r is None or not r.ok:
        return False, f"Kategorie {pfad} nicht erreichbar ({status_label(r, err)})"
    links = []
    for b in soup(r.text).select(sel["product_box"]):
        a = b.select_one(sel["product_link"]) or b.select_one("a[href]")
        if a is not None:
            u = urljoin(pfad, a["href"]).split("?")[0]
            if u not in links:
                links.append(u)
    if not links:
        return False, f"Kategorie {pfad} zeigt keine Produkte"
    for u in links[:6]:
        r2, _, _ = shop.get(sess, u)
        if r2 is None or not r2.ok:
            continue
        d = soup(r2.text)
        offer = microdata_offer(d)
        avail = offer.get("availability", "")
        if d.select_one(sel["buy_form"]) is None or (avail and "instock" not in avail.lower()) or not groessen(d, sel):
            continue
        if not offer.get("price"):
            return False, f"Produktseite ohne Preis ({u})"
        if land.get("waehrung") and offer.get("priceCurrency") and offer["priceCurrency"] != land["waehrung"]:
            return False, f"falsche Währung {offer['priceCurrency']} statt {land['waehrung']} ({u})"
        return True, f"Artikel für {offer.get('price')} {offer.get('priceCurrency', '')} mit lieferbarer Größe (Warenkorb nicht getestet)"
    return None, "kein lieferbarer Artikel unter den ersten 6 der Kategorie"
