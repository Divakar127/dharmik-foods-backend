# Dharmik Foods backend

Independent FastAPI service for the customer storefront and staff warehouse. MongoDB storage is restricted to the **DharmicFoods** database; the database embedded in the connection URI is ignored. No frontend checkout is required to run this service.

## Setup

For Docker and Azure container settings, see [DOCKER.md](DOCKER.md).

Requires Python 3.11+ and MongoDB Atlas or a replica set supporting transactions. From this repository:

```powershell
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Configure `MONGODB_URI` privately in `.env`. Keep `DATABASE_NAME=DharmicFoods` and `DATABASE_BACKEND=mongodb`. Generate a staff key locally:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Set that value as `WAREHOUSE_API_KEY` in this service's `.env` and the warehouse application's `.env.local`. Keep secrets out of source control and logs. On macOS/Linux, replace `.venv/Scripts/python.exe` with `.venv/bin/python`.

```powershell
.venv/Scripts/python.exe -m app.seed
.venv/Scripts/python.exe -m app.seed_experience
.venv/Scripts/python.exe -m app.seed_delivery
.venv/Scripts/python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

The explicit seeds populate missing sample products and initialize empty delivery settings. They preserve existing edits and configured delivery settings; no PIN codes are granted delivery automatically. Sample product metadata and prices require business review before sale. Enter actual served PIN codes in Warehouse → Pantry → Delivery before accepting orders.

Warehouse delivery saves use `POST /api/v1/warehouse/delivery` with `X-Warehouse-Key`. Fetch the current version with GET, then post the complete allowed list:

```json
{"version": 1, "enabled": true, "areas": [{"pincode": "641005", "label": "Served locality", "enabled": true}]}
```

This replaces the complete list and increments the version. Unlisted, disabled or globally paused PIN codes are unavailable, including at order creation. Invalid/duplicate PIN codes return 422; stale versions return 409. PUT remains available for existing clients and MCP. The warehouse UI proxies POST through `/api/warehouse/delivery` using its authenticated staff session.

- Health: http://localhost:8000/health
- Interactive API specification: http://localhost:8000/docs
- OpenAPI JSON: http://localhost:8000/openapi.json

## APIs and persistence

Public catalog endpoints expose published products, categories, search suggestions, About Us, homepage campaigns and delivery checks. Staff endpoints under `/api/v1/warehouse` require `X-Warehouse-Key` and provide product CRUD, audit, customers, orders, dashboard, merchandising and delivery controls. Use the OpenAPI specification for request schemas and routes.

MongoDB stores products, SKU counters, metadata, audit history, media, pages, users, sessions, OAuth state, carts, orders and newsletter subscriptions. Product and order operations use transactional updates, decimal prices, version checks and server-side validation. Customer APIs use separate session/cart tokens; warehouse credentials never belong in the storefront.

## Configuration

See `.env.example`. For deployed services set `CORS_ORIGINS` to the storefront and warehouse origins, use HTTPS, and run without `--reload`. Google OAuth requires `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `GOOGLE_REDIRECT_URI` matching the storefront callback. Phone numbers are collected; SMS verification is not implemented.

Local uploads use `storage/uploads` and require persistent storage in deployment. For Azure set `MEDIA_STORAGE=azure`, `AZURE_STORAGE_CONNECTION_STRING`, `AZURE_MEDIA_CONTAINER` and `AZURE_MEDIA_PUBLIC_BASE_URL`. Use a public HTTPS delivery URL without SAS credentials; provision the container's public delivery permissions separately. Runtime uploads, database files and local secrets are intentionally ignored by Git.

Billing creates unpaid orders. Payments, stock reservation, dispatch and multi-tenant isolation remain future work. A local MCP adapter and a hosted partner MCP endpoint are available; see below.

## Local MCP adapter

The MCP dependencies are part of `requirements.txt` and need Python 3.11+ (Docker and CI use 3.12):

```powershell
.venv/Scripts/python.exe -m pip install -r requirements-mcp.txt
.venv/Scripts/python.exe mcp_server.py
```

This is a stdio server: an MCP host launches it and communicates through stdin/stdout. It does not open another HTTP port. Keep the FastAPI backend running separately. Use `mcp.config.example.json` as a host configuration example and replace both absolute paths. The entry point works from any working directory. Settings load privately from `backend/.env`, with process environment variables taking precedence.

| Setting | Default | Purpose |
| --- | --- | --- |
| `MCP_API_BASE_URL` | `http://127.0.0.1:8000` | Existing API origin; remote origins require HTTPS |
| `MCP_ENABLE_STAFF` | `false` | Register staff tools using `WAREHOUSE_API_KEY` |
| `MCP_ENABLE_WRITES` | `false` | Register product and pantry mutations; requires staff mode |

Public tools: `search_products`, `get_product`, `catalog_options`, `check_delivery`.
Staff tools: `get_warehouse_product`, `list_inventory`.
Optional write tools: `create_product`, `update_product`, `delete_product`.

### Warehouse pantry tools

The pantry adapter covers the same dashboard, customers, homepage banners and delivery sections as `/pantry` in the warehouse app. All pantry tools require `MCP_ENABLE_STAFF=true` and a valid `WAREHOUSE_API_KEY`; credentials load from the backend environment and are never supplied as tool arguments.

| Tool | Behavior |
| --- | --- |
| `get_pantry_dashboard` | Seven-day IST metrics, customer/cart/stock counts, prepared bills and paid totals |
| `search_pantry_customers` | Search by name/email/phone, 20 customers per page; includes private contact details |
| `get_pantry_homepage` | Complete ordered slide list, including hidden slides, dimensions, interval and version |
| `get_pantry_delivery` | Global delivery status, all PIN code areas and version |
| `get_pantry_delivery_preset` | Read Coimbatore suggestions without applying them |
| `get_pantry_media_config` | Upload byte limit and storage configuration status |
| `update_pantry_homepage` | Replace homepage settings with existing banner URLs; requires writes enabled |
| `update_pantry_delivery` | Replace delivery settings; requires writes enabled |

To use pantry reads, set `MCP_ENABLE_STAFF=true` in the MCP host's environment, keeping `MCP_ENABLE_WRITES=false`. Restart the host's MCP connection after changing settings. To permit saves, set both flags to `true`. The write flag also enables the existing product write tools. This adds tools to the local stdio server; it does not install or connect that server to an MCP host automatically.

For banner edits, fetch `get_pantry_homepage`, modify the returned document and send the complete settings to `update_pantry_homepage`. Retain hidden slides, unchanged dimensions and interval. The ordered slide list controls banner order; at least one slide must remain enabled. Image files can be uploaded through the warehouse UI, then referenced by their returned URL in MCP; this adapter does not upload files.

For delivery changes, fetch `get_pantry_delivery`, retain every area to keep and send the complete document to `update_pantry_delivery`. `enabled=false` pauses delivery globally; disabling one area affects that PIN only. Enabling delivery requires at least one enabled area and duplicate PIN codes are rejected. Fetching the preset does not replace coverage.

Both saves require the current version. A stale save returns HTTP 409 without overwriting concurrent changes. Reload and review the changes before retrying. Existing API schemas validate MCP inputs too, including safe banner URLs, store-only links, dimensions, intervals, unique slides and PIN codes. Pantry backend routes require MongoDB; they return HTTP 503 on the offline SQLite backend.

Every operation calls the existing API, retaining publication rules, staff authentication, validation, transactions, audit records and version conflicts. Credentials are never model arguments. Public requests do not receive the warehouse key. Redirects are rejected. Tool errors expose HTTP status codes without backend response bodies. Update is a full replacement of editable fields; first fetch the staff product and preserve fields that should remain. Update and delete require the current version; on HTTP 409, fetch again and review the concurrent edits before retrying. Create defaults to draft.

Only enable staff mode for trusted local MCP clients. Staff mode exposes private customer contact details through the pantry customer tool. A host with write tools can modify production data using the configured staff identity. Tool annotations and confirmation wording are guidance to hosts, not an authorization control. This adapter covers only the catalog and pantry. Orders, refunds, promotions, customer care, suppliers and settings are in the remote endpoint below, which also runs locally at `http://127.0.0.1:8000/mcp`; prefer it.

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -p test_mcp.py
.venv/Scripts/python.exe -m unittest discover -s tests -p test_mcp_pantry.py
```

The MCP suite uses mock HTTP responses plus a real stdio client and disposable SQLite API for the create/publish/conflict/delete lifecycle; no production data is written. The SDK is the [official MCP Python SDK](https://py.sdk.modelcontextprotocol.io/).

For pantry integration with the real API and disposable `qa_<random>_` MongoDB collections (banner/delivery saves, conflicts, delivery pause and staff authentication):

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -p test_mcp_pantry_mongo.py
```

## Remote MCP for partners

The API also serves a hosted MCP endpoint at `<PUBLIC_API_URL>/mcp` (Streamable HTTP, stateless, JSON responses). Partner companies connect their own agents to it with a per-client API key. Changes they make write to the same MongoDB as the warehouse, so they reach production immediately. The endpoint is mounted only on MongoDB with `REMOTE_MCP_ENABLED=true`. The `mcp` and `httpx` packages are in `requirements.txt`, which needs Python 3.11+.

Staff manage clients on the warehouse **Partner API** page (`/partners`), or through `/api/v1/warehouse/api-clients` and `/api/v1/warehouse/api-activity`:

- Create a client with scopes and a per-minute rate limit (5–600, default 60).
- Issue keys (`dmk_…`). A key is shown once and stored only as a SHA-256 hash. Each client can hold up to 5 active keys.
- Revoke individual keys, or suspend the client to block every key at once.
- Review the activity log, which records every tool call (outcome, target, duration) for 180 days.

Agents send `Authorization: Bearer dmk_…`. Missing or invalid keys get HTTP 401 with OAuth protected-resource metadata at `/.well-known/oauth-protected-resource/mcp`. Claude Code example:

```powershell
claude mcp add --transport http dharmik https://dharmik-foods-api.azurewebsites.net/mcp --header "Authorization: Bearer dmk_..."
```

| Scope | Tools |
| --- | --- |
| any valid key | `whoami`, `search_products`, `get_product`, `catalog_options`, `check_delivery` (shopper view) |
| `catalog:read` | `catalog_guide`, `get_family_profile`, `suggest_placement`, `check_product_draft`, `list_catalog_products`, `get_catalog_product`, `list_inventory`, `list_product_changes`, `list_families`, `get_family`, `get_homepage`, `get_delivery_settings`, `find_catalog_gaps`, `get_stock_alerts`, `list_batches` |
| `products:write` | `edit_products` (any field), `create_product`, `update_product` |
| `inventory:write` | `edit_products` (stock fields), `update_stock`, `receive_batch`, `adjust_batch`, `write_off_expired_batches` |
| `pricing:write` | `edit_products` (price fields), `update_price` |
| `products:delete` | `delete_product` |
| `families:write` | `create_family`, `update_family` |
| `homepage:write` | `update_homepage` |
| `media:write` | `upload_image`, `import_image_from_url`, `create_image_upload`, `get_uploaded_image`, `upload_image_data` |
| `delivery:write` | `edit_delivery_areas`, `update_delivery_settings` |
| `insights:read` | `get_work_queue`, `get_sales_report`, `get_dashboard` |
| `customers:read` | `search_customers`, `get_customer` (private contact details) |
| `orders:read` | `list_orders`, `get_order`, `list_returns`, `trace_batch` (private contact details) |
| `orders:write` | `update_order_status`, `ship_order`, `refresh_order_tracking`, `process_return` (a refund also needs `refunds:write`) |
| `refunds:write` | `cancel_order`, `refund_order`, `retry_refund` |
| `promotions:manage` | `list_promotions`, `create_coupon`, `edit_coupon`, `create_combo`, `edit_combo`, `delete_combo` |
| `support:manage` | `list_reviews`, `moderate_review`, `list_enquiries`, `get_enquiry`, `update_enquiry`, `list_restock_requests`, `close_restock_request` |
| `settings:manage` | `get_store_settings`, `update_store_settings` |
| `vendors:manage` | `list_vendors`, `get_vendor`, `create_vendor`, `update_vendor`, `add_vendor_note` |

**Running the store.** Code in `app/mcp_operations.py`; every tool calls the same service function as the warehouse screen.

- `tools/list` returns only the tools the connection may use. `whoami` lists what else could be granted. The scope is still checked on every call.
- `edit_products` changes only the fields sent, for up to 25 products per call. Each edit is saved separately and reports its own result. Problems a product already had are reported but don't block an unrelated edit.
- `list_catalog_products` returns a short summary unless `detail="full"`.
- Shipping, cancelling, refunding, returns, write-offs, deleting a combo and store settings require `user_confirmation`, the user's own words, which are kept in the activity log. The server can't prove a person said them, so grant `refunds:write` only to connections you trust.
- Order timelines record the connected app for staff. Customers see only the store.
- New scopes are off for existing partners. After ticking them, disconnect and reconnect apps that signed in with OAuth.
- The prompts `daily_check` and `improve_products` guide common work.
- Test with `python -m unittest tests.test_mcp_operations`.

**Existing products.** Code in `app/duplicates.py`. Names are compared by the words that tell items apart, so "Cold Pressed Coconut Oil", "Coconut Oil" and "til oil" / "Gingelly (Sesame) Oil" match; "Virgin Coconut Oil" and other brands do not. When a new product matches, `create_product` saves nothing, lists the existing products and tells the agent to ask its user. The agent then updates the existing product, or repeats the call with `existing_product_decision`:

- `new_pack` must use the same name, brand, family and variety, so it joins the existing product as another size.
- `separate_product` is always saved as a draft, and only the warehouse can publish it beside a product of the same size.
- The same product, brand and size is always refused.

The user's answer is kept in the partner's activity log. The check runs again inside the save transaction, so simultaneous saves cannot both succeed. The warehouse editor shows the same matches through `POST /warehouse/product-matches` and lets staff decide. Test with `python -m unittest tests.test_duplicates`.

**Images from agents.** Code in `app/media_upload.py`. Every route ends in the same code as a warehouse upload: converted to WebP (up to 2000 px), saved to media storage, recorded in the `media` collection. The returned `url` has no expiry; pass it to `create_product` or `update_product`.

- `upload_image`: ChatGPT passes the file itself (`openai/fileParams`), and the server downloads it.
- `create_image_upload`: returns a one-time link (30 minutes, one image). An agent sends the file with `curl -T photo.png "<link>"`, or a person opens the link in a browser. `get_uploaded_image` then returns the permanent url. Claude.ai connectors cannot transfer files, so they use this.
- `import_image_from_url`: copies an image from a public HTTPS link. Private and internal addresses are refused, also after redirects.
- `upload_image_data`: base64, for programs. Models should not write base64 out themselves.

A hosted server (HTTPS `PUBLIC_API_URL`) refuses these uploads until `MEDIA_STORAGE=azure` is configured, because its own disk is wiped on restart. The blob container must allow public read of blobs. Test with `python -m unittest tests.test_media_upload`.

**Catalog-aware product workflow.** Agents get the catalog's structure, not only its fields. The `add_product` prompt and the server instructions walk them through these tools (code in `app/product_guide.py`):

- `catalog_guide` covers:
  - departments, categories with their SKU codes and shopper aisles;
  - what each collection is for;
  - every family and its lens (spectrum bar, grid map, table, plot, tiles, tabs, use chips) and the fields each lens reads;
  - what every field means;
  - the facts an agent must ask a person for instead of inventing: price, stock, ingredients, allergens, origin, best-before, health claims.
- Highlights on the product page are product fields: `good_points` and `avoid_points` (up to 6 of `{icon, title, detail}`), `how_to_use`, and `auto_good_points`. `create_product`, `edit_products` and `check_product_draft` accept them. The store adds more from the label by itself (`src/shared/product-highlights.ts`, identical in the storefront and warehouse). Icon names are `PointIcon` in `app/schemas.py`.
- `get_family_profile` returns, for one family:
  - its two 1–5 scales in the family's own words (for example `flavour_level` = Taste, Light → Bold);
  - its grid fields and the fields a new variety must set;
  - the vocabulary already in use, so new varieties reuse it;
  - every existing variety and pack.
- `suggest_placement` ranks categories and families from words shared with live products, lists similar products and shows what is already in the catalogue. It reports evidence strength (`strong` / `moderate` / `weak` / `none`); the agent decides.
- `check_product_draft` is a dry run that returns:
  - errors and warnings, including fields the family's lens needs (required when publishing), a category that differs from the family's, duplicates, and terms new to the family;
  - questions for the user;
  - the resulting department, aisle and SKU code.

`create_product` and `update_product` run the same review. They refuse errors and return `review_warnings`.

Writes run through the same repository code as the warehouse, so validation, transactions and version checks still apply. A stale `version` returns HTTP 409. Audit events record the actor as `api:<client id>`. After a storefront-visible write (products, families, homepage, delivery), the backend calls the storefront's `/api/revalidate` so shoppers see the change within seconds. The warehouse UI triggers the same refresh. Errors return the HTTP status and detail only; unexpected failures are logged, not returned.

| Setting | Purpose |
| --- | --- |
| `REMOTE_MCP_ENABLED` | Mount `/mcp` (default `true`; MongoDB only) |
| `PUBLIC_API_URL` | Public HTTPS origin of this API, used for OAuth metadata |
| `STOREFRONT_REVALIDATE_URL` | Storefront `https://…/api/revalidate` endpoint; leave empty to disable |
| `STOREFRONT_REVALIDATE_SECRET` | Shared secret (24+ characters), also set on the storefront |

Keys carry production write access. Give each partner only the scopes it needs, and revoke keys when a partnership ends. Vendor-scoped access (own products only) is planned.

### OAuth sign-in for connector screens (Claude.ai, ChatGPT)

Connector screens can't send a custom header, so the same `/mcp` endpoint also acts as an OAuth 2.1 server. A partner adds a custom connector with only the `/mcp` address. The app then:

1. discovers the server (`/.well-known/oauth-protected-resource/mcp`, `/.well-known/oauth-authorization-server`);
2. registers itself (`/register`);
3. opens the Dharmik sign-in page (`/oauth/partner/sign-in`).

On that page the partner approves the connection, either with one of its API keys or with Google. Google works only for emails staff listed under **Google sign-in emails** on the partner. After approval the app exchanges the code with PKCE at `/token`.

- Access tokens (`dma_…`) last one hour. Refresh tokens (`dmr_…`) last 30 days and rotate on every use. Only hashes are stored.
- A connection never gets more than the partner's scopes, and every call rechecks the partner.
- A connection stops working immediately when staff disconnect it, suspend the partner, remove a scope, or revoke the key used to approve it. Staff disconnect it under **Connected apps** in the warehouse.
- Apps may register redirects only on the hosts in `PARTNER_OAUTH_REDIRECT_HOSTS` (HTTPS, including subdomains), or on localhost for desktop agents.
- Each approval is recorded as `connect_app` in the partner's activity.

| Setting | Purpose |
| --- | --- |
| `PARTNER_GOOGLE_SIGN_IN` | Show "Continue with Google" on the sign-in page (default `false`) |
| `PARTNER_OAUTH_REDIRECT_HOSTS` | Comma-separated HTTPS hosts apps may redirect to (default: Claude and ChatGPT domains) |

To turn on Google sign-in:

1. Add `<PUBLIC_API_URL>/oauth/partner/google/callback` as an authorized redirect URI on the existing Google OAuth client (`GOOGLE_CLIENT_ID`).
2. Set `PARTNER_GOOGLE_SIGN_IN=true`.

Shopper and partner Google sign-ins use separate, non-interchangeable states.

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -p test_partner_oauth.py
```

```powershell
.venv/Scripts/python.exe -m unittest discover -s tests -p test_remote_mcp.py
```

## Verification

```powershell
.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
.venv/Scripts/python.exe -m unittest discover -s tests -p test_catalog.py
.venv/Scripts/python.exe -m unittest discover -s tests
```

Catalog tests use disposable SQLite storage and need no database credentials. The full suite also needs MongoDB and uses disposable `qa_<random>_` collections inside DharmicFoods, cleaning up afterward. GitHub Actions runs the offline catalog suite without secrets.

Companion repositories: [Storefront](https://github.com/Divakar127/dharmik-foods-storefront), [Warehouse](https://github.com/Divakar127/dharmik-foods-warehouse). Each has its own install, build and environment setup.


## Business homepage, locations and WhatsApp sign-in

The storefront root `/` is a business introduction. The original shopping experience is at `/shop`; product pages, filters, cart, checkout and existing Google login remain available. Legacy root query links still render the shopping page and old root catalog fragments forward to `/shop`. Homepage history uses the client-confirmed Kannan founder connection and the retail milestones from [T. Thanushgaran’s 2019 interview](https://www.retail4growth.com/viewpoints/health-wellness-have-become-top-priority-categories-584). Those dates describe Sangeetha (1985) and Kannan (1999), not Dharmik’s founding. An optional confirmed Dharmik founding year/history can be set with `BUSINESS_FOUNDED_YEAR` and `BUSINESS_HISTORY` in the storefront environment.

For location selection, set `GOOGLE_MAPS_API_KEY` in `backend/.env`. A key stored as `gMapKey` in the storefront does not configure this separate process; copy it into this backend setting and restart the API after changing environment values. If Google returns `REQUEST_DENIED` or `PERMISSION_DENIED`, check billing, enabled APIs and server-key restrictions in the same Google Cloud project. Enable **Places API (New)** and **Geocoding API**, configure billing, and restrict the server key by API and server IP. It is never sent to the browser. The browser asks for geolocation only after the customer clicks Use my current location. Place search uses a session token shared with Place Details; only required address fields are requested. Resolved Indian PIN codes still pass through the warehouse allowlist. Non-Indian addresses and missing PIN codes are rejected. No radius-based coverage or pickup option is invented. A manual PIN fallback remains available when permissions are denied, a provider fails or the key is not configured. Only the selected PIN is saved locally; returned Google address text and coordinates are not persisted by the app.

Routes: `GET /api/v1/delivery/config`, `GET /api/v1/delivery/places?q=...&session_token=...`, `POST /api/v1/delivery/place` (`place_id`, `session_token`), and `POST /api/v1/delivery/location` (`latitude`, `longitude`). Provider responses never override warehouse delivery availability. Location calls are limited per source IP in shared MongoDB storage. Use HTTPS or localhost for browser geolocation. The delivery modal shows Google attribution for predictions; Google’s terms and privacy policy apply to its location processing.

For Meta WhatsApp Cloud API, configure these server-only values in `backend/.env`:

- `WHATSAPP_ACCESS_TOKEN`: token with WhatsApp messaging permissions.
- `WHATSAPP_PHONE_NUMBER_ID`: registered sender phone ID.
- `WHATSAPP_OTP_TEMPLATE`: an approved **AUTHENTICATION** template with a **COPY_CODE** button, a body code parameter and a five-minute expiration notice.
- `WHATSAPP_TEMPLATE_LANGUAGE`: the approved language, default `en_US`.
- `WHATSAPP_GRAPH_VERSION`: default `v27.0`.
- `WHATSAPP_OTP_SECRET`: independently generated private random secret, at least 32 characters.

For example, generate the secret locally with `.venv/Scripts/python.exe -c "import secrets; print(secrets.token_urlsafe(48))"` and save it privately. Restart the backend after configuring provider credentials. Verify the sender/template with Meta before trying real delivery. No template is registered or provider message sent during the automated tests.

`POST /api/v1/auth/whatsapp/start` accepts an international `phone` and explicit `consent: true`. `POST /api/v1/auth/whatsapp/verify` accepts `phone`, `challenge_id`, six-digit `code` and an optional guest cart token. Codes expire after five minutes, are limited to five verification attempts, and are stored only as keyed hashes. Sending has a 60-second cooldown, a five-request hourly limit per phone and an IP limit. No automatic provider-send retry occurs after an uncertain timeout. A resend invalidates the previous challenge. Verification, challenge consumption, phone identity creation, session creation and guest-cart merging share a MongoDB transaction, preventing replay or partial login when a merge fails.

The storefront proxy injects the guest cart cookie, keeps the session token in a secure HttpOnly cookie and returns only user data to browser JavaScript. Existing Google sign-in stays available. A self-reported phone number on a Google account is never sufficient to link accounts; WhatsApp identities have their own unique verified phone key. Profile phone edits remove verification when the number changes. The existing Google subject index is migrated to a partial unique index so multiple phone-only users can exist. Customer views and order snapshots retain accurate verification status. Account linking is not implemented.

Without valid credentials, these integrations return unavailable states; they never return a fake OTP or simulate verification. Automated tests mock the external providers and use isolated QA MongoDB collections. Run `python -m unittest discover -s tests -p test_location_and_otp.py` for provider payloads, cooldown/attempt/expiry/replay handling, account separation, transactional cart merging, location parsing and warehouse coverage checks.

Reference APIs: [Google Places autocomplete](https://developers.google.com/maps/documentation/places/web-service/place-autocomplete), [Google reverse geocoding](https://developers.google.com/maps/documentation/geocoding/guides-v3/requests-reverse-geocoding), [Meta authentication templates](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/authentication-templates/authentication-templates).


## Razorpay payments

Set `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, and `RAZORPAY_WEBHOOK_SECRET` in `backend/.env`, starting with test credentials. Restart the API after env changes. Only the public key ID is sent to checkout; secrets stay on the backend. All three settings are required before checkout is enabled. Configure **automatic capture** in Razorpay Dashboard.

Register the publicly reachable HTTPS webhook at `https://YOUR-STOREFRONT/api/payments/razorpay/webhook` (or directly at the API's `/api/v1/payments/razorpay/webhook`) with the matching webhook secret. Subscribe to `payment.captured`, `order.paid`, and `payment.failed`. A localhost URL cannot receive gateway webhooks.

Checkout creates an immutable order with server-calculated INR totals, then opens Razorpay Standard Checkout. Unpaid orders can be retried from the customer's order page. Signed browser callbacks are verified against the stored gateway order and fetched payment; only an exact captured amount/currency marks an order paid. Signed webhooks recover settlement after a closed tab or dropped callback. Check payment status also reconciles directly with Razorpay. Callback and webhook replay cannot allocate inventory twice. Failed/authorized attempts never confirm an order, and out-of-order failure notifications cannot undo a payment.

Inventory is allocated in the same MongoDB transaction as settlement. Stock is not held while checkout is open. If stock or warehouse delivery coverage changes during payment, the payment is recorded but fulfillment becomes `review_required`; warehouse staff must resolve fulfillment or issue a refund in Razorpay Dashboard. Refund initiation/reconciliation and dispatch workflows are outside this payment-collection integration. Never dispatch an unpaid or review-required order. The order summary is not a tax invoice.

Run `python -m unittest tests.test_payments -q` from `backend/`. Tests use disposable QA MongoDB collections and mocked Razorpay HTTP calls; no money is moved. Before accepting real payments, complete real Razorpay test-mode success, failure, cancellation, delayed capture, browser-close and webhook-delivery checks with your merchant credentials, then switch the key pair and webhook configuration together to live mode.


## Product offers and card controls

Warehouse product editing includes optional `compare_at_price` (original/MRP), `badge_text` (up to 32 characters), `badge_tone` (`navy`, `green`, `amber`), `show_discount`, `show_stock`, `low_stock_threshold` and `force_sold_out`. The selling `price` remains the amount charged by cart, checkout and Razorpay. The original price must exceed it. `discount_percent` is read-only, calculated by the server and rounded down; empty original prices create no invented offer. Existing products require no migration and retain their price/availability.

The warehouse percentage calculator changes the selling price; it does not create an independent, potentially inconsistent discount. The live card preview shows the resulting labels, crossed-out price and stock messaging. `force_sold_out` keeps physical stock unchanged while disabling buying in the catalog, cart and payment stock checks. Turning it off restores normal availability only if stock, expiry and publishing permit. Stock labels can be hidden without bypassing availability checks. Set the low-stock threshold to zero to hide counts.

Use `python -m unittest tests.test_merchandising -q` for schema, warehouse permissions/versioning, public-card data, sold-out filtering and real cart-price regressions in isolated QA collections.


## Contact enquiries

The storefront `/contact` page accepts guest and signed-in enquiries through `POST /api/v1/contact/enquiries`. Required fields are `submission_id` (a UUID v4 idempotency key), `name`, `email`, `topic`, `subject`, `message` and `consent: true`; `phone` and `order_reference` are optional. Successful submissions return only a public reference and `received` status. Retries with the same key and payload return the same reference. The endpoint validates input and applies shared MongoDB submission limits.

Warehouse staff can use `/enquiries` to search and page through messages, filter New/In progress/Resolved/Spam, and save internal notes. The protected backend routes are `GET /api/v1/warehouse/enquiries`, `GET /api/v1/warehouse/enquiries/{id}` and `PUT /api/v1/warehouse/enquiries/{id}`. Updates require `version`, `status` and `notes`; stale versions return 409 instead of overwriting another operator’s changes. Staff routes require the warehouse key, kept server-side by the warehouse proxy. Saving status or notes does not send an email or WhatsApp reply. Contact details remain staff-only and do not subscribe customers to marketing.

Run `.venv/Scripts/python.exe -m unittest tests.test_enquiries -v` for intake, idempotency, validation, access control, status/notes, stale updates, search and rate-limit tests in disposable MongoDB collections.


## Customer onboarding and insights

Customer identities are stored in the existing `users` collection. A successful WhatsApp OTP verification creates or reuses the account for its verified phone number, merges the guest cart and records one successful sign-in in a single MongoDB transaction. New accounts expose `needs_name: true`; the storefront continues in the same modal and saves the name through authenticated `PATCH /api/v1/auth/name`. Returning customers with a saved name skip that step. Incomplete accounts remain visible to staff, and a name is required before checkout. Updating a name does not change phone verification.

Successful WhatsApp and Google authentications write a `customer_logins` event with customer ID, provider and UTC time, and update the account login counter/last-login time. Session reads and page navigation do not create login events. OTPs, bearer/session tokens and provider credentials are excluded from this history. Older accounts keep their existing last-login timestamp; past individual logins are not reconstructed.

Warehouse `/customers` provides search and pagination; `/customers/{id}` shows verified contact details, recorded sign-ins, active-session/cart counts, paid/prepared order totals and paginated order items/delivery details. The Pantry customer tab uses the same directory. `GET /api/v1/warehouse/customers/{id}?orders_page=1&logins_page=1` is staff-only, as is the existing customer list endpoint. Paid totals count paid orders only.

Run `.venv/Scripts/python.exe -m unittest tests.test_customer_insights tests.test_location_and_otp tests.test_commerce tests.test_experience -v`. Providers are mocked and all test records use disposable MongoDB collection prefixes.


## Product varieties

Each pack or flavour is an independent warehouse product/SKU with its own price, offer, stock and publication status. Set the same optional `variant_group` key (for example `organic-honey`) and a distinct `variant_label` (`250 g`, `500 g`, `Tulsi honey`) on related SKUs. Both fields are required together. Groups support up to 24 options in one category. Existing products remain standalone until an operator explicitly groups them. The warehouse “Add variety” action copies a grouped product into a new draft with zero stock and an automatically assigned new SKU.

Public catalog pagination counts product groups once. Published siblings are returned in `variants`; drafts remain private. Card selection changes the displayed option and adds that exact SKU to the existing cart. SKU searches still select the matched option. Product pages link to all published varieties. Cart and order snapshots retain the selected option label, pack, SKU and price; inventory and payment allocation continue to operate on individual SKU IDs. No customer stock or pricing is invented or automatically migrated.

Verify with `.venv/Scripts/python.exe -m unittest tests.test_varieties tests.test_catalog -v`.

## Order confirmation emails

`app/order_emails.py` emails the customer when an order is confirmed: as soon as a cash-on-delivery order is placed, or when an online payment is verified. If a payment arrives but the order needs store review, the email says the payment was received rather than that the order is confirmed. Unpaid and cancelled orders get no email.

Set `SMTP_HOST`, `SMTP_PORT` (587 or 465), `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_FROM`, optionally `EMAIL_REPLY_TO`, and `STOREFRONT_URL` (the store's public address, for the order link), then restart the API. Use a sender address on a domain verified with the mail provider (SPF and DKIM), or messages are likely to land in spam.

The email is queued on the order inside the transaction that confirms it and sent by a background job, normally within about two minutes. A mail failure never affects the order. Failed sends are retried after 2 minutes, 10 minutes, 1 hour and 6 hours, then marked `failed` in the order's `confirmation_email` field. Emails still unsent after two days are skipped. Run `python -m unittest tests.test_order_emails`; it never connects to a mail server.

## Store operations (orders, shipping, returns, promotions, reviews, lots, analytics)

Staff endpoints live under `/api/v1/warehouse/` (see `app/routers/operations.py`); the warehouse pages are Orders, Returns, Reviews, Promotions & checkout, Inventory & lots and Sales analytics. Everything needs MongoDB and is covered by `tests/test_operations.py`.

- **Order lifecycle**: processing → packed → shipped → out for delivery → delivered, plus cancelled and returned-to-origin (RTO). Every change checks the status staff last saw and is written to the order timeline that customers see. Customers can cancel until an order is packed.
- **Refunds**: Razorpay refunds are recorded as pending first and carry our refund id as the Razorpay `receipt`, so a retry finds an existing refund instead of paying twice. Add `refund.processed` and `refund.failed` to the Razorpay webhook events. Cash-on-delivery refunds are paid outside the store and recorded with a UPI or bank reference.
- **Cash on delivery**: off by default. Turn it on, and set the per-order limit and return window, in Warehouse → Promotions & checkout. COD orders take stock when placed and are marked paid on delivery.
- **Batch lots (FEFO)**: receiving the first lot converts a product's current stock into an `OPENING` lot. From then on stock and best-before come from unexpired lots: direct stock edits are refused with 409, orders draw from the earliest-expiring lot, and each order line records its lots for recall tracing. A background task stops selling expired lots every hour.
- **Shiprocket (optional)**: set `SHIPROCKET_EMAIL` and `SHIPROCKET_PASSWORD` (a Shiprocket *API user*), plus `SHIPROCKET_PICKUP_LOCATION` (a pickup nickname from the Shiprocket panel). For tracking pushes, set `SHIPROCKET_WEBHOOK_TOKEN` and register `<PUBLIC_API_URL>/api/v1/shipping/courier-updates` with that token as the `x-api-key` header. Shiprocket rejects webhook URLs containing its own name, hence the neutral path. Optional default package size: `SHIPPING_DEFAULT_WEIGHT_KG` and `SHIPPING_DEFAULT_{LENGTH,BREADTH,HEIGHT}_CM`. Without these settings, staff enter the courier and AWB by hand.

## Customer retention (slots, rewards, reminders, recommendations)

Covered by `tests/test_growth.py`. All of it is off until staff turn it on in the warehouse.

- **Combo packs and gift boxes** (Warehouse → Combos & gift boxes): a set of products with a percentage saving. A combo has no stock of its own: adding one puts its products in the cart, and every bill takes off the saving for each complete set. A unit counts towards one set only, best saving first. Promo codes and points apply to what is left. `discount` on a cart or order includes `combo_discount`.
- **Gift orders**: the customer adds the recipient's address and mobile number, their own name and a message at checkout. Gifts must be paid online. Couriers get the recipient's number, and the order page in the warehouse shows the message. Check that your courier's label doesn't print prices.
- **"Tell me when it's back"**: customers leave an Indian mobile number or an email address on a sold-out product. They get one message when it can be bought again. Emails need the SMTP settings above. WhatsApp needs `WHATSAPP_RESTOCK_TEMPLATE`, an approved template with one body parameter (the product name) and an optional URL button that gets `products/<id>` appended to your storefront address. Until then, and for any message that fails, Warehouse → Inventory & lots lists who to message by hand. Requests are deleted after 180 days, or 30 days after the message.
- **Delivery slots** (Warehouse → Promotions & checkout): windows with a per-day order capacity, days offered ahead, minimum notice and closed weekdays, in India time. A place is reserved in the same transaction as the order and is given back when the order is cancelled or returned to the store.
- **Reward points and referrals** (Warehouse → Rewards & reminders): points are earned when an order is delivered, used at checkout up to a set share of the bill, returned if that order is cancelled, and taken back in proportion to a refund. Each change is a `loyalty_ledger` entry with a fixed ID, so a repeated event never counts twice. Referral codes can be added only before a customer's first order. Both people get their points when that first order is delivered.
- **Unpaid orders**: an online order left unpaid for 2 hours that holds points or a delivery slot is cancelled so they are released. If the payment arrives later, it is accepted and the order goes to staff review, as before.
- **Buy again and regular orders**: customers can put a past order back in the cart, or ask to be reminded every 7–60 days. A reminder is never an automatic charge. Due reminders show on the account page. They are also sent on WhatsApp when `WHATSAPP_REPEAT_TEMPLATE` is set.
- **Abandoned-cart reminders**: only for signed-in customers who turned on WhatsApp updates on their account page. Each cart gets at most one reminder, and each customer at most one every few days. Needs `WHATSAPP_CART_TEMPLATE`. Orders placed within a week of a reminder are counted as recovered.
- **WhatsApp templates**: create them as *Marketing* (cart) or *Utility* (regular order) templates in Meta Business Manager, in the language set by `WHATSAPP_TEMPLATE_LANGUAGE`. The body takes three parameters: first name, item count or item summary, and cart total or order number. The optional URL button gets `cart` or `orders/<id>` appended to your storefront address. They use the same `WHATSAPP_ACCESS_TOKEN` and `WHATSAPP_PHONE_NUMBER_ID` as sign-in.
- **Frequently bought together**: computed from the last year of confirmed orders, filled up with products from the same category, without other pack sizes of the same product.
- **Background jobs** (`app/jobs.py`): each job takes a lease in the `metadata` collection, so several backend workers do not run it twice.
