<!-- repo-header -->
# dsd-storefront

Part of Dead Stock Doctor: the whole system, its docs and how to run it are in [dead-stock-doctor/dsd-platform](https://github.com/dead-stock-doctor/dsd-platform).

**In short:**

- The online shop and the business (B2B) portal.
- Businesses register, order packs in the night and morning windows and bargain with the store.
- The B2B agent sets how far the store gives way; code keeps every price above the limit.
- Records the agent's offers and their outcomes for learning (D72).
- Reads receipts with Tesseract OCR.

- **Owner:** Mohammad (B), team `@dead-stock-doctor/team-orchestration`
- **Port:** 8011
- **Image:** `ghcr.io/dead-stock-doctor/dsd-storefront:<git sha>` (and `:main`)

## Endpoints

- `GET /business/catalogue`
- `GET /business/deals`
- `POST /business/deals`
- `POST /business/deals/{deal_id}/accept`
- `POST /business/deals/{deal_id}/offers`
- `GET /business/offers`
- `GET /business/orders`
- `POST /business/orders`
- `GET /business/profile`
- `POST /business/profile`
- `GET /business/requirements`
- `GET /business/window`
- `GET /health`
- `GET /manage/agent-deals`
- `GET /manage/businesses`
- `POST /manage/businesses/{business_id}/decision`
- `GET /manage/documents/{document_id}`
- `GET /manage/orders`
- `POST /manage/orders/{order_id}/collected`
- `PUT /manage/window`
- `POST /shop/add-on`
- `GET /shop/catalogue`
- `GET /shop/orders`
- `POST /shop/orders`

## Run

```sh
docker build -t dsd-storefront . && docker run --env-file .env -p 8011:8011 dsd-storefront
# or the whole system: see dsd-platform (make clone-all && make up)
```

## Test

```sh
uv sync
uv run ruff check .
uv run pytest -q
```

The database tests need Postgres with pgvector: set `DATABASE_URL` and `TEST_DATABASE_URL` to `postgresql+asyncpg://dsd:dsd@localhost:5432/dsd` (CI starts `pgvector/pgvector:pg16`); without them they skip or use SQLite.

<!-- /repo-header -->

# storefront

The customer shop, the business portal, the KYC agent and the night negotiator.

- **Owner:** B
- **Port:** 8011, schema `storefront`. Browsers reach it only through nginx in `web`, which adds the `X-User-*` headers.
- **Endpoints:** `docs/spec/03-http-apis.md`. **Why it works this way:** D53 to D57 in `docs/spec/06-decisions.md`.

| File | What it does |
|---|---|
| `ids.py`, `documents.py` | number formats and check digits; reading text from PDFs and photos (Tesseract) |
| `kyc.py` | the checks and the agent's advice; a manager decides |
| `window.py` | the two daily windows, and opening one by hand |
| `stock.py`, `orders.py` | prices, packs, and orders as sales in inventory |
| `negotiator.py`, `llm.py` | the counter-offers (code) and their wording (model, or fixed words without a key) |

To show the business side outside its hours, a manager opens a window on the Businesses page.
