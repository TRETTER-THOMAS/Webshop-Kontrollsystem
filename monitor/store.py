"""Ergebnisse dauerhaft ablegen: Google Sheet (für das Dashboard) oder lokal als CSV.

Tabs/Dateien:
  Status      – aktueller Wert je Kennzahl mit Basis, Abweichung und Bewertung (eine Zeile je Kennzahl)
  Tageswerte  – Median je Tag und Kennzahl (Verlauf, 120 Tage)
  Verlauf     – Rohwerte jedes Laufs (8 Tage, Grundlage für die Tageswerte)
  Läufe       – ein Eintrag je Lauf mit Anzahl Befunde (30 Tage)
  Befunde     – aktuell offene Befunde je Suite, mit "seit"-Datum

Google Sheet: Secret GOOGLE_SERVICE_ACCOUNT_JSON (Schlüssel eines Service-Accounts) und
config.yaml -> sheet.spreadsheet_id. Das Sheet muss für die E-Mail des Service-Accounts freigegeben sein.
"""
from __future__ import annotations

import base64
import csv
import json
import os
import statistics
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests

TABS = {
    "Status": ["Kennzahl", "Bezeichnung", "Thema", "Wert", "Einheit", "Basis", "Abweichung %", "Bewertung", "Suite", "Stand",
               "Vorher", "Vorher Stand"],
    "Tageswerte": ["Datum", "Kennzahl", "Wert", "Läufe"],
    "Verlauf": ["Zeitpunkt", "Suite", "Kennzahl", "Wert"],
    "Läufe": ["Zeitpunkt", "Suite", "Ergebnis", "Kritisch", "Hoch", "Mittel", "Niedrig", "Dauer s", "Report"],
    "Befunde": ["Suite", "Stufe", "Thema", "Prüfung", "Befund", "URL", "Detail", "To-do", "Seit", "Fingerprint", "Modul"],
    "Journey": ["Nr", "Schritt", "Ergebnis", "Detail", "Suite", "Stand", "Vorher", "Vorher Stand"],
    "Behoben": ["Suite", "Stufe", "Thema", "Befund", "URL", "Seit", "Behoben am", "Fingerprint"],
    "Erreichbarkeit": ["Gruppe", "Name", "URL", "HTTP", "OK", "Detail", "Stand"],
    "Referenz": ["Schlüssel", "Wert", "Hash", "Stand"],
    "Screenshots": ["Fingerprint", "Bild", "Seite", "Stand"],
    "Prüfungen": ["ID", "Thema", "Bereich", "Prüfung", "Ergebnis", "Detail", "Häufigkeit", "Stand", "Vorher", "Vorher Stand"],
    "Problemseiten": ["Fingerprint", "Befund", "Seite", "URL", "Detail", "Stand"],
}
MAX_SEITEN_JE_BEFUND = 3000
KEEP_DAYS = {"Tageswerte": 120, "Verlauf": 8, "Läufe": 30, "Behoben": 14}


# --------------------------------------------------------------------- Speicher
class LocalStore:
    """CSV-Dateien in einem Ordner (Standard: state/). Für lokale Läufe und als Rückfall."""

    def __init__(self, folder="state"):
        self.dir = Path(folder)
        self.dir.mkdir(parents=True, exist_ok=True)

    def read(self, tab):
        p = self.dir / f"{tab}.csv"
        if not p.exists():
            return []
        with p.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.reader(fh))
        return rows[1:] if rows else []

    def write_all(self, tables: dict):
        for tab, rows in tables.items():
            with (self.dir / f"{tab}.csv").open("w", encoding="utf-8", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(TABS[tab])
                w.writerows(rows)

    def describe(self):
        return f"lokal ({self.dir})"


class SheetStore:
    """Google Sheet über die Sheets-API mit einem Service-Account (ohne zusätzliche Bibliothek)."""

    API = "https://sheets.googleapis.com/v4/spreadsheets/"

    def __init__(self, spreadsheet_id, sa_info: dict, session=None):
        self.id = spreadsheet_id
        self.sa = sa_info
        self.s = session or requests.Session()
        self._token = None

    # --- Auth (JWT, RS256) ---
    def _auth(self):
        if self._token and self._token[1] > time.time() + 60:
            return self._token[0]
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        def b64(d):
            return base64.urlsafe_b64encode(d).rstrip(b"=")
        now = int(time.time())
        head = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
        claim = b64(json.dumps({"iss": self.sa["client_email"], "scope": "https://www.googleapis.com/auth/spreadsheets",
                                "aud": self.sa.get("token_uri", "https://oauth2.googleapis.com/token"),
                                "iat": now, "exp": now + 3600}).encode())
        key = serialization.load_pem_private_key(self.sa["private_key"].encode(), password=None)
        sig = b64(key.sign(head + b"." + claim, padding.PKCS1v15(), hashes.SHA256()))
        r = self.s.post(self.sa.get("token_uri", "https://oauth2.googleapis.com/token"), timeout=30, data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": (head + b"." + claim + b"." + sig).decode()})
        r.raise_for_status()
        j = r.json()
        self._token = (j["access_token"], now + int(j.get("expires_in", 3600)))
        return self._token[0]

    def _call(self, method, path, **kw):
        r = self.s.request(method, self.API + self.id + path, timeout=60,
                           headers={"Authorization": f"Bearer {self._auth()}"}, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"Sheets-API {r.status_code}: {r.text[:300]}")
        return r.json()

    def ensure_tabs(self):
        meta = self._call("GET", "?fields=sheets.properties.title")
        have = {s["properties"]["title"] for s in meta.get("sheets", [])}
        missing = [t for t in TABS if t not in have]
        if missing:
            self._call("POST", ":batchUpdate", json={"requests": [{"addSheet": {"properties": {"title": t}}} for t in missing]})

    def read(self, tab):
        j = self._call("GET", f"/values/{quote(tab)}!A2:Z?valueRenderOption=UNFORMATTED_VALUE")
        return [[("" if c is None else c) for c in row] for row in j.get("values", [])]

    def write_all(self, tables: dict):
        self._call("POST", "/values:batchClear", json={"ranges": [f"'{t}'!A1:Z" for t in tables]})
        self._call("POST", "/values:batchUpdate", json={
            "valueInputOption": "RAW",
            "data": [{"range": f"'{t}'!A1", "values": [TABS[t]] + [[_cell(c) for c in r] for r in rows]}
                     for t, rows in tables.items()]})

    def describe(self):
        return f"Google Sheet {self.id}"


def _cell(v):
    return "" if v is None else v


def open_store(cfg):
    sh = cfg.get("sheet") or {}
    # Je Shop ein eigenes Sheet: Secret-Name steht in sheet.secret_name (z. B. MONITOR_SHEET_ID_TRETTER)
    sid = (os.environ.get(sh.get("secret_name") or "MONITOR_SHEET_ID") or os.environ.get("MONITOR_SHEET_ID")
           or sh.get("spreadsheet_id"))
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")
    if sid and raw:
        st = SheetStore(sid, json.loads(raw))
        st.ensure_tabs()
        return st
    if sid and not raw:
        print("ℹ️  sheet.spreadsheet_id gesetzt, aber kein Secret GOOGLE_SERVICE_ACCOUNT_JSON – speichere lokal.")
    return LocalStore((cfg.get("sheet") or {}).get("local_folder", "state"))


# --------------------------------------------------------------------- Logik
def daily_rows(store):
    return [(str(r[0]), str(r[1]), r[2]) for r in store.read("Tageswerte") if len(r) >= 3]


def publish(store, suite, values, status, res, started, report_url="", now=None):
    """Schreibt alle Tabs für diesen Lauf. Gibt nichts zurück; Fehler werden nach oben gereicht."""
    now = now or datetime.now(timezone.utc)
    # Demo-Daten (Suite "demo", nur zur Ansicht des Dashboards) beim ersten echten Lauf komplett entfernen
    if any(len(r) >= 9 and str(r[8]) == "demo" for r in store.read("Status")):
        print("🧹 Demo-Daten im Ergebnis-Speicher gefunden – werden entfernt.")
        store.write_all({t: [] for t in TABS})
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    today = now.date().isoformat()

    def recent(rows, days, col=0):
        lim = (now - timedelta(days=days)).strftime("%Y-%m-%d")
        return [r for r in rows if r and str(r[col])[:10] >= lim]

    # Verlauf (Rohwerte)
    verlauf = recent(store.read("Verlauf"), KEEP_DAYS["Verlauf"])
    verlauf += [[stamp, suite, k, v] for k, v in values.items()]

    # Tageswerte: Median aller heutigen Läufe je Kennzahl
    today_vals = {}
    for r in verlauf:
        if len(r) >= 4 and str(r[0])[:10] == today:
            try:
                today_vals.setdefault(str(r[2]), []).append(float(str(r[3]).replace(",", ".")))
            except ValueError:
                pass
    tw = [r for r in recent(store.read("Tageswerte"), KEEP_DAYS["Tageswerte"])
          if not (str(r[0]) == today and str(r[1]) in today_vals)]
    tw += [[today, k, _num(statistics.median(v)), len(v)] for k, v in sorted(today_vals.items())]
    tw.sort(key=lambda r: (str(r[0]), str(r[1])))

    # Status: Zeilen dieser Kennzahlen ersetzen
    # „Vorher“ = Wert der vorherigen Messung derselben Kennzahl (für das Delta im Dashboard)
    keys = {s["key"] for s in status}
    alt = store.read("Status")
    prev = {str(r[0]): r for r in alt if r}
    st = [r for r in alt if r and str(r[0]) not in keys]
    for s in status:
        p = prev.get(s["key"])
        vw, vs = (p[3], p[9]) if p and len(p) >= 10 else ("", "")
        st.append([s["key"], s["label"], s["theme"], s["wert"], s["unit"], _num(s["basis"]), s["abw"], s["bewertung"], suite, stamp,
                   vw, vs])
    from .metrics import METRICS
    pos = {k: i for i, k in enumerate(METRICS)}
    st.sort(key=lambda r: (pos.get(str(r[0]), 999), str(r[1])))

    # Journey: Schritte dieses Laufs ersetzen
    steps = {s[0]: s for s in res.steps}
    from . import katalog
    lm = res.stats.get("lesemodus") or {}
    kat = katalog.alle(lm)
    aus = katalog.abgeschaltet(lm)
    jalt = [r for r in store.read("Journey") if r and ("J" + str(r[0]).zfill(2)) in kat]   # veraltete Schritt-Nummern fallen raus
    # im Lesemodus abgeschaltete Schritte nicht mit altem Ergebnis stehen lassen
    jalt = [r[:2] + ["nicht prüfbar", aus["J" + str(r[0]).zfill(2)]] + r[4:] if ("J" + str(r[0]).zfill(2)) in aus else r for r in jalt]
    jprev = {str(r[0]).zfill(2): r for r in jalt if r}
    jr = [r for r in jalt if r and str(r[0]).zfill(2) not in steps]
    for nr, name, ok, detail in res.steps:
        p = jprev.get(str(nr).zfill(2))
        vw, vs = (p[2], p[5]) if p and len(p) >= 6 else ("", "")
        jr.append([nr, name, "OK" if ok is True else "FEHLER" if ok is False else "HINWEIS" if ok == "hinweis" else "nicht prüfbar", detail, suite, stamp,
                   vw, vs])
    jr.sort(key=lambda r: str(r[0]).zfill(2))

    # Läufe
    cnt = {s: sum(f.severity == s for f in res.findings) for s in ("KRITISCH", "HOCH", "MITTEL", "NIEDRIG")}
    worst = next((s for s in cnt if cnt[s]), None)
    ergebnis = "OK" if not worst else f"{sum(cnt.values())} Befunde, schlimmster: {worst}"
    laeufe = recent(store.read("Läufe"), KEEP_DAYS["Läufe"])
    laeufe.append([stamp, suite, ergebnis, cnt["KRITISCH"], cnt["HOCH"], cnt["MITTEL"], cnt["NIEDRIG"],
                   round(time.time() - started), report_url])

    # Befunde: Befunde der Module ersetzen, die in diesem Lauf gelaufen sind; "seit" beibehalten.
    # Module, die nicht gelaufen sind (anderer Lauf, Lesemodus), behalten ihre Befunde.
    old = store.read("Befunde")
    gelaufen = set(res.stats.get("gelaufen") or [])
    seit = {str(r[9]): str(r[8]) for r in old if len(r) >= 10}

    def ersetzt(r):
        modul = str(r[10]) if len(r) >= 11 else ""
        if modul:
            return modul in gelaufen
        return str(r[0]) == suite      # alte Zeilen ohne Modul: wie früher nach Lauf-Art

    now_fps = {f.fingerprint for f in res.findings if f.severity != "INFO"}
    behoben = recent(store.read("Behoben"), KEEP_DAYS["Behoben"], col=6)
    for r in old:
        # nur Befunde, deren Modul wirklich erneut geprüft hat, gelten als behoben (alte Zeilen ohne Modul: nie)
        if len(r) >= 11 and str(r[10]) in gelaufen and str(r[9]) not in now_fps:
            behoben.append([r[0], r[1], r[2], r[4], r[5], r[8], stamp, r[9]])
    bef = [r for r in old if r and not ersetzt(r)]
    behalten_fps = {str(r[9]) for r in bef if len(r) >= 10}
    for f in res.sorted_findings():
        if f.severity == "INFO":
            continue
        bef.append([suite, f.severity, f.theme, f.check, f.title, f.url, f.detail[:2000], f.todo[:300],
                    seit.get(f.fingerprint, stamp), f.fingerprint, f.modul])
    rank = {"KRITISCH": 0, "HOCH": 1, "MITTEL": 2, "NIEDRIG": 3}
    # Problemseiten: alle betroffenen Seiten je Sammelbefund (für „alle Seiten anzeigen“ im Dashboard)
    ps = [r for r in store.read("Problemseiten") if r and str(r[0]) in behalten_fps]
    for f in res.findings:
        if f.severity == "INFO" or not f.seiten:
            continue
        for s in f.seiten[:MAX_SEITEN_JE_BEFUND]:
            ps.append([f.fingerprint, f.title[:200], s["name"], s["url"], s["detail"], stamp])
    bef.sort(key=lambda r: (rank.get(str(r[1]), 9), str(r[2]), str(r[4])))

    # Erreichbarkeit: Zeilen der in diesem Lauf geprüften Gruppen ersetzen
    er_neu = res.stats.get("erreichbarkeit") or []
    gruppen = {e["gruppe"] for e in er_neu}
    if "Kategorien" in gruppen:
        gruppen.add("Produktseiten")   # PDP-Fehler stammen aus demselben Lauf, auch wenn heute keine da sind
    er = [r for r in store.read("Erreichbarkeit") if r and str(r[0]) not in gruppen]
    er += [[e["gruppe"], e["name"], e["url"], e["http"], "ja" if e["ok"] else "nein", e["detail"], stamp] for e in er_neu]
    ordnung = {"Startseiten": 0, "Kategorien": 1, "Produktseiten": 2, "Service & Recht": 3}
    er.sort(key=lambda r: (ordnung.get(str(r[0]), 9), str(r[4]) != "nein", str(r[1])))

    # Prüfkatalog: Zeilen dieses Laufs ersetzen, alles andere behalten, fehlende als „nicht geprüft“ vorbelegen
    palt = {str(r[0]): r for r in store.read("Prüfungen") if r and str(r[0]) in kat}
    for row in res.stats.get("pruefungen") or []:
        cid = row["id"]
        if cid not in kat:
            continue
        p = palt.get(cid)
        vw, vs = (p[4], p[7]) if p and len(p) >= 8 and str(p[4]) != "nicht geprüft" else ("", "")
        palt[cid] = [cid, *kat[cid][:3], row["ergebnis"], row["detail"], kat[cid][3], stamp, vw, vs]
    for cid, grund in aus.items():
        if cid in kat:
            palt[cid] = [cid, *kat[cid][:3], "nicht geprüft", grund, kat[cid][3], "", "", ""]
    for cid, meta in kat.items():
        if cid not in palt:
            palt[cid] = [cid, *meta[:3], "nicht geprüft", "läuft " + meta[3] + ", noch kein Ergebnis", meta[3], "", "", ""]
        else:   # Namen/Thema aus dem Katalog aktuell halten
            palt[cid][1:4] = meta[:3]
            palt[cid][6] = meta[3]
    thema_pos = {t: i for i, t in enumerate(katalog.THEMEN)}
    pr = sorted(palt.values(), key=lambda r: (thema_pos.get(str(r[1]), 9), str(r[2]), str(r[0])))

    tabs_extra = {"Prüfungen": pr, "Problemseiten": ps}
    if res.stats.get("referenz_rows"):
        tabs_extra["Referenz"] = [r + [stamp] for r in res.stats["referenz_rows"]]
    store.write_all({**tabs_extra, "Erreichbarkeit": er, "Status": st, "Tageswerte": tw, "Verlauf": verlauf, "Läufe": laeufe, "Befunde": bef, "Journey": jr,
                     "Behoben": behoben})


def _num(v):
    if v is None:
        return ""
    return int(v) if float(v).is_integer() else round(float(v), 3)
