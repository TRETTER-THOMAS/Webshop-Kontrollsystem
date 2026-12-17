"""Screenshots der Fundstellen (täglich, im Browser-Lauf)

Für jeden offenen Link-Befund („gefunden auf: …“) öffnet der Monitor die Seite im echten Browser,
sucht den kaputten Link, blättert einen Slider auf die richtige Slide, markiert die Stelle rot
und speichert einen kleinen JPEG-Ausschnitt. Das Bild landet als data:-URL im Tab „Screenshots“
(eine Zelle, < 45.000 Zeichen) – kein Bild-Hosting nötig. Das Dashboard zeigt es direkt am Befund.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
from urllib.parse import urlparse

# OXID-Theme TRE/THO: VCMS-Blöcke (dd-shortcode-nox_image = Bild-Teaser), Produktkacheln (.productBox),
# Slider je nach Widget slick/swiper/owl/Bootstrap-Carousel. Geklonte Slides (Endlos-Slider) werden übersprungen.
CLONE = ".slick-cloned, .swiper-slide-duplicate, .owl-item.cloned"
SLIDE = ".slick-slide, .swiper-slide, .owl-item, .carousel-item"
BOX = ".slick-slide, .swiper-slide, .owl-item, .carousel-item, .dd-shortcode-nox_image, .dd-image-box, .productBox, [class*=dd-shortcode-], .card"

MARK_JS = """(href) => {
  document.querySelectorAll('.sn-mon-mark').forEach(e => e.remove());
  const path = new URL(href, location.origin).pathname.toLowerCase();
  const links = [...document.querySelectorAll('a[href]')].filter(a => {
    try { return new URL(a.getAttribute('href'), location.origin).pathname.toLowerCase().replace(/\\/$/, '') === path.replace(/\\/$/, ''); } catch (e) { return false; }
  }).filter(a => !a.closest('%(clone)s') && a.offsetParent !== null);
  if (!links.length) return null;
  const a = links[0];
  let info = {slider: null};
  const slider = a.closest('.slick-slider, .swiper, .owl-carousel, .carousel');
  if (slider) {
    const slides = [...slider.querySelectorAll('%(slide)s')].filter(s => !s.matches('%(clone)s'));
    const idx = slides.indexOf(a.closest('%(slide)s'));
    const dots = (slider.parentElement || slider).querySelectorAll('.slick-dots button, .swiper-pagination-bullet, .owl-dot, .carousel-indicators [data-slide-to], [class*=dots] button');
    if (idx >= 0 && dots[idx]) dots[idx].click();
    info.slider = idx + 1 + ' von ' + slides.length;
  }
  const box = a.closest('%(box)s') || a;
  box.scrollIntoView({block: 'center'});
  return info;
}""" % {"clone": CLONE, "slide": SLIDE, "box": BOX}

OVERLAY_JS = """(href) => {
  const path = new URL(href, location.origin).pathname.toLowerCase().replace(/\\/$/, '');
  const a = [...document.querySelectorAll('a[href]')].filter(x => !x.closest('%(clone)s') && x.offsetParent !== null).find(x => {
    try { return new URL(x.getAttribute('href'), location.origin).pathname.toLowerCase().replace(/\\/$/, '') === path; } catch (e) { return false; } });
  if (!a) return null;
  const box = a.closest('%(box)s') || a;
  box.style.position = box.style.position || 'relative';
  const m = document.createElement('div'); m.className = 'sn-mon-mark';
  m.style.cssText = 'position:absolute;inset:0;border:6px solid #ea003a;z-index:99999;pointer-events:none';
  const l = document.createElement('div'); l.textContent = 'Link defekt';
  l.style.cssText = 'position:absolute;left:8px;top:8px;background:#ea003a;color:#fff;font:600 14px/1 Helvetica,Arial;padding:6px 10px';
  m.append(l); box.append(m);
  const sec = box.closest('.slick-slider, .swiper, .owl-carousel, .carousel, .row') || box;
  const r = sec.getBoundingClientRect(), b = box.getBoundingClientRect();
  const top = Math.max(0, Math.min(r.top, b.top - 120)), bottom = Math.min(innerHeight, Math.max(b.bottom + 40, Math.min(r.bottom, b.top + 700)));
  return {x: 0, y: top, width: innerWidth, height: Math.max(200, bottom - top)};
}""" % {"clone": CLONE, "box": BOX}


def capture(shop, store, max_bilder: int = 12):
    """Erzeugt Screenshots für offene Link-Befunde und schreibt den Tab „Screenshots“."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("ℹ️  Playwright fehlt – keine Screenshots.")
        return
    befunde = store.read("Befunde")
    ziele = []
    for r in befunde:
        if len(r) < 10 or not str(r[6]).startswith("gefunden auf:") or str(r[1]) not in ("KRITISCH", "HOCH", "MITTEL"):
            continue
        seite = str(r[6]).split(":", 1)[1].split(",")[0].split(" · ")[0].strip()
        ziele.append((str(r[9]), str(r[5]), seite))
    # Sammelbefunde „N tote interne Links“: Fundstellen stehen im Tab Problemseiten (Detail „toter Link → /ziel (…)“)
    stufe = {str(r[9]): str(r[1]) for r in befunde if len(r) >= 10}
    try:
        seiten = store.read("Problemseiten")
    except Exception:  # noqa: BLE001
        seiten = []
    for r in seiten:
        if len(r) < 5 or not str(r[4]).startswith("toter Link → ") or stufe.get(str(r[0])) not in ("KRITISCH", "HOCH", "MITTEL"):
            continue
        ziel = str(r[4])[len("toter Link → "):].rsplit(" (", 1)[0].strip()
        quelle = urlparse(str(r[3])).path or "/"
        ziele.append((str(r[0]), shop.url(ziel), quelle))
    ziele = ziele[:max_bilder]
    rows = []
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if ziele:
        bc = shop.cfg.get("browser", {})
        with sync_playwright() as pw:
            br = pw.chromium.launch()
            ctx = br.new_context(viewport={"width": 1280, "height": 900}, locale="de-DE",
                                 user_agent="Mozilla/5.0 Chrome/131.0 " + shop.ua)
            page = ctx.new_page()
            from .browser import _dismiss_consent
            for fp, ziel, seite in ziele:
                try:
                    page.goto(shop.url(seite), wait_until="load", timeout=45000)
                    _dismiss_consent(page, bc)
                    info = page.evaluate(MARK_JS, urlparse(ziel).path)
                    if info is None:
                        continue
                    page.wait_for_timeout(1200)
                    clip = page.evaluate(OVERLAY_JS, urlparse(ziel).path)
                    if not clip:
                        continue
                    for q in (60, 45, 32, 22):
                        jpg = page.screenshot(type="jpeg", quality=q, clip=clip, scale="css")
                        data = "data:image/jpeg;base64," + base64.b64encode(jpg).decode()
                        if len(data) < 45000:
                            break
                    else:
                        page.set_viewport_size({"width": 800, "height": 900})
                        clip = page.evaluate(OVERLAY_JS, urlparse(ziel).path)
                        jpg = page.screenshot(type="jpeg", quality=30, clip=clip, scale="css")
                        data = "data:image/jpeg;base64," + base64.b64encode(jpg).decode()
                        page.set_viewport_size({"width": 1280, "height": 900})
                    if len(data) < 49000:
                        rows.append([fp, data, seite + (f" · Slide {info['slider']}" if info.get("slider") else ""), stamp])
                except Exception as e:  # noqa: BLE001
                    print(f"⚠️  Screenshot {seite} fehlgeschlagen: {e}")
            br.close()
    store.write_all({"Screenshots": rows})
    print(f"📸 {len(rows)} Screenshot(s) gespeichert.")
