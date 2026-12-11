"""Technik & Recht von außen (täglich, ohne Systemzugang)

- Soft-404: eine Zufalls-URL je Startseite (OXID: nur „/“) muss 404/410 liefern
- OXID-System-/Debug-Pfade (/Setup/, /log/, /tmp/, EXCEPTION_LOG.txt, config.inc.php, /.env, /.git …)
  dürfen nicht lesbar sein, der Admin-Login (/admin/) sollte nicht offen im Netz stehen (nur außerhalb des Lesemodus)
- Security-Header (HSTS, X-Content-Type-Options) auf der Startseite
- Sprach-/Geo-Weiterleitungen: Startseite mit fremder Browser-Sprache darf nicht umleiten (z. B. nach /en/)
- Domain-Ablauf (RDAP) und Mail-DNS (MX, SPF, DMARC) per DNS-over-HTTPS, Änderungen als Diff
- Rechtsseiten: veralteter Link auf die EU-OS-Plattform, Änderungen am Text als Info
"""
from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

from .core import Result, Shop, soup

# OXID eShop: Pfade, die von außen nicht lesbar sein dürfen (robots.txt sperrt /admin/, /Core/, /tmp/, /Setup/, /log/ nur
# für Suchmaschinen, das schützt nichts). /admin/ wird gesondert bewertet (Login-Seite = Hinweis, kein Datenleck).
DEBUG_PFADE = ["/admin/", "/Setup/", "/log/", "/log/EXCEPTION_LOG.txt", "/log/oxideshop.log", "/EXCEPTION_LOG.txt",
               "/tmp/", "/config.inc.php", "/config.inc.php.dist", "/.env", "/.git/HEAD", "/composer.lock",
               "/phpinfo.php", "/Core/", "/views/"]


def _doh(name: str, typ: str):
    try:
        r = requests.get("https://dns.google/resolve", params={"name": name, "type": typ}, timeout=10)
        return sorted(a.get("data", "").strip('"') for a in r.json().get("Answer", []) or [])
    except Exception:  # noqa: BLE001
        return None


def run(shop: Shop) -> Result:
    res = Result("technik")
    tc = shop.cfg.get("technik") or {}
    from .categories import besucher_session
    sess = besucher_session(shop)
    stores = tc.get("storefronts", [shop.locale or ""])
    ref = {}

    # --- Soft-404 -----------------------------------------------------------
    for sf in stores:
        sf = (sf or "").rstrip("/")
        p = f"{sf}/gibt-es-nicht-{uuid.uuid4().hex[:8]}/"
        r, _, err = shop.get(sess, p, allow_redirects=True)
        if r is not None and r.status_code == 200:
            res.add("HOCH", "SEO", f"Soft-404: nicht existierende Seite liefert 200 ({sf or '/'})", shop.url(p),
                    f"Endet auf {r.url}", "Fehlerseite muss HTTP 404 liefern, sonst indexiert Google leere Seiten.")
        elif r is not None and r.status_code >= 500:
            res.add("HOCH", "Erreichbarkeit", f"404-Seite liefert Serverfehler ({sf or '/'})", shop.url(p), f"HTTP {r.status_code}")

    # --- System-/Debug-Pfade -------------------------------------------------------
    # Im Lesemodus aus: Abrufe wie /Setup/ oder /.env sehen im Server-Log aus wie ein Angriff und lösen die Firewall aus.
    if shop.lesemodus:
        res.check("R02", None, "im Lesemodus nicht geprüft: Abrufe von Systempfaden (/admin/, /Setup/, /log/ …) "
                               "sähen im Server-Log wie ein Angriff aus")
    for p in ([] if shop.lesemodus else tc.get("debug_pfade", DEBUG_PFADE)):
        r, _, err = shop.get(sess, p, allow_redirects=False)
        if r is None or r.status_code != 200 or len(r.content) == 0:
            continue   # 30x/403/404 bzw. leere Antwort (z. B. ausgeführte config.inc.php) = nicht lesbar
        text = r.text[:30000]
        html = "<html" in text[:1500].lower() or "<!doctype html" in text[:300].lower()
        if p.rstrip("/").lower() == "/admin":
            if html and re.search(r'name="(user|usr|lgn_usr|pwd|lgn_pwd)"|type="password"', text, re.I):
                res.add("MITTEL", "Sicherheit", f"Admin-Login öffentlich erreichbar: {p}", shop.url(p),
                        "Anmeldeseite des OXID-Backends ist aus dem Internet erreichbar.",
                        "Agentur: Zugriff auf /admin/ per IP-Freigabe oder vorgeschaltetem Passwortschutz beschränken.")
            continue
        if p.lower().startswith("/setup"):
            if html and re.search(r"setup|installation|lizenz|license|systemvoraussetzungen", text, re.I):
                res.add("KRITISCH", "Sicherheit", f"Setup-Assistent öffentlich erreichbar: {p}", shop.url(p), "",
                        "Sofort Agentur informieren: Setup-Verzeichnis löschen (wer es aufruft, kann den Shop neu einrichten).")
            continue
        if html:
            if re.search(r"<title>\s*Index of", text, re.I):
                res.add("KRITISCH", "Sicherheit", f"Verzeichnisliste öffentlich: {p}", shop.url(p), "",
                        "Sofort Agentur informieren: Verzeichnis sperren (Webserver-Konfiguration, kein Directory Listing).")
            elif re.search(r"symfony profiler|stack ?trace|whoops|fatal error|uncaught exception", text, re.I):
                res.add("KRITISCH", "Sicherheit", f"Debug-Ausgabe öffentlich: {p}", shop.url(p), "",
                        "OXID läuft vermutlich mit Debug-Ausgabe (iDebug/Produktivmodus aus). Sofort Agentur informieren.")
            continue   # normale Shop-Seite (z. B. Fehlerseite)
        res.add("KRITISCH", "Sicherheit", f"Systempfad öffentlich erreichbar: {p}", shop.url(p),
                f"HTTP 200, {len(r.content)} Byte",
                "Sofort Agentur informieren: Pfad sperren, Logs/Konfiguration aus dem Web-Verzeichnis nehmen, Zugangsdaten rotieren.")

    # --- Security-Header -------------------------------------------------------
    r, _, err = shop.get(sess, shop.locale + "/")
    if r is not None and r.ok:
        h = {k.lower(): v for k, v in r.headers.items()}
        fehlt = [n for n in ("strict-transport-security", "x-content-type-options") if n not in h]
        if fehlt:
            res.add("NIEDRIG", "Sicherheit", "Security-Header fehlen: " + ", ".join(fehlt), shop.url(shop.locale + "/"), "",
                    "Agentur bitten, HSTS und X-Content-Type-Options zu setzen.")
        if re.search(r'(src|href)="http://', r.text):
            res.add("NIEDRIG", "Sicherheit", "Gemischte Inhalte (http://) auf der Startseite", shop.url(shop.locale + "/"),
                    "", "Ressourcen auf https umstellen.")

    # --- Sprach-/Geo-Weiterleitungen ----------------------------------------------
    for sf in stores:
        sf = (sf or "").rstrip("/")
        for lang in tc.get("fremdsprachen", ["en-US,en;q=0.9", "fr-FR,fr;q=0.9"]):
            rr, _, _err = shop.get(sess, sf + "/", headers={"Accept-Language": lang})
            if rr is None:
                continue
            ziel = urlparse(rr.url).path
            if ziel.rstrip("/") != sf or urlparse(rr.url).netloc != urlparse(shop.base).netloc:
                res.add("HOCH", "SEO", f"{sf or ''}/ leitet bei Browsersprache {lang.split(',')[0]} um", shop.url(sf + "/"),
                        f"landet auf {rr.url}",
                        "Keine erzwungenen Sprach-/Geo-Weiterleitungen (z. B. nach /en/): Google crawlt aus den USA und würde "
                        "die deutsche Startseite nie sehen. Hinweis-Banner statt Redirect.")
                break

    # --- Domain-Ablauf + Mail-DNS ---------------------------------------------------
    domain = urlparse(shop.base).netloc.replace("www.", "")
    try:
        rd = requests.get(f"https://rdap.org/domain/{domain}", timeout=15).json()
        exp = next((e["eventDate"] for e in rd.get("events", []) if e.get("eventAction") == "expiration"), None)
        if exp:
            tage = (datetime.fromisoformat(exp.replace("Z", "+00:00")) - datetime.now(timezone.utc)).days
            res.stats["domain_tage"] = tage
            if tage < tc.get("domain_kritisch_tage", 30):
                res.add("KRITISCH", "Erreichbarkeit", f"Domain {domain} läuft in {tage} Tagen ab", "", exp,
                        "Verlängerung beim Registrar sofort prüfen.")
            elif tage < tc.get("domain_warn_tage", 60):
                res.add("HOCH", "Erreichbarkeit", f"Domain {domain} läuft in {tage} Tagen ab", "", exp)
    except Exception:  # noqa: BLE001
        pass  # .com: RDAP liefert das Datum; bei .de gibt es keins (DENIC)
    mx = _doh(domain, "MX")
    txt = _doh(domain, "TXT")
    dmarc = _doh("_dmarc." + domain, "TXT")
    if mx is not None:
        spf = [t for t in (txt or []) if t.lower().startswith("v=spf1")]
        if not mx:
            res.add("HOCH", "Technik", f"Kein MX-Eintrag für {domain}", "", "", "Mailempfang prüfen (DNS).")
        if not spf:
            res.add("HOCH", "Technik", f"Kein SPF-Eintrag für {domain}", "", "",
                    "Bestell- und Newsletter-Mails landen sonst im Spam. SPF beim DNS-Anbieter setzen.")
        if not [t for t in (dmarc or []) if t.lower().startswith("v=dmarc1")]:
            res.add("MITTEL", "Technik", f"Kein DMARC-Eintrag für {domain}", "", "",
                    "DMARC setzen (Pflicht für Massenversand an Gmail/Yahoo).")
        ref["dns MX"] = "\n".join(mx)
        ref["dns SPF"] = "\n".join(spf)
        ref["dns DMARC"] = "\n".join(dmarc or [])

    # --- Rechtsseiten -------------------------------------------------------------
    for p in shop.cfg.get("legal_pages", []):
        r, _, err = shop.get(sess, p["path"])
        if r is None or not r.ok:
            continue
        doc = soup(r.text)
        # OXID-CMS-Seite: Text steht in #content (VCMS: .cms-content); Skripte/Formulare (Tokens) nicht mitzählen
        main = doc.select_one(tc.get("rechtstext_selector", "#content .cms-content, #content, main")) or doc
        for x in main.select("script, style, noscript, form, input"):
            x.decompose()
        text = " ".join(main.get_text(" ").split())
        if re.search(r"ec\.europa\.eu/consumers/odr", r.text, re.I):
            res.add("MITTEL", "Recht", f"Veralteter Link zur EU-OS-Plattform auf „{p['name']}“", shop.url(p["path"]), "",
                    "Plattform wurde im Juli 2025 eingestellt. Link/Hinweis entfernen (rechtlich bestätigen lassen).")
        ref["recht " + p["name"]] = hashlib.sha1(text.encode()).hexdigest()[:16] + f" ({len(text)} Zeichen)"
    res.stats["referenz"] = ref
    return res
