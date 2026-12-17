"""Link-Check (stündlich): alle Links auf Startseiten und wichtigen Seiten prüfen.

Findet kaputte Teaser, Banner- und Menülinks, Links über Weiterleitungen
und Links auf Nebenvarianten einer URL (abweichender Canonical).
Der tägliche Crawl (crawl.py) prüft zusätzlich die Links aller Sitemap-Seiten.
"""
from __future__ import annotations

import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

from .core import Result, Shop, soup, ist_soft404

CANON_RE = re.compile(r'<link\b(?=[^>]*\brel=["\']canonical["\'])[^>]*\bhref=["\']([^"\']+)["\']', re.I)
# OXID: Konto, Warenkorb, Merkzettel & Co. (per robots.txt gesperrt, leiten ohne Login um) und Funktions-URLs
SKIP_PATH = ("/warenkorb/", "/mein-konto/", "/mein-merkzettel/", "/mein-wunschzettel/", "/konto-eroeffnen/",
             "/passwort-vergessen/", "/index.php", "/widget.php")
SKIP_EXT = (".jpg", ".jpeg", ".png", ".webp", ".avif", ".gif", ".svg", ".pdf", ".css", ".js", ".ico")


def _norm(u: str) -> str:
    return u.split("#")[0].rstrip("/")


# OXID-VCMS-Blöcke (dd-shortcode-*: Bild-Teaser nox_image, Überschrift tre_d_headline …), Produktkacheln, Footer, Menü
BLOCK_RE = re.compile(r"dd-shortcode|dd-image-box|cms-content|vcms|teaser|productBox|footer|navbar|header")
SLIDER_RE = re.compile(r"slick-slider|swiper|owl-carousel|carousel|slider")
SLIDE_RE = re.compile(r"^(slick-slide|swiper-slide|owl-item|carousel-item|item)$")


def _bereich(a) -> str:
    """Wo auf der Seite steckt der Link? Überschrift des umgebenden Blocks (Teaser, Slider, Footer …)."""
    if a.find_parent("footer") or a.find_parent(class_=re.compile(r"^footer")):
        return "Footer"
    if a.find_parent(["nav", "header"]) or a.find_parent(id="header"):
        return "Menü/Kopfzeile"
    slider = a.find_parent(class_=SLIDER_RE)
    if slider is not None:
        slides = [s_ for s_ in slider.find_all(class_=SLIDE_RE)
                  if not {"slick-cloned", "swiper-slide-duplicate", "cloned"} & set(s_.get("class") or [])]
        mine = a.find_parent(class_=SLIDE_RE)
        idx = slides.index(mine) + 1 if mine in slides else 0
        name = a.get("aria-label") or a.get("title") or ""
        return ("Bild-Slider" + (f", Slide {idx} von {len(slides)}" if idx else "") + (f" ({name})" if name else ""))
    blk = a.find_parent(class_=BLOCK_RE)
    for _ in range(4):
        if blk is None:
            break
        cls = " ".join(blk.get("class") or [])
        if "footer" in cls:
            return "Footer"
        if "navbar" in cls or "header" in cls:
            return "Menü/Kopfzeile"
        h = blk.find(["h1", "h2", "h3", "h4"]) or blk.find(class_=re.compile(r"title|headline"))
        if h and h.get_text(strip=True):
            return " ".join(h.get_text(" ", strip=True).split())[:60]
        img = blk.find("img", alt=True)
        if img is not None and img.get("alt", "").strip():
            return "Teaser „" + " ".join(img["alt"].split())[:50] + "“"
        blk = blk.find_parent(class_=BLOCK_RE)
    return ""


def _collect(shop: Shop, sess, path: str):
    """Liefert {url: (linktext, bereich)} für alle Links einer Seite."""
    r, _, err = shop.get(sess, path)
    if err or r is None or not r.ok:
        return {}, f"{path}: Seite selbst nicht abrufbar"
    doc = soup(r.text)
    out = {}
    for a in doc.find_all("a", href=True):
        h = a["href"].strip()
        if not h or h.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        u = urljoin(r.url, h).split("#")[0]
        text = " ".join(a.get_text(" ", strip=True).split())[:60]
        if not text:
            img = a.find("img")
            text = (img.get("alt") or img.get("title") or "Bild-Link") if img else "Link ohne Text"
        out.setdefault(u, (text, _bereich(a)))
    return out, None


def _check_internal(shop: Shop, sess, url: str):
    r, _, err = shop.get(sess, url, allow_redirects=False)
    if r is None:
        return {"status": None, "error": err}
    res = {"status": r.status_code, "error": ""}
    if 300 <= r.status_code < 400:
        loc = urljoin(url, r.headers.get("Location", ""))
        res["location"] = loc
        r2, _, err2 = shop.get(sess, loc)
        res["final_status"] = r2.status_code if r2 is not None else None
    elif r.status_code == 200 and "html" in r.headers.get("content-type", ""):
        m = CANON_RE.search(r.text[:200000])
        if m:
            res["canonical"] = m.group(1)
    return res


def _check_external(shop: Shop, sess, url: str):
    try:
        r = sess.head(url, timeout=shop.timeout, allow_redirects=True)
        if r.status_code in (405, 501) or r.status_code >= 400:
            r = sess.get(url, timeout=shop.timeout, allow_redirects=True, stream=True)
        return {"status": r.status_code, "error": ""}
    except Exception as e:  # noqa: BLE001
        return {"status": None, "error": type(e).__name__}


def run(shop: Shop, pages=None, label="Startseiten") -> Result:
    res = Result("links")
    lc = shop.cfg.get("links", {})
    pages = pages or lc.get("hourly_pages", [shop.locale + "/"])
    from .categories import besucher_session
    sess = besucher_session(shop)
    host = urlparse(shop.base).netloc
    ignore_ext = set(lc.get("ignore_external_status", [403, 429, 999]))
    # Startseiten (OXID: nur „/“, ggf. weitere aus technik.storefronts): kaputte Links dort sind HOCH
    roots = {(sf or "").rstrip("/") for sf in (shop.cfg.get("technik") or {}).get("storefronts", [""])} | \
        {shop.locale.rstrip("/")}
    home_paths = {p for p in pages if p.split("?")[0].rstrip("/") in roots}
    skip = tuple(SKIP_PATH) + tuple(lc.get("skip_pfade") or ())

    found = defaultdict(list)   # url -> [(seite, linktext, bereich)]
    for p in pages:
        links, err = _collect(shop, sess, p)
        if err:
            res.add("HOCH", "Links", "Seite für Link-Check nicht abrufbar", shop.url(p), err)
            continue
        for u, (text, ber) in links.items():
            found[u].append((p, text, ber))

    internal = [u for u in found if urlparse(u).netloc == host
                and not any(s in u for s in skip) and not u.lower().endswith(SKIP_EXT) and "?" not in u]
    external = [u for u in found if urlparse(u).netloc not in ("", host) and u.startswith("http")]
    if lc.get("max_interne_links"):
        internal = internal[: int(lc["max_interne_links"])]
    if lc.get("max_externe_links"):
        external = external[: int(lc["max_externe_links"])]

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=shop.cfg.get("crawl", {}).get("workers", 2)) as ex:
        int_res = dict(zip(internal, ex.map(lambda u: _check_internal(shop, sess, u), internal)))
        ext_res = dict(zip(external, ex.map(lambda u: _check_external(shop, sess, u), external))) \
            if lc.get("check_external", True) else {}

    def where(u):
        """(linktext, 'Seite · Bereich „…“, Seite …', auf_startseite)"""
        srcs = found[u]
        orte = []
        for s_, _, ber in srcs:
            o = s_ + (f" · Bereich „{ber}“" if ber else "")
            if o not in orte:
                orte.append(o)
        return srcs[0][1], ", ".join(orte), any(s_ in home_paths for s_, _, _ in srcs)

    redirects, variants = [], []
    for u, r in int_res.items():
        text, on, on_home = where(u)
        st = r["status"]
        soft = bool(st and 300 <= st < 400 and ist_soft404(r.get("location", ""), u))
        broken = st is None or st >= 500 or st in (404, 410) or soft or \
            (st and 300 <= st < 400 and (r.get("final_status") is None or r.get("final_status", 200) >= 400))
        if broken:
            code = st if st and not (300 <= st < 400) else (
                f"leitet auf {urlparse(r.get('location', '')).path or '/'} um – Seite gibt es nicht mehr" if soft
                else f"{st} → {r.get('final_status')}")
            res.add("HOCH" if on_home else "MITTEL", "Links",
                    f"Kaputter Link „{text}“ ({code or r.get('error')})", u,
                    f"gefunden auf: {on}",
                    "Teaser/Link im OXID-Backend (VCMS-Inhalt bzw. Kategorie) korrigieren oder 301 für die alte URL einrichten.")
        elif st and 300 <= st < 400:
            redirects.append((u, r.get("location", ""), text, on))
        elif st == 200 and r.get("canonical") and _norm(r["canonical"]) != _norm(u):
            variants.append((u, r["canonical"], text, on))

    if redirects:
        ex_ = "; ".join(f"„{t}“ {urlparse(u).path} → {urlparse(l).path} [auf: {on}]" for u, l, t, on in redirects[:20])
        res.add("NIEDRIG", "Links", f"{len(redirects)} Links über Weiterleitung", shop.url(pages[0]), ex_,
                "Links direkt auf die Ziel-URL setzen (spart Ladezeit und Crawl-Budget).",
                seiten=[(f"„{t}“", u, f"→ {l} · auf: {on}") for u, l, t, on in redirects])
    if variants:
        ex_ = "; ".join(f"„{t}“ {urlparse(u).path} (Canonical: {urlparse(c).path}) [auf: {on}]" for u, c, t, on in variants[:20])
        res.add("NIEDRIG", "Links", f"{len(variants)} Links auf Nebenvarianten einer URL", shop.url(pages[0]), ex_,
                "Immer auf die kanonische URL verlinken (Schreibweise, Größe/Variante beachten).",
                seiten=[(f"„{t}“", u, f"Canonical: {c} · auf: {on}") for u, c, t, on in variants])

    ext_broken = [(u, r) for u, r in ext_res.items()
                  if (r["status"] is None or r["status"] >= 400) and r["status"] not in ignore_ext]
    for u, r in ext_broken[:10]:
        text, on, _ = where(u)
        res.add("NIEDRIG", "Links", f"Externer Link „{text}“ nicht erreichbar ({r['status'] or r['error']})", u,
                f"gefunden auf: {on}", "Link prüfen und ggf. aktualisieren oder entfernen.")

    ok_int = len(int_res) - len([f for f in res.findings if f.severity in ("HOCH", "MITTEL")])
    res.ok("Kaufprozess & Usability",
           f"Link-Check {label}: {ok_int} von {len(int_res)} internen Links ok, {len(ext_res)} externe geprüft "
           f"({time.time() - t0:.0f}s)")
    n_broken = len([f for f in res.findings if f.check == "Links" and f.title.startswith("Kaputter Link")])
    res.step("12", "Links und Teaser auf Startseiten funktionieren", n_broken == 0,
             f"{n_broken} kaputte von {len(int_res)} internen Links" if n_broken else f"{len(int_res)} interne Links ok")
    res.stats.update({"links_internal": len(int_res), "links_external": len(ext_res), "links_kaputt": n_broken})
    return res
