"""Prüfkatalog: jede einzelne Prüfung des Monitors mit Thema, Bereich, Name und Häufigkeit.
Aus einem Lauf entsteht je Prüfung eine Zeile OK / FEHLER / HINWEIS / nicht geprüft (Tab „Prüfungen“).
So sieht man im Dashboard nicht nur Fehler, sondern auch, was geprüft wurde und in Ordnung ist.

Drei Quellen:
1. Journey-Schritte (res.step)            -> ID "J<nr>"  (Endung d = Desktop-Browser, m = iPhone-Browser)
2. Ausdrückliche Prüfungen (res.check)    -> ID aus CHECKS
3. Abgeleitet aus Befunden eines Moduls   -> BEFUND_REGELN: kein passender Befund = OK
"""
from __future__ import annotations

import re

T_KAUF, T_ERR, T_SEO, T_SPEED = "Kaufprozess", "Erreichbarkeit & Technik", "SEO", "Pagespeed"
T_SORT, T_RECHT, T_UX = "Sortiment & Preise", "Recht & Sicherheit", "Usability & Barrierefreiheit"
THEMEN = [T_KAUF, T_ERR, T_SEO, T_SPEED, T_SORT, T_RECHT, T_UX]

# nr -> (Name, Etappe, Suite, je_geraet, Thema)
STEPS = {
    "01": ("Startseite lädt", "1 Ankommen", "hourly", False, T_KAUF),
    "14": ("Cookie-Banner lässt sich schließen", "1 Ankommen", "daily", False, T_KAUF),
    "02": ("Navigation zeigt Kategorien", "2 Stöbern", "hourly", False, T_KAUF),
    "18": ("Alle Links im Menü erreichbar", "2 Stöbern", "hourly", False, T_KAUF),
    "22": ("Menü öffnet und führt zur Kategorie", "2 Stöbern", "daily", True, T_KAUF),
    "03": ("Kategorieseiten zeigen Produkte", "2 Stöbern", "hourly", False, T_KAUF),
    "27": ("Filter grenzt die Produktliste ein", "2 Stöbern", "hourly", False, T_KAUF),
    "28": ("Sortierung nach Preis stimmt", "2 Stöbern", "hourly", False, T_KAUF),
    "19": ("„Mehr laden“ funktioniert", "2 Stöbern", "hourly", "beides", T_KAUF),
    "21": ("Breadcrumbs stimmen und funktionieren", "2 Stöbern", "hourly", False, T_KAUF),
    "04": ("Suche liefert Treffer", "2 Stöbern", "hourly", False, T_KAUF),
    "29": ("Suche ohne Treffer zeigt eine saubere Seite", "2 Stöbern", "hourly", False, T_KAUF),
    "30": ("Suchvorschläge beim Tippen", "2 Stöbern", "hourly", False, T_KAUF),
    "05": ("Produktseite mit Preis", "3 Produkt", "hourly", False, T_KAUF),
    "06": ("Produktbilder", "3 Produkt", "hourly", False, T_KAUF),
    "07": ("Größen und Varianten wählbar", "3 Produkt", "hourly", False, T_KAUF),
    "31": ("Variante wechseln (andere Größe/Farbe)", "3 Produkt", "hourly", False, T_KAUF),
    "32": ("Beschreibung, Lieferzeit und Größentabelle", "3 Produkt", "hourly", False, T_KAUF),
    "08": ("Testartikel lieferbar", "3 Produkt", "hourly", False, T_KAUF),
    "23": ("Auf den Merkzettel legen", "3 Produkt", "daily", True, T_KAUF),
    "25": ("Merkzettel zeigen und Artikel entfernen", "3 Produkt", "daily", True, T_KAUF),
    "09": ("In den Warenkorb legen", "4 Warenkorb", "hourly", False, T_KAUF),
    "15": ("Klick auf „In den Warenkorb“", "4 Warenkorb", "daily", True, T_KAUF),
    "10": ("Warenkorb zeigt Produkt und Summe", "4 Warenkorb", "hourly", False, T_KAUF),
    "33": ("Menge im Warenkorb ändern", "4 Warenkorb", "hourly", False, T_KAUF),
    "34": ("Gutscheinfeld reagiert", "4 Warenkorb", "hourly", False, T_KAUF),
    "35": ("Versandkosten-Hinweis im Warenkorb", "4 Warenkorb", "hourly", False, T_KAUF),
    "24": ("Artikel aus dem Warenkorb entfernen", "4 Warenkorb", "hourly", "beides", T_KAUF),
    "11": ("Kasse als Gast erreichbar", "5 Kasse & Konto", "hourly", False, T_KAUF),
    "36": ("Kasse: Adresse, Versand- und Zahlarten", "5 Kasse & Konto", "ab Januar", False, T_KAUF),
    "37": ("Login, Registrierung, Passwort, Newsletter: Formulare da", "5 Kasse & Konto", "hourly", False, T_KAUF),
    "38": ("Kaufweg Österreich (Kategorie → Produkt → Warenkorb)", "6 Länder", "hourly", False, T_KAUF),
    "39": ("Kaufweg Schweiz (Kategorie → Produkt → Warenkorb, CHF)", "6 Länder", "hourly", False, T_KAUF),
    "12": ("Links und Teaser auf den Startseiten", "7 Überall", "hourly", False, T_KAUF),
    "26": ("Links auf allen Seiten (Crawl)", "7 Überall", "daily", False, T_KAUF),
    "17": ("Keine JavaScript-Fehler", "7 Überall", "daily", True, T_UX),
    "13": ("Rechtsseiten erreichbar", "Pflichtangaben", "hourly", False, T_RECHT),
    "20": ("SEO-Texte auf Kategorieseiten", "Inhalte", "hourly", False, T_SEO),
}

# Ausdrückliche Prüfungen (res.check): id -> (Thema, Bereich, Name, Suite)
CHECKS = {
    "S06": (T_SEO, "Onpage", "Seitentitel vorhanden und passend lang", "hourly"),
    "S07": (T_SEO, "Onpage", "Meta-Beschreibung vorhanden und passend lang", "hourly"),
    "S08": (T_SEO, "Onpage", "Genau eine H1-Überschrift je Seite", "hourly"),
    "S09": (T_SEO, "Onpage", "Produktdaten für Google vollständig", "hourly"),
    "S10": (T_SEO, "Onpage", "Bilder mit Alt-Text", "hourly"),
    "S11": (T_SEO, "Onpage", "Vorschaubild und Titel für Social Media", "hourly"),
    "G01": (T_SPEED, "Google-Messung mobil", "Startseite: Google-Score & Ladezeit", "daily"),
    "G02": (T_SPEED, "Google-Messung mobil", "Kategorie: Google-Score & Ladezeit", "daily"),
    "G03": (T_SPEED, "Google-Messung mobil", "Produktseite: Google-Score & Ladezeit", "daily"),
    "G08": (T_SPEED, "Google-Messung mobil", "Echte Nutzer, ganzer Shop: Core Web Vitals (Ranking-Faktor)", "daily"),
    "G09": (T_SPEED, "Google-Messung mobil", "Echte Nutzer, ganzer Shop: erster Inhalt (FCP) & Server-Antwort (TTFB)", "daily"),
    "G04": (T_SPEED, "Eigene Messung im Browser", "Ladezeit Desktop (größtes Element sichtbar)", "daily"),
    "G05": (T_SPEED, "Eigene Messung im Browser", "Ladezeit Mobil (größtes Element sichtbar)", "daily"),
    "G06": (T_SPEED, "Eigene Messung im Browser", "Seitengewicht (Datenmenge je Seite)", "daily"),
    "U03": (T_UX, "Mobil", "Seiten passen aufs Display (kein Querscrollen)", "daily"),
    "U04": (T_UX, "Barrierefreiheit", "Automatischer Basis-Check (axe)", "daily"),
    "U06": (T_UX, "Mobil", "Tipp-Flächen groß genug", "daily"),
    "R05": (T_RECHT, "Datenschutz", "Kein Tracking vor der Einwilligung", "daily"),
    "R06": (T_RECHT, "Datenschutz", "Kein Tracking nach Ablehnen", "daily"),
}

# Abgeleitet: (id, Thema, Bereich, Name, Suite, Modul, Regex auf "<Prüfung>: <Befundtitel>")
BEFUND_REGELN = [
    ("E01", T_ERR, "Seiten", "Kernseiten erreichbar (Startseiten, Warenkorb, Login …)", "hourly", "smoke",
     r"^Erreichbarkeit: .*(nicht erreichbar|liefert HTTP|Wartungsmodus|blockiert)"),
    ("E03", T_ERR, "Technik", "SSL-Zertifikat gültig", "hourly", "smoke", r"SSL"),
    ("E04", T_ERR, "Seiten", "Alle Kategorien erreichbar", "alle 3 h", "categories", r"^Kategorie: .*nicht erreichbar"),
    ("E05", T_ERR, "Seiten", "Alle Produktseiten aus den Kategorien erreichbar", "alle 3 h", "categories",
     r"^(Produktseite|Erreichbarkeit): .*(nicht erreichbar|blockiert)"),
    ("E06", T_ERR, "Technik", "Domain läuft nicht ab", "daily", "technik", r"Domain .* läuft"),
    ("E07", T_ERR, "Technik", "Mail-Einträge der Domain (MX, SPF, DMARC)", "daily", "technik", r"(MX|SPF|DMARC)-Eintrag|DNS-Eintrag"),
    ("E08", T_ERR, "Seiten", "Alle Seiten aus der Sitemap erreichbar", "daily", "crawl", r"^Crawl: "),
    ("E09", T_ERR, "Technik", "Fehlerquote der Abrufe unauffällig", "hourly", "smoke", r"der Abrufe"),
    ("G07", T_SPEED, "Server", "Antwortzeit der Kernseiten", "hourly", "smoke", r"^Performance: .*langsam"),
    ("S01", T_SEO, "Indexierung", "robots.txt sperrt Google nicht aus", "hourly", "smoke", r"robots\.txt (nicht|sperrt)"),
    ("S02", T_SEO, "Indexierung", "Sitemap abrufbar", "hourly", "smoke", r"Sitemap nicht"),
    ("S03", T_SEO, "Indexierung", "Wichtige Seiten nicht auf noindex", "hourly", "seo", r"steht auf noindex"),
    ("S04", T_SEO, "Indexierung", "Canonical korrekt", "hourly", "seo", r"Canonical"),
    ("S05", T_SEO, "International", "hreflang korrekt (falls im Einsatz)", "hourly", "seo", r"hreflang"),
    ("S12", T_SEO, "Indexierung", "robots.txt und Sitemap unverändert", "hourly", "seo", r"wurde geändert"),
    ("S13", T_SEO, "Technik", "Nicht vorhandene Seiten liefern echten 404", "daily", "technik", r"Soft-404|404-Seite"),
    ("S14", T_SEO, "International", "Keine Umleitung nach Browsersprache", "daily", "technik", r"Browsersprache"),
    ("S15", T_SEO, "Indexierung", "Sitemap ohne noindex-Seiten und Weiterleitungen", "daily", "crawl",
     r"in Sitemap, aber noindex|Weiterleitungen in der Sitemap"),
    ("S16", T_SEO, "Onpage", "Breadcrumb für Google ausgezeichnet", "hourly", "navigation", r"Breadcrumb-Auszeichnung"),
    ("P01", T_SORT, "Preise", "Kein Artikel mit Preis 0", "hourly", "inhalt", r"Preis 0"),
    ("P02", T_SORT, "Preise", "Streichpreise und Rabatt-Angaben stimmen", "hourly", "inhalt", r"Streichpreis|Rabatt-Badge"),
    ("P03", T_SORT, "Preise", "Richtige Währung in den Listings (€)", "hourly", "inhalt", r"Währung"),
    ("P05", T_SORT, "Preise", "Preis auf der Produktseite = Preis für Google", "hourly", "inhalt", r"strukturierte Daten bei"),
    ("P06", T_SORT, "Inhalte", "Keine abgelaufenen Aktionen sichtbar", "hourly", "inhalt", r"Abgelaufene Aktion"),
    ("P07", T_SORT, "Sortiment", "Keine leere Kategorie", "alle 3 h", "categories", r"zeigt keine Produkte"),
    ("P08", T_SORT, "Sortiment", "Keine Einbrüche bei Artikelzahlen", "hourly", "metrics", r"^Kennzahlen: "),
    ("P09", T_SORT, "Sortiment", "Testartikel lieferbar", "hourly", "journey", r"^Bestand: "),
    ("R01", T_RECHT, "Pflichtangaben", "Impressum, AGB, Datenschutz, Widerruf im Footer verlinkt", "hourly", "smoke", r"-Link auf der Startseite"),
    ("R02", T_RECHT, "Sicherheit", "Keine System- oder Debug-Seiten öffentlich", "daily", "technik",
     r"Systempfad|Debug-Ausgabe|Admin-Login|Setup-Assistent|Verzeichnisliste"),
    ("R03", T_RECHT, "Sicherheit", "Sicherheits-Header gesetzt, keine unsicheren Inhalte", "daily", "technik", r"Security-Header|Gemischte Inhalte"),
    ("R04", T_RECHT, "Pflichtangaben", "Kein veralteter Link zur EU-Streitschlichtung", "daily", "technik", r"EU-OS"),
    ("R07", T_RECHT, "Pflichtangaben", "Preise mit Hinweis „inkl. MwSt.“", "hourly", "inhalt", r"MwSt"),
    ("R08", T_RECHT, "Pflichtangaben", "Rechtstexte unverändert", "daily", "technik", r"Rechtstext geändert"),
    ("U02", T_UX, "Darstellung", "Keine fehlenden Bilder oder Skripte", "daily", "browser", r"fehlerhafte Ressourcen"),
    ("U05", T_UX, "Darstellung", "Externe Links erreichbar", "hourly", "linkcheck", r"Externer Link"),
    ("U07", T_UX, "Darstellung", "Seiten laden im Browser", "daily", "browser", r"Seite lädt nicht im Browser"),
]

SUITE_TXT = {"hourly": "stündlich", "daily": "täglich", "alle 3 h": "alle 3 Stunden", "ab Januar": "ab Januar"}

# Welches Modul liefert welche Prüfung (für den Lesemodus: Häufigkeit bzw. abgeschaltet)
STEP_MODUL = {"01": "smoke", "13": "smoke", "12": "linkcheck", "26": "crawl", "14": "browser"}
STEP_MODUL.update({n: "journey" for n in ("02", "03", "04", "05", "06", "07", "08", "09", "10", "11", "24", "33", "34", "35")})
STEP_MODUL.update({n: "navigation" for n in ("18", "19", "20", "21")})
STEP_MODUL.update({n: "kaufprozess" for n in ("27", "28", "29", "30", "31", "32", "36", "37", "38", "39")})
CHECK_MODUL = {"S06": "seo", "S07": "seo", "S08": "seo", "S09": "seo", "S10": "seo", "S11": "seo",
               "G01": "pagespeed", "G02": "pagespeed", "G03": "pagespeed", "G08": "pagespeed", "G09": "pagespeed"}
# Schritte, die im Lesemodus bewusst nicht laufen, weil sie im Shop etwas anlegen (Warenkorb, Gutschein)
LESEN_NICHT = {"J10", "J11", "J24", "J33", "J34", "J35", "R02"}


def _modul(cid: str) -> str:
    if cid.startswith("J"):
        nr = cid[1:3]
        return "browser" if cid[3:] in ("d", "m") else STEP_MODUL.get(nr, "")
    if cid in CHECK_MODUL:
        return CHECK_MODUL[cid]
    for rid, *_r, modul, _rx in BEFUND_REGELN:
        if rid == cid:
            return modul
    return "browser"   # übrige ausdrückliche Prüfungen (G04–G06, U03–U06, R05–R06) kommen aus dem Testbrowser


def abgeschaltet(lm: dict | None) -> dict:
    """Im Lesemodus abgeschaltete Prüfungen: id -> Grund."""
    if not lm or not lm.get("aktiv"):
        return {}
    laeuft = set(lm.get("stuendlich") or []) | set(lm.get("taeglich") or []) | {"metrics"}
    aus = {}
    for cid in _roh():
        if cid == "R02":
            aus[cid] = "im Lesemodus aus: Abrufe von Systempfaden (/admin/, /Setup/, /log/, /.env) sehen im Server-Log wie ein Angriff aus"
        elif cid in LESEN_NICHT:
            aus[cid] = "im Lesemodus aus: würde einen Test-Warenkorb im Shop anlegen"
        elif _modul(cid) not in laeuft:
            aus[cid] = ("im Lesemodus aus: Klicktest im Browser würde den Bot-Schutz auslösen" if _modul(cid) == "browser"
                        else "im Lesemodus aus")
    return aus


def _erg(ok):
    return "OK" if ok is True else "FEHLER" if ok is False else "HINWEIS" if ok == "hinweis" else "nicht geprüft"


def alle(lm: dict | None = None) -> dict:
    """Vollständiger Katalog: id -> [Thema, Bereich, Prüfung, Häufigkeit]. Im Lesemodus mit tatsächlicher Häufigkeit."""
    out = _roh()
    if lm and lm.get("aktiv"):
        std, tag = set(lm.get("stuendlich") or []) | {"metrics"}, set(lm.get("taeglich") or [])
        aus = abgeschaltet(lm)
        for cid, meta in out.items():
            m = _modul(cid)
            meta[3] = "aus (Lesemodus)" if cid in aus else "stündlich" if m in std else "täglich nachts" if m in tag else meta[3]
    return out


def _roh() -> dict:
    out = {}
    for nr, (name, etappe, suite, geraet, thema) in STEPS.items():
        if geraet in (False, "beides"):
            out["J" + nr] = [thema, etappe, name, SUITE_TXT[suite]]
        if geraet in (True, "beides"):
            out["J" + nr + "d"] = [thema, etappe, name + " · im Browser, Desktop", "täglich"]
            out["J" + nr + "m"] = [thema, etappe, name + " · im Browser, iPhone", "täglich"]
    for cid, (thema, bereich, name, suite) in CHECKS.items():
        out[cid] = [thema, bereich, name, SUITE_TXT[suite]]
    for cid, thema, bereich, name, suite, _, _ in BEFUND_REGELN:
        out[cid] = [thema, bereich, name, SUITE_TXT[suite]]
    return out


def build(res, module: set[str]) -> list[dict]:
    """Zeilen dieses Laufs: [{id, ergebnis, detail}] – nur Prüfungen, die in diesem Lauf wirklich liefen."""
    rows = {}
    for nr, _name, ok, detail in res.steps:
        rows["J" + str(nr)] = (_erg(ok), detail)
    for cid, (ok, detail) in res.checks.items():
        rows[cid] = (_erg(ok), detail)
    for cid, _t, _b, _n, _s, modul, rx in BEFUND_REGELN:
        if modul not in module or cid in rows:
            continue   # Modul lief nicht, oder das Modul hat die Prüfung ausdrücklich gesetzt (z. B. None = nicht anwendbar)
        if modul == "categories" and "kategorien_gesamt" not in res.stats:
            continue  # Kategorien-Zählung läuft nur alle paar Stunden
        treffer = [f for f in res.findings if re.search(rx, f"{f.check}: {f.title}")]
        if not treffer:
            rows[cid] = ("OK", "")
        else:
            nur_niedrig = all(f.severity in ("NIEDRIG", "INFO") for f in treffer)
            rows[cid] = ("HINWEIS" if nur_niedrig else "FEHLER",
                         treffer[0].title + (f" (+{len(treffer) - 1} weitere)" if len(treffer) > 1 else ""))
    return [{"id": k, "ergebnis": v[0], "detail": v[1]} for k, v in rows.items()]
