"""Gemeinsame Bausteine: Findings, HTTP-Session, Hilfsfunktionen."""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field, asdict
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

SEVERITIES = ["KRITISCH", "HOCH", "MITTEL", "NIEDRIG", "INFO"]
SEV_RANK = {s: i for i, s in enumerate(SEVERITIES)}
SEV_ICON = {"KRITISCH": "🔴", "HOCH": "🟠", "MITTEL": "🟡", "NIEDRIG": "🔵", "INFO": "⚪"}

# Themen für die Gliederung des Reports (Reihenfolge = Standardreihenfolge bei Gleichstand)
THEMES = {
    "Erreichbarkeit & Technik": "⚙️",
    "Kaufprozess & Usability": "🛒",
    "Sortiment & Bestand": "📦",
    "SEO": "🔍",
    "Performance": "⚡",
    "Recht": "⚖️",
    "Monitor-System": "🛠️",
}
CHECK_THEME = {
    "Erreichbarkeit": "Erreichbarkeit & Technik", "Technik": "Erreichbarkeit & Technik",
    "Crawl": "Erreichbarkeit & Technik", "Browser": "Erreichbarkeit & Technik",
    "Suche": "Kaufprozess & Usability", "Kategorie": "Kaufprozess & Usability",
    "Kaufprozess": "Kaufprozess & Usability", "Interne Links": "Kaufprozess & Usability",
    "Links": "Kaufprozess & Usability",
    "Topseller": "Sortiment & Bestand", "Preise": "Sortiment & Bestand", "Kampagnen": "Kaufprozess & Usability", "Sicherheit": "Erreichbarkeit & Technik", "Produktseite": "Erreichbarkeit & Technik", "Bestand": "Sortiment & Bestand",
    "SEO": "SEO",
    "Performance": "Performance", "Core Web Vitals": "Performance",
    "Recht": "Recht",
    "Monitor": "Monitor-System",
    "Kennzahlen": "Erreichbarkeit & Technik",
}


def ist_soft404(location: str, von: str = "") -> bool:
    """OXID leitet nicht (mehr) vorhandene Seiten gern um statt 404 zu liefern: auf die Startseite, auf
    index.php?cl=manufacturerlist…&softredirect=1 (unbekannte Marke) oder die Bereichsseite mit ?redirected=1
    (deaktivierte Kategorie). Für Kunden ist das ein toter Link."""
    if not location:
        return False
    if von and (urlparse(von).path or "/") in ("/", "/index.php"):
        return False   # Startseiten-Varianten (/index.php, /?x=…) dürfen auf / umleiten
    u = urlparse(location)
    q = (u.query or "").lower()
    return ("softredirect" in q or "redirected=1" in q or u.path in ("", "/", "/index.php")
            or (u.path.rstrip("/") == "/marken" and not q))


def _seiten(seiten) -> list:
    out = []
    for s in seiten or []:
        if isinstance(s, dict):
            d = {"name": s.get("name", ""), "url": s.get("url", ""), "detail": s.get("detail", "")}
        elif isinstance(s, (list, tuple)):
            s = list(s)
            d = ({"name": "", "url": s[0], "detail": s[1] if len(s) > 1 else ""} if len(s) <= 2
                 else {"name": s[0], "url": s[1], "detail": s[2]})
        else:
            d = {"name": "", "url": str(s), "detail": ""}
        d = {k: " ".join(str(v or "").split())[:300] for k, v in d.items()}
        if d["url"] or d["name"]:
            out.append(d)
    return out


@dataclass
class Finding:
    severity: str
    check: str
    title: str
    url: str = ""
    detail: str = ""
    todo: str = ""
    theme: str = ""
    modul: str = ""
    seiten: list = field(default_factory=list)   # alle betroffenen Seiten: [{"name", "url", "detail"}]

    @property
    def fingerprint(self) -> str:
        # Zahlen (Sekunden, Anzahl) ignorieren, damit "6.1s" vs. "6.4s" nicht als neuer Befund gilt
        return f"{self.check}|{re.sub(r'[0-9]+([.,][0-9]+)?', '#', self.title)}|{self.url}"

    def to_dict(self):
        d = asdict(self)
        d["fingerprint"] = self.fingerprint
        return d


@dataclass
class Result:
    suite: str
    findings: list[Finding] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    attachments: dict = field(default_factory=dict)  # dateiname -> inhalt (str)
    steps: list = field(default_factory=list)        # User-Journey: (nr, schritt, ok|None, detail)
    checks: dict = field(default_factory=dict)       # Prüfkatalog: id -> (ok|"hinweis"|None, detail)
    started: float = field(default_factory=time.time)

    def check(self, cid: str, ok, detail: str = ""):
        """Einzelprüfung für den Prüfkatalog (Tab „Prüfungen“). ok: True/False/"hinweis"/None = nicht prüfbar."""
        self.checks[cid] = (ok, " ".join(str(detail).split())[:300])

    def add(self, severity, check, title, url="", detail="", todo="", theme=None, seiten=None):
        """seiten: alle betroffenen Seiten eines Sammelbefunds – Liste aus URLs, (url, detail),
        (name, url, detail) oder Dicts; landen im Tab „Problemseiten“ und sind im Dashboard aufklappbar."""
        assert severity in SEV_RANK, severity
        detail = " ".join(str(detail).split())
        theme = theme or CHECK_THEME.get(check, "Erreichbarkeit & Technik")
        self.findings.append(Finding(severity, check, title, url, detail, todo, theme, seiten=_seiten(seiten)))

    def step(self, nr: str, name: str, ok, detail: str = ""):
        """Schritt der User Journey festhalten. ok: True/False, None = nicht prüfbar."""
        self.steps = [s for s in self.steps if s[0] != nr] + [(nr, name, ok, " ".join(str(detail).split())[:300])]

    def ok(self, theme: str, label: str | None = None):
        if label is None:
            theme, label = "Erreichbarkeit & Technik", theme
        self.passed.append((theme, label))

    def by_theme(self):
        """[(thema, [findings sortiert])], Thema mit dem schlimmsten Befund zuerst."""
        order = list(THEMES)
        groups = {}
        for f in self.sorted_findings():
            groups.setdefault(f.theme, []).append(f)
        return sorted(groups.items(), key=lambda kv: (SEV_RANK[kv[1][0].severity],
                                                       order.index(kv[0]) if kv[0] in order else 99))

    def merge(self, other: "Result"):
        self.findings += other.findings
        self.passed += other.passed
        ref = {**self.stats.get("referenz", {}), **other.stats.get("referenz", {})}
        liste = self.stats.get("erreichbarkeit", []) + other.stats.get("erreichbarkeit", [])
        self.stats.update(other.stats)
        if liste:
            self.stats["erreichbarkeit"] = liste
        if ref:
            self.stats["referenz"] = ref
        self.attachments.update(other.attachments)
        for s in other.steps:
            self.step(*s)
        self.checks.update(other.checks)

    def sorted_findings(self):
        return sorted(self.findings, key=lambda f: (SEV_RANK[f.severity], f.check, f.url))

    def worst(self) -> str | None:
        return self.sorted_findings()[0].severity if self.findings else None


class Shop:
    """Kapselt Konfiguration + HTTP-Zugriff auf den Shop."""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        s = cfg["shop"]
        self.base = s["base_url"].rstrip("/")
        self.locale = s.get("locale", "")
        self.timeout = s.get("timeout_s", 20)
        self.ua = s["user_agent"]
        self.th = cfg.get("thresholds", {})
        self.zaehler = {"requests": 0, "fehler": 0, "blockiert": 0}   # für die Fehlerquote je Lauf
        lm = cfg.get("lesemodus") or {}
        self.lesemodus = bool(lm.get("aktiv"))
        # Mindestabstand zwischen zwei Abrufen: Lesemodus-Wert, sonst shop.min_abstand_s (schont den Shop auch im Vollbetrieb)
        self.abstand = float(lm.get("min_abstand_s", 0) if self.lesemodus else s.get("min_abstand_s", 0))
        self.stopp_bei_sperre = self.lesemodus and lm.get("stopp_bei_sperre", True)
        self.gesperrt = ""          # gesetzt, sobald der Bot-Schutz antwortet: danach keine Abrufe mehr
        self._takt = threading.Lock()
        self._naechster = 0.0

    def url(self, path: str) -> str:
        if path.startswith("http"):
            return path
        return self.base + path

    def session(self) -> requests.Session:
        sess = requests.Session()
        sess.headers.update({
            "User-Agent": self.ua,
            "Accept-Language": "de-DE,de;q=0.9",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        # Nur Verbindungsfehler wiederholen, keine HTTP-Fehler (die wollen wir sehen)
        retry = Retry(total=2, connect=2, read=1, status=0, backoff_factor=1.5,
                      allowed_methods=False)
        ad = HTTPAdapter(max_retries=retry, pool_maxsize=20)
        sess.mount("https://", ad)
        sess.mount("http://", ad)
        # OXID-Theme merkt sich per Cookie „gender“ die zuletzt besuchte Abteilung und leitet „/“ dann auf /damen/ um.
        # Solche Cookies verwerfen, damit jede Prüfung wie ein neuer Besucher abruft (Session-Cookie bleibt).
        ignorieren = set((self.cfg.get("shop") or {}).get("cookies_ignorieren", ["gender"]))
        if ignorieren:
            from http.cookiejar import DefaultCookiePolicy

            class _Policy(DefaultCookiePolicy):
                def set_ok(self, cookie, request):
                    return cookie.name not in ignorieren and super().set_ok(cookie, request)
            sess.cookies.set_policy(_Policy())
        return sess

    def get(self, sess, path, **kw):
        """GET mit Zeitmessung. Gibt (response|None, sekunden, fehlertext|None)."""
        kw.setdefault("timeout", self.timeout)
        intern = self.is_internal(self.url(path))
        if intern and self.gesperrt:
            return None, 0.0, "übersprungen (Lauf wegen Bot-Schutz gestoppt)"
        if intern and self.abstand:
            # Abrufe beim Shop gleichmäßig verteilen, auch wenn mehrere Threads gleichzeitig wollen
            with self._takt:
                warte = self._naechster - time.time()
                if warte > 0:
                    time.sleep(warte)
                self._naechster = time.time() + self.abstand
        t0 = time.time()
        self.zaehler["requests"] += 1
        try:
            r = sess.get(self.url(path), **kw)
            if r.status_code >= 500:
                self.zaehler["fehler"] += 1
            elif r.status_code in (403, 429):
                self.zaehler["blockiert"] += 1
                if intern and self.stopp_bei_sperre and not self.gesperrt:
                    self.gesperrt = f"HTTP {r.status_code} bei {urlparse(r.url).path[:60]}"
            return r, time.time() - t0, None
        except requests.Timeout:
            self.zaehler["fehler"] += 1
            return None, time.time() - t0, f"Timeout nach {self.timeout}s"
        except requests.ConnectionError:
            self.zaehler["fehler"] += 1
            return None, time.time() - t0, "Verbindung fehlgeschlagen"
        except requests.RequestException as e:
            self.zaehler["fehler"] += 1
            return None, time.time() - t0, f"{type(e).__name__}"

    def is_internal(self, url: str) -> bool:
        return urlparse(url).netloc in ("", urlparse(self.base).netloc)


def soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "lxml")


def meta_robots(doc) -> str:
    m = doc.find("meta", attrs={"name": "robots"})
    return (m.get("content") or "").lower() if m else ""


def jsonld_objects(doc) -> list[dict]:
    """Alle JSON-LD-Objekte der Seite (Listen und @graph aufgelöst)."""
    import json
    out = []
    for sc in doc.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.get_text() or "null")
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            o = stack.pop(0)
            if isinstance(o, list):
                stack.extend(o)
            elif isinstance(o, dict):
                out.append(o)
                if isinstance(o.get("@graph"), list):
                    stack.extend(o["@graph"])
    return out


def microdata_offer(doc) -> dict:
    """Preis/Verfügbarkeit/GTIN aus schema.org: erst JSON-LD (OXID), dann Microdata."""
    out = {}
    for o in jsonld_objects(doc):
        if o.get("@type") != "Product":
            continue
        offers = o.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        if offers.get("@type") == "AggregateOffer" and "price" not in offers:
            offers = {**offers, "price": offers.get("lowPrice")}
        for k in ("price", "priceCurrency", "availability", "sku", "gtin13", "gtin"):
            v = offers.get(k, o.get(k))
            if v not in (None, ""):
                out[k] = str(v).strip()
        if out:
            return out
    for prop in ("price", "priceCurrency", "availability", "sku", "gtin13", "gtin"):
        el = doc.find(attrs={"itemprop": prop})
        if el is not None:
            out[prop] = (el.get("content") or el.get("href") or el.get_text(strip=True) or "").strip()
    return out


def oxid_url(shop, key: str, **fmt) -> str:
    """Shop-spezifische URL aus config oxid.urls (z. B. 'suche', 'warenkorb'), mit Platzhaltern wie {q}."""
    from urllib.parse import quote_plus
    urls = (shop.cfg.get("oxid") or {}).get("urls") or {}
    tpl = urls.get(key, "")
    return tpl.format(**{k: quote_plus(str(v)) for k, v in fmt.items()}) if tpl else ""


def abs_links(doc, page_url: str) -> set[str]:
    links = set()
    for a in doc.find_all("a", href=True):
        h = a["href"].strip()
        if not h or h.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        u = urljoin(page_url, h).split("#")[0]
        links.add(u)
    return links


def status_label(r, err) -> str:
    return err if err else f"HTTP {r.status_code}"
