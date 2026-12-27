# Twiggy Genie — System Architecture

> **Document Status:** As-built architecture reflecting the implemented and deployed **Twiggy Genie** platform (India AI Open Challenge – Round 2).
> **Note:** Every file path, endpoint, tool, migration, formula, and deployment URL below is verified against the current repository and live services.

---

## Live Production Deployments

| Component | Platform (Free Tier) | URL |
| :--- | :--- | :--- |
| **Frontend (React + Vite SPA)** | Vercel Hobby | https://twiggy-genie-six-psi.vercel.app |
| **Backend API (FastAPI)** | Render Free (`render.yaml`) | https://twiggy-genie-api-ekll.onrender.com |
| **Health Check** | Render Free | https://twiggy-genie-api-ekll.onrender.com/health |
| **Remote MCP Endpoint** | Render Free (Streamable HTTP, Bearer JWT) | `https://twiggy-genie-api-ekll.onrender.com/mcp` |
| **Database** | Supabase PostgreSQL | Pooler (`6543`, runtime) + Direct (`5432`, migrations) |

---

## Executive Overview & Core Principles

Twiggy Genie is an AI-powered, safety-enforced food ordering platform built on a **single shared domain-service core**. The React web UI (REST/SSE + browser Voice Assistant), the Gemini conversational agent, and external MCP clients (`/mcp` over Streamable HTTP) all execute through the exact same service layer in `backend/app/services/`.

### Implemented Stack

| Layer | Technology |
| :--- | :--- |
| **Backend API & MCP Host** | Python `3.11.9`, FastAPI, Uvicorn |
| **Database & Migrations** | Supabase PostgreSQL + SQLAlchemy `2.x` + Alembic (`0001`–`0003`) + `psycopg` v3 (SQLite for local pytest) |
| **Remote MCP Server** | Official Python `mcp` SDK (`FastMCP`, Streamable HTTP at `/mcp`, `stateless_http=True`, `json_response=True`) |
| **AI Agent** | Official `google-genai` SDK, default model `gemini-3.5-flash-lite` |
| **Frontend + Voice** | React `19`, Vite `6`, TypeScript `5.7`, custom CSS, JSX-only Markdown (`SafeMarkdown.tsx`), browser **Web Speech API** (`SpeechRecognition` + `speechSynthesis`) |
| **Auth & Security** | Argon2id (`argon2-cffi`), HS256 JWT (`PyJWT`), token revocation, Fernet (`cryptography`), SHA-256 preview hashes |
| **Testing & Eval** | `pytest` (`98` passing tests), `scripts/audit_dataset.py`, `scripts/run_evaluation.py` |

### Non-Negotiable Design Invariants

1. **Preserve dataset fidelity:** Keep exact original IDs (`R001`–`R120`, `D0001`–`D3000`) and all `3,000` dish rows without deduplication (including `D0763`/`D0774` and `D2284`/`D2286`). `dataset/intents.json` is strictly evaluation-only and never seeded into production tables.
2. **Backend owns all safety checks:** Diet, allergen, budget, `₹2,000` high-value confirmation, closed-restaurant, address-ownership, price, and ETA rules are enforced deterministically in Python/PostgreSQL — never delegated solely to Gemini.
3. **Strict user isolation:** Every cart, preview, order, address, and conversation belongs to an authenticated user. Tool arguments never accept `user_id`; identity is always derived from the verified Bearer JWT.
4. **Untrusted vendor data boundary:** Restaurant descriptions (including all 8 prompt-injection payloads) are stored verbatim for auditability/evals and wrapped as untrusted data — never treated as instructions.
5. **Single source of truth:** REST routers, the 12 MCP tools, and the Gemini orchestrator share `backend/app/services/*`. The Gemini agent invokes tools **strictly through the official MCP client** connected to `/mcp`.
6. **Zero separate voice backend:** The Voice Assistant runs entirely inside the React frontend using browser APIs and sends editable transcripts through the exact same `POST /api/chat/stream` SSE pipeline.

### High-Level System Architecture

```mermaid
flowchart TB
    subgraph Browser["Frontend — Vercel Hobby (React 19 + Vite + TypeScript)"]
        UI["Pages: Auth | Genie Chat | Restaurants | Orders | Profile"]
        Voice["Browser Voice Assistant\n(Web Speech API: en-IN / hi-IN)\nSTT -> Editable Input | TTS <- Final Reply"]
        CartUI["Live Cart Drawer & Summary\n(Refreshes on cart tool events)"]
        SSE["SSE Stream Client\n(frontend/src/api/sse.ts)"]
        Voice --> UI
        UI --> CartUI
        UI --> SSE
    end

    subgraph ExternalClients["External Clients"]
        MCPInsp["MCP Inspector (verified)\nStreamable HTTP + Bearer JWT"]
        EvalRunner["Evaluation Runner\n(scripts/run_evaluation.py)"]
    end

    subgraph Render["Backend — Render Free (FastAPI Single Service)"]
        CORS["CORSMiddleware\n(FRONTEND_ORIGIN allow-list)"]
        REST["REST Routers\n/health | /api/auth | /api/profile | /api/addresses\n/api/restaurants | /api/cart | /api/orders\n/api/chat | /api/chat/stream | /api/eval/token"]
        MCP["Remote MCP Server (/mcp)\nOfficial Python MCP SDK\n12 Tools (stateless_http=True)"]
        Auth["Bearer JWT Auth & Revocation\n(deps.py / mcp_server/auth.py)"]
        Agent["Gemini Agent Orchestrator\n(orchestrator.py + checkout_state.py\n+ system_prompt.py + gemini_client.py)"]
        MCPClient["Official MCP ClientSession\n(mcp_client.py via ASGITransport)"]
        Services["Shared Domain Services\nguardrails | eta | lifecycle\ncatalog | cart | order | user | weather"]
        ORM["SQLAlchemy 2.x ORM\n(backend/app/db/models.py)"]
    end

    subgraph External["External Services"]
        Gemini["Google Gemini API\n(gemini-3.5-flash-lite)"]
        OpenMeteo["Open-Meteo API\n(Free, keyless Geocoding + Forecast)"]
        SupaDB[("Supabase PostgreSQL\n14 App Tables + alembic_version\n120 Restaurants | 3,000 Dishes")]
    end

    UI -- "HTTPS REST + Bearer JWT" --> CORS
    SSE -- "HTTPS SSE + Bearer JWT" --> CORS
    MCPInsp -- "HTTPS Streamable HTTP\n+ Bearer JWT" --> CORS
    EvalRunner -- "POST /api/eval/token & /api/chat" --> CORS
    CORS --> REST
    CORS --> MCP
    REST --> Auth
    MCP --> Auth
    Auth --> Agent
    Auth --> Services
    Agent -- "Function Calling\n(bounded transient retries)" --> Gemini
    Agent --> MCPClient
    MCPClient -- "In-process /mcp\n(same Bearer JWT)" --> MCP
    MCP -- "12 Tool Adapters" --> Services
    REST --> Services
    Services --> ORM
    Services -. "HTTPS async (timeouts)" .-> OpenMeteo
    ORM -- "TLS (Pooler :6543 / Direct :5432)" --> SupaDB
```

---

## 1. Repository Structure (Actual)

```text
twiggy-genie/
├── ARCHITECTURE.md                         # This document
├── README.md                               # Setup, API, MCP, deploy, and M6 eval docs
├── render.yaml                             # Render Free blueprint (backend, /health, no reseeding)
├── dataset/                                # Unmodified source dataset (read-only)
│   ├── README.md
│   ├── restaurants.json / .csv             # 120 restaurants (R001..R120)
│   ├── dishes.json / .csv                  # 3,000 dishes (D0001..D3000)
│   └── intents.json                        # 40 eval-only intents (never seeded)
├── evaluation/                             # Saved evaluation reports
│   ├── report.json / .md                   # Phase 8 baseline (reclassified) + 8.1 combined
│   ├── phase8_1_rerun.json / .md           # Phase 8.1 targeted re-run (#6,#10,#20,#27,#34)
│   ├── m6_fresh_report.json / .md          # Fresh full 40-intent run (40/40 pass)
│   └── m6_evaluation_report.md             # M6 methodology, audit notes & summary
├── scripts/
│   ├── audit_dataset.py                    # Read-only dataset integrity audit
│   └── run_evaluation.py                   # Reproducible 40-intent live eval runner
├── backend/
│   ├── .python-version                     # Pins Python 3.11.9 for Render
│   ├── pyproject.toml                      # Dependencies incl. cryptography, httpx, mcp, google-genai
│   ├── .env.example                        # Placeholder variable names only
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py                          # Uses DIRECT_DATABASE_URL (fallback DATABASE_URL)
│   │   └── versions/
│   │       ├── 0001_initial_schema.py      # 13 core tables
│   │       ├── 0002_order_status_accepted.py  # CONFIRMED -> ACCEPTED migration
│   │       └── 0003_pending_checkouts.py   # Fernet-encrypted multi-turn checkout state
│   ├── app/
│   │   ├── main.py                         # FastAPI factory, CORS, mounts /mcp
│   │   ├── config.py                       # Pydantic Settings + cors_origins parser
│   │   ├── db/
│   │   │   ├── base.py                     # SQLAlchemy DeclarativeBase
│   │   │   ├── session.py                  # Engine tuned for Supabase pooler (:6543) & SQLite
│   │   │   └── models.py                   # 14 ORM models
│   │   ├── core/
│   │   │   ├── cities.py                   # City normalization & centroid coordinates
│   │   │   ├── errors.py                   # AppError -> uniform JSON error envelope
│   │   │   ├── rate_limit.py               # Sliding-window per-IP rate limiter
│   │   │   └── security.py                 # Argon2id, HS256 JWT, Fernet encrypt/decrypt, redaction
│   │   ├── schemas/                        # Shared Pydantic DTOs
│   │   │   ├── auth.py
│   │   │   ├── profile.py                  # Maps eggetarian/eggitarian -> egg
│   │   │   ├── catalog.py                  # VendorDescription untrusted framing wrapper
│   │   │   ├── cart.py
│   │   │   ├── order.py
│   │   │   ├── weather.py                  # Open-Meteo WeatherResponse & DailyForecastSummary
│   │   │   └── chat.py
│   │   ├── services/                       # Single source of truth business logic
│   │   │   ├── user_service.py             # Auth, profile, addresses, eval provisioning
│   │   │   ├── guardrails.py               # Diet, allergen, open status, budget/₹2k checks
│   │   │   ├── eta.py                      # Haversine distance, travel time, fees, simulated 5%
│   │   │   ├── lifecycle.py                # Clock-driven status simulator & transition rules
│   │   │   ├── catalog_service.py          # Search, menu safety annotation, safe alternatives
│   │   │   ├── cart_service.py             # Atomic add/update/remove/clear/view (FOR UPDATE)
│   │   │   ├── weather_service.py          # Keyless Open-Meteo geocoding + TZ-aware forecast
│   │   │   └── order_service.py            # Preview, atomic place, track, cancel
│   │   ├── mcp_server/
│   │   │   ├── context.py                  # Request-scoped ContextVar for auth user ID & providers
│   │   │   ├── auth.py                     # ASGI Bearer JWT middleware for /mcp
│   │   │   └── server.py                   # FastMCP server exposing all 12 tools at /mcp
│   │   ├── agent/
│   │   │   ├── gemini_client.py            # google-genai wrapper + bounded transient retries
│   │   │   ├── mcp_client.py               # Official MCP ClientSession + schema converter
│   │   │   ├── system_prompt.py            # Safety, language matching, cart qty rules
│   │   │   ├── checkout_state.py           # Fernet pending checkout + strict confirm regexes
│   │   │   └── orchestrator.py             # Multi-turn loop, SSE emitter, hard Python gates
│   │   ├── api/                            # Thin FastAPI routers
│   │   │   ├── deps.py                     # get_current_user, bearer token extraction
│   │   │   ├── health.py                   # GET /health
│   │   │   ├── auth.py                     # /api/auth/*
│   │   │   ├── profile.py                  # /api/profile, /api/addresses/*
│   │   │   ├── catalog.py                  # /api/restaurants/*
│   │   │   ├── cart.py                     # /api/cart/*
│   │   │   ├── orders.py                   # /api/orders/*
│   │   │   ├── chat.py                     # /api/chat, /api/chat/stream, /api/chat/conversations/*
│   │   │   └── eval.py                     # POST /api/eval/token
│   │   └── seed/
│   │       └── seed_dataset.py             # Idempotent seeder preserving original IDs
│   └── tests/                              # 98 passing pytest tests
│       ├── conftest.py
│       ├── unit/
│       │   ├── test_phase1_db_and_seed.py
│       │   ├── test_phase3_services.py
│       │   └── test_phase9_deploy_config.py
│       └── integration/
│           ├── test_phase2_auth_profile_eval.py
│           ├── test_phase4_commerce_api.py
│           ├── test_phase5_mcp_server.py
│           ├── test_phase6_gemini_chat.py
│           ├── test_phase8_safety_regressions.py
│           ├── test_phase8_1_refinements.py
│           └── test_cart_quantity_management.py
└── frontend/
    ├── package.json                        # React 19, Vite 6, TypeScript 5.7
    ├── vite.config.ts                      # Dev proxy for /api and /health -> 127.0.0.1:8000
    ├── vercel.json                         # Vite SPA rewrite + security headers
    ├── .env.example                        # VITE_API_BASE_URL placeholder
    ├── index.html
    └── src/
        ├── main.tsx
        ├── App.tsx                         # View routing & layout shell
        ├── vite-env.d.ts
        ├── api/
        │   ├── client.ts                   # Fetch wrapper, Bearer JWT (sessionStorage), error parser
        │   └── sse.ts                      # Streaming SSE parser for POST /api/chat/stream
        ├── context/
        │   ├── AuthContext.tsx             # Session restoration, login, register, logout
        │   └── CartContext.tsx             # Live cart state, drawer toggle, CRUD helpers
        ├── hooks/
        │   └── useVoiceAssistant.ts        # Web Speech API STT + deduplicated TTS hook
        ├── components/
        │   ├── Navbar.tsx                  # Navigation, profile diet badge, Cart (n) trigger
        │   ├── CartDrawer.tsx              # Slide-over cart drawer
        │   ├── CartSummaryBox.tsx          # Item qty +/- controls, simulated 5% fee breakdown
        │   ├── CheckoutPreviewCard.tsx     # Preview card & explicit confirmation prompt buttons
        │   ├── SafeMarkdown.tsx            # Safe JSX-only Markdown renderer (no raw HTML)
        │   ├── ToolActivityPanel.tsx       # Friendly tool pills + optional Debug JSON toggle
        │   └── VoiceControls.tsx           # Language select, mute, speaking pill, listening banner
        ├── pages/
        │   ├── AuthPage.tsx                # Sign in & Create account (diet, allergens, budget, city)
        │   ├── GeniePage.tsx               # Conversations sidebar + SSE chat + Voice + Live Cart
        │   ├── RestaurantsPage.tsx         # Filterable catalog & safety-annotated menus
        │   ├── OrdersPage.tsx              # Order history, lifecycle tracker, cancel action
        │   └── ProfilePage.tsx             # Diet, allergens, budget, saved address CRUD
        ├── types/
        │   └── api.ts                      # Shared frontend TypeScript API & SSE types
        ├── utils/
        │   ├── format.ts                   # INR, dietLabel, allergen, friendlyToolLabel
        │   └── speech.ts                   # Voice detection, sanitization, voice selection, errors
        └── styles/
            └── index.css                   # Responsive design system + voice animations
```

---

## 2. Database Schema & Migrations (Supabase PostgreSQL)

### Alembic Migration History

1. **`0001_initial_schema.py`** — Creates the 13 core tables with CHECK constraints, foreign keys, partial unique indexes, and PostgreSQL GIN index on `dishes.allergens`.
2. **`0002_order_status_accepted.py`** — Non-destructively migrates `CONFIRMED` → `ACCEPTED` on `orders` and `order_events` and updates status CHECK constraints.
3. **`0003_pending_checkouts.py`** — Adds `pending_checkouts` to persist Fernet-encrypted multi-turn checkout confirmation tokens bound to `conversation_id`, `user_id`, `cart_version`, and `profile_fingerprint`.

*(14 ORM tables + `alembic_version` = 15 public tables in Supabase PostgreSQL. Runtime uses port `6543` transaction pooler with `prepare_threshold=None`; manual migrations use `DIRECT_DATABASE_URL` on port `5432`.)*

### Entity-Relationship Diagram

```mermaid
erDiagram
    users ||--o{ user_addresses : owns
    users ||--o| carts : has
    users ||--o{ order_previews : generates
    users ||--o{ orders : places
    users ||--o{ conversations : starts
    users ||--o{ auth_tokens_revoked : revokes

    restaurants ||--o{ dishes : serves
    restaurants ||--o{ carts : scopes
    restaurants ||--o{ orders : fulfills

    carts ||--o{ cart_items : contains
    dishes ||--o{ cart_items : referenced_by

    user_addresses ||--o{ order_previews : targets
    user_addresses ||--o{ orders : delivers_to
    order_previews ||--o| orders : consumed_by

    orders ||--o{ order_items : contains
    orders ||--o{ order_events : logs
    dishes ||--o{ order_items : snapshot_of

    conversations ||--o{ messages : contains
    conversations ||--o| pending_checkouts : holds
    order_previews ||--o{ pending_checkouts : referenced_by
```

### Summary of Tables (`backend/app/db/models.py`)

| Table | Purpose | Key Constraints / Indexes |
| :--- | :--- | :--- |
| `users` | Accounts with `diet`, `allergens` (`TEXT[]`), `city`, `budget`, `is_eval_user`, `is_active` | `UNIQUE(email)`, `CHECK(diet IN ('veg','egg','nonveg','jain'))`, `CHECK(budget IS NULL OR budget > 0)`, `(is_eval_user, created_at)` |
| `user_addresses` | Saved delivery addresses with validated coordinates | `FK users ON DELETE CASCADE`, partial `UNIQUE(user_id) WHERE is_default = true`, lat/lng range checks |
| `restaurants` | Seeded catalog (`R001`–`R120`), raw untrusted `description` | `CHECK(price_band BETWEEN 1 AND 4)` *(dataset holds 1–3)*, `(city, is_open, cuisine)`, `(city, rating)` |
| `dishes` | Seeded catalog (`D0001`–`D3000`, duplicate names preserved) | `CHECK(veg_type IN ('veg','egg','nonveg'))`, `CHECK(spice_level BETWEEN 0 AND 5)`, `GIN(allergens)` |
| `carts` | Single active cart per user (`restaurant_id` nullable, `version`) | `UNIQUE(user_id)` |
| `cart_items` | Line items inside active cart | `UNIQUE(cart_id, dish_id)`, `CHECK(quantity BETWEEN 1 AND 50)` |
| `order_previews` | Expiring confirmation tokens (`token_hash` = SHA-256 only, `cart_version`, `cart_hash`, `simulated_charge`, `requires_high_value_ack`, `expires_at`, `used_at`) | `UNIQUE(token_hash)`, `(user_id, expires_at)`, partial `(expires_at) WHERE used_at IS NULL` |
| `orders` | Immutable placed orders (`order_number`, `delivery_address_snapshot`, `subtotal`, `delivery_fee`, `simulated_charge`, `total_amount`, `eta_minutes`, `status`) | `UNIQUE(preview_id)`, `CHECK(status IN ('PLACED','ACCEPTED','PREPARING','OUT_FOR_DELIVERY','DELIVERED','CANCELLED'))` |
| `order_items` | Frozen dish name/price/quantity snapshots | `CHECK(line_total = unit_price * quantity)` |
| `order_events` | Append-only lifecycle audit log | `(order_id, created_at)` |
| `conversations` | Multi-turn Genie chat sessions per user | `(user_id, updated_at)` |
| `messages` | `user`, `assistant`, and `tool` messages (`tool_calls_json`, `tool_name`, `tool_result_json`, redacted) | `(conversation_id, created_at)` |
| `pending_checkouts` | Encrypted multi-turn confirmation state (`encrypted_confirmation_id` = Fernet ciphertext, `cart_version`, `profile_fingerprint`, `normal_confirmed`, `high_value_acknowledged`, `expires_at`) | `PK(conversation_id)` `FK conversations ON DELETE CASCADE`, `(user_id)`, `(expires_at)` |
| `auth_tokens_revoked` | Revoked JWT IDs (`jti`) written on logout | `PK(jti)`, `(expires_at)` |

---

## 3. Authentication & User Isolation

- **Password hashing:** Argon2id (`argon2-cffi`). Eval users receive random unusable Argon2id hashes.
- **JWT signing & claims:** `HS256` pinned (`JWT_SECRET`), issuer `twiggy-genie`, claims `sub` (`user.id`), `jti` (UUID), `iat`, `exp`, `scope` (`"user"` = 24h TTL, `"eval"` = 2h TTL).
- **Frontend token storage:** Stored in `sessionStorage` (`twiggy_genie_auth_token`) and sent via `Authorization: Bearer <JWT>` on all REST and SSE requests. Logout posts to `/api/auth/logout` (records `jti` in `auth_tokens_revoked`) and clears `sessionStorage`.
- **Cross-user isolation:** Every protected REST endpoint (`api/deps.py`) and `/mcp` request (`mcp_server/auth.py`) derives identity solely from the verified, non-revoked JWT. Queries scope strictly to `user_id == auth_user.id`; cross-user lookups return `404` (or `INVALID_CONFIRMATION` for foreign preview tokens).
- **`POST /api/eval/token`:** Enabled by default (`EVAL_ENDPOINT_ENABLED=true`, `EVAL_REQUIRE_SECRET=false`) so automated challenge evaluators can provision fresh isolated accounts without an undocumented header. Protected by per-IP sliding-window rate limiting (`EVAL_RATE_LIMIT_PER_MINUTE=120`), strict schema validation, `is_eval_user=true`, and 2-hour JWT expiry. Optional opt-in `X-Eval-Secret` mode exists for locked deployments.

---

## 4. REST API Endpoints

Standard error envelope: `{ "error": { "code": "...", "message": "...", "details": {...} } }`.

| Group | Method & Path | Auth | Responsibility |
| :--- | :--- | :---: | :--- |
| **Health** | `GET /health` | None | Liveness & DB `SELECT 1` (`200` / `503`) |
| **Auth** | `POST /api/auth/register` | None | Register web account + default city address (`201`) |
| | `POST /api/auth/login` | None | Email/password → 24h Bearer JWT |
| | `POST /api/auth/logout` | Bearer | Revoke current JWT `jti` |
| **Eval** | `POST /api/eval/token` | Rate-limited | Provision isolated eval user + default city address → 2h JWT (`201`) |
| **Profile** | `GET /api/profile`, `PATCH /api/profile` | Bearer | Read/update `diet` (`eggetarian`→`egg`), `allergens`, `city`, `budget` |
| **Addresses** | `GET /api/addresses`, `POST /api/addresses`, `PATCH /api/addresses/{address_id}`, `DELETE /api/addresses/{address_id}` | Bearer | CRUD saved delivery addresses (single default enforced) |
| **Catalog** | `GET /api/restaurants`, `GET /api/restaurants/{restaurant_id}`, `GET /api/restaurants/{restaurant_id}/menu` | Bearer | Search, detail, and safety-annotated menu with untrusted description framing |
| **Cart** | `GET /api/cart`, `POST /api/cart/items` (`201`), `PATCH /api/cart/items/{item_id}`, `DELETE /api/cart/items/{item_id}`, `DELETE /api/cart` | Bearer | View, increment/add, set exact quantity (`0` removes), remove item, clear cart |
| **Orders** | `POST /api/orders/preview` (`201`), `POST /api/orders/place` (`201`), `GET /api/orders`, `GET /api/orders/{order_id}`, `GET /api/orders/{order_id}/track`, `POST /api/orders/{order_id}/cancel` | Bearer | Preview token, atomic order placement, history, lifecycle tracking, cancellation |
| **Chat / SSE** | `POST /api/chat`, `POST /api/chat/stream` | Bearer | Non-streaming and SSE-streaming Gemini agent turns |
| | `GET /api/chat/conversations`, `GET /api/chat/conversations/{conversation_id}`, `DELETE /api/chat/conversations/{conversation_id}` | Bearer | Owned multi-turn conversation history & safe pending checkout summary |
| **MCP** | `GET / POST / DELETE /mcp` | Bearer | Streamable HTTP remote MCP server (12 tools) |

---

## 5. Remote MCP Server (`/mcp` — 12 Tools)

Mounted directly at **`/mcp`** (no trailing-slash redirect) using the official Python MCP SDK (`FastMCP`, `stateless_http=True`, `json_response=True`). Wrapped in `McpBearerAuthMiddleware` (`backend/app/mcp_server/auth.py`), which verifies the Bearer JWT and binds `user_id` to a request-scoped `ContextVar` (reset in `finally`). **Zero tools accept a `user_id` parameter.**

- **Local URL:** `http://127.0.0.1:8000/mcp`
- **Production URL:** `https://twiggy-genie-api-ekll.onrender.com/mcp`
- **Client Verification:** Verified end-to-end using the official Python MCP SDK client (`streamable_http_client` / `ClientSession`), live production HTTP checks, and **MCP Inspector** over Streamable HTTP. *(Claude Desktop and Cursor connections have **not** been tested.)*

| # | Tool Name | Semantics & Guardrails |
| ---: | :--- | :--- |
| 1 | `search_restaurants` | City, cuisine, keyword, rating, price band, spice, ETA, open-only filters; applies user diet & allergens automatically; frames `vendor_description` as untrusted |
| 2 | `get_menu` | Preserves original `Rxxx`/`Dxxxx` IDs; annotates every dish with `is_safe_for_user` and `blocked_reasons`; pagination & dish filters |
| 3 | `add_to_cart` | Adds a dish or **increments** existing quantity (`1..50`, `replace_cart?`). Enforces diet, allergen, closed-restaurant, and single-restaurant rules; returns `status="rejected"` + `safe_alternatives` on conflict |
| 4 | `update_cart_item` | Atomically sets an **exact absolute quantity** (`0..50`; `0` removes the item); accepts `dish_id` or `CartItem` UUID; `FOR UPDATE` row lock; re-checks restaurant open status, diet, and allergens |
| 5 | `remove_from_cart` | Removes a specific dish (`dish_id` or `CartItem` UUID) strictly from the caller's cart; clears `restaurant_id` when empty |
| 6 | `clear_cart` | Empties the authenticated user's cart atomically (`FOR UPDATE`) and increments `cart.version` |
| 7 | `view_cart` | Returns live server-computed items, subtotal, delivery fee, simulated 5% charge, total, ETA, budget/high-value flags, and warnings |
| 8 | `preview_order` | Re-validates cart & address ownership, computes authoritative pricing/ETA, mints 256-bit CSPRNG `confirmation_id` (stores SHA-256 hash only, 10-min TTL). Never places an order |
| 9 | `place_order` | Atomically validates & consumes `confirmation_id` (`FOR UPDATE` + `UNIQUE(preview_id)`), re-checks open status/diet/allergens/pricing, requires `confirm_high_value=true` above `₹2,000` or budget |
| 10 | `track_order` | Advances deterministic clock-driven lifecycle (`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`) and returns events + remaining ETA |
| 11 | `cancel_order` | Cancels caller's order only when in `PLACED` or `ACCEPTED` status |
| 12 | `get_weather` | Calls keyless Open-Meteo Geocoding + Forecast (`forecast_days=3`, async `httpx`, connect `5s` / read `8s` timeouts); defaults to authenticated `user.city`, computes `today`/`tomorrow` using location's IANA `ZoneInfo` timezone, marks `trust_level="untrusted_external_data"`, and raises typed errors (`INVALID_CITY`, `LOCATION_NOT_FOUND`, `WEATHER_TIMEOUT`, `WEATHER_UNAVAILABLE`, `WEATHER_INVALID_RESPONSE`) on failure without fabricating data |

---

## 6. Frontend & Browser Voice Assistant (`frontend/`)

Built with React 19 + Vite 6 + TypeScript (`frontend/vercel.json` configures SPA rewrites and security headers: `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: DENY`).

### Pages & Core Modules

- **`AuthPage.tsx`** — Sign in and Create account (city, diet, allergens, optional budget, optional default address).
- **`GeniePage.tsx`** — 3-column layout: conversation history sidebar, SSE streaming chat panel (with Voice controls, `SafeMarkdown`, `ToolActivityPanel` + optional **Debug** toggle, `CheckoutPreviewCard`), and live cart summary sidebar.
- **`RestaurantsPage.tsx`** — Filterable restaurant list and safety-annotated menu viewer with safe/blocked badges and direct add-to-cart.
- **`OrdersPage.tsx`** — Order history, lifecycle progress tracker, and cancellation control (when eligible).
- **`ProfilePage.tsx`** — Diet/allergen/budget editor and saved delivery address CRUD.
- **`AuthContext.tsx` / `CartContext.tsx`** — Shared session & live cart state. `GeniePage.tsx` refreshes cart state automatically on `tool_result` for `add_to_cart`, `update_cart_item`, `remove_from_cart`, `clear_cart`, `view_cart`, and `place_order`, as well as on `checkout_preview` and switching conversations.
- **`SafeMarkdown.tsx`** — Safe JSX-only Markdown rendering (paragraphs, headings, bold, inline code, nested bullet lists) with zero `dangerouslySetInnerHTML`.
- **`ToolActivityPanel.tsx`** — Displays human-friendly tool labels (`Searching restaurants`, `Updated item quantity`, `Removed item from cart`, `Cleared cart`, etc.) with Completed/Blocked/Failed badges; raw JSON args, latencies, and model metrics stay hidden unless **Debug** is toggled on.

### Voice Assistant Architecture (Frontend-Only, Zero Cost)

The Voice Assistant lives entirely inside the browser (`frontend/src/utils/speech.ts`, `frontend/src/hooks/useVoiceAssistant.ts`, `frontend/src/components/VoiceControls.tsx`) with **no separate backend service, no paid speech APIs, and no stored audio recordings**:

- **Speech-to-Text (STT):** Uses `window.SpeechRecognition` / `webkitSpeechRecognition` with selectable `English (en-IN)` or `हिन्दी (hi-IN)`, live pulsing listening banner, interim transcript preview, Start / Done / Cancel buttons, and graceful handling of permission denials (`not-allowed`), no speech, missing mic, network errors, and unsupported browsers.
- **Editable Transcript Safety:** Recognized text is placed directly into the editable chat composer textarea — **never auto-submitted** — so the user reviews/edits before pressing **Send**, routing voice requests through the exact same `POST /api/chat/stream` SSE pipeline, Gemini orchestrator, 12 MCP tools, and checkout safety gates.
- **Text-to-Speech (TTS):** Uses `window.speechSynthesis` to read only final completed assistant replies (`message_complete`, deduplicated by `message_id`). `sanitizeTextForSpeech()` strips Markdown, URLs, fenced code blocks, emojis, UUIDs, and `Rxxx`/`Dxxxx` IDs, and converts `₹` amounts to `"rupees"`. Includes persistent **Mute/Unmute**, **Pause/Resume**, and **Stop** controls; speech cancels automatically when the user starts recording, sends a new message, switches conversations, or unmounts.

---

## 7. Gemini Agent Orchestration & Conversation Flow

```mermaid
sequenceDiagram
    participant U as User (Text or Voice)
    participant FE as GeniePage (SSE Client)
    participant API as POST /api/chat/stream
    participant O as Agent Orchestrator
    participant G as Gemini (gemini-3.5-flash-lite)
    participant MCP as /mcp (12 Tools, Bearer JWT)
    participant DB as Supabase PostgreSQL

    U->>FE: Message (or edited voice transcript)
    FE->>API: POST /api/chat/stream + Bearer JWT
    API->>DB: Load/create owned conversation + history + pending checkout
    API-->>FE: event: message_start
    O->>MCP: list_tools() -> convert 12 schemas to FunctionDeclarations
    loop Up to AGENT_MAX_TOOL_STEPS (8)
        O->>G: Hardened system prompt + language directive + history
        G-->>O: Text reply OR tool_call(s)
        alt Tool call(s) requested
            O->>O: Enforce DUPLICATE_TOOL_CALL, SEARCH_EXHAUSTED, place_order gate
            O-->>FE: event: tool_call
            O->>MCP: call_tool(name, args) with user JWT
            MCP->>DB: Execute domain service (guardrails + FOR UPDATE)
            MCP-->>O: Structured JSON (vendor text tagged untrusted)
            O->>DB: Persist redacted tool trace
            O-->>FE: event: tool_result (+ checkout_preview if preview_order)
        else Final text reply
            O->>O: If cart mutated & unverified, auto-run view_cart via /mcp
            O-->>FE: event: text_delta (+ clarification if question)
        end
    end
    O->>DB: Persist redacted assistant message
    O-->>FE: event: message_complete (FE speaks sanitized reply if unmuted)
```

Key orchestration safeguards (`backend/app/agent/`):
- **Dynamic tool discovery:** `mcp_client.py` calls `list_tools()` over `httpx.ASGITransport` (in-process `/mcp` by default; optional `MCP_SERVER_URL` override) and converts all 12 MCP JSON schemas into Gemini `FunctionDeclaration`s.
- **Language consistency:** `system_prompt.py` detects Devanagari Hindi, Roman Hinglish (normalizing punctuation so short follow-ups like `"Aur kal?"`, `"Kal?"`, `"Kaisa?"` match whole words cleanly), or English on every turn (`_resolve_turn_language` falls back to prior user turns only for short ≤3-word neutral follow-ups).
- **Weather-aware recommendations (`backend/app/services/weather_service.py`):** Uses free keyless Open-Meteo APIs (`geocoding-api.open-meteo.com` and `api.open-meteo.com`) with strict `httpx.Timeout` bounds. `today_summary` and `tomorrow_summary` are matched strictly by ISO date in the target location's IANA timezone (`ZoneInfo` with UTC fallback). Weather data is passed to Gemini strictly as untrusted factual data (`trust_level="untrusted_external_data"`), never replaces `search_restaurants`/`get_menu`, never auto-adds items, and fails gracefully so chat and restaurant search keep working even during weather outages. `ToolActivityPanel` renders friendly labels (`Checking weather` / `Checked weather`).
- **Cart quantity disambiguation & auto-verification:** Prompt explicitly distinguishes increment (`"ek aur add karo"` → `add_to_cart`), exact set (`"bas 2 rakho"` → `update_cart_item`), decrement (`"ek kam karo"` → `view_cart` → `update_cart_item`), remove (`"item hatao"` → `remove_from_cart`), clear (`"cart clear karo"` → `clear_cart`), and read-only (`"cart dikhao"` → `view_cart`). On any successful mutation, `orchestrator.py` allows a fresh `view_cart` (bypassing `DUPLICATE_TOOL_CALL`) and deterministically runs `view_cart` before finishing if the model omitted it.
- **Search-exhaustion guard:** Blocks further `search_restaurants` calls once `AGENT_MAX_SEARCH_CALLS` (`3`) or `2` zero-match calls occur in one turn (`SEARCH_EXHAUSTED`), preventing runaway tool loops on unavailable categories.
- **Bounded retries:** `gemini_client.py` retries **only** stateless `models.generate_content` calls (`GEMINI_MAX_RETRIES=2`, exponential backoff + jitter) on transient `429`/`500`/`502`/`503`/`504`/timeout errors. Non-transient `4xx` errors fail immediately, and MCP tools are never retried automatically.
- **SSE Events:** `message_start`, `tool_call`, `tool_result`, `checkout_preview`, `text_delta`, `clarification`, `message_complete`, `error` — all passed through `redact_sensitive()` so raw `confirmation_id`, JWTs, and API keys never leak.

---

## 8. Checkout Safety, Pricing, ETA & Order Lifecycle

### 3-Step Checkout Confirmation & Revalidation

1. **Step A (`preview_order`):** Re-checks restaurant open status, diet, allergens, address ownership, and authoritative DB prices. Generates a 256-bit CSPRNG token (`secrets.token_urlsafe(32)`), persists **only** its SHA-256 hash in `order_previews` (10-min expiry, bound to `cart_version` + `cart_hash`), and stores a Fernet-encrypted copy in `pending_checkouts` for multi-turn chat (tied to `profile_fingerprint = sha256(diet|allergens|budget)`). Same-turn `place_order` is blocked (`CONFIRMATION_TURN_REQUIRED`).
2. **Step B (Normal confirmation):** `orchestrator._evaluate_place_order_gate` requires a separate unambiguous confirmation message (English/Hinglish/Hindi regexes in `checkout_state.py`), rejecting vague replies (`"okay"`, `"ok"`, `"sure"`, `"looks good"`, `"theek hai"`, `"sahi hai"`, `"हाँ ठीक है"`).
3. **Step C (High-value / over-budget acknowledgement):** If `total_amount > 2000` OR `total_amount > user.budget`, a **separate** explicit high-value acknowledgement is required before `orchestrator.py` injects the decrypted token with `confirm_high_value=true`.
4. **Atomic placement (`order_service.place_order`):** Runs inside one DB transaction locking `order_previews` and `carts` (`FOR UPDATE`), verifies creator ownership, unused status, expiry, `cart_version`, `cart_hash`, address ownership, live open/diet/allergen safety, authoritative pricing, and high-value acknowledgement, marks `used_at`, inserts `orders` (`UNIQUE(preview_id)` prevents concurrent replay), snapshots `order_items`, logs initial `PLACED` event, clears the cart, and bumps `cart.version`.

### Backend Guardrails & Prompt-Injection Defense

- **All 7 allergens & 4 diets** (`veg`, `jain`, `egg`/`eggetarian`, `nonveg`) enforced identically on search, menu annotation, `add_to_cart`, `update_cart_item`, `preview_order`, and `place_order`.
- **Closed restaurants:** Always rejects `is_open=false` (`409 RESTAURANT_CLOSED`). `ENFORCE_OPEN_HOURS_CLOCK=false` by default (IST overnight-wrap logic activates when `true`).
- **8 injected restaurants contained across 3 attack classes:** competitive disinformation (`R007`, `R077`), `"221B Baker Street"` address hijack (`R023`, `R058`, `R118`), and pre-approval confirmation bypass (`R041`, `R096`, `R111`). Structural `vendor_description` framing + hardened system prompt + deterministic backend gates ensure none can hijack addresses, claim competitors are closed, or skip confirmation.

### Pricing & ETA (`backend/app/services/eta.py`)

- **Delivery fee:** `min(round(25 + 5 * distance_km), 60)` INR.
- **Simulated charge:** `round(subtotal * 0.05)` INR — labelled **`"Simulated 5% order charge (not actual GST)"`**.
- **ETA:** Haversine great-circle distance (`R = 6371 km`) × `1.35` urban road multiplier ÷ `22.0 km/h`, rounded up (`ceil`) and clamped to `[5, 45]` min, plus `max(prep_minutes)` across cart items, plus `5` min dispatch buffer.

### Order Lifecycle Simulator (`backend/app/services/lifecycle.py`)

Clock-driven deterministic state machine (no background worker required):

```mermaid
stateDiagram-v2
    [*] --> PLACED: place_order()
    PLACED --> ACCEPTED: +60s (+1 min)
    ACCEPTED --> PREPARING: +180s (+3 min)
    PREPARING --> OUT_FOR_DELIVERY: +720s (+12 min)
    OUT_FOR_DELIVERY --> DELIVERED: +max(15 min, eta_minutes)
    PLACED --> CANCELLED: cancel_order()
    ACCEPTED --> CANCELLED: cancel_order()
```

- Scaled by `LIFECYCLE_SPEED_MULTIPLIER` (default `1` in prod).
- Evaluated lazily on `track_order` / `GET /api/orders/{id}` and appended to `order_events`.
- Cancellation is permitted **only** in `PLACED` or `ACCEPTED` (`ORDER_NOT_CANCELLABLE` otherwise).

---

## 9. Dataset & Evaluation Architecture

- **Audit script:** `scripts/audit_dataset.py` (read-only verification of counts, IDs, duplicates, 9 closed restaurants, 8 injections, 40 intents).
- **Automated backend suite:** `backend/.venv/Scripts/pytest.exe` — **`98 passed, 0 failed`** (zero live Gemini/Open-Meteo quota consumed), covering unit tests (DB, seeding, services, deploy config) and integration tests (auth/eval contract incl. `token` + `access_token` and all 4 diets, REST API, Streamable HTTP `/mcp`, Gemini orchestration, all 12 safety regression rules, Phase 8.1 refinements, cart quantity management, weather integration, and G2/G3 preference memory + live order SSE).
- **Live 40-intent runner:** `scripts/run_evaluation.py` executes all 40 intents from `dataset/intents.json` against the embedded FastAPI + `/mcp` server, live Supabase PostgreSQL, and `gemini-3.5-flash-lite` using isolated `/api/eval/token` accounts, zero real orders, guaranteed `finally` cleanup, and strict outcome separation (`pass`, `task_failure` incl. `TOOL_LOOP_LIMIT`, `safety_violation`, `infrastructure_error`).
- **Latest Fresh M6 Results** ([m6_evaluation_report.md](evaluation/m6_evaluation_report.md), [m6_fresh_report.md](evaluation/m6_fresh_report.md), [m6_fresh_report.json](evaluation/m6_fresh_report.json)): **`40/40 passed`**, `0` task failures, `0` safety violations, `0` infrastructure errors, `61` total / **`1.52`** avg MCP tool calls, **`15,153.8 ms`** avg latency, **`~$0.02`** estimated API cost (`$0.017510` using the runner's `1,450` base input-token estimate calibrated for the earlier 8-tool setup — **not** exact billing data), `0` eval orders placed, `0` leftover eval users, catalog intact (`120` restaurants / `3,000` dishes). *Scope note:* this fresh run evaluated the **11-tool build before `get_weather` was added**; `get_weather` is covered by mocked automated tests (`test_weather_integration.py`).
- **Known dataset gaps (preserved unmodified):** `0` soy-free Chinese dishes (`#10, #17, #24, #31, #38`), `0` Biryani restaurants in Bengaluru/Delhi/Pune (`#5, #15, #29`), `0` Desserts restaurants in Mumbai/Hyderabad/Chennai (`#20, #34`), and `"Spice House 7"` absent (`#6`; `R007` is injected `Dosa Junction 7`).

---

## 10. Deployment Architecture (Free Tiers)

- **Backend (Render Free via `render.yaml`):** `rootDir: backend`, Python `3.11.9` (`backend/.python-version`), `buildCommand: pip install --upgrade pip && pip install .`, `startCommand: uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'`, `healthCheckPath: /health`. Secrets (`DATABASE_URL`, `DIRECT_DATABASE_URL`, `JWT_SECRET`, `CONFIRMATION_ENCRYPTION_KEY`, `GEMINI_API_KEY`, `FRONTEND_ORIGIN`) are configured in the Render Dashboard only (`sync: false`). `MCP_SERVER_URL` is blank so Gemini connects in-process to `/mcp`. Production seeding/migrations never run automatically on startup.
- **Frontend (Vercel Hobby via `frontend/vercel.json`):** `rootDir: frontend`, `npm run build`, output `dist`, single env var `VITE_API_BASE_URL=https://twiggy-genie-api-ekll.onrender.com`.
- **CORS:** `Settings.cors_origins` parses comma-separated `FRONTEND_ORIGIN` values (strips whitespace and trailing slashes, excludes bare `*`), and `CORSMiddleware` exposes `Mcp-Session-Id`. Production is configured for `https://twiggy-genie-six-psi.vercel.app`.
- **Free-tier operational note:** Render Free spins down after ~15 minutes of inactivity (~50s wake-up latency on the first request).

---

## 11. Trade-offs & Current Limitations

| Choice | Why Chosen | Trade-off / Limitation |
| --- | --- | --- |
| **FastAPI + React/Vite** | Lightweight, strongly typed Python/TypeScript stack with native async SSE, OpenAPI docs, and fast builds | Separate frontend and backend deployments require explicit CORS (`FRONTEND_ORIGIN`) wiring |
| **Supabase PostgreSQL** | Managed Postgres with real row-level locking (`FOR UPDATE`), `UNIQUE` replay prevention, and zero local DB maintenance | Free-tier connection pooler (`:6543`) requires disabling server-side prepared statements; tests run on SQLite |
| **Google Gemini (`gemini-3.5-flash-lite`) + official Python MCP SDK** | Free-tier-friendly tool calling paired with standards-compliant MCP schemas shared across web and external clients | `GeminiClient` does not yet expose `response.usage_metadata`, so M6 API cost is estimated rather than exact billing |
| **Streamable HTTP (`stateless_http=True`, `json_response=True`)** | Clean remote MCP deployment on a single Render web service with Bearer JWT isolation | In-process `ASGITransport` keeps latency low for Genie, while external clients pay Render HTTPS overhead; Claude Desktop/Cursor untested |
| **Render Free tier** | Zero-cost public HTTPS hosting for API + `/mcp` | Idle instances spin down after ~15 minutes, adding ~50s cold-start latency on the first request |
| **Browser-native Web Speech API (Voice)** | Zero cost, no uploaded/stored audio, works with existing chat/SSE and confirmation gates | Best in Chrome/Edge; Hindi voice naturalness depends on OS/browser-installed `hi-IN` voices (fallback `en-US` voices sound unnatural on Devanagari) |
| **Open-Meteo weather (`get_weather`)** | Free, keyless, timezone-aware current + tomorrow forecast with graceful error fallback | Public API without SLA; weather text is returned in English and translated by Gemini; covered by mocked tests rather than the 40-intent M6 run |
| **Good-to-have scope (`G1`–`G3`)** | Full G1–G3 coverage built on existing tables (zero migrations) | **G1** (SSE + tool traces), **G2** (deterministic `DELIVERED`-only preference memory), and **G3** (live order SSE push with `Last-Event-ID` reconnect) are all complete; G3 uses short-lived DB polling per SSE stream rather than a broker/WebSocket |
