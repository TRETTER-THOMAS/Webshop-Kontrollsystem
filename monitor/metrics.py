"""Kennzahlen je Lauf + Einbruch-Erkennung.

Jeder Lauf liefert Kennzahlen (z. B. Anzahl Artikel-URLs in der Sitemap). Sie werden mit der
Basis verglichen: dem Median der Tageswerte der letzten 7 Tage (ohne heute). Bricht eine
Kennzahl stark ein (oder steigt eine Fehlerzahl stark an), entsteht ein Befund – je nach
Ausmaß HOCH oder KRITISCH. Schwellen lassen sich in config.yaml unter `metrics:` ändern.
"""
from __future__ import annotations

import re
import statistics
from datetime import date, timedelta
from urllib.parse import urlparse

from .core import Result, Shop

# key: (Bezeichnung, Einheit, Thema, Regel)
#   Regel "drop": weniger ist schlecht (Einbruch).  "rise": mehr ist schlecht (Anstieg).  None: nur anzeigen.
#   hoch/kritisch = Abweichung in % ab der Basis; min_abs = Mindestabstand, damit 1 -> 2 keinen Alarm auslöst.
METRICS = {
    # Sitemap (jeder Lauf)
    "sitemap_urls":           ("URLs in der Sitemap", "", "SEO", {"rule": "drop", "hoch": 20, "kritisch": 50, "min_abs": 50}),
    "sitemap_artikel_urls":   ("Artikel-URLs in der Sitemap", "", "SEO", {"rule": "drop", "hoch": 20, "kritisch": 50, "min_abs": 50}),
    "sitemap_kategorie_urls": ("Kategorie-URLs in der Sitemap", "", "SEO", {"rule": "drop", "hoch": 20, "kritisch": 50, "min_abs": 5}),
    # Erreichbarkeit (stündlich bzw. alle 3 Stunden)
    "startseiten_ok":         ("Startseiten erreichbar", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 1, "kritisch": 20, "min_abs": 1}),
    "startseiten_gesamt":     ("Startseiten geprüft", "", "Erreichbarkeit & Technik", None),
    "service_ok":             ("Service- & Rechtsseiten erreichbar", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 1, "kritisch": 30, "min_abs": 1}),
    "service_gesamt":         ("Service- & Rechtsseiten geprüft", "", "Erreichbarkeit & Technik", None),
    "stores_ok":              ("Storeseiten erreichbar", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 1, "kritisch": 30, "min_abs": 1}),
    "stores_gesamt":          ("Storeseiten geprüft", "", "Erreichbarkeit & Technik", None),
    "kategorien_ok":          ("Kategorien erreichbar", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 5, "kritisch": 20, "min_abs": 1}),
    "kategorien_gesamt":      ("Kategorien geprüft", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 20, "kritisch": 50, "min_abs": 3}),
    "pdp_ok":                 ("Produktseiten erreichbar", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 10, "kritisch": 30, "min_abs": 20}),
    "pdp_gesamt":             ("Produktseiten in Kategorien verlinkt", "", "Sortiment & Bestand", {"rule": "drop", "hoch": 20, "kritisch": 50, "min_abs": 50}),
    "pdp_blockiert":          ("Produktseiten vom Bot-Schutz blockiert", "", "Erreichbarkeit & Technik", None),
    "pdp_nicht_lieferbar":    ("Produktseiten nicht lieferbar", "", "Sortiment & Bestand", None),
    "fehlerquote":            ("Abrufe mit Serverfehler/Timeout", "%", "Erreichbarkeit & Technik", {"rule": "rise", "hoch": 200, "kritisch": 500, "min_abs": 2}),
    "preise_geprueft":        ("Preise geprüft (Listings)", "", "Sortiment & Bestand", None),
    "domain_tage":            ("Domain gültig noch", "Tage", "Erreichbarkeit & Technik", None),
    "seo_noindex":            ("Wichtige Seiten auf noindex", "", "SEO", None),
    "seo_seiten_geprueft":    ("SEO-Wächter: geprüfte Seiten", "", "SEO", None),
    # stündlich
    "startseite_s":           ("Antwortzeit Startseite", "s", "Performance", {"rule": "rise", "hoch": 100, "kritisch": 300, "min_abs": 1.0}),
    "kernseiten_gesamt":      ("Wichtige Seiten geprüft", "", "Erreichbarkeit & Technik", None),
    "kernseiten_ok":          ("Kernseiten erreichbar", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 10, "kritisch": 30, "min_abs": 1}),
    "suche_treffer":          ("Suchtreffer (Testbegriffe)", "", "Kaufprozess & Usability", {"rule": "drop", "hoch": 30, "kritisch": 60, "min_abs": 5}),
    "kategorie_produkte":     ("Produkte in Testkategorien", "", "Sortiment & Bestand", {"rule": "drop", "hoch": 30, "kritisch": 60, "min_abs": 5}),
    "topseller_lieferbar":    ("Testartikel lieferbar", "", "Sortiment & Bestand", {"rule": "drop", "hoch": 30, "kritisch": 60, "min_abs": 1}),
    "warenkorb_ok":           ("Warenkorb funktioniert", "ja/nein", "Kaufprozess & Usability", None),
    "checkout_ok":            ("Checkout erreichbar", "ja/nein", "Kaufprozess & Usability", None),
    "links_kaputt":           ("Kaputte Links auf Startseiten", "", "Kaufprozess & Usability", None),
    "ssl_tage":               ("SSL-Zertifikat gültig noch", "Tage", "Erreichbarkeit & Technik", None),
    # täglich
    "crawl_urls":             ("Gecrawlte Sitemap-URLs", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 20, "kritisch": 50, "min_abs": 50}),
    "crawl_pdp_ok":           ("Produktseiten im Crawl erreichbar", "", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 5, "kritisch": 20, "min_abs": 50}),
    "crawl_pdp_gesamt":       ("Produktseiten im Crawl geprüft", "", "Erreichbarkeit & Technik", None),
    "crawl_ok_quote":         ("Sitemap-URLs mit HTTP 200", "%", "Erreichbarkeit & Technik", {"rule": "drop", "hoch": 5, "kritisch": 20, "min_abs": 2}),
    "crawl_404":              ("Sitemap-URLs mit 404", "", "SEO", {"rule": "rise", "hoch": 100, "kritisch": 400, "min_abs": 10}),
    "crawl_5xx":              ("Serverfehler im Crawl", "", "Erreichbarkeit & Technik", {"rule": "rise", "hoch": 100, "kritisch": 400, "min_abs": 5}),
    "crawl_links_kaputt":     ("Kaputte interne Links", "", "Kaufprozess & Usability", {"rule": "rise", "hoch": 100, "kritisch": 400, "min_abs": 5}),
    "crawl_nicht_lieferbar":  ("Nicht lieferbare Artikel-URLs", "", "Sortiment & Bestand", {"rule": "rise", "hoch": 50, "kritisch": 100, "min_abs": 50}),
    "crawl_blockiert":        ("Vom Bot-Schutz blockiert", "", "Erreichbarkeit & Technik", None),
    "js_fehler":              ("JavaScript-Fehler (Browser-Test)", "", "Erreichbarkeit & Technik", None),
    "cwv_lcp_s":              ("LCP Startseite (PageSpeed)", "s", "Performance", None),
    "cwv_inp_ms":             ("INP Startseite (PageSpeed)", "ms", "Performance", None),
    "cwv_cls":                ("CLS Startseite (PageSpeed)", "", "Performance", None),
    "cwv_fcp_s":              ("FCP echte Nutzer (PageSpeed)", "s", "Performance", None),
    "cwv_ttfb_s":             ("Server-Antwort echte Nutzer (PageSpeed)", "s", "Performance", None),
    "psi_start":              ("Google-Score Startseite mobil", "/100", "Performance", None),
    "psi_kategorie":          ("Google-Score Kategorie mobil", "/100", "Performance", None),
    "psi_produkt":            ("Google-Score Produktseite mobil", "/100", "Performance", None),
    "lcp_desktop_s":          ("Ladezeit Desktop (Testbrowser, langsamste Seite)", "s", "Performance", None),
    "lcp_mobil_s":            ("Ladezeit Mobil (Testbrowser, langsamste Seite)", "s", "Performance", None),
    "seitengewicht_mb":       ("Seitengewicht mobil (schwerste Seite)", "MB", "Performance", None),
    "a11y_probleme":          ("Barrierefreiheit: schwere Problemstellen", "", "Kaufprozess & Usability", None),
    "nav_links_ok":           ("Menü-Links erreichbar", "", "Kaufprozess & Usability", None),
    "seo_text_kategorien_ok": ("Kategorien mit SEO-Text", "", "SEO", None),
}

TODO = {
    "sitemap_artikel_urls": "Prüfen, ob Artikel versehentlich deaktiviert wurden oder die Sitemap fehlerhaft erzeugt wurde "
                            "(OXID: Sitemap-Modul/Cronjob, Artikel-Import). Sofort Agentur informieren.",
    "sitemap_urls": "Sitemap-Erzeugung prüfen (Modul/Cronjob), Import- oder Sortimentsänderungen abgleichen.",
    "sitemap_kategorie_urls": "Wurden Kategorien deaktiviert oder umgehängt? Navigation und Kategoriebaum im OXID-Backend prüfen.",
    "suche_treffer": "Suche/Suchindex prüfen lassen (OXID-Suche bzw. Such-Modul), Agentur informieren.",
    "kategorie_produkte": "Artikelzuordnung, Bestand und Aktiv-Status der Artikel im OXID-Backend prüfen.",
    "topseller_lieferbar": "Bestand der Testartikel prüfen; ggf. Kategorie-Sortierung anpassen.",
    "kernseiten_ok": "Report öffnen: welche Kernseiten fehlen? Agentur informieren.",
    "startseite_s": "Server/Cache prüfen (smoxy-Cache, OXID-Module), Agentur informieren.",
    "crawl_urls": "Sitemap-Erzeugung prüfen.",
    "crawl_ok_quote": "crawl.csv im Report öffnen und fehlerhafte URLs prüfen.",
    "crawl_404": "Gelöschte Artikel/Kategorien? 301-Weiterleitungen einrichten, Sitemap bereinigen (crawl.csv).",
    "crawl_5xx": "OXID-/Server-Logs (EXCEPTION_LOG) prüfen lassen, Agentur informieren.",
    "crawl_links_kaputt": "Quellseiten in crawl.csv (Spalte gefunden_auf) korrigieren.",
    "crawl_nicht_lieferbar": "Bestandsimport/Warenwirtschaft prüfen: sind plötzlich viele Artikel auf 0?",
}

# OXID: Artikel-URLs enden auf .html (Variante mit ?varID=), Kategorie-URLs auf /
PRODUCT_RE = re.compile(r"^/[^?]+\.html$")
TEIL_RE = re.compile(r"(products|categories|manufacturers|cms|tags|[a-z]+)_shop_\d+_page_\d+\.xml", re.I)


def _rules(cfg):
    over = (cfg.get("metrics") or {}).get("rules") or {}
    out = {}
    for k, (label, unit, theme, rule) in METRICS.items():
        r = dict(rule) if rule else None
        if k in over:
            r = None if over[k] is False else {**(r or {}), **over[k]}
        out[k] = (label, unit, theme, r)
    return out


def _zaehle(urls) -> tuple[int, int]:
    art = kat = 0
    for u in urls:
        p = urlparse(u).path
        if p.endswith("/"):
            kat += 1
        elif PRODUCT_RE.match(p):
            art += 1
    return art, kat


def sitemap_counts(shop: Shop) -> dict:
    """Zählt URLs der Haupt-Sitemap (crawl.sitemap_url): gesamt, Artikel (*.html inkl. ?varID=-Varianten),
    Kategorien/Marken (enden auf /).

    OXID-Index mit Teil-Sitemaps à 1000 URLs (products_shop_1_page_1..63.xml): statt alle ~65 Dateien
    zu laden (jede Stunde!), je Art nur erste und letzte Teil-Sitemap laden und hochrechnen
    (volle Seiten × Seitengröße + Rest). Abschalten mit metrics.sitemap_hochrechnen: false."""
    from .crawl import _locs, load_sitemap
    cc = shop.cfg.get("crawl") or {}
    path = cc.get("sitemap_url") or ((shop.cfg.get("seo") or {}).get("sitemaps") or ["/sitemap.xml"])[0]
    sess = shop.session()
    hochrechnen = (shop.cfg.get("metrics") or {}).get("sitemap_hochrechnen", True)
    locs, ist_index = _locs(shop, sess, path)
    if not locs:
        raise RuntimeError(f"Sitemap {path} leer oder nicht abrufbar")
    if not ist_index:
        urls = list(dict.fromkeys(locs))
        art, kat = _zaehle(urls)
        return {"sitemap_urls": len(urls), "sitemap_artikel_urls": art, "sitemap_kategorie_urls": kat}
    if not hochrechnen:
        urls = list(dict.fromkeys(load_sitemap(shop, sess, path)))
        art, kat = _zaehle(urls)
        return {"sitemap_urls": len(urls), "sitemap_artikel_urls": art, "sitemap_kategorie_urls": kat}
    gruppen = {}
    for u in locs:
        m = TEIL_RE.search(urlparse(u).path)
        gruppen.setdefault(m.group(1).lower() if m else urlparse(u).path, []).append(u)
    gesamt = art = kat = 0
    for teile in gruppen.values():
        teile = sorted(teile, key=lambda x: int((re.findall(r"(\d+)\.xml", x) or ["0"])[-1]))
        erste, _ = _locs(shop, sess, teile[0])
        letzte = erste if len(teile) == 1 else _locs(shop, sess, teile[-1])[0]
        a1, k1 = _zaehle(erste)
        a2, k2 = _zaehle(letzte)
        voll = len(teile) - 1
        gesamt += voll * len(erste) + len(letzte) if len(teile) > 1 else len(erste)
        art += voll * a1 + a2 if len(teile) > 1 else a1
        kat += voll * k1 + k2 if len(teile) > 1 else k1
    return {"sitemap_urls": gesamt, "sitemap_artikel_urls": art, "sitemap_kategorie_urls": kat}


# Feste Sollwerte: Der 7-Tage-Median erkennt Ausreißer, macht Dauerprobleme aber mit der Zeit „normal“.
# Ist ein Sollwert verletzt, steht im Status „über Soll“/„unter Soll“ statt „OK“ (ohne zusätzlichen Befund,
# die einzelnen Seiten sind schon als Befund gemeldet).
SOLL = {"crawl_5xx": ("max", 0), "crawl_404": ("max", 0), "crawl_links_kaputt": ("max", 0), "links_kaputt": ("max", 0),
        "seo_noindex": ("max", 0), "warenkorb_ok": ("min", 1), "checkout_ok": ("min", 1),
        "ssl_tage": ("min", 21), "domain_tage": ("min", 30)}
# „x von y erreichbar“: Soll ist die Zahl der geprüften Seiten. Ändert sich der Prüfumfang, wandert das Soll mit
# (kein Fehlalarm „+150 %“, nur weil mehr Seiten geprüft werden).
VOLL = {"kernseiten_ok": "kernseiten_gesamt", "startseiten_ok": "startseiten_gesamt", "service_ok": "service_gesamt",
        "stores_ok": "stores_gesamt", "kategorien_ok": "kategorien_gesamt", "crawl_pdp_ok": "crawl_pdp_gesamt"}

KAT_RULE = {"rule": "drop", "hoch": 30, "kritisch": 60, "min_abs": 3}
LABELS = {}  # dynamische Bezeichnungen (Kategorien)


def collect(shop: Shop, res: Result, sitemap: bool = True) -> dict:
    vals = {}
    if sitemap:
        try:
            vals.update(sitemap_counts(shop))
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Sitemap-Zählung fehlgeschlagen: {e}")
    for k in METRICS:
        if k in res.stats and isinstance(res.stats[k], (int, float)):
            vals[k] = res.stats[k]
    for path, v in (res.stats.get("kategorien") or {}).items():
        key = "kat:" + path
        vals[key] = v["anzahl"]
        LABELS[key] = "Artikel in " + v["name"]
    return vals


def baseline(daily_rows, key, today: date, days=7, min_points=3):
    """Median der Tageswerte der letzten `days` Tage vor heute. None, solange zu wenig Daten."""
    start = today - timedelta(days=days)
    pts = []
    for d, k, v in daily_rows:
        if k != key:
            continue
        try:
            dd = date.fromisoformat(d)
            vv = float(str(v).replace(",", "."))
        except ValueError:
            continue
        if start <= dd < today:
            pts.append(vv)
    return statistics.median(pts) if len(pts) >= min_points else None


def evaluate(cfg, values: dict, daily_rows, today: date):
    """Gibt [{key, label, unit, theme, wert, basis, abw, bewertung}] und eine Liste Befund-Argumente zurück."""
    mc = cfg.get("metrics") or {}
    days, min_points = mc.get("baseline_days", 7), mc.get("min_points", 3)
    status, alarms = [], []
    rules = _rules(cfg)
    kat_rule = {**KAT_RULE, **((mc.get("rules") or {}).get("kategorie") or {})}
    for key in values:
        if key.startswith("kat:") and key not in rules:
            rules[key] = (LABELS.get(key, "Artikel in " + key[4:]), "", "Sortiment & Bestand", kat_rule)
    for key, (label, unit, theme, rule) in rules.items():
        if key not in values:
            continue
        v = values[key]
        if key in VOLL and isinstance(values.get(VOLL[key]), (int, float)) and values[VOLL[key]]:
            g = values[VOLL[key]]
            status.append({"key": key, "label": label, "unit": unit, "theme": theme, "wert": v, "basis": g,
                           "abw": round(100 * (v - g) / g, 1), "bewertung": "OK" if v >= g else "unter Soll"})
            continue
        b = baseline(daily_rows, key, today, days, min_points)
        abw = None if b in (None, 0) else round(100 * (v - b) / b, 1)
        bew = "OK"
        if rule is None:
            bew = "Info"
        elif b is None:
            bew = "Basis fehlt"
        else:
            diff = (b - v) if rule["rule"] == "drop" else (v - b)
            pct = 100 * diff / b if b else (100.0 if diff > 0 else 0.0)
            if diff >= rule.get("min_abs", 0):
                if pct >= rule["kritisch"]:
                    bew = "KRITISCH"
                elif pct >= rule["hoch"]:
                    bew = "HOCH"
            if bew in ("HOCH", "KRITISCH"):
                word = "eingebrochen" if rule["rule"] == "drop" else "gestiegen"
                base = (cfg.get("shop") or {}).get("base_url", "").rstrip("/")
                url = base + key[4:] if key.startswith("kat:") else ""
                alarms.append((bew, "Kennzahlen",
                               f"{label} um {abs(abw if abw is not None else pct):.0f} % {word} "
                               f"({_fmt(v, unit)} statt {_fmt(b, unit)})",
                               url, f"Basis: Median der Tageswerte der letzten {days} Tage. Kennzahl: {key}.",
                               TODO.get(key, TODO["kategorie_produkte"] if key.startswith("kat:") else "Report prüfen."), theme))
        if key in SOLL and bew in ("OK", "Info", "Basis fehlt"):
            art, soll = SOLL[key]
            if art == "max" and v > soll:
                bew = "über Soll"
            elif art == "min" and v < soll:
                bew = "unter Soll"
        status.append({"key": key, "label": label, "unit": unit, "theme": theme, "wert": v,
                       "basis": b, "abw": abw, "bewertung": bew})
    return status, alarms


def _fmt(v, unit):
    if v is None:
        return "–"
    s = f"{v:,.2f}".rstrip("0").rstrip(".") if isinstance(v, float) and not float(v).is_integer() else f"{int(v):,}"
    s = s.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} {unit}".strip() if unit not in ("", "ja/nein") else s
