"""Inhalte stimmen? (stündlich, ohne Systemzugang)

- Preise: > 0, Streichpreis höher als Verkaufspreis, Rabatt-Angabe („- 20%“) rechnerisch richtig,
  sichtbarer Preis = strukturierte Daten (JSON-LD) auf den Testartikel-PDPs
- Währung und Preisangaben je Listing (Währung laut inhalt.listings, Hinweis „inkl. MwSt.“)
- Kampagnen-Aktualität: Aktionsbegriffe auf den Startseiten nach ihrem Enddatum
"""
from __future__ import annotations

import re
from datetime import date

from .core import Result, Shop, microdata_offer, soup

NUM = re.compile(r"(\d{1,3}(?:[.,']\d{3})*(?:[.,]\d{2})|\d+)")
SYMBOL = {"EUR": ("€", "EUR"), "CHF": ("CHF", "Fr."), "USD": ("$", "USD"), "GBP": ("£", "GBP")}


def _preis(txt: str):
    m = NUM.search(txt or "")
    if not m:
        return None
    s = m.group(1).replace("'", "")
    if re.search(r"[.,]\d{2}$", s):
        s = re.sub(r"[.,](?=\d{3}\b)", "", s[:-3]) + "." + s[-2:]
    else:
        s = re.sub(r"[.,]", "", s)
    try:
        return float(s)
    except ValueError:
        return None


def _sel(shop: Shop, key: str, default: str) -> str:
    return ((shop.cfg.get("journey") or {}).get("selectors") or {}).get(key, default)


def _boxen(doc, shop: Shop | None = None):
    """Produktkacheln eines OXID-Listings: Verkaufspreis `.price .lead`, Streichpreis `.oldprice`,
    Rabatt `.reduction-percentage` („- 20%“), Name aus Marke + Titel."""
    box = _sel(shop, "product_box", ".productBox") if shop else ".productBox"
    out = []
    for b in doc.select(box):
        pe = b.select_one(".price .lead, .price .content, .price")
        if not pe:
            continue
        own = " ".join(pe.get_text(" ", strip=True).split())
        lp = b.select_one(".oldprice")
        marke = b.select_one(".manufacturer")
        name = b.select_one(".title")
        badge = b.select_one(".reduction-percentage")
        nm = " ".join(((marke.get_text(" ", strip=True) + " ") if marke else "").split()
                      + (name.get_text(" ", strip=True) if name else "?").split())
        out.append({"name": nm[:60], "preis_txt": own, "preis": _preis(own),
                    "liste": _preis(lp.get_text()) if lp else None,
                    "badge": _preis(badge.get_text()) if badge else None})
    return out


def _waehrung_ok(txt: str, waehrung: str) -> bool:
    """Preis zeigt die erwartete Währung (Zeichen oder Kürzel) und keine fremde."""
    w = waehrung.upper()
    if not any(z in txt for z in SYMBOL.get(w, (w,))):
        return False
    return not any(z in txt for andere, zs in SYMBOL.items() if andere != w for z in zs)


def run(shop: Shop) -> Result:
    res = Result("inhalt")
    ic = shop.cfg.get("inhalt") or {}
    from .categories import besucher_session
    sess = besucher_session(shop)
    geprueft = 0
    # --- Listings: Preise, Währung, MwSt-Hinweis -------------------------------
    for sf in ic.get("listings", []):
        path, waehrung = sf["path"], sf.get("waehrung", "EUR")
        r, _, err = shop.get(sess, path)
        if r is None or r.status_code >= 400:
            continue
        doc = soup(r.text)
        boxen = _boxen(doc, shop)
        if not boxen:
            continue
        txt = doc.get_text(" ")
        if not re.search(r"inkl\.?\s*(gesetzl\.?\s*)?(MwSt|Mehrwertsteuer)", txt, re.I):
            res.add("HOCH", "Preise", f"Hinweis „inkl. MwSt.“ fehlt ({path})", shop.url(path), "",
                    "Preisangaben-Pflicht (PAngV): Hinweis auf MwSt. und Versandkosten wiederherstellen.")
        falsch = [b for b in boxen if b["preis_txt"] and not _waehrung_ok(b["preis_txt"], waehrung)]
        if falsch:
            res.add("HOCH", "Preise", f"Falsche Währung auf {path} (erwartet {waehrung})", shop.url(path),
                    "; ".join(f"{b['name']}: {b['preis_txt']}" for b in falsch[:5]),
                    "Währungseinstellung bzw. Preise im OXID-Backend prüfen.")
        for b in boxen:
            geprueft += 1
            if b["preis"] is not None and b["preis"] <= 0:
                res.add("KRITISCH", "Preise", f"Preis 0 bei „{b['name']}“", shop.url(path), b["preis_txt"],
                        "Preis im OXID-Backend sofort korrigieren oder Artikel deaktivieren.")
            if b["liste"] and b["preis"] and b["liste"] <= b["preis"]:
                res.add("HOCH", "Preise", f"Streichpreis nicht höher als Verkaufspreis bei „{b['name']}“",
                        shop.url(path), f"Verkaufspreis {b['preis']}, Streichpreis {b['liste']}",
                        "UVP/Streichpreis (TPrice) im OXID-Backend prüfen (Abmahnrisiko bei falschen Streichpreisen).")
            if b["badge"] and b["liste"] and b["preis"]:
                soll = 100 * (1 - b["preis"] / b["liste"])
                if min(abs(soll - b["badge"]), abs(int(soll) - b["badge"])) > 1:   # Shop rundet ggf. ab
                    res.add("HOCH", "Preise", f"Rabatt-Badge falsch bei „{b['name']}“", shop.url(path),
                            f"Badge {b['badge']:.0f} %, rechnerisch {round(soll)} % ({b['preis']} statt {b['liste']})",
                            "Rabatt-Anzeige bzw. Preise im OXID-Backend prüfen.")
    # --- Testartikel-PDPs: sichtbarer Preis = strukturierte Daten -------------
    preis_sel = _sel(shop, "pdp_price", "#productPrice .price, .product-price .price")
    try:
        from .journey import testartikel
        artikel = testartikel(shop, sess)
    except Exception:  # noqa: BLE001
        artikel = []
    for t in artikel:
        if t.get("fehler") or t.get("doc") is None:
            continue
        doc = t["doc"]
        md = microdata_offer(doc).get("price")
        shown = doc.select_one(preis_sel)
        if md and shown:
            try:
                p_md = float(md)            # JSON-LD: Zahl mit Punkt (169.9)
            except ValueError:
                p_md = _preis(md)
            p_sh = _preis(shown.get_text())
            if p_md is not None and p_sh is not None and abs(p_md - p_sh) > 0.01:
                res.add("HOCH", "Preise", f"Preis auf PDP ≠ strukturierte Daten bei {t['name']}", t["url"],
                        f"sichtbar {p_sh}, strukturierte Daten {p_md}",
                        "Google Shopping/Merchant Center lehnt abweichende Preise ab. Theme (JSON-LD)/Cache prüfen.")
            if p_sh is not None and p_sh <= 0:
                res.add("KRITISCH", "Preise", f"Preis 0 bei {t['name']}", t["url"])
    res.stats["preise_geprueft"] = geprueft
    # --- Kampagnen-Aktualität ---------------------------------------------------
    heute = date.today()
    for sf in ic.get("kampagnen_seiten", []):
        r, _, err = shop.get(sess, sf)
        if r is None or r.status_code >= 400:
            continue
        d = soup(r.text)
        for x in d.select("script, style, noscript"):
            x.decompose()
        txt = " ".join(d.get_text(" ").split())
        for k in ic.get("kampagnen", []):
            if len(k["bis"]) == 10:
                bis = date.fromisoformat(k["bis"])
            else:
                mo, ta = map(int, k["bis"].split("-"))
                bis = date(heute.year, mo, ta)
                if bis >= heute:
                    bis = date(heute.year - 1, mo, ta)
            aktiv_falsch = 0 < (heute - bis).days <= int(k.get("warnen_tage", 90))
            if aktiv_falsch and re.search(k["muster"], txt, re.I):
                m = re.search(k["muster"], txt, re.I)
                ctx = txt[max(0, m.start() - 40): m.end() + 40]
                # Fundstelle genauer: Link (Menü, Footer, Teaser) mit Ziel
                wo = ""
                el = d.find(string=re.compile(k["muster"], re.I))
                if el is not None:
                    a = el.find_parent("a")
                    bereich = "Footer" if el.find_parent("footer") or el.find_parent(class_="footer") else \
                        "Menü" if el.find_parent(["nav", "header"]) or el.find_parent(id="header") else "Inhalt"
                    wo = f" · Bereich „{bereich}“" + (f", Link auf {a.get('href', '').replace(shop.base, '')}" if a else "")
                res.add("MITTEL", "Kampagnen", f"Abgelaufene Aktion noch sichtbar: „{m.group(0)}“ auf {sf}",
                        shop.url(sf), f"…{ctx}… (Aktion lief bis {bis.strftime('%d.%m.')}){wo}",
                        "Banner/Teaser im VCMS austauschen (veraltete Aktionen wirken unglaubwürdig, UWG-Risiko).")
    return res
