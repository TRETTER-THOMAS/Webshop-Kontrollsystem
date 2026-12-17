"""Täglicher Test im echten Browser (Desktop + Mobil) für den OXID-Shop: Cookie-Banner (Usercentrics),
Menü, „Mehr laden“, Suche im Kopf, Merkliste, Warenkorb legen/entfernen, JS-Fehler, Ladezeit.
Schritte mit Endung d (Desktop) bzw. m (Mobil). Tracking wird blockiert, damit GA4/econda/trbo nicht verfälscht werden.
Selektoren: docs/OXID-NOTIZEN.md und config journey.selectors.
"""
from __future__ import annotations

import os
import time
from urllib.parse import urlparse

import requests

from .core import Result, Shop, oxid_url

# OXID-Theme TRE/THO (beide Shops). Überschreibbar über config browser.selektoren.<name>
SEL = {
    "menu_top": "#js-bootstrap-offcanvas ul.navbar-nav > li.first-category",
    "burger": ".hamburger-icon",
    "suche_toggle": ".js-tooglesearchform",
    "suche_feld": "input[name=searchparam]",
    "mehr_laden": ".js-load-next",
    "groesse_offcanvas": ".js-variants-offcanvas",
    "warenkorb_knopf": "form.js-oxProductForm #toBasket-online, #toBasket-online",
    "korb_zaehler": ".js-minibasketcount",
    "korb_flyout": "#basketFlyout, .minibasket-addmessage.success",
    "korb_entfernen": ".js-basket-remove",
    "merkliste_knopf": ".product-to-myfavs",
    "merkliste_aktiv": ".product-to-myfavs.trigger-active",
    "merkliste_artikel": ".nrMF_article",
    "merkliste_entfernen": ".nrMF_article .delete-article-action",
    "bestaetigen": ".bootbox.in [data-bb-handler=confirm], .bootbox.in .bootbox-accept, .bootbox.in .btn-primary",
}


def _sel(bc, name):
    return ((bc.get("selektoren") or {}).get(name)) or SEL[name]


def _jsel(shop, name, default):
    return ((shop.cfg.get("journey") or {}).get("selectors") or {}).get(name) or default

LCP_JS = """
() => new Promise(resolve => {
  let v = 0;
  try {
    new PerformanceObserver(l => { for (const e of l.getEntries()) v = e.startTime; })
      .observe({type: 'largest-contentful-paint', buffered: true});
  } catch (e) {}
  setTimeout(() => resolve(v), 1500);
})
"""


BLOCK_IMMER = ("digitaldrang.de", "googlesyndication.com", "trbo.com", "econda-monitor.de")
GIF_1PX =bytes.fromhex("47494638396101000100800000000000ffffff21f90401000000002c00000000010001000002024401003b")


def _route(route, block, sparen):
    """Tracking-Hosts sperren. In den Klicktests (sparen) Bilder durch ein 1-px-GIF ersetzen statt abbrechen:
    Ein abgebrochenes Bild löst im OXID-Theme eine onerror-Schleife auf nopic.jpg aus, das „load“-Ereignis kommt nie."""
    req = route.request
    if any(h in (urlparse(req.url).hostname or "") for h in block):
        return route.abort()
    if sparen and req.resource_type == "image":
        return route.fulfill(status=200, content_type="image/gif", body=GIF_1PX)
    if sparen and req.resource_type in ("media", "font"):
        return route.abort()
    return route.continue_()


def run(shop: Shop) -> Result:
    res = Result("browser")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        res.add("INFO", "Browser", "Playwright nicht installiert – Browser-Test übersprungen")
        return res

    bc = shop.cfg.get("browser", {})
    # Tracking-Hosts aus der Config, plus Dienste, die der Shop auch ohne Einwilligung lädt (würden sonst Testklicks zählen)
    block = tuple(dict.fromkeys(list(bc.get("block_hosts", [])) + list(BLOCK_IMMER)))
    ignore = [s.lower() for s in bc.get("ignore_console", [])]
    shop_host = urlparse(shop.base).hostname

    # Testartikel: fest konfiguriert (browser.buy_test_pdp) oder wie in der Journey der erste lieferbare Live-Artikel
    pdp = bc.get("buy_test_pdp") or ""
    if not pdp:
        try:
            from . import journey
            live = [t for t in journey.testartikel(shop, shop.session()) if not t.get("fehler")]
        except Exception:  # noqa: BLE001
            live = []
        if live:
            pdp = live[0].get("path") or live[0].get("url") or ""
    if pdp:
        bc = {**bc, "buy_test_pdp": pdp, "pages": list(bc.get("pages", [])) + [pdp]}

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for label, ctx_args in (
            ("Desktop", {"viewport": {"width": 1366, "height": 900},
                         "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"}),
            ("Mobil", {**pw.devices["iPhone 13"]}),
        ):
            sfx = "d" if label == "Desktop" else "m"
            ctx_args = {**ctx_args, "locale": "de-DE"}
            ctx_args["user_agent"] = ctx_args.get("user_agent", "") + " " + shop.ua
            ctx = browser.new_context(**ctx_args)
            sparen = [False]
            ctx.route("**/*", lambda route: _route(route, block, sparen[0]))
            page = ctx.new_page()
            page.set_default_timeout(15000)
            errors, failed = [], []
            page.on("pageerror", lambda e: errors.append(_js_fehler(e)))
            page.on("console", lambda m: errors.append(m.text[:200]) if m.type == "error"
                    and not any(x in m.text for x in ("Failed to load resource", "net::ERR", "ERR_FAILED", "ERR_BLOCKED")) else None)
            page.on("response", lambda r: failed.append(f"{r.status} {r.url[:120]}")
                    if r.status >= 400 and urlparse(r.url).hostname == shop_host else None)

            js_total, banner = 0, None
            gewicht = [0]
            page.on("response", lambda r: gewicht.__setitem__(0, gewicht[0] + int(r.headers.get("content-length") or 0)))
            mess = []   # (pfad, lcp_s, mb, überbreite_px, kleine_tippflächen)
            for path in bc.get("pages", []):
                errors.clear(); failed.clear()
                url = shop.url(path)
                try:
                    gewicht[0] = 0
                    t0 = time.time()
                    _gehe(page, url, bc)
                    load_s = time.time() - t0
                    closed = _dismiss_consent(page, bc)
                    if banner is None:
                        banner = closed
                    lcp = (page.evaluate(LCP_JS) or 0) / 1000
                    extra = page.evaluate(LAYOUT_JS) or {}
                    mess.append((path, lcp, gewicht[0] / 1e6, extra.get("ueber", 0), extra.get("klein", 0)))
                except Geblockt:
                    res.stats["browser_geblockt"] = res.stats.get("browser_geblockt", 0) + 1
                    continue
                except Exception as e:  # noqa: BLE001
                    res.add("HOCH", "Browser", f"[{label}] Seite lädt nicht im Browser", url, str(e)[:200])
                    continue
                errs = [e for e in errors if not any(i in e.lower() for i in ignore)]
                js_total += len(errs)
                if errs:
                    res.add("MITTEL", "Browser", f"[{label}] {len(errs)} JavaScript-Fehler", url,
                            " | ".join(dict.fromkeys(errs))[:400],
                            "An Agentur geben: JS-Fehler können Filter, Galerie oder Warenkorb lahmlegen.")
                if failed:
                    res.add("NIEDRIG", "Browser", f"[{label}] {len(failed)} fehlerhafte Ressourcen (4xx/5xx)", url,
                            " | ".join(dict.fromkeys(failed))[:400], "Fehlende Bilder/Skripte prüfen.")
                res.ok("Erreichbarkeit & Technik", f"[{label}] {path}: geladen in {load_s:.1f}s, LCP≈{lcp:.1f}s")
            res.stats[f"js_fehler_{sfx}"] = js_total
            res.stats["js_fehler"] = res.stats.get("js_fehler", 0) + js_total
            res.step("17" + sfx, f"Keine JavaScript-Fehler ({label})", js_total == 0,
                     f"{js_total} Fehler auf {len(bc.get('pages', []))} Seiten" if js_total else "keine Fehler")

            _messwerte(shop, res, bc, label, sfx, mess)
            if sfx == "d":
                _a11y(shop, res, page, bc)
            sparen[0] = True
            for test, nrs in ((_menu_test, ("22",)), (_mehr_laden, ("19",)), (_suche_test, ()),
                              (_wishlist_test, ("23", "25")), (_buy_test, ("15", "24"))):
                vorher = len(res.findings)
                test(shop, res, page, bc, label, sfx)
                # Klicktests können am Bot-Schutz oder an Ladezeiten scheitern: ein Fehler zählt erst nach dem zweiten Versuch
                if any(st[0] in {n + sfx for n in nrs} and st[2] is False for st in res.steps):
                    del res.findings[vorher:]
                    page.wait_for_timeout(int(1000 * bc.get("wiederholung_warten_s", 25)))
                    test(shop, res, page, bc, label, sfx)
                    for i, st in enumerate(res.steps):
                        if st[0] in {n + sfx for n in nrs} and st[2] is False:
                            res.steps[i] = (st[0], st[1], st[2], (st[3] + " (auch im 2. Versuch)")[:300])
            ctx.close()
            if sfx == "d":
                time.sleep(bc.get("pause_zwischen_geraeten_s", 40))
        try:
            _consent_test(browser, shop, res, bc)
        except Exception as e:  # noqa: BLE001
            res.check("R05", None, f"Test abgebrochen: {type(e).__name__}: {e}"[:160])
        browser.close()

    if res.stats.get("browser_geblockt"):
        res.add("MITTEL", "Monitor", f"Bot-Schutz des Shops hat den Browser-Test {res.stats['browser_geblockt']}-mal ausgesperrt (HTTP 403)",
                shop.base, "Betroffene Schritte stehen als „nicht prüfbar“ im Prüfkatalog.",
                f"Hosting/Agentur bitten, im Proxy/Bot-Schutz (smoxy) den User-Agent „{shop.ua}“ freizugeben.")
    _pagespeed(shop, res, bc)
    return res


LAYOUT_JS = """
() => {
  const w = window.innerWidth;
  const ueber = Math.max(0, document.documentElement.scrollWidth - w);
  let klein = 0;
  for (const e of document.querySelectorAll('a[href], button')) {
    const r = e.getBoundingClientRect();
    if (r.width === 0 || r.height === 0 || r.top > 3000 || r.bottom < 0) continue;
    const st = getComputedStyle(e);
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    if (r.width < 24 || r.height < 24) klein++;
  }
  return {ueber, klein};
}
"""

TRACKER = ("google-analytics.com", "analytics.google.com", "doubleclick.net", "googleadservices.com", "googlesyndication.com",
           "facebook.com/tr", "connect.facebook.net", "tiktok.com", "pinterest.com", "pinimg.com/ct", "hotjar.com", "clarity.ms",
           "bing.com/action", "bat.bing.com", "klaviyo.com", "criteo.", "awin1.com", "snapchat.com", "linkedin.com/px",
           "econda-monitor.de", "trbo.com", "digitaldrang.de")
TRACK_COOKIES = ("_ga", "_gid", "_gcl_", "_fbp", "_fbc", "_ttp", "_uetsid", "_uetvid", "_hj", "_clck", "_pin_", "emos_", "trbo_")


def _messwerte(shop, res, bc, label, sfx, mess):
    """Ladezeit (LCP im Testbrowser), Seitengewicht, Querscrollen und kleine Tipp-Flächen je Gerät."""
    if not mess:
        return
    name = lambda p: "Startseite" if p.rstrip("/") == shop.locale.rstrip("/") else p.rstrip("/").rsplit("/", 1)[-1][:28]
    lcp_max = max(m[1] for m in mess)
    key = "lcp_desktop_s" if sfx == "d" else "lcp_mobil_s"
    res.stats[key] = round(lcp_max, 2)
    gut, schlecht = bc.get("lcp_gut_s", 2.5), bc.get("lcp_schlecht_s", 4.0)
    det = " · ".join(f"{name(m[0])} {m[1]:.1f} s" for m in mess)
    res.check("G04" if sfx == "d" else "G05", True if lcp_max <= gut else "hinweis" if lcp_max <= schlecht else False,
              det + f" (Ziel ≤ {gut} s, Messung im Testbrowser)")
    if lcp_max > schlecht:
        lang = max(mess, key=lambda m: m[1])
        res.add("MITTEL", "Performance", f"[{label}] Seite baut sich langsam auf ({lang[1]:.1f} s bis zum größten Element)",
                shop.url(lang[0]), det, "Großes Bild/Slider oben optimieren (Format, Größe, Vorladen), Skripte reduzieren. Mit Agentur priorisieren.")
    mb_max = max(m[2] for m in mess)
    if sfx == "m":
        res.stats["seitengewicht_mb"] = round(mb_max, 2)
        grenze = bc.get("seitengewicht_max_mb", 4)
        res.check("G06", True if mb_max <= grenze else "hinweis",
                  " · ".join(f"{name(m[0])} {m[2]:.1f} MB" for m in mess) + f" (mobil, Richtwert ≤ {grenze} MB)")
        if mb_max > grenze:
            schwer = max(mess, key=lambda m: m[2])
            res.add("NIEDRIG", "Performance", f"Schwere Seite mobil: {schwer[2]:.1f} MB", shop.url(schwer[0]),
                    " · ".join(f"{name(m[0])} {m[2]:.1f} MB" for m in mess), "Bilder komprimieren/nachladen (Lazy Loading), ungenutzte Skripte entfernen.")
        breit = [m for m in mess if m[3] > 5]
        res.check("U03", not breit, ("Querscrollen auf: " + ", ".join(f"{name(m[0])} (+{m[3]} px)" for m in breit)) if breit
                  else f"{len(mess)} Seiten passen aufs iPhone-Display")
        if breit:
            res.add("MITTEL", "Browser", f"Seite ist am Handy breiter als das Display ({name(breit[0][0])}, +{breit[0][3]} px)",
                    shop.url(breit[0][0]), ", ".join(f"{name(m[0])} +{m[3]} px" for m in breit),
                    "Am Handy öffnen und seitlich wischen: ein Element ragt heraus (oft Tabelle, Slider oder Bild). Agentur.",
                    theme="Kaufprozess & Usability",
                    seiten=[(name(m[0]), shop.url(m[0]), f"+{m[3]} px breiter als das Display") for m in breit])
        kl = max(m[4] for m in mess)
        res.check("U06", True if kl <= bc.get("kleine_tippflaechen_max", 15) else "hinweis",
                  " · ".join(f"{name(m[0])}: {m[4]}" for m in mess) + " Links/Buttons kleiner als 24 px")


def _a11y(shop, res, page, bc):
    """Automatischer Barrierefreiheits-Basischeck mit axe-core (findet nur einen Teil der Probleme)."""
    try:
        src = requests.get(bc.get("axe_url", "https://cdn.jsdelivr.net/npm/axe-core@4/axe.min.js"), timeout=30).text
        if "axe" not in src[:2000]:
            raise RuntimeError("axe-core nicht ladbar")
    except Exception as e:  # noqa: BLE001
        res.check("U04", None, f"Prüfwerkzeug nicht ladbar: {type(e).__name__}")
        return
    funde, seiten = {}, 0
    for path in bc.get("pages", []):
        try:
            _gehe(page, shop.url(path), bc)
            _dismiss_consent(page, bc)
            page.evaluate(src)
            out = page.evaluate("""async () => {
              const r = await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21aa']}, resultTypes: ['violations']});
              return r.violations.filter(v => ['critical', 'serious'].includes(v.impact)).map(v => ({id: v.id, help: v.help, impact: v.impact, n: v.nodes.length}));
            }""")
            seiten += 1
            for v in out:
                f = funde.setdefault(v["id"], {"help": v["help"], "impact": v["impact"], "n": 0, "seiten": 0})
                f["n"] += v["n"]; f["seiten"] += 1
        except Exception:  # noqa: BLE001
            continue
    if not seiten:
        res.check("U04", None, "keine Seite prüfbar")
        return
    res.stats["a11y_probleme"] = sum(f["n"] for f in funde.values())
    if not funde:
        res.check("U04", True, f"{seiten} Seiten: keine schweren Probleme gefunden (automatischer Teilcheck)")
        return
    top = sorted(funde.items(), key=lambda kv: -kv[1]["n"])
    det = "; ".join(f"{v['help']} ({v['n']}×)" for _, v in top[:6])
    res.check("U04", "hinweis", f"{len(funde)} Problemarten auf {seiten} Seiten: " + det)
    res.add("MITTEL", "Browser", f"Barrierefreiheit: {len(funde)} schwere Problemarten ({res.stats['a11y_probleme']} Stellen)",
            shop.url(bc.get("pages", ["/"])[0]), det,
            "An Agentur geben (Stichwort BFSG/WCAG 2.1 AA): Kontraste, Alt-Texte, Formular-Beschriftungen, Tastaturbedienung. "
            "Automatik findet nur einen Teil, ersetzt keine Prüfung durch Fachleute.", theme="Kaufprozess & Usability")


def _consent_test(browser, shop, res, bc):
    """14 + R05/R06: Cookie-Banner (Usercentrics) schließen per „Ablehnen“; lädt Tracking vor der Einwilligung bzw.
    nach „Ablehnen“? Eigener Browser ohne Tracking-Sperre."""
    ctx = browser.new_context(viewport={"width": 1366, "height": 900}, locale="de-DE",
                              user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                                         "Chrome/131.0 Safari/537.36 " + shop.ua)
    page = ctx.new_page()
    treffer = []
    page.on("request", lambda r: treffer.append(r.url) if any(t in r.url for t in TRACKER) else None)
    url = shop.url(shop.locale + "/")

    def stand():
        hosts = sorted({urlparse(u).hostname or u[:40] for u in treffer})
        cookies = sorted({c["name"] for c in ctx.cookies() if c["name"].startswith(TRACK_COOKIES)})
        return hosts, cookies

    try:
        _gehe(page, url, bc)
        banner_da = _warte_banner(page, bc)
        page.wait_for_timeout(3000)
        hosts, cookies = stand()
        if not banner_da:
            hinweis = ("Im Testbrowser wurde kein Cookie-Banner gefunden, deshalb nicht prüfbar"
                       + (" · dort geladen: " + ", ".join(hosts[:4]) if hosts else ""))
            res.check("R05", None, hinweis)
            res.check("R06", None, "kein Cookie-Banner angezeigt")
            res.step("14", "Cookie-Banner lässt sich schließen", None, "im Testbrowser kein Cookie-Banner gefunden")
            return

        def urteil(cid, wann, hosts, cookies):
            if not hosts and not cookies:
                res.check(cid, True, f"{wann} keine Tracking-Aufrufe und keine Tracking-Cookies")
                return
            det = ("Aufrufe an: " + ", ".join(hosts[:6]) if hosts else "") + (" · Cookies: " + ", ".join(cookies[:6]) if cookies else "")
            det = det.strip(" ·")
            nur_google_ohne_cookie = not cookies and all("google" in h or "doubleclick" in h for h in hosts)
            if nur_google_ohne_cookie:
                res.check(cid, "hinweis", det + " (ohne Cookies, vermutlich Google Consent Mode)")
                res.add("MITTEL", "Recht", f"Google-Aufrufe {wann}", url, det,
                        "Mit Agentur/Datenschutz klären: Der Shop sendet schon ohne Zustimmung cookielose Signale an Google "
                        "(Consent Mode „erweitert“). Verbreitet, rechtlich aber umstritten. Entscheidung dokumentieren oder auf „einfach“ umstellen.")
            else:
                res.check(cid, False, det)
                vorher = next((f for f in res.findings if f.title == "Tracking lädt vor der Cookie-Einwilligung"
                               and f.detail == det), None)
                if cid == "R06" and vorher is not None:   # gleiche Ursache: ein Befund statt zwei
                    vorher.title = "Tracking lädt vor der Cookie-Einwilligung und auch nach „Ablehnen“"
                    return
                res.add("HOCH", "Recht", f"Tracking lädt {wann}", url, det,
                        "Mit Agentur/Datenschutz klären: Dienste in Usercentrics bzw. im Tag Manager erst nach Zustimmung "
                        "laden (TDDDG/DSGVO, Abmahnrisiko).")

        urteil("R05", "vor der Cookie-Einwilligung", hosts, cookies)
        treffer.clear()
        info = {}
        zu = _dismiss_consent(page, bc, info)
        if zu and info.get("ebene") == 2:
            det = "„Ablehnen“ erst unter „Einstellungen“ (2. Ebene), danach Banner geschlossen"
        elif zu:
            det = "„Ablehnen“ geklickt, Banner geschlossen"
        else:
            det = info.get("grund") or "Banner lässt sich per „Ablehnen“ nicht schließen"
        res.step("14", "Cookie-Banner lässt sich schließen", bool(zu), det)
        if zu and info.get("ebene") == 2:
            res.add("MITTEL", "Recht", "Cookie-Banner: „Ablehnen“ nicht auf der ersten Ebene", url,
                    "Erste Ebene zeigt nur „Akzeptieren“ und „Einstellungen“; „Ablehnen“ erst nach Klick auf „Einstellungen“.",
                    "Mit Datenschutz/Agentur klären: Aufsichtsbehörden und Gerichte verlangen meist einen gleichwertigen "
                    "„Ablehnen“-Knopf direkt neben „Akzeptieren“ (Usercentrics: Option „Deny-Button auf erster Ebene“).")
        if not zu:
            res.add("HOCH", "Kaufprozess", "Cookie-Banner lässt sich nicht schließen", url, det + " · " + _diagnose(page),
                    "Selbst testen (privates Fenster): Banner muss sich per „Ablehnen“ schließen lassen. Agentur/Usercentrics prüfen.")
            res.check("R06", None, "Cookie-Banner ließ sich nicht schließen")
        else:
            _gehe(page, url, bc)
            page.wait_for_timeout(4000)
            hosts, cookies = stand()
            urteil("R06", "nach „Ablehnen“ im Cookie-Banner", hosts, cookies)
    finally:
        ctx.close()


class Geblockt(Exception):
    """Der Bot-Schutz des Shops hat den Testbrowser ausgesperrt (HTTP 403/429)."""


def _gehe(page, url, bc):
    """Seite öffnen: kurze Pause davor (schont den Shop), bei 403/429 einmal warten und wiederholen."""
    page.wait_for_timeout(int(1000 * bc.get("pause_s", 2.5)))
    rsp = page.goto(url, wait_until="load", timeout=45000)
    if rsp is not None and rsp.status in (403, 429):
        page.wait_for_timeout(int(1000 * bc.get("block_warten_s", 50)))
        rsp = page.goto(url, wait_until="load", timeout=45000)
        if rsp is not None and rsp.status in (403, 429):
            raise Geblockt(f"HTTP {rsp.status}")
    return rsp


GEBLOCKT_TXT = "nicht prüfbar: der Bot-Schutz des Shops hat den Testbrowser ausgesperrt (HTTP 403)"


def _js_fehler(e) -> str:
    """JS-Fehler mit der ersten Stelle im Stacktrace (Funktion + Datei), damit die Agentur ihn findet."""
    txt = str(e).split("\n")[0][:160]
    stack = (getattr(e, "stack", "") or "").split("\n")
    stelle = next((z.strip() for z in stack[1:] if z.strip().startswith("at ")), "")
    if stelle:
        stelle = stelle.split("?")[0]
        txt += f" ({stelle[3:][:110]})"
    return txt[:280]


def _sichtbare(page, sel, limit=80):
    """Sichtbare Treffer eines Selektors (auch Selektor-Listen mit Komma); page darf auch ein Locator sein."""
    loc = page.locator(sel)
    out = []
    for i in range(min(loc.count(), limit)):
        try:
            if loc.nth(i).is_visible():
                out.append(loc.nth(i))
        except Exception:  # noqa: BLE001
            pass
    return out


# Usercentrics rendert im Shadow-DOM #usercentrics-root; Playwright-Selektoren mit „>>“ durchdringen es.
BANNER_DEFAULT = ["#usercentrics-root >> [data-testid=uc-accept-all-button]",
                  "#usercentrics-root >> [data-testid=uc-deny-all-button]",
                  "#usercentrics-root >> [data-testid=uc-more-button]"]
WEITER_DEFAULT = ["#usercentrics-root >> [data-testid=uc-more-button]"]
_CONSENT_ERLEDIGT: set = set()   # Browser-Kontexte, in denen der Banner schon behandelt wurde


def _banner_offen(page, bc) -> bool:
    for s in bc.get("consent_banner_selektoren") or BANNER_DEFAULT:
        if _sichtbare(page, s, 3):
            return True
    return False


def _warte_banner(page, bc) -> bool:
    """Usercentrics lädt nach dem Seitenaufbau nach: bis consent_warten_s auf den Banner warten."""
    ende = time.time() + float(bc.get("consent_warten_s", 6))
    while time.time() < ende:
        if _banner_offen(page, bc):
            return True
        page.wait_for_timeout(300)
    return False


def _consent_knopf(page, bc):
    """Ablehnen-Knopf des Cookie-Banners: erst die Selektoren aus der Config, dann per Text (auch im Shadow-DOM)."""
    for s in bc.get("consent_selektoren", []):
        vis = _sichtbare(page, s, 4)
        if vis:
            return vis[0]
    for txt in bc.get("consent_buttons", []):
        for loc in (page.locator("#usercentrics-root").get_by_role("button", name=txt, exact=True),
                    page.get_by_role("button", name=txt, exact=True)):
            try:
                for i in range(min(loc.count(), 4)):
                    if loc.nth(i).is_visible():
                        return loc.nth(i)
            except Exception:  # noqa: BLE001
                pass
    return None


def _dismiss_consent(page, bc, info: dict | None = None) -> bool:
    """Cookie-Banner per „Ablehnen“ schließen. Usercentrics zeigt „Ablehnen“ ggf. erst unter „Einstellungen“ (2. Ebene).
    True nur, wenn der Banner danach wirklich verschwunden ist."""
    info = info if info is not None else {}
    key = id(page.context)
    if key not in _CONSENT_ERLEDIGT:
        _CONSENT_ERLEDIGT.add(key)
        _warte_banner(page, bc)
    if not _banner_offen(page, bc) and _consent_knopf(page, bc) is None:
        info["grund"] = "kein Cookie-Banner sichtbar"
        return False
    btn, info["ebene"] = _consent_knopf(page, bc), 1
    if btn is None:
        for s in bc.get("consent_weiter_selektoren") or WEITER_DEFAULT:
            vis = _sichtbare(page, s, 3)
            if vis:
                try:
                    vis[0].click(timeout=3000)
                    page.wait_for_timeout(900)
                except Exception:  # noqa: BLE001
                    continue
                btn, info["ebene"] = _consent_knopf(page, bc), 2
                break
    if btn is None:
        info["grund"] = "kein „Ablehnen“-Knopf im Cookie-Banner gefunden (auch nicht unter „Einstellungen“)"
        return False
    try:
        btn.click(timeout=3000)
    except Exception as e:  # noqa: BLE001
        info["grund"] = f"Klick auf „Ablehnen“ scheitert: {str(e).splitlines()[0][:80]}"
        return False
    for _ in range(10):
        page.wait_for_timeout(300)
        if not _banner_offen(page, bc):
            return True
    info["grund"] = "„Ablehnen“ geklickt, Banner bleibt sichtbar"
    return False


DIAG_JS = """
() => {
  const kurz = (e) => e ? (e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\\s+/).slice(0, 2).join('.') : '')) : '-';
  const mitte = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
  let top = mitte; for (let i = 0; i < 12 && top && top.parentElement && top.parentElement !== document.body; i++) top = top.parentElement;
  const dialoge = [...document.querySelectorAll('.modal.in, .bootbox.in, [role=dialog], [aria-modal=true], .navbar-offcanvas.in, .offcanvas.in')]
    .filter((e) => { const r = e.getBoundingClientRect(); return r.width > 50 && r.height > 30 && getComputedStyle(e).display !== 'none' && getComputedStyle(e).visibility !== 'hidden'; })
    .slice(0, 3).map((e) => kurz(e) + ' „' + (e.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 50) + '“');
  const uc = document.querySelector('#usercentrics-root');
  const ucKnoepfe = uc && uc.shadowRoot ? [...uc.shadowRoot.querySelectorAll('button')].filter((b) => b.offsetWidth > 0).map((b) => (b.innerText || '').trim().slice(0, 22)).filter(Boolean) : [];
  const text = (document.body.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 90);
  return 'Titel: ' + document.title.slice(0, 40) + ' · Text: ' + text + (ucKnoepfe.length ? ' · Cookie-Banner offen: ' + ucKnoepfe.join(' | ') : '') + ' · vorn: ' + kurz(top) + ' > ' + kurz(mitte) + (dialoge.length ? ' · Overlays: ' + dialoge.join(' | ') : ' · keine Overlays') + ' · Seite: ' + location.host + location.pathname.slice(0, 40);
}
"""


def _diagnose(page) -> str:
    try:
        return str(page.evaluate(DIAG_JS))[:400]
    except Exception:  # noqa: BLE001
        return "Diagnose nicht möglich"


def _bereit(page, bc):
    """Nach dem Laden: Cookie-Banner und sonstige Dialoge (Bootstrap 3: .modal.in) schließen, damit Klicks ankommen."""
    zu = _dismiss_consent(page, bc)
    for _ in range(2):
        try:
            x = _sichtbare(page, ".modal.in [data-dismiss='modal'], .modal.in .close, .bootbox.in .bootbox-close-button", 6)
            if not x:
                break
            x[0].click(timeout=2000)
            page.wait_for_timeout(400)
        except Exception:  # noqa: BLE001
            break
    return zu


def _bestaetigen(page, bc) -> bool:
    """Sicherheitsabfrage („Wirklich entfernen?“, Bootbox) bestätigen, falls sie erscheint."""
    for _ in range(10):
        vis = _sichtbare(page, _sel(bc, "bestaetigen"), 6)
        if vis:
            vis[0].click(timeout=3000)
            return True
        page.wait_for_timeout(300)
    return False


def _fail(res, nr, name, label, url, err, titel, todo, sev="HOCH", page=None):
    if isinstance(err, Geblockt):
        res.step(nr, f"{name} ({label})", None, GEBLOCKT_TXT)
        res.stats["browser_geblockt"] = res.stats.get("browser_geblockt", 0) + 1
        return
    kurz = str(err).split("Call log")[0].split("=====")[0].strip()[:110]
    diag = _diagnose(page) if page is not None else ""
    res.step(nr, f"{name} ({label})", False, kurz.replace("Locator.", "").replace("Page.", "").replace("Timeout", "Zeitüberschreitung")[:140])
    res.add(sev, "Kaufprozess", f"[{label}] {titel}", url, (kurz + " · " + diag)[:400], todo)


def _kategorie_link(href: str, kat: str) -> int:
    """Rang eines Menü-Links (kleiner = besser): tiefe Unterkategorie der Wunsch-Hauptkategorie (z. B.
    /damen/schuhe/sneaker/) zuerst, Zwischenebenen (/damen/neuheiten/) danach; 9 = kein Kategorie-Link."""
    p = urlparse(href or "").path
    tiefe = p.strip("/").count("/")
    if not p or p.endswith(".html") or tiefe < 1:
        return 9
    return (0 if p.startswith(kat) else 2) + (0 if tiefe >= 2 else 1)


def _menu_test(shop, res, page, bc, label, sfx):
    """22: Menü öffnet sich und führt zu einer Kategorie mit Produkten (Desktop: Hauptmenü mit Flyout, Mobil: Burger-Menü)."""
    url = shop.url(shop.locale + "/")
    nr, name = "22" + sfx, "Menü öffnet und führt zur Kategorie"
    kat = bc.get("menu_kategorie", "/damen/")
    top_sel = _sel(bc, "menu_top")
    box = _jsel(shop, "product_box", ".productBox")
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)

        def kandidaten(sel, scope=None):
            links = [(_kategorie_link(l.get_attribute("href"), kat), i, l)
                     for i, l in enumerate(_sichtbare(scope or page, sel, 120))]
            return [l for r, _, l in sorted(links, key=lambda x: (x[0], x[1])) if r < 9]

        if sfx == "m":
            burger = _sichtbare(page, _sel(bc, "burger"), 4)
            if not burger:
                raise RuntimeError("Burger-Menü-Symbol nicht sichtbar")
            burger[0].click()
            page.wait_for_selector(top_sel + " > a", state="visible", timeout=8000)
            sichtbar = kandidaten(top_sel + " a[href]")
            if not sichtbar:   # Akkordeon zu: oberste Ebene aufklappen
                for t in _sichtbare(page, top_sel + " > a", 6)[:3]:
                    t.click()
                    page.wait_for_timeout(800)
                    sichtbar = kandidaten(top_sel + " a[href]")
                    if sichtbar:
                        break
        else:
            tops = _sichtbare(page, top_sel + " > a", 12)
            if len(tops) < 2:
                raise RuntimeError(f"Hauptmenü zeigt nur {len(tops)} Einträge")
            sichtbar = []
            for t in tops[:4]:
                t.hover()
                page.wait_for_timeout(900)
                sichtbar = kandidaten("a[href]", t.locator("xpath=.."))
                if sichtbar:
                    break
        if not sichtbar:
            raise RuntimeError("keine Kategorie im geöffneten Menü sichtbar")
        # Manche Links im Menü klappen nur eine Ebene auf (Akkordeon): dann den nächsten Kandidaten nehmen
        href, start, letzter = "", page.url, None
        for ziel in sichtbar[:3]:
            href = ziel.get_attribute("href") or ""
            try:
                with page.expect_navigation(wait_until="load", timeout=12000):
                    ziel.click(timeout=5000)
                break
            except Exception as e:  # noqa: BLE001
                letzter = e
                if page.url != start:
                    page.wait_for_load_state("load")
                    break
        else:
            raise RuntimeError(f"Klick auf Menü-Links führt zu keiner Seite ({urlparse(href).path}): "
                               + str(letzter).split("Call log")[0].split("====")[0].strip()[:80])
        n = page.locator(box).count()
        if n == 0:
            raise RuntimeError(f"Klick auf {urlparse(href).path} zeigt keine Produkte")
        res.step(nr, f"{name} ({label})", True, f"{len(sichtbar)} Kategorie-Links im Menü sichtbar, Klick → {urlparse(page.url).path} ({n} Artikel)")
    except Exception as e:  # noqa: BLE001
        _fail(res, nr, name, label, url, e, "Menü lässt sich nicht bedienen",
              "Selbst testen (Burger-Menü am Handy bzw. Hauptmenü am Desktop). Häufig: JS-Fehler oder Theme-Update.", page=page)


def _listing_pfad(shop, bc):
    """Kategorie mit Produktliste für „Mehr laden“: browser.mehr_laden_kategorie, sonst erster Testartikel-Pfad."""
    if bc.get("mehr_laden_kategorie"):
        return bc["mehr_laden_kategorie"]
    for k in (shop.cfg.get("journey") or {}).get("testartikel") or []:
        if isinstance(k, dict) and k.get("path"):
            return k["path"]
    seiten = [p for p in bc.get("pages", []) if p.rstrip("/") and not p.endswith(".html")]
    return seiten[0] if seiten else ""


def _mehr_laden(shop, res, page, bc, label, sfx):
    """19: Klick auf „Mehr laden“ (.js-load-next) in einer Kategorie lädt weitere Artikel nach."""
    path = _listing_pfad(shop, bc)
    if not path:
        return
    url = shop.url(path)
    nr, name = "19" + sfx, "„Mehr laden“ funktioniert"
    box = _jsel(shop, "product_box", ".productBox")
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)
        btn = _sichtbare(page, _sel(bc, "mehr_laden"), 4)
        if not btn:
            res.step(nr, f"{name} ({label})", None, "kein „Mehr laden“-Button in " + path)
            return
        vorher = page.locator(box).count()
        btn[0].scroll_into_view_if_needed()
        btn[0].click()
        page.wait_for_function("([s, n]) => document.querySelectorAll(s).length > n", arg=[box, vorher], timeout=15000)
        nachher = page.locator(box).count()
        res.step(nr, f"{name} ({label})", True, f"{vorher} → {nachher} Artikel nach Klick")
    except Exception as e:  # noqa: BLE001
        _fail(res, nr, name, label, url, e, "„Mehr laden“ lädt keine weiteren Artikel",
              "Kategorie öffnen und „Weitere Produkte laden“ klicken. Agentur: Listing-JS prüfen.", page=page)


def _suche_test(shop, res, page, bc, label, sfx):
    """Suchfeld im Kopf (Formular cl=search, Feld searchparam) liefert Treffer; Newsletter-Anmeldung im Footer vorhanden
    (wird nicht abgeschickt). Kein eigener Journey-Schritt (Suche = Schritt 04 der stündlichen Journey)."""
    url = shop.url(shop.locale + "/")
    term = ((shop.cfg.get("journey") or {}).get("search_terms") or ["sneaker"])[0]
    box = _jsel(shop, "product_box", ".productBox")
    fehler = None
    for versuch in range(2):
        try:
            _gehe(page, url, bc)
            _bereit(page, bc)
            if versuch == 0 and sfx == "d":
                nl = page.evaluate("""() => {
                  const f = [...document.querySelectorAll('footer form, #footer form, .footer form, form')]
                    .find(f => /newsletter/i.test((f.action || '') + ' ' + f.className + ' ' + f.id) && f.querySelector('input[type=email], input[name*=mail]'));
                  if (f) return 'Formular';
                  return document.querySelector('a[href*="newsletter"]') ? 'Link' : '';
                }""")
                if nl:
                    res.ok("Kaufprozess & Usability", f"Newsletter-Anmeldung im Footer vorhanden ({nl})")
                else:
                    res.add("NIEDRIG", "Kaufprozess", "Newsletter-Anmeldung im Footer fehlt", url,
                            "Weder Newsletter-Formular noch Link auf /newsletter/ auf der Startseite gefunden.",
                            "Footer prüfen: Newsletter-Anmeldung (Formular oder Link) sollte auf jeder Seite stehen.")
            feld = page.locator(_sel(bc, "suche_feld")).first
            if not feld.is_visible():
                tg = _sichtbare(page, _sel(bc, "suche_toggle"), 4)
                if not tg:
                    raise RuntimeError("Such-Symbol im Kopf nicht sichtbar")
                tg[0].click()
                feld.wait_for(state="visible", timeout=5000)
            feld.fill(term)
            with page.expect_navigation(wait_until="load", timeout=30000):
                feld.press("Enter")
            n = page.locator(box).count()
            if "searchparam" not in page.url and "cl=search" not in page.url and n == 0:
                raise RuntimeError(f"Suche führt nicht zur Trefferseite ({urlparse(page.url).path})")
            if n == 0:
                raise RuntimeError(f"Suche nach „{term}“ zeigt keine Treffer")
            res.ok("Kaufprozess & Usability", f"[{label}] Suche im Kopf: „{term}“ → {n} Treffer")
            return
        except Geblockt:
            res.stats["browser_geblockt"] = res.stats.get("browser_geblockt", 0) + 1
            return
        except Exception as e:  # noqa: BLE001
            fehler = e
            if versuch == 0:
                page.wait_for_timeout(int(1000 * bc.get("wiederholung_warten_s", 25)))
    kurz = str(fehler).split("Call log")[0].strip()[:150]
    res.add("HOCH", "Suche", f"[{label}] Suche im Kopf funktioniert im Browser nicht", url,
            (kurz + " (auch im 2. Versuch) · " + _diagnose(page))[:400],
            "Selbst testen: Lupe im Kopf anklicken, Suchbegriff eingeben, Enter. Agentur: Such-JS/-Formular prüfen.")


def _testartikel_url(shop, bc):
    pdp = bc.get("buy_test_pdp")
    return shop.url(pdp) if pdp else None


def _wishlist_test(shop, res, page, bc, label, sfx):
    """23: Herz (Merkliste) auf der Produktseite; 25: Merkliste-Seite zeigt den Artikel, Entfernen leert sie.
    Gäste haben eine vorläufige Merkliste (nrMyFavs), /mein-merkzettel/ braucht dagegen ein Login."""
    url = _testartikel_url(shop, bc)
    if not url:
        return
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)
        btn = _sichtbare(page, _sel(bc, "merkliste_knopf"), 6)
        if not btn:
            raise RuntimeError("Merkliste-Herz auf der Produktseite nicht sichtbar")
        btn[0].scroll_into_view_if_needed()
        btn[0].click()
        page.wait_for_selector(_sel(bc, "merkliste_aktiv"), state="attached", timeout=10000)
        res.step("23" + sfx, f"Auf den Merkzettel legen ({label})", True, "Herz aktiv, Artikel auf der Merkliste")
    except Exception as e:  # noqa: BLE001
        _fail(res, "23" + sfx, "Auf den Merkzettel legen", label, url, e, "Merkliste-Herz auf der Produktseite funktioniert nicht",
              "Selbst testen: Herz auf der Produktseite anklicken. Agentur: Merkliste-Modul (nrMyFavs) prüfen.", "MITTEL", page=page)
        return
    wl = shop.url(bc.get("merkliste_url", "/index.php?cl=nrMyFavs_ListController"))
    art, weg = _sel(bc, "merkliste_artikel"), _sel(bc, "merkliste_entfernen")
    try:
        _gehe(page, wl, bc)
        _bereit(page, bc)
        page.wait_for_selector(art, state="visible", timeout=15000)
        vorher = len(_sichtbare(page, weg, 20))
        if not vorher:
            raise RuntimeError("Merkliste zeigt keinen Entfernen-Knopf")
        for _ in range(4):
            knopf = _sichtbare(page, weg, 20)
            if not knopf:
                break
            knopf[0].click(timeout=5000)
            _bestaetigen(page, bc)
            page.wait_for_timeout(2000)
        _gehe(page, wl, bc)
        page.wait_for_timeout(1500)
        rest = len(_sichtbare(page, art, 20))
        if rest:
            raise RuntimeError(f"nach dem Entfernen noch {rest} Artikel auf der Merkliste")
        res.step("25" + sfx, f"Merkzettel zeigen und Artikel entfernen ({label})", True, "Artikel sichtbar, nach Entfernen leer")
    except Exception as e:  # noqa: BLE001
        _fail(res, "25" + sfx, "Merkzettel zeigen und Artikel entfernen", label, wl, e,
              "Merkliste: Artikel wird nicht angezeigt oder lässt sich nicht entfernen",
              "Merkliste selbst testen (Herz → „Zur Merkliste“ → Papierkorb). Agentur: Merkliste-Modul prüfen.", "MITTEL", page=page)


KORB_JS = """(s) => Math.max(0, ...[...document.querySelectorAll(s)].map(e => parseInt((e.innerText || e.textContent || '').replace(/\\D/g, '')) || 0))"""


def _korb_leeren(page, shop, bc):
    """Testkorb notfalls über das Warenkorb-Formular leeren (Menge 0 = entfernen, wie im Shop vorgesehen)."""
    try:
        if "/warenkorb" not in page.url:
            _gehe(page, shop.url(oxid_url(shop, "warenkorb") or "/warenkorb/"), bc)
        if page.locator("form#basket_form input[name$='[am]']").count():
            with page.expect_navigation(wait_until="load", timeout=30000):
                page.evaluate("""() => { const f = document.querySelector('form#basket_form');
                  f.querySelectorAll("input[name$='[am]']").forEach(i => i.value = 0); f.submit(); }""")
    except Exception:  # noqa: BLE001
        pass


def _buy_test(shop, res, page, bc, label, sfx):
    """15: Größe wählen + Klick auf „In den Warenkorb“ → Mini-Warenkorb zählt hoch;
    24: im Warenkorb /warenkorb/ per „Entfernen“ wieder löschen."""
    url = _testartikel_url(shop, bc)
    if not url:
        return
    groesse = _jsel(shop, "size_available", "a.selectval[data-selection-id]")
    zaehler = _sel(bc, "korb_zaehler")
    try:
        _gehe(page, url, bc)
        _bereit(page, bc)
        sizes = _sichtbare(page, groesse, 40)
        if not sizes:   # Mobil: Größen ggf. im Offcanvas „Bitte Größe wählen“
            tg = _sichtbare(page, _sel(bc, "groesse_offcanvas"), 4)
            if tg:
                tg[0].click()
                page.wait_for_timeout(1200)
                sizes = _sichtbare(page, groesse, 40)
        if not sizes:
            res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", None,
                     "Testartikel hat im Browser keine lieferbare Größe (Testartikel prüfen)")
            return
        gr = (sizes[0].inner_text() or "").strip()[:8]
        vorher = page.evaluate(KORB_JS, zaehler)
        sizes[0].click()
        page.wait_for_selector(groesse.split(",")[0].strip() + ".active, .selectval.active", state="attached", timeout=10000)
        page.wait_for_timeout(1200)   # Variante wird per Ajax nachgeladen
        knopf = _sichtbare(page, _sel(bc, "warenkorb_knopf"), 4)
        if not knopf:
            knopf = [b for b in _sichtbare(page, "form.js-oxProductForm button", 12) if "warenkorb" in (b.inner_text() or "").lower()]
        if not knopf:
            raise RuntimeError("Button „In den Warenkorb“ nach Größenwahl nicht sichtbar")
        knopf[0].click(timeout=10000)
        # Offcanvas mit Größen (Mobil) statt Warenkorb? Dann dort die Größe wählen
        page.wait_for_timeout(800)
        if page.evaluate(KORB_JS, zaehler) <= vorher:
            offen = _sichtbare(page, "#js-variants-offcanvas " + groesse.split(",")[0].strip(), 20)
            if offen:
                offen[0].click()
        page.wait_for_function("([s, n, f]) => Math.max(0, ...[...document.querySelectorAll(s)].map(e => parseInt((e.innerText || e.textContent || '').replace(/\\D/g, '')) || 0)) > n"
                               " || [...document.querySelectorAll(f)].some(e => e.offsetWidth > 0)",
                               arg=[zaehler, vorher, _sel(bc, "korb_flyout")], timeout=15000)
        nachher = page.evaluate(KORB_JS, zaehler)
        res.ok("Kaufprozess & Usability", f"[{label}] Warenkorb-Button funktioniert (Mini-Warenkorb {vorher} → {nachher})")
        res.stats[f"atc_{label.lower()}"] = 1
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", True,
                 f"Größe {gr} gewählt, Mini-Warenkorb {vorher} → {nachher}")
    except Geblockt:
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", None, GEBLOCKT_TXT)
        res.stats["browser_geblockt"] = res.stats.get("browser_geblockt", 0) + 1
        return
    except Exception as e:  # noqa: BLE001
        kurz = str(e).split("Call log")[0].strip()[:160]
        res.add("KRITISCH", "Kaufprozess", f"[{label}] Klick auf 'In den Warenkorb' funktioniert im Browser nicht",
                url, (kurz + " · " + _diagnose(page))[:400],
                "Sofort selbst testen (Desktop + Handy): Größe wählen, „In den Warenkorb“. Häufig: JS-Fehler nach Modul-/Theme-Update.")
        res.stats[f"atc_{label.lower()}"] = 0
        res.step("15" + sfx, f"Klick auf „In den Warenkorb“ ({label})", False,
                 "Mini-Warenkorb zählt nach dem Klick nicht hoch: " + kurz.replace("Timeout", "Zeitüberschreitung")[:100])
        try:
            os.makedirs("reports", exist_ok=True)
            page.screenshot(path=f"reports/buytest_fail_{label}.png", full_page=False)
        except Exception:  # noqa: BLE001
            pass
        _korb_leeren(page, shop, bc)
        return
    cart = shop.url(oxid_url(shop, "warenkorb") or "/warenkorb/")
    zeile = _jsel(shop, "cart_item", ".basket-itemrow, .js-cartitem").split(",")[0].strip()
    try:
        _gehe(page, cart, bc)
        _bereit(page, bc)
        vorher = page.locator(zeile).count()
        if vorher == 0:
            raise RuntimeError("Warenkorb-Seite zeigt den Artikel nicht")
        weg = _sel(bc, "korb_entfernen")
        if not _sichtbare(page, weg, 6):
            raise RuntimeError("kein „Entfernen“ im Warenkorb sichtbar")
        for _ in range(6):
            if page.locator(zeile).count() == 0:
                break
            knopf = _sichtbare(page, weg, 6)
            if not knopf:
                break
            knopf[0].click(timeout=5000)
            _bestaetigen(page, bc)   # „Wirklich entfernen?“ → Entfernen
            page.wait_for_timeout(2500)
            try:
                page.wait_for_load_state("load", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
        rest = page.locator(zeile).count()
        if rest:
            raise RuntimeError(f"nach dem Entfernen noch {rest} Artikel im Warenkorb")
        res.step("24" + sfx, f"Artikel aus dem Warenkorb entfernen ({label})", True, f"{vorher} Position(en) entfernt, Warenkorb leer")
    except Exception as e:  # noqa: BLE001
        _fail(res, "24" + sfx, "Artikel aus dem Warenkorb entfernen", label, cart, e,
              "Artikel lässt sich im Warenkorb per Klick nicht entfernen",
              "Selbst testen: Warenkorb → „Entfernen“ → Sicherheitsabfrage bestätigen. Falls der Artikel bleibt: Agentur.",
              "MITTEL", page=page)
        _korb_leeren(page, shop, bc)   # Testkorb trotzdem leeren


def _pagespeed(shop: Shop, res: Result, bc: dict | None = None):
    """Google PageSpeed Insights (mobil) für Startseite, Kategorie und Produktseite. Mit PSI_API_KEY zuverlässig,
    ohne Schlüssel nur ein Versuch (Google drosselt anonyme Abfragen)."""
    key = os.environ.get("PSI_API_KEY")
    pc = shop.cfg.get("pagespeed", {})
    kat = (pc.get("urls") or [shop.locale + "/", ""])[1] if len(pc.get("urls") or []) > 1 else ""
    pdp = (bc or {}).get("buy_test_pdp") or ""
    seiten = [("G01", "Startseite", shop.locale + "/"), ("G02", "Kategorie", kat), ("G03", "Produktseite", pdp)]
    domain_stat: dict = {}
    for cid, typ, path in seiten:
        if not path:
            res.check(cid, None, "keine Seite konfiguriert")
            continue
        url = shop.url(path)
        params = {"url": url, "strategy": "mobile", "category": "performance"}
        if key:
            params["key"] = key
        try:
            r = requests.get("https://www.googleapis.com/pagespeedonline/v5/runPagespeed", params=params, timeout=120)
            data = r.json()
        except Exception as e:  # noqa: BLE001
            res.check(cid, None, f"Google-Abfrage fehlgeschlagen ({type(e).__name__})")
            continue
        if "error" in data:
            res.check(cid, None, ("Google hat die Abfrage abgelehnt (ohne Schlüssel gedrosselt): Secret PSI_API_KEY anlegen"
                                  if not key else "Google-Fehler: " + str(data["error"].get("message", ""))[:120]))
            continue
        le = data.get("loadingExperience") or {}
        domain_daten = bool(le.get("origin_fallback"))  # Seite hat zu wenig Besucher -> Google liefert Werte der ganzen Domain
        if not domain_daten and not le.get("metrics"):
            le = {}
        if domain_daten:  # ganze Domain: einmal bewerten (als eigener Befund), nicht der einzelnen Seite anlasten
            le = data.get("originLoadingExperience") or le
        m = le.get("metrics") or {}
        lcp = m.get("LARGEST_CONTENTFUL_PAINT_MS", {}).get("percentile")
        inp = m.get("INTERACTION_TO_NEXT_PAINT", {}).get("percentile")
        cls = m.get("CUMULATIVE_LAYOUT_SHIFT_SCORE", {}).get("percentile")
        fcp = m.get("FIRST_CONTENTFUL_PAINT_MS", {}).get("percentile")
        ttfb = m.get("EXPERIMENTAL_TIME_TO_FIRST_BYTE", {}).get("percentile")
        lh = data.get("lighthouseResult") or {}
        a = lh.get("audits", {})
        score = ((lh.get("categories") or {}).get("performance") or {}).get("score")
        score = round(score * 100) if score is not None else None
        lab_lcp = (a.get("largest-contentful-paint") or {}).get("numericValue")
        lab_tbt = (a.get("total-blocking-time") or {}).get("numericValue")
        lab_fcp = (a.get("first-contentful-paint") or {}).get("numericValue")
        lab_srv = (a.get("server-response-time") or {}).get("numericValue")
        lab_cls = (a.get("cumulative-layout-shift") or {}).get("numericValue")
        if score is not None:
            res.stats[{"G01": "psi_start", "G02": "psi_kategorie", "G03": "psi_produkt"}[cid]] = score

        def _schlecht(l, i, c):
            b = []
            if l is not None and l / 1000 > pc.get("lcp_s", 2.5):
                b.append(f"LCP {l / 1000:.1f} s")
            if i is not None and i > pc.get("inp_ms", 200):
                b.append(f"INP {i} ms")
            if c is not None and c > pc.get("cls", 0.1):
                b.append(f"CLS {c:.2f}")
            return b

        feld_txt, feld_bad, hilfs_txt = "", [], ""
        if lcp is not None or inp is not None:
            c = cls / 100 if cls is not None else None
            feld_bad = _schlecht(lcp, inp, c)
            werte = [f"LCP {lcp / 1000:.1f} s" if lcp is not None else "", f"INP {inp} ms" if inp is not None else "",
                     f"CLS {c:.2f}" if c is not None else ""]
            feld_txt = " · ".join(w for w in werte if w)
            hilfs_txt = " · ".join(w for w in [f"FCP {fcp / 1000:.1f} s" if fcp is not None else "",
                                                f"Server {ttfb / 1000:.2f} s" if ttfb is not None else ""] if w)
            if domain_daten or cid == "G01":
                if not domain_stat.get("fertig"):
                    domain_stat["fertig"] = True
                    if lcp is not None:
                        res.stats["cwv_lcp_s"] = round(lcp / 1000, 2)
                    if inp is not None:
                        res.stats["cwv_inp_ms"] = inp
                    if c is not None:
                        res.stats["cwv_cls"] = round(c, 3)
                    if fcp is not None:
                        res.stats["cwv_fcp_s"] = round(fcp / 1000, 2)
                    if ttfb is not None:
                        res.stats["cwv_ttfb_s"] = round(ttfb / 1000, 2)
                    # Hilfswerte (kein Ranking-Faktor): erklären, ob Langsamkeit vom Server oder vom Frontend kommt
                    hilfe = []
                    if fcp is not None and fcp / 1000 > pc.get("fcp_s", 1.8):
                        hilfe.append(f"FCP {fcp / 1000:.1f} s (Ziel < {pc.get('fcp_s', 1.8)} s)")
                    if ttfb is not None and ttfb / 1000 > pc.get("ttfb_s", 0.8):
                        hilfe.append(f"Server {ttfb / 1000:.2f} s (Ziel < {pc.get('ttfb_s', 0.8)} s): Hosting/Caching prüfen")
                    if hilfs_txt:
                        res.check("G09", "hinweis" if hilfe else True,
                                  (" · ".join(hilfe) if hilfe else hilfs_txt) + f" (Google-Felddaten, 28 Tage, "
                                  f"{'ganze Domain' if domain_daten else 'Startseite'})")
                    res.check("G08", not feld_bad, f"{feld_txt} (Google-Felddaten, letzte 28 Tage, "
                              f"{'ganze Domain' if domain_daten else 'Startseite'})")
                    if domain_daten and feld_bad:
                        res.add("MITTEL", "Core Web Vitals", "Echte Nutzer (ganze Domain, mobil) nicht im grünen Bereich: "
                                + ", ".join(feld_bad), shop.base, "Google-Felddaten, letzte 28 Tage",
                                "Zählt für das Google-Ranking. Mit Agentur angehen: Skripte/Plugins und Bilder reduzieren.")
        lab_txt = " · ".join(w for w in [f"Score {score}/100" if score is not None else "",
                                          f"LCP {lab_lcp / 1000:.1f} s" if lab_lcp is not None else "",
                                          f"FCP {lab_fcp / 1000:.1f} s" if lab_fcp is not None else "",
                                          f"Blockierzeit {round(lab_tbt)} ms" if lab_tbt is not None else "",
                                          f"Server {lab_srv / 1000:.2f} s" if lab_srv is not None else "",
                                          f"CLS {lab_cls:.2f}" if lab_cls is not None else ""] if w)
        teile = [f"Google-Test: {lab_txt}"] if lab_txt else []
        if feld_txt and domain_daten:
            teile.append("Echte Nutzer: zu wenig eigene Besucher, Werte des ganzen Shops siehe G08/G09")
        elif feld_txt:
            teile.append(f"Echte Nutzer ({'ganze Domain' if domain_daten else 'diese Seite'}, 28 Tage): {feld_txt}"
                         + (f" · {hilfs_txt}" if hilfs_txt else ""))
        detail = " | ".join(teile)
        # Bewertung der Seite: eigene Nutzerdaten, wenn Google welche hat, sonst der Google-Score
        if feld_txt and not domain_daten:
            ok = not feld_bad
            grund = ", ".join(feld_bad)
        elif score is not None:
            ok = score >= pc.get("score_min", 50)
            grund = f"Google-Score {score}/100"
        else:
            res.check(cid, None, detail or "keine Werte von Google")
            continue
        res.check(cid, ok, detail)
        if not ok:
            # Eigene Nutzerdaten zählen fürs Ranking (MITTEL); der Google-Score ist eine Labor-Messung mit gedrosseltem Handy (NIEDRIG)
            res.add("MITTEL" if feld_txt and not domain_daten else "NIEDRIG", "Core Web Vitals", f"{typ} mobil langsam: {grund}",
                    url, detail[:300], "Bilder (WebP/AVIF, feste Maße), Skripte/Plugins reduzieren. Mit Agentur priorisieren.")
        else:
            res.ok("Performance", f"Ladezeit ok: {path} ({grund or 'Werte im grünen Bereich'})")
