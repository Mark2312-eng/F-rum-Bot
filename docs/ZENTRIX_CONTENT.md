# ZENTRIX Store and Articles

## Public pages

- `/store.html` — published, active catalogue items.
- `/articles.html` — published articles.
- `/article.html?slug=<slug>` — one published article.

The public site reads data from the backend:
- `GET /api/content/products`
- `GET /api/content/articles`
- `GET /api/content/articles/{slug}`

Descriptions and article bodies are plain text. The frontend inserts user-authored content as text, not executable HTML.

## Director management

The closed panel has director-only sections for Store and Articles.

Store:
- Create a catalogue item with a unique URL slug, category, description, price label, image URL, and sort order.
- Hide or show an existing item.

Articles:
- Save a draft with title, slug, excerpt, category, cover image, and body.
- Publish a draft or archive a published article.

Admin API endpoints require a valid `panel_session`, the exact configured `PANEL_ORIGIN`, and the account matching `OWNER_TELEGRAM_ID`. The browser's role or user ID is never accepted as proof of authorization.

## Data model

The backend creates two PostgreSQL tables at startup:
- `zentrix_products`
- `zentrix_articles`

This first release is a catalogue and editorial CMS. It does not process payments, create paid orders, or deliver digital goods. Payment and order workflows should be designed separately after a payment provider and fulfilment rules are selected.
