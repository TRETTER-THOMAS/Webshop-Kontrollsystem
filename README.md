# Shop-Monitor TRETTER & THOMAS

Automatisches Kontrollsystem für die OXID-Onlineshops **tretter.com** und **thomas-schuhe.de**.
Läuft in GitHub Actions, schreibt je Shop in ein eigenes Google Sheet, das ein Dashboard liest.
Abgeleitet vom Shop-Monitor für super.natural (Shopware 6), auf OXID umgebaut.

## Was wird geprüft?
| Rhythmus | Prüfung |
|---|---|
| stündlich | Erreichbarkeit (Kernseiten, Rechtsseiten, SSL, Antwortzeit, Fehlerquote), User Journey ohne Bestellung (Navigation → Kategorie → Suche → Testartikel mit Preis, Bildern, Größen → Warenkorb → Kasse → Warenkorb leeren), SEO-Wächter (noindex, Canonical, robots.txt, Sitemaps), Preise & Inhalte, abgelaufene Aktionen |
| täglich | Kategorien und Produktseiten, Sitemap-Crawl (rotierende Stichprobe), Link-Check, Filter/Sortierung/Suche, Browser-Klicktest Desktop + iPhone (Usercentrics-Banner, Größe wählen, In den Warenkorb), PageSpeed/Core Web Vitals, Technik & Recht von außen |
| jeder Lauf | Einbruch-Erkennung gegen den Median der letzten 7 Tage |

**Ohne Nebenwirkungen:** keine Bestellungen, kein Login, kein Kundenkonto. Der Test-Warenkorb (Gast-Session) wird am Ende geleert. Tracking wird im Browser-Test blockiert, das Cookie-Banner abgelehnt.
**Lesemodus** (`lesemodus.aktiv: true`): kein Warenkorb, kein Browser, gedrosselte Abrufe. Abschalten, sobald die Agentur den User-Agent freigegeben hat.

## Aufbau
```
configs/tretter.yaml, configs/thomas.yaml   alles Einstellbare je Shop
run.py                                      python run.py --config configs/tretter.yaml --suite hourly|daily|<modul>
monitor/                                    ein Modul je Prüfbereich (journey, kaufprozess, browser, seo, …)
docs/OXID-NOTIZEN.md                        URLs, Selektoren, Warenkorb-Ablauf der beiden Shops
tests/fixtures/                             gespeicherte Beispielseiten (Startseite, Kategorie, Produkt, Warenkorb)
.github/workflows/                          stündlich, täglich, keepalive; beide Shops nacheinander (Matrix)
```

## Einrichtung
Kurzfassung: **öffentliches** Repo in der TRETTER-Organisation (unbegrenzte kostenlose Actions-Minuten),
Secrets `MONITOR_SHEET_ID_TRETTER`, `MONITOR_SHEET_ID_THOMAS`, `GOOGLE_SERVICE_ACCOUNT_JSON`, `PSI_API_KEY`,
SMTP-Secrets (Alarm per Mail), optional Healthcheck-Secrets, dann *Actions → Run workflow*.

**Öffentlich sichtbar** sind Code, Configs und Lauf-Logs (nur Zahlen). Befunde stehen nur im Sheet, im Dashboard und in Mails
(`alerts.repo_oeffentlich: true`), Secrets sind nie sichtbar. Keine Report-Artefakte, keine GitHub-Issues.

## Lokal testen
```
pip install -r requirements.txt
python run.py --config configs/tretter.yaml --suite smoke --no-alert
```
Ohne Secret `GOOGLE_SERVICE_ACCOUNT_JSON` speichert der Monitor lokal in `state/<shop>/`.

## Gut zu wissen
- **Theme-Umbau:** Ändert die Agentur das OXID-Theme, zuerst `journey.selectors` in den Configs prüfen.
- **Bot-Schutz:** Antwortet der Shop mit 403/429, stoppt der Lauf und speichert nichts (keine Fehlalarme).
- **Zeitplan:** GitHub startet geplante Läufe teils verspätet. Für Ausfall-Alarm im Minutentakt zusätzlich einen Uptime-Dienst nutzen.
- **Grenzen:** geprüft bis zur Kasse (Login/Gast-Auswahl), nicht Zahlarten und Bestellabschluss.
