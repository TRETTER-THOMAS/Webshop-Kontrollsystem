# OXID-Notizen: tretter.com & thomas-schuhe.de

Stand 11.12.2026, lesend erhoben. Beide Shops laufen auf **demselben OXID-Theme** (Theme-Ordner `out/TRE` bzw. `out/THO`, gemeinsame JS-Bundles). Ein Code, zwei Configs (`configs/tretter.yaml`, `configs/thomas.yaml`).
Beispielseiten liegen in `tests/fixtures/` (tretter_home/cat/pdp/cart/search_leer, thomas_home/cat/pdp).

## Allgemein
- Kein Storefront-Präfix: `shop.locale: ""`. Englisch unter `/en/` (nicht überwacht). Keine hreflang-Tags.
- Server-Header `smoxy` (Proxy/CDN). Bot-Schutz unbekannt → User-Agent bei der Agentur freigeben lassen.
- Cookie-Banner: **Usercentrics** (`app.usercentrics.eu/browser-ui/latest/loader.js`, Settings-ID TRETTER `cZm6fhzVn`). UI im Shadow-DOM `#usercentrics-root` (Playwright-CSS-/Text-Selektoren durchdringen offenes Shadow-DOM).
- Tracking: GTM, econda, trbo, Trusted Shops (etrusted), Apple Pay SDK, lightwidget.
- robots.txt: Sitemap-Index `/sitemaps/sitemapIndex_shop_1.xml` (TRETTER, 65 Teil-Sitemaps à 1000 URLs, Produkte inkl. `?varID=`), `/sitemaps/sitemapIndex_shop_2.xml` (THOMAS, 36 Teil-Sitemaps); zusätzlich `/sitemap-filter-categories.xml` (Filter-Landingpages).
- robots.txt sperrt `/warenkorb/`, `/mein-konto/`, `cl=search`, `fnc=tobasket` usw. Das ist korrekt und darf nicht als Fehler gelten.

## URLs (in config.yaml unter `oxid.urls`)
| Zweck | URL |
|---|---|
| Suche | `/index.php?cl=search&searchparam={q}` |
| Warenkorb | `/warenkorb/` |
| Kasse Schritt 2 (Adresse/Login) | `/index.php?cl=user` |
| Login/Konto | `/mein-konto/` |
| Merkzettel | `/mein-merkzettel/` |
| Listing Seite 2 („Mehr laden“) | `<kategorie>?pgNr=1&loadpartial=1` (steht im `data-link` von `.js-load-next`) |
| Sortierung | `<kategorie>?listorderby=article.oxvarminprice&listorder=asc&cl=alist&cnid=…` (Links `a.sortlink`) |

## Listing (Kategorie / Suche)
- Produktkachel: `.productBox` (div, `data-productid`), Link `a.listDetails[href]` bzw. `.product-image a[href]`, Marke `.manufacturer`, Name `.title`, Preis `.price .lead`, Streichpreis `.oldprice`.
- Anzahl: `.js-count-max` (z. B. 862) bzw. Text „862 Produkte“ (`.list-title-count`). 16 Artikel je Seite.
- „Mehr laden“: `.js-load-next[data-link]`.
- SEO-Text: `.categoryDescription`. Breadcrumb: `.breadcrumb` + JSON-LD `BreadcrumbList`.
- Filter: Formular mit `fnc=executefilter`, Felder `attrfilter[<attribut>][]`, z. B. `attrfilter[article.nr_eusize][]=38`. Gruppen `.filter-group-title` (Größe, Farbe, Marke, Produkttyp, …, Preis).
- Suche ohne Treffer: Text „Leider keine Artikel gefunden.“, keine `.productBox`.
- Produkt-URLs enden auf `.html`.

## Produktseite
- Strukturierte Daten nur als **JSON-LD** (`@type: Product`, `offers.price`, `offers.priceCurrency`, `offers.availability`), kein Microdata. `core.microdata_offer()` liest jetzt beides.
- Kaufformular: `form.js-oxProductForm` (POST `index.php`, `cl=details`, `fnc=tobasket`, `aid`, `anid`, `parentid`, `am`, `varselid[0]`).
- Größen: `a.selectval[data-selection-id]` (lieferbar) bzw. `div.selectval.outofstock-variant` (ausverkauft); Größe im `span.selectval-size-label[data-size-eu]`.
- Variante wählen: PDP-URL mit `?varselid[0]=<data-selection-id>` abrufen → im Kaufformular stehen dann `aid`/`anid` der Variante.
- In den Warenkorb (HTTP): alle Felder aus `form.js-oxProductForm` der Varianten-Seite, `am=1`, `fnc=tobasket` → POST `/index.php?` → 302. Getestet am 11.12.2026: Artikel liegt danach im Warenkorb.
- Bilder: `.details-picture img`, Galerie-Bilder `static.tretter.com/out/pictures/...`.
- Weitere Elemente: `.stockFlag`, `.availability`, Button „Reservieren und Abholen“ (Click & Collect, `.nrcnc-tobasket`), Größentabelle `.js-opensizetable`, Merkzettel `.product-to-myfavs`.

## Warenkorb `/warenkorb/`
- Position: `.basket-itemrow` / `.js-cartitem`, Menge `input[name^=aproducts][name$='[am]']`, Entfernen `.js-basket-remove`.
- Formular `#basket_form` (POST, `cl=basket`, `fnc=changebasket`, `stoken`, `aproducts[<id>][aid|basketitemid|override|am]`).
  - Menge ändern: `aproducts[<id>][am]=2`. Entfernen: `aproducts[<id>][remove]=1` (oder `am=0`).
- Gutschein: Formular mit `fnc=addVoucher`, Feld `voucherNr`.
- Summe: `.grandtotal` / `.summary-value`; Versand-Hinweis `.free-shipping`, `.summary-vat-info`.
- Weiter zur Kasse: Formular `cl=user` → `/index.php?cl=user` (Login, Registrierung oder Gast).
- Mini-Warenkorb-Zähler: `.js-minibasketcount`.

## Begriffe
TRETTER = **Stores**, THOMAS = **Boutiquen**. Treueprogramm „Dauerläufer“ (`/dauerlaeufer/`).
