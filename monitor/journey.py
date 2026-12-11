"""Stündlicher Kaufprozess-Test (ohne Bestellung), OXID eShop:
Navigation -> Suche -> Kategorie -> Testartikel-PDP (je Kategorie der erste lieferbare Live-Artikel mit lieferbarer Größe)
-> Größe wählen + In den Warenkorb -> Warenkorb (Menge, Gutschein, Versandkosten) -> Kasse (Gastoption) -> Aufräumen.
Technische Details zum Shop: docs/OXID-NOTIZEN.md
"""
from __future__ import annotations

import re
import time
from urllib.parse import urljoin

from .core import Result, Shop, microdata_offer, oxid_url, soup, status_label

STD_SEL = {
    "product_box": ".productBox",
    "product_box_alt": ".js-productbox",
    "product_link": "a.listDetails[href], .product-image a[href]",
    "product_name": ".listDetails .title, .title",
    "buy_form": "form.js-oxProductForm",
    "size_available": "a.selectval[data-selection-id]",
    "size_soldout": ".selectval.outofstock-variant",
    "product_images": ".details-picture img, .details-picture [data-src]",
    "variants": ".selectval, .js-variants",
    "cart_item": ".basket-itemrow, .js-cartitem",
    "cart_total": ".grandtotal, .summary-value",
    "cart_form": "form#basket_form",
    "cart_summary": "#basketSummary",
    "guest_option": ".js-checkoutGuest, .loginbox-guest",
    "nav_link": ".main-category-link[href], .dropdown-menu a[href]",
    "no_results": "Leider keine Artikel gefunden",
}
TESTCODE = "MONITOR-TEST-UNGUELTIG"


def selektoren(shop: Shop) -> dict:
    """journey.selectors aus der Config, fehlende Einträge mit den OXID-Standardwerten (Theme TRE/THO)."""
    return {**STD_SEL, **((shop.cfg.get("journey") or {}).get("selectors") or {})}


def such_pfad(shop: Shop, term: str) -> str:
    return oxid_url(shop, "suche", q=term) or f"/index.php?cl=search&searchparam={term}"


def warenkorb_pfad(shop: Shop) -> str:
    return oxid_url(shop, "warenkorb") or "/warenkorb/"


def variante_url(url: str, selection_id: str) -> str:
    """PDP-URL mit gewählter Größe (OXID: ?varselid[0]=<data-selection-id>)."""
    return url + ("&" if "?" in url else "?") + "varselid[0]=" + selection_id


def groessen(doc, sel: dict) -> list[tuple[str, str]]:
    """Lieferbare Größen der PDP: [(data-selection-id, Größe)]."""
    out = []
    for a in doc.select(sel["size_available"]):
        sid = a.get("data-selection-id")
        if not sid:
            continue
        lbl = a.select_one("[data-size-eu]")
        out.append((sid, (lbl.get("data-size-eu") if lbl else "") or " ".join(a.get_text(" ", strip=True).split())))
    return out


def formdaten(form, ohne=()) -> list[tuple[str, str]]:
    """Alle Felder eines Formulars wie der Browser sie schicken würde (ohne nicht gewählte Checkboxen)."""
    data = []
    for inp in form.select("input[name]"):
        if inp.get("type") in ("radio", "checkbox") and not inp.has_attr("checked"):
            continue
        if inp.get("type") in ("submit", "image", "button") or inp["name"] in ohne:
            continue
        data.append((inp["name"], inp.get("value", "")))
    for s in form.select("select[name]"):
        if s["name"] in ohne:
            continue
        opt = s.select_one("option[selected]") or s.select_one("option")
        data.append((s["name"], opt.get("value", "") if opt else ""))
    return data


def post(shop: Shop, sess, url: str, data, referer: str = "", folgen: bool = True):
    """POST an den Shop (Warenkorb-Aktionen). Hält wie shop.get() den Mindestabstand ein und
    stoppt, sobald der Bot-Schutz geantwortet hat. -> (response|None, fehlertext|None)"""
    if shop.gesperrt:
        return None, "übersprungen (Lauf wegen Bot-Schutz gestoppt)"
    if shop.abstand:
        time.sleep(shop.abstand)
    shop.zaehler["requests"] += 1
    try:
        r = sess.post(url, data=data, timeout=shop.timeout, allow_redirects=folgen,
                      headers={"Referer": referer} if referer else None)
    except Exception as e:  # noqa: BLE001
        shop.zaehler["fehler"] += 1
        return None, type(e).__name__
    if r.status_code >= 500:
        shop.zaehler["fehler"] += 1
    elif r.status_code in (403, 429):
        shop.zaehler["blockiert"] += 1
        if shop.stopp_bei_sperre and not shop.gesperrt:
            shop.gesperrt = f"HTTP {r.status_code} bei POST"
    return r, None


def _text(el, n=40) -> str:
    return " ".join(el.get_text(" ", strip=True).split())[:n] if el is not None else ""


def summe(doc, sel: dict) -> str:
    """Gesamtsumme im Warenkorb (erstes Summen-Element mit Ziffer)."""
    for el in doc.select(sel["cart_total"]):
        t = _text(el, 30)
        if re.search(r"\d", t):
            return t
    return ""


def fehlermeldungen(doc) -> list[str]:
    """Sichtbare Fehlermeldungen des Shops (leere Platzhalter wie das Erinnerungs-Formular ausgenommen)."""
    out = []
    for a in doc.select(".alert-danger, .alert-warning, .errorbox"):
        if "js-notification-error" in (a.get("class") or []):
            continue
        t = _text(a, 200)
        if t:
            out.append(t)
    return out


def _positionen(form) -> list[str]:
    """Warenkorb-Positionen (basketitemid) aus #basket_form."""
    ids = []
    for inp in form.select("input[name^=aproducts]"):
        m = re.match(r"aproducts\[([^\]]+)\]\[am\]", inp.get("name", ""))
        if m and m.group(1) not in ids:
            ids.append(m.group(1))
    return ids


def run(shop: Shop) -> Result:
    res = Result("journey")
    jc = shop.cfg.get("journey", {})
    sel = selektoren(shop)
    box = sel["product_box"]
    sess = shop.session()

    res.stats.update({"suche_treffer": 0, "kategorie_produkte": 0, "warenkorb_ok": 0, "checkout_ok": 0,
                      "topseller_lieferbar": 0})
    # --- 0. Navigation ---------------------------------------------------
    from .categories import discover
    try:
        nav = discover(shop, sess)
    except Exception:  # noqa: BLE001
        nav = []
    if not nav:
        # eigener Blick ins OXID-Menü, falls categories.discover (noch) andere Selektoren nutzt
        r, _, _ = shop.get(sess, "/")
        if r is not None and r.ok:
            nav = sorted({urljoin(shop.base + "/", a["href"]).split("#")[0] for a in soup(r.text).select(sel["nav_link"])
                          if shop.is_internal(urljoin(shop.base + "/", a["href"]))})
    res.stats["navi_kategorien"] = len(nav)
    res.step("02", "Navigation zeigt Kategorien", len(nav) > 0, f"{len(nav)} Kategorie-Links im Menü")
    if not nav:
        res.add("HOCH", "Kaufprozess", "Navigation enthält keine Kategorie-Links", shop.url("/"), "",
                "Menü im Browser prüfen (Theme-Update? Kategorien deaktiviert?), Agentur informieren.")

    # --- 1. Suche --------------------------------------------------------
    search_bad = []
    for term in jc.get("search_terms", []):
        path = such_pfad(shop, term)
        r, secs, err = shop.get(sess, path)
        if err or r.status_code >= 400:
            res.add("KRITISCH", "Suche", f"Suche '{term}' fehlerhaft ({status_label(r, err)})", shop.url(path), "",
                    "Suche im Browser testen. Agentur informieren: Suchmodul (didFind) und Server-Logs prüfen.")
            search_bad.append(term)
            continue
        n = len(soup(r.text).select(box))
        res.stats["suche_treffer"] += n
        if n < shop.th.get("min_search_results", 1):
            search_bad.append(term)
            leer = sel["no_results"] in r.text
            res.add("KRITISCH", "Suche", f"Suche '{term}' liefert 0 Treffer", shop.url(path),
                    "Shop meldet „Leider keine Artikel gefunden“." if leer else "Keine Produktkacheln auf der Ergebnisseite.",
                    "Suche im Browser testen. Agentur informieren: Suchindex (didFind) neu aufbauen lassen.")
        else:
            res.ok("Kaufprozess & Usability", f"Suche '{term}': {n} Treffer ({secs:.1f}s)")

    if jc.get("search_terms"):
        res.step("04", "Suche liefert Treffer", not search_bad,
                 ("ohne Treffer: " + ", ".join(search_bad)) if search_bad else f"{res.stats['suche_treffer']} Treffer für "
                 + ", ".join(jc["search_terms"]))

    # --- 2. Kategorien nicht leer ---------------------------------------
    cat_bad = []
    for path in jc.get("categories", []):
        path = path if isinstance(path, str) else path["path"]
        r, secs, err = shop.get(sess, path)
        if err or r.status_code >= 400:
            res.add("HOCH", "Kategorie", f"Kategorie nicht erreichbar ({status_label(r, err)})", shop.url(path))
            cat_bad.append(path)
            continue
        cdoc = soup(r.text)
        n = len(cdoc.select(box))
        if n == 0:
            # Einstiegsseiten (/damen/, /herren/ …) zeigen Produkte nur in Slidern ohne Listing-Kachel
            n = len(cdoc.select(sel["product_box_alt"]))
        res.stats["kategorie_produkte"] += n
        if n == 0:
            cat_bad.append(path)
            res.add("HOCH", "Kategorie", "Kategorie zeigt keine Produkte", shop.url(path), "",
                    "Produktzuordnung, Aktivierung und Bestand im OXID-Backend prüfen.")
        else:
            res.ok("Kaufprozess & Usability", f"Kategorie {path}: {n} Produkte")

    if jc.get("categories"):
        res.step("03", "Kategorieseiten zeigen Produkte", not cat_bad,
                 ("leer/fehlerhaft: " + ", ".join(cat_bad)) if cat_bad else f"{len(jc['categories'])} Kategorien, "
                 f"{res.stats['kategorie_produkte']} Produkte auf Seite 1")

    # --- 3. Testartikel-PDPs ---------------------------------------------
    buyable = []
    pdp = {"ok": 0, "preis": 0, "bilder": 0, "varianten": 0, "lieferbar": 0, "n": 0}
    artikel = testartikel(shop, sess)
    for t in artikel:
        name, url = t["name"], t["url"]
        if t.get("fehler"):
            sev = "KRITISCH" if t.get("fest") else "HOCH"
            res.add(sev, "Testartikel", f"{name}: {t['fehler']}", url, t.get("detail", ""),
                    t.get("todo", "Artikel deaktiviert/gelöscht? Sonst 301 auf Nachfolger einrichten."))
            continue
        doc = t["doc"]
        offer = microdata_offer(doc)
        avail = offer.get("availability", "")
        gr = t.get("groessen") or []
        hat_auswahl = bool(doc.select(sel["variants"]))
        lieferbar = (not avail or "instock" in avail.lower()) and (bool(gr) or not hat_auswahl)
        pdp["n"] += 1
        pdp["ok"] += 1
        pdp["preis"] += bool(offer.get("price"))
        has_img = bool(doc.select(sel["product_images"]))
        pdp["bilder"] += has_img
        pdp["varianten"] += hat_auswahl
        pdp["lieferbar"] += lieferbar
        if not has_img:
            res.add("HOCH", "Testartikel", f"{name}: keine Produktbilder gefunden", url, "",
                    "Bilder im OXID-Backend prüfen, Galerie im Browser testen.")
        if not offer.get("price"):
            res.add("HOCH", "Testartikel", f"{name}: kein Preis in den strukturierten Daten", url, "",
                    "JSON-LD (Product/offers) im Theme prüfen – ohne Preis-Markup leidet die Google-Sichtbarkeit (Händler-Box). Agentur informieren.")
        if not lieferbar:
            grund = avail.rsplit("/", 1)[-1] if avail and "instock" not in avail.lower() else "keine Größe lieferbar"
            res.add("MITTEL" if not t.get("fest") else "HOCH", "Bestand", f"{name} nicht lieferbar ({grund})", url,
                    t.get("detail", ""),
                    "Bestand prüfen. Sind die ersten Artikel der Kategorie ausverkauft, Sortierung anpassen.")
        form = doc.select_one(sel["buy_form"])
        if form is None:
            res.add("HOCH", "Testartikel", f"{name}: kein Warenkorb-Button", url, "",
                    "Artikel kaufbar? Aktivierung und Bestand im OXID-Backend prüfen.")
        elif lieferbar:
            buyable.append(t)
            res.stats["topseller_lieferbar"] += 1
            res.ok("Sortiment & Bestand", f"{name}: {offer.get('price', '?')} {offer.get('priceCurrency', '')}, "
                   f"{len(gr)} Größen lieferbar")

    n_ts = len(artikel)
    namen = ", ".join(t["name"] for t in artikel if not t.get("fehler"))
    if n_ts:
        res.step("05", "Produktseite mit Preis", pdp["ok"] == n_ts and pdp["preis"] == n_ts,
                 f"{pdp['ok']} von {n_ts} erreichbar, {pdp['preis']} mit Preis" + (f" ({namen})" if namen else ""))
        res.step("06", "Produktbilder", pdp["bilder"] == pdp["ok"] if pdp["ok"] else False,
                 f"{pdp['bilder']} von {pdp['ok']} Produktseiten mit Bildern")
        res.step("07", "Größen und Varianten", (pdp["varianten"] > 0) if pdp["ok"] else None,
                 f"{pdp['varianten']} von {pdp['ok']} Produktseiten mit Größenauswahl")
        res.step("08", "Testartikel lieferbar", pdp["lieferbar"] == pdp["ok"] if pdp["ok"] else None,
                 f"{pdp['lieferbar']} von {pdp['ok']} erreichbaren lieferbar (mit lieferbarer Größe)"
                 + (f" ({n_ts - pdp['ok']} nicht erreichbar, siehe 05)" if pdp["ok"] < n_ts else ""))

    # Fallback: wenn kein Testartikel kaufbar ist, nimm einen Suchtreffer
    if not buyable:
        buyable = _find_buyable_from_search(shop, sess, jc, sel)

    # --- 4. Warenkorb + Kasse --------------------------------------------
    if not buyable:
        res.add("KRITISCH", "Kaufprozess", "Kein kaufbares Produkt gefunden – Warenkorb-Test unmöglich",
                shop.url("/"), "", "Onlineshop manuell testen. Möglicherweise sind alle Produkte nicht kaufbar.")
        res.step("09", "In den Warenkorb legen", False, "kein kaufbares Produkt gefunden")
        return res
    if shop.lesemodus:
        res.step("09", "In den Warenkorb legen", None,
                 f"Lesemodus: Kaufen-Button bei „{buyable[0]['name']}“ vorhanden, nicht geklickt")
        return res
    _cart_flow(shop, res, buyable[0], sel)
    return res


def _produktlinks(shop: Shop, doc, sel: dict) -> list[tuple[str, str]]:
    """[(PDP-URL, Name)] aus einer Listing-/Suchseite."""
    links, seen = [], set()
    for b in doc.select(sel["product_box"]):
        a = b.select_one(sel["product_link"]) or b.select_one("a[href]")
        if a is None:
            continue
        u = urljoin(shop.base + "/", a["href"]).split("?")[0].split("#")[0]
        if u in seen or not shop.is_internal(u):
            continue
        seen.add(u)
        marke = _text(b.select_one(".manufacturer"), 30)
        titel = _text(b.select_one(sel["product_name"]) or a, 60)
        links.append((u, f"{marke} {titel}".strip()))
    return links


def _find_buyable_from_search(shop, sess, jc, sel):
    terms = jc.get("search_terms") or ["sneaker"]
    r, _, err = shop.get(sess, such_pfad(shop, terms[0]))
    if err or not r.ok:
        return []
    for u, nm in _produktlinks(shop, soup(r.text), sel)[:5]:
        r2, _, err2 = shop.get(sess, u)
        if r2 is None or not r2.ok:
            continue
        d2 = soup(r2.text)
        gr = groessen(d2, sel)
        if d2.select_one(sel["buy_form"]) is not None and (gr or not d2.select(sel["variants"])):
            return [{"name": f"Suchtreffer: {nm[:60]}", "path": u.replace(shop.base, ""), "url": r2.url, "doc": d2,
                     "groessen": gr}]
    return []


def _cart_flow(shop: Shop, res: Result, t: dict, sel: dict):
    name, pdp_url, gr = t["name"], t["url"], t.get("groessen") or []
    sess = shop.session()  # frische Session = neuer, leerer Warenkorb
    korb = warenkorb_pfad(shop)
    korb_url = shop.url(korb)

    # Größe wählen: PDP mit varselid laden, dann stehen aid/anid der Variante im Kaufformular
    groesse = ""
    url = pdp_url.split("?")[0]
    if gr:
        sid, groesse = gr[0]
        url = variante_url(url, sid)
    r, _, err = shop.get(sess, url)
    if r is None or r.status_code >= 400:
        res.add("KRITISCH", "Kaufprozess", f"Produktseite mit gewählter Größe nicht erreichbar ({status_label(r, err)})", shop.url(url), "",
                "Größe auf der Produktseite im Browser wählen. Agentur informieren.")
        res.step("09", "In den Warenkorb legen", False, f"Größenwahl fehlgeschlagen ({status_label(r, err)})")
        return
    vdoc = soup(r.text)
    form = vdoc.select_one(sel["buy_form"])
    if form is None:
        res.add("KRITISCH", "Kaufprozess", f"Kein Kaufformular nach Größenwahl ('{name}')", r.url, "",
                "Produktseite im Browser testen (Größe wählen, In den Warenkorb). Agentur sofort informieren.")
        res.step("09", "In den Warenkorb legen", False, "kein Kaufformular nach Größenwahl")
        return
    fd = dict(formdaten(form))
    if gr and fd.get("aid") and fd.get("aid") == fd.get("parentid"):
        res.add("HOCH", "Kaufprozess", f"Größenwahl übernimmt die Variante nicht ('{name}')", r.url,
                f"Größe {groesse}: Kaufformular enthält weiter den Hauptartikel.",
                "Größe auf der Produktseite im Browser wählen. Agentur: Variantenauswahl (varselid) prüfen.")
    data = formdaten(form, ohne=("am", "fnc")) + [("am", "1"), ("fnc", "tobasket")]
    action = urljoin(r.url, form.get("action") or "/index.php?")
    ra, err = post(shop, sess, action, data, referer=r.url, folgen=False)
    if ra is None:
        res.add("KRITISCH", "Kaufprozess", "In-den-Warenkorb-Request fehlgeschlagen", action, err or "",
                "Sofort manuell testen und Agentur informieren.")
        res.step("09", "In den Warenkorb legen", False, f"Request fehlgeschlagen ({err})")
        return
    add_status = ra.status_code
    if add_status >= 500:
        res.add("KRITISCH", "Kaufprozess", f"In den Warenkorb legen: Serverfehler HTTP {add_status}", pdp_url, "",
                "Sofort manuell testen und Agentur informieren.")
        res.step("09", "In den Warenkorb legen", False, f"Serverfehler HTTP {add_status}")
        return

    # Warenkorb prüfen
    r, secs, err = shop.get(sess, korb)
    if err or r.status_code >= 400:
        res.add("KRITISCH", "Kaufprozess", f"Warenkorb nicht erreichbar ({status_label(r, err)})", korb_url, "",
                "Warenkorb im Browser öffnen. Agentur sofort informieren.")
        res.step("10", "Warenkorb zeigt Produkt und Summe", False, status_label(r, err))
        return
    cdoc = soup(r.text)
    items = cdoc.select(sel["cart_item"])
    if not items:
        res.add("KRITISCH", "Kaufprozess", f"Produkt landet nicht im Warenkorb ('{name}')", pdp_url,
                f"Größe {groesse or '-'}, Add-Request HTTP {add_status}, Warenkorb leer.",
                "Kaufprozess manuell testen (Desktop + Handy), Agentur sofort informieren.")
        res.step("09", "In den Warenkorb legen", False, "Produkt landet nicht im Warenkorb")
        return
    res.ok("Kaufprozess & Usability", f"Warenkorb: Produkt '{name}' hinzugefügt ({secs:.1f}s)")
    res.stats["warenkorb_ok"] = 1
    res.step("09", "In den Warenkorb legen", True, f"„{name}“" + (f" in Größe {groesse}" if groesse else "") + " hinzugefügt")
    total = summe(cdoc, sel)
    res.step("10", "Warenkorb zeigt Produkt und Summe", True if total else None,
             ("Summe " + total) if total else "Produkt da, Summe nicht erkannt")
    alerts = fehlermeldungen(cdoc)
    if alerts:
        res.add("MITTEL", "Kaufprozess", "Warnhinweis im Warenkorb", korb_url, " | ".join(alerts)[:300],
                "Hinweis prüfen (z. B. Versandart/Zahlart nicht verfügbar).")

    letzter = cdoc   # zuletzt gesehener Warenkorb (für das Aufräumen)
    # 35: Versandkosten-Hinweis
    summe_txt = _text(cdoc.select_one(sel["cart_summary"]) or cdoc, 100000)
    res.step("35", "Versandkosten-Hinweis im Warenkorb", "hinweis" if "ersand" not in summe_txt else True,
             "Versandkosten werden im Warenkorb genannt" if "ersand" in summe_txt else "kein Hinweis auf Versandkosten gefunden")

    # 33: Menge ändern (#basket_form, aproducts[<id>][am]=2)
    bform = cdoc.select_one(sel["cart_form"])
    ids = _positionen(bform) if bform is not None else []
    if bform is None or not ids:
        res.step("33", "Menge im Warenkorb ändern", False, "kein Mengenfeld im Warenkorb")
        res.add("HOCH", "Kaufprozess", "Im Warenkorb fehlt das Mengenfeld", korb_url, "",
                "Warenkorb im Browser prüfen, Agentur informieren.")
    else:
        bestand = re.search(r"Nur noch (\d+|ein) Exemplar", _text(items[0], 2000))
        if bestand and bestand.group(1) in ("1", "ein"):
            res.step("33", "Menge im Warenkorb ändern", None, f"„{name}“ nur 1 Stück verfügbar, Erhöhen nicht testbar")
        else:
            feld = f"aproducts[{ids[0]}][am]"
            q = [(k, "2" if k == feld else v) for k, v in formdaten(bform)]
            rq, eq = post(shop, sess, urljoin(korb_url, bform.get("action") or "/index.php?"), q, referer=korb_url)
            qd = soup(rq.text) if rq is not None and rq.ok else None
            if qd is not None and not qd.select_one(sel["cart_form"]):
                rq, _, eq = shop.get(sess, korb)
                qd = soup(rq.text) if rq is not None and rq.ok else None
            if qd is None:
                res.step("33", "Menge im Warenkorb ändern", None, f"Test abgebrochen ({status_label(rq, eq)})")
            else:
                letzter = qd
                q2 = qd.select_one(f'input[name="{feld}"]')
                t2 = summe(qd, sel)
                ok_q = q2 is not None and str(q2.get("value")) == "2"
                res.step("33", "Menge im Warenkorb ändern", ok_q,
                         ("Menge 2 übernommen" + (f", Summe {t2}" if t2 else "")) if ok_q
                         else f"Menge bleibt {q2.get('value') if q2 is not None else '?'} nach Änderung auf 2")
                if not ok_q:
                    hinweis = " | ".join(fehlermeldungen(qd))[:200]
                    res.add("HOCH", "Kaufprozess", "Menge im Warenkorb lässt sich nicht ändern", korb_url,
                            f"„{name}“: Änderung auf 2 nicht übernommen" + (f" ({hinweis})" if hinweis else ""),
                            "Warenkorb selbst testen (Plus/Minus), Agentur informieren.")

    # 34: Gutscheinfeld (ungültiger Code muss sauber abgelehnt werden)
    vinp = letzter.select_one("input[name=voucherNr]") or cdoc.select_one("input[name=voucherNr]")
    vform = vinp.find_parent("form") if vinp is not None else None
    if vform is None:
        res.step("34", "Gutscheinfeld reagiert", "hinweis", "kein Gutscheinfeld im Warenkorb")
    else:
        vd = formdaten(vform, ohne=("voucherNr",)) + [("voucherNr", TESTCODE)]
        rp, ep = post(shop, sess, urljoin(korb_url, vform.get("action") or "/index.php?"), vd, referer=korb_url)
        if rp is None:
            res.step("34", "Gutscheinfeld reagiert", None, f"Test abgebrochen: {ep}")
        else:
            pd = soup(rp.text) if rp.status_code < 500 else None
            meld = [m for m in fehlermeldungen(pd) if "utschein" in m or TESTCODE in m] if pd is not None else []
            if pd is not None and pd.select_one(sel["cart_form"]):
                letzter = pd
            res.step("34", "Gutscheinfeld reagiert", False if rp.status_code >= 500 else True if meld else "hinweis",
                     ("ungültiger Testcode wird abgelehnt: „" + meld[0][:90] + "“") if meld
                     else (f"Serverfehler HTTP {rp.status_code}" if rp.status_code >= 500 else "ungültiger Testcode: keine Fehlermeldung sichtbar"))
            if rp.status_code < 500 and not meld:
                res.add("NIEDRIG", "Kaufprozess", "Ungültiger Gutscheincode: keine Fehlermeldung im Warenkorb", korb_url,
                        "Test mit einem erfundenen Code, der Warenkorb zeigt danach keinen Hinweis.",
                        "Selbst testen: falschen Code eingeben. Ohne Rückmeldung wissen Kunden nicht, warum der Rabatt fehlt (Agentur).")
            if rp.status_code >= 500:
                res.add("HOCH", "Kaufprozess", f"Gutschein einlösen führt zu Serverfehler (HTTP {rp.status_code})",
                        korb_url, "", "Gutscheinfeld im Warenkorb testen, Agentur informieren.")

    # 11: Kasse (OXID cl=user: Login, Registrierung oder Gastbestellung) – nichts abschicken
    kasse = oxid_url(shop, "kasse") or "/index.php?cl=user"
    r, secs, err = shop.get(sess, kasse, headers={"Referer": korb_url})
    if err or r.status_code >= 400:
        res.add("KRITISCH", "Kaufprozess", f"Kasse nicht erreichbar ({status_label(r, err)})", shop.url(kasse), "",
                "Sofort manuell testen, Agentur informieren.")
        res.step("11", "Kasse als Gast erreichbar", False, status_label(r, err))
    else:
        kdoc = soup(r.text)
        gast = kdoc.select_one(sel["guest_option"]) is not None or "als Gast bestellen" in r.text
        if korb.rstrip("/") in r.url and "cl=user" not in r.url:
            res.add("HOCH", "Kaufprozess", "Kasse leitet zurück in den Warenkorb", r.url,
                    "Erwartet: Schritt „Adresse/Anmelden“ (cl=user).", "Weiter zur Kasse im Browser testen, Agentur informieren.")
            res.step("11", "Kasse als Gast erreichbar", False, "Weiterleitung zurück in den Warenkorb")
        elif not gast:
            res.add("HOCH", "Kaufprozess", "Gastbestellung in der Kasse nicht (mehr) angeboten", r.url, "",
                    "OXID-Einstellung bzw. Checkout-Modul prüfen (Agentur) – Pflicht-Registrierung kostet Conversion.")
            res.step("11", "Kasse als Gast erreichbar", False, "keine Gastoption")
        else:
            res.ok("Kaufprozess & Usability", f"Kasse mit Gastoption erreichbar ({secs:.1f}s)")
            res.stats["checkout_ok"] = 1
            res.step("11", "Kasse als Gast erreichbar", True, f"Anmelden, Registrieren oder Gastbestellung ({secs:.1f} s)")

    # 24: Aufräumen = Artikel entfernen (OXID: Menge 0; falls das nicht reicht, remove-Feld)
    _leeren(shop, res, sess, letzter, sel, name)


def _leeren(shop: Shop, res: Result, sess, letzter, sel: dict, name: str):
    korb = warenkorb_pfad(shop)
    korb_url = shop.url(korb)
    bform = letzter.select_one(sel["cart_form"])
    if bform is None:
        r, _, _ = shop.get(sess, korb)
        bform = soup(r.text).select_one(sel["cart_form"]) if r is not None and r.ok else None
    rest = None
    if bform is not None and _positionen(bform):
        for variante in ("am0", "remove"):
            ids = _positionen(bform)
            daten = formdaten(bform)
            if variante == "am0":
                daten = [(k, "0" if re.match(r"aproducts\[[^\]]+\]\[am\]$", k) else v) for k, v in daten]
            else:
                daten += [(f"aproducts[{i}][remove]", "1") for i in ids]
            rr, _ = post(shop, sess, urljoin(korb_url, bform.get("action") or "/index.php?"), daten, referer=korb_url)
            if rr is None or not rr.ok:
                continue
            d = soup(rr.text)
            if not d.select(sel["cart_item"]):
                break
            bform = d.select_one(sel["cart_form"]) or bform
    # Kontrolle: Warenkorb muss jetzt leer sein
    r, _, err = shop.get(sess, korb)
    if r is None or r.status_code >= 400:
        res.step("24", "Artikel aus dem Warenkorb entfernen", None, f"Warenkorb nicht abrufbar ({status_label(r, err)})")
        return
    rest = soup(r.text).select(sel["cart_item"])
    if bform is None:
        res.step("24", "Artikel aus dem Warenkorb entfernen", False, "kein Warenkorb-Formular zum Entfernen gefunden")
        res.add("HOCH", "Kaufprozess", "Im Warenkorb fehlt das Formular zum Entfernen", korb_url, "",
                "Warenkorb im Browser prüfen: Kunden müssen Artikel löschen können.")
    elif rest:
        res.step("24", "Artikel aus dem Warenkorb entfernen", False, f"nach dem Entfernen noch {len(rest)} Artikel im Warenkorb")
        res.add("HOCH", "Kaufprozess", "Artikel lässt sich nicht aus dem Warenkorb entfernen", korb_url,
                f"„{name}“ nach Löschen noch im Warenkorb", "Selbst testen (Desktop + Handy), Agentur informieren.")
    else:
        res.step("24", "Artikel aus dem Warenkorb entfernen", True, "Warenkorb nach dem Löschen leer")


def testartikel(shop: Shop, sess) -> list[dict]:
    """Je Kategorie aus journey.testartikel den ersten lieferbaren Live-Artikel mit lieferbarer Größe holen
    (plus optionale feste Artikel aus journey.topseller). Ergebnis wird pro Lauf gecacht,
    damit SEO- und Preis-Checks dieselben Artikel prüfen.
    Liefert dicts: name, path, url, doc (BeautifulSoup), groessen [(selection-id, Größe)] oder fehler/detail/todo, fest."""
    cache = getattr(shop, "_testartikel", None)
    if cache is not None:
        return cache
    jc = shop.cfg.get("journey", {})
    sel = selektoren(shop)
    buy = sel["buy_form"]
    max_v = int(jc.get("testartikel_max_versuche", 8))
    out = []
    for p in jc.get("topseller") or []:
        r, _, err = shop.get(sess, p["path"])
        if err or r.status_code >= 400:
            out.append({"name": p["name"], "path": p["path"], "url": shop.url(p["path"]),
                        "fehler": f"nicht erreichbar ({status_label(r, err)})", "fest": True})
        else:
            d = soup(r.text)
            out.append({"name": p["name"], "path": p["path"], "url": r.url, "doc": d, "groessen": groessen(d, sel),
                        "fest": True})
    for k in jc.get("testartikel") or []:
        kat = k["name"]
        r, _, err = shop.get(sess, k["path"])
        if err or r.status_code >= 400:
            out.append({"name": f"Testartikel {kat}", "path": k["path"], "url": shop.url(k["path"]),
                        "fehler": f"Kategorie nicht erreichbar ({status_label(r, err)})",
                        "todo": "Kategorie-Pfad in der Config prüfen (journey.testartikel)."})
            continue
        links = _produktlinks(shop, soup(r.text), sel)
        if not links:
            out.append({"name": f"Testartikel {kat}", "path": k["path"], "url": shop.url(k["path"]),
                        "fehler": "keine Produkte in der Kategorie gefunden",
                        "todo": "Kategorie im Browser prüfen; Artikelzuordnung und Aktivierung im OXID-Backend."})
            continue
        erster, tote, gewaehlt = None, [], None
        for u, nm in links[:max_v]:
            r2, _, err2 = shop.get(sess, u)
            if err2 or r2.status_code >= 400:
                tote.append(u)   # wird von der Kategorie-/PDP-Prüfung als Befund gemeldet
                continue
            d2 = soup(r2.text)
            avail = microdata_offer(d2).get("availability", "")
            gr = groessen(d2, sel)
            eintrag = {"name": f"{kat}: {nm[:60]}", "path": r2.url.replace(shop.base, ""),
                       "url": r2.url, "doc": d2, "groessen": gr}
            if erster is None:
                erster = eintrag
            ohne_auswahl = not d2.select(sel["variants"])   # Artikel ohne Größen (z. B. Pflegemittel)
            if (not avail or "instock" in avail.lower()) and d2.select_one(buy) is not None and (gr or ohne_auswahl):
                gewaehlt = eintrag
                break
        if gewaehlt is None and erster is not None:
            erster["detail"] = f"keiner der ersten {min(max_v, len(links))} Artikel in „{kat}“ mit lieferbarer Größe"
            gewaehlt = erster
        if gewaehlt is None:
            out.append({"name": f"Testartikel {kat}", "path": k["path"], "url": shop.url(k["path"]),
                        "fehler": f"die ersten {len(tote)} Produktlinks der Kategorie sind nicht erreichbar",
                        "detail": " · ".join(t.replace(shop.base, "") for t in tote)[:1000],
                        "todo": "Artikel deaktiviert, Links in der Kategorie aber noch da? OXID-Cache/Index prüfen (Agentur)."})
            continue
        out.append(gewaehlt)
    shop._testartikel = out
    return out
