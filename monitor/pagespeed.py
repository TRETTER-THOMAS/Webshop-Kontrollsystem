"""Google PageSpeed Insights ohne eigenen Browser (für den Lesemodus).
Die Messung macht Google von seinen eigenen Servern aus: 3 Abrufe am Tag, kein Testbrowser beim Shop.
Seiten: Startseite, pagespeed.urls[1] (Kategorie) und der erste lieferbare Testartikel (Produktseite)."""
from __future__ import annotations

from .core import Result, Shop


def run(shop: Shop) -> Result:
    from .browser import _pagespeed
    res = Result("pagespeed")
    bc = dict(shop.cfg.get("browser") or {})
    if not bc.get("buy_test_pdp"):
        try:
            from .categories import besucher_session
            from .journey import testartikel
            live = [t for t in testartikel(shop, besucher_session(shop)) if not t.get("fehler")]
        except Exception:  # noqa: BLE001 – ohne Testartikel nur Startseite und Kategorie messen
            live = []
        if live:
            bc["buy_test_pdp"] = live[0]["path"]
    _pagespeed(shop, res, bc)
    return res
