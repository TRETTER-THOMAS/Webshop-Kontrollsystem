#!/usr/bin/env python3
"""Shop-Monitor TRETTER & THOMAS – Einstiegspunkt.

Beispiele:
  python run.py --config configs/tretter.yaml --suite hourly   # Erreichbarkeit + Kaufprozess
  python run.py --config configs/thomas.yaml  --suite daily    # Crawl + Browser-Test + Core Web Vitals
  python run.py --config configs/tretter.yaml --suite smoke --no-alert
"""
import argparse
import os
import sys
import time
from datetime import date, timedelta

import yaml

from monitor import alerts, browser, categories, crawl, inhalt, journey, katalog, kaufprozess, linkcheck, metrics, navigation, pagespeed, report, screenshots, seo, smoke, technik
from monitor import store as store_mod
from monitor.core import Result, Shop

SUITES = {
    "smoke": [smoke],
    "journey": [journey],
    "navigation": [navigation],
    "kaufprozess": [kaufprozess],
    "crawl": [crawl],
    "browser": [browser],
    "links": [linkcheck],
    "kategorien": [categories],
    "seo": [seo],
    "inhalt": [inhalt],
    "technik": [technik],
    "hourly": [smoke, journey, kaufprozess, navigation, linkcheck, seo, inhalt],
    "daily": [categories, crawl, browser, technik],
    "pagespeed": [pagespeed],
}
MODULE = {m.__name__.split(".")[-1]: m for ms in SUITES.values() for m in ms}


def _setze(cfg: dict, pfad: str, wert):
    """lesemodus.grenzen: 'crawl.max_urls' -> cfg['crawl']['max_urls'] = wert"""
    teile = pfad.split(".")
    d = cfg
    for t in teile[:-1]:
        d = d.setdefault(t, {})
    d[teile[-1]] = wert


def leere_kategorien_gewichten(cfg, total, hist):
    """Leere Kategorie = HOCH nur, wenn sie in den letzten 30 Tagen Artikel hatte („plötzlich leer“).
    Dauerhaft leere (technische, saisonale) Kategorien → NIEDRIG mit Hinweis. kategorien.leer_ok: bewusst leer → kein Befund."""
    cc = cfg.get("kategorien") or {}
    base = (cfg.get("shop") or {}).get("base_url", "").rstrip("/")
    ok_ = {base + str(p_) for p_ in (cc.get("leer_ok") or [])}
    grenze = (date.today() - timedelta(days=30)).isoformat()
    hatte = {}
    for d, k, v in hist:
        if str(k).startswith("kat:") and str(d) >= grenze:
            try:
                hatte[str(k)[4:]] = max(hatte.get(str(k)[4:], 0), float(str(v).replace(",", ".")))
            except ValueError:
                pass
    tage = len({str(d) for d, k, _ in hist if str(d) >= grenze})
    bleibt = []
    for f in total.findings:
        if f.check == "Kategorie" and f.title.endswith("zeigt keine Produkte"):
            if f.url in ok_:
                continue
            pfad = f.url[len(base):] if f.url.startswith(base) else f.url
            vorher = hatte.get(pfad, 0)
            if vorher > 0:
                f.detail = f"Plötzlich leer: in den letzten 30 Tagen bis zu {int(vorher)} Artikel."
            else:
                f.severity = "NIEDRIG"
                f.detail = (f"Dauerhaft leer (seit Beginn der Aufzeichnung, {tage} Tag(e), nie Artikel)." if tage < 30
                            else "Dauerhaft leer (in den letzten 30 Tagen nie Artikel).")
                f.todo = ("Kategorie deaktivieren, aus Menü/Sitemap nehmen oder befüllen. Bewusst leer (Technik, Saison)? "
                          "In der Config unter kategorien.leer_ok eintragen.")
        bleibt.append(f)
    total.findings[:] = bleibt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", choices=SUITES, default="hourly")
    ap.add_argument("--config", default="configs/tretter.yaml")
    ap.add_argument("--base-url", help="überschreibt shop.base_url (z. B. für Staging)")
    ap.add_argument("--out", default="reports")
    ap.add_argument("--no-alert", action="store_true")
    ap.add_argument("--fail-on", choices=["KRITISCH", "HOCH", "MITTEL"], help="Exit-Code 1 ab dieser Stufe")
    a = ap.parse_args()

    with open(a.config, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    start = cfg.get("start_date")
    if start and os.environ.get("GITHUB_EVENT_NAME") == "schedule" and date.today() < date.fromisoformat(str(start)):
        print(f"⏸️  Monitor startet erst am {start} – geplanter Lauf übersprungen.")
        return
    if a.base_url:
        cfg["shop"]["base_url"] = a.base_url
    lm = cfg.get("lesemodus") or {}
    if lm.get("aktiv"):
        for pfad, wert in (lm.get("grenzen") or {}).items():
            _setze(cfg, pfad, wert)
    shop = Shop(cfg)
    started = time.time()
    print(f"🏪 {(cfg.get('marke') or {}).get('name', shop.base)} · {shop.base} · Suite {a.suite}")

    total = Result(a.suite)
    # Totalausfall? Dann eine einzige klare Meldung statt Dutzender Folgefehler
    r, secs, err = shop.get(shop.session(), shop.locale + "/")
    if err or r.status_code >= 500:
        total.add("KRITISCH", "Erreichbarkeit", f"SHOP KOMPLETT NICHT ERREICHBAR ({err or f'HTTP {r.status_code}'})",
                  shop.url(shop.locale + "/"), "Alle weiteren Prüfungen wurden übersprungen.",
                  "Sofort Hosting/Agentur anrufen. Status selbst im Browser und mobil (ohne WLAN) prüfen.")
        modules = []
        total.step("01", "Startseite lädt", False, err or f"HTTP {r.status_code}")
    else:
        modules = SUITES[a.suite]
        if shop.lesemodus and a.suite in ("hourly", "daily"):
            namen = lm.get("stuendlich" if a.suite == "hourly" else "taeglich") or []
            modules = [MODULE[n] for n in namen if n in MODULE]
            print(f"📖 Lesemodus: {', '.join(namen)} · mind. {shop.abstand:g} s zwischen zwei Abrufen")
    # Fehlersuche: nur einzelne Module laufen lassen, nichts speichern, Schritte ins Log (nur bei manuellem Start)
    debug = cfg.get("debug_nur") if os.environ.get("GITHUB_EVENT_NAME") != "schedule" else None
    if debug and modules:
        modules = [m for m in modules if m.__name__.split(".")[-1] in debug]
    gelaufen = {"metrics"}
    for mod in modules:
        name = mod.__name__.split(".")[-1]
        try:
            teil = mod.run(shop)
            for f in teil.findings:
                f.modul = f.modul or name
            total.merge(teil)
            if not teil.stats.get("uebersprungen"):   # übersprungen = nicht geprüft: alte Befunde bleiben offen
                gelaufen.add(name)
        except Exception as e:  # noqa: BLE001 – ein kaputter Check darf den Rest nicht stoppen
            total.add("HOCH", "Monitor", f"Prüfmodul '{name}' ist abgestürzt", "", f"{type(e).__name__}: {e}"[:300],
                      "Monitor-Code prüfen (evtl. hat sich das Shop-Theme geändert).")

    # --- Kennzahlen + Einbruch-Erkennung -----------------------------
    store, hist = None, []
    try:
        store = store_mod.open_store(cfg)
        hist = store_mod.daily_rows(store)
    except Exception as e:  # noqa: BLE001
        total.add("MITTEL", "Monitor", "Ergebnis-Speicher (Google Sheet) nicht erreichbar", "",
                  f"{type(e).__name__}: {e}"[:300],
                  "Secret GOOGLE_SERVICE_ACCOUNT_JSON und Freigabe des Sheets für den Service-Account prüfen.")
    # Fehlerquote des Laufs (5xx/Timeouts) – Frühwarnung für Teilausfälle, 403/429 getrennt
    z = shop.zaehler
    if z["requests"] >= 20:
        quote = round(100 * z["fehler"] / z["requests"], 1)
        total.stats["fehlerquote"] = quote
        total.stats["blockiert_quote"] = round(100 * z["blockiert"] / z["requests"], 1)
        if quote > cfg.get("thresholds", {}).get("fehlerquote_kritisch", 5):
            total.add("KRITISCH", "Erreichbarkeit", f"{quote} % der Abrufe mit Serverfehler/Timeout", shop.base,
                      f"{z['fehler']} von {z['requests']} Abrufen in diesem Lauf",
                      "Teilausfall des Shops: Hosting/Agentur informieren.")
        if total.stats["blockiert_quote"] > 10:
            total.add("MITTEL", "Monitor", f"{total.stats['blockiert_quote']} % der Abrufe vom Bot-Schutz blockiert", shop.base,
                      f"{z['blockiert']} von {z['requests']}", "Ergebnisse unvollständig. User-Agent beim Hosting freigeben lassen.")

    # robots.txt / Sitemap-Index mit der gespeicherten Referenz vergleichen
    if total.stats.get("referenz"):
        try:
            old_ref = store.read("Referenz") if store is not None else []
            total.stats["referenz_rows"] = seo.compare(total, old_ref, shop.base)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Referenzvergleich fehlgeschlagen: {e}")
    values = metrics.collect(shop, total, sitemap=bool(modules))
    status, alarms = metrics.evaluate(cfg, values, hist, date.today())
    for alarm in alarms:
        total.add(*alarm)
        # Kennzahl-Befunde darf nur ein Lauf schließen, der diese Kennzahl auch gemessen hat
        # (sonst „behebt“ der stündliche Lauf die toten Links aus dem Nachtlauf)
        k_ = (alarm[4].split("Kennzahl: ")[-1].rstrip(".") if "Kennzahl: " in alarm[4] else "")
        if k_:
            total.findings[-1].modul = "metrics:" + k_
    gelaufen |= {"metrics:" + k_ for k_ in values}
    leere_kategorien_gewichten(cfg, total, hist)
    for f in total.findings:
        f.modul = f.modul or ("smoke" if not modules else "metrics")
    if shop.gesperrt:
        # Bot-Schutz hat geantwortet: Lauf abgebrochen, nichts speichern (sonst stünden lauter falsche Fehler im Dashboard)
        print(f"🛑 Bot-Schutz hat geantwortet ({shop.gesperrt}) nach {shop.zaehler['requests']} Abrufen. "
              "Lauf gestoppt, Ergebnisse verworfen, Dashboard bleibt beim letzten Stand.")
        return
    total.stats["pruefungen"] = katalog.build(total, gelaufen)
    total.stats["gelaufen"] = sorted(gelaufen)
    total.stats["lesemodus"] = lm if shop.lesemodus else {}
    print(f"Abrufe beim Shop: {shop.zaehler['requests']}")
    if debug:
        for st_ in sorted(total.steps):
            print("SCHRITT", st_[0], "OK" if st_[2] is True else "FEHLER" if st_[2] is False else st_[2], "|", st_[3])
        for cid_, (ok_, det_) in sorted(total.checks.items()):
            print("CHECK", cid_, ok_, "|", det_)
        print("DEBUG-Lauf: nichts gespeichert.")
        return

    rep = report.write_all(total, shop.base, a.out)
    oeffentlich = cfg.get("alerts", {}).get("repo_oeffentlich", False)
    if oeffentlich:
        # Öffentliches Repo: Logs sind für alle lesbar → nur Zahlen, keine Befunde/URLs
        cnt = {s_: sum(f.severity == s_ for f in total.findings) for s_ in ("KRITISCH", "HOCH", "MITTEL", "NIEDRIG")}
        print(f"Ergebnis: {cnt} – Details im Dashboard bzw. Google Sheet.")
    else:
        print(rep["markdown"])

    if not a.no_alert:
        if not oeffentlich:
            try:
                alerts.github_issue(total, cfg, rep["markdown"])
            except Exception as e:  # noqa: BLE001
                print(f"⚠️  GitHub-Alarm fehlgeschlagen: {e}")
        bekannt = None
        if store is not None:
            try:
                bekannt = {str(r[9]) for r in store.read("Befunde") if len(r) >= 10}
            except Exception:  # noqa: BLE001
                bekannt = None
        try:
            alerts.email(total, cfg, rep, always=a.suite == "daily", bekannt=bekannt)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Mailversand fehlgeschlagen: {e}")

    if store is not None:
        run_url = ""
        if os.environ.get("GITHUB_RUN_ID"):
            run_url = (f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/"
                       f"{os.environ.get('GITHUB_REPOSITORY')}/actions/runs/{os.environ['GITHUB_RUN_ID']}")
        try:
            store_mod.publish(store, a.suite, values, status, total, started, run_url)
            print(f"💾 Ergebnisse gespeichert: {store.describe()}")
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Ergebnisse konnten nicht gespeichert werden: {e}")
        # Täglich: Screenshots der Fundstellen kaputter Links (für das Dashboard)
        if a.suite == "daily" and not shop.lesemodus:   # Lesemodus: kein Testbrowser, vorhandene Screenshots bleiben stehen
            try:
                screenshots.capture(shop, store)
            except Exception as e:  # noqa: BLE001
                print(f"⚠️  Screenshots fehlgeschlagen: {e}")

    # Lebenszeichen an healthchecks.io (o. ä.): bleibt es aus, meldet der Dienst den Ausfall per Mail
    kz = str((cfg.get("marke") or {}).get("kuerzel", "")).upper()
    hc = (kz and os.environ.get(f"HEALTHCHECK_URL_{a.suite.upper()}_{kz}")) or os.environ.get(f"HEALTHCHECK_URL_{a.suite.upper()}")
    if hc:
        try:
            import requests
            requests.get(hc, timeout=10)
        except Exception as e:  # noqa: BLE001
            print(f"⚠️  Lebenszeichen nicht gesendet: {e}")

    if a.fail_on and total.worst() and report.SEVERITIES.index(total.worst()) <= report.SEVERITIES.index(a.fail_on):
        sys.exit(1)


if __name__ == "__main__":
    main()
