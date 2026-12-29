# storefront

The customer shop, the business portal, the KYC agent and the night negotiator.

- **Owner:** B
- **Port:** 8011, schema `storefront`. Browsers reach it only through nginx in `web`, which adds the `X-User-*` headers.
- **Endpoints:** `docs/spec/03-http-apis.md`. **Why it works this way:** D49 to D53 in `docs/spec/06-decisions.md`.

| File | What it does |
|---|---|
| `ids.py`, `documents.py` | number formats and check digits; reading text from PDFs and photos (Tesseract) |
| `kyc.py` | the checks and the agent's advice; a manager decides |
| `window.py` | the two daily windows, and opening one by hand |
| `stock.py`, `orders.py` | prices, packs, and orders as sales in inventory |
| `negotiator.py`, `llm.py` | the counter-offers (code) and their wording (model, or fixed words without a key) |

To show the business side outside its hours, a manager opens a window on the Businesses page.
