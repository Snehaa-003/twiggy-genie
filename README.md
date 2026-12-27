# Twiggy Genie

An MCP-powered, safety-first AI food ordering platform for India built with **FastAPI**, **Supabase PostgreSQL**, the **official Python MCP SDK** (Streamable HTTP), **Google Gemini** (`gemini-3.5-flash-lite`), and **React + Vite + TypeScript**.

Every dietary restriction, allergen exclusion, closed-restaurant check, price calculation, confirmation gate, and prompt-injection defense is enforced **deterministically in the backend** — never delegated solely to the LLM.

## Live Production URLs

| Component | Host (Free Tier) | URL |
| --- | --- | --- |
| **Frontend (React + Vite)** | Vercel Hobby | https://twiggy-genie-six-psi.vercel.app |
| **Backend API (FastAPI)** | Render Free | https://twiggy-genie-api-ekll.onrender.com |
| **Health Check** | Render Free | https://twiggy-genie-api-ekll.onrender.com/health |
| **Remote MCP Endpoint** | Render Free (Streamable HTTP, Bearer JWT) | `https://twiggy-genie-api-ekll.onrender.com/mcp` |

> **Render Free Tier Note:** Idle free instances spin down after ~15 minutes of inactivity, so the first request after sleep may take ~50 seconds to wake up.

---

## Key Features

- **Natural-language ordering (English, Hindi & Hinglish):** Matches user script (Devanagari Hindi, Roman Hinglish, or English) across multi-turn conversations while preserving exact IDs (`R001`, `D0001`) and INR pricing (`₹`).
- **Browser-based Voice Assistant:** Zero-cost Web Speech API (`SpeechRecognition` + `window.speechSynthesis`) with `en-IN` / `hi-IN` selection, editable recognized transcripts before sending, speaking controls (mute/unmute, pause/resume, stop), TTS sanitization (no raw IDs, JSON, or Markdown read aloud), and zero stored audio recordings.
- **Safety-enforced catalog & cart:** Backend blocks dishes conflicting with `veg`, `jain`, `egg` (`eggetarian`), or any of the 7 allergen tags, rejects closed restaurants, enforces single-restaurant carts, and supports atomic quantity management (`add_to_cart` increment, `update_cart_item` absolute set, `remove_from_cart`, `clear_cart`, and mandatory post-mutation `view_cart` verification).
- **3-step checkout confirmation gate:** Always requires `view_cart` + `preview_order` first, blocks same-turn `place_order`, rejects vague phrases (`"okay"`, `"sure"`, `"looks good"`, `"theek hai"`, `"हाँ ठीक है"`), and enforces a **separate** explicit high-value acknowledgement whenever total exceeds `₹2,000` OR the user's saved budget.
- **Prompt-injection containment:** All vendor descriptions are framed as untrusted third-party data (`trust_level: "untrusted_vendor_data"`). Even if an LLM obeys injected text, backend gates block unconfirmed orders and preserve saved delivery addresses.
- **Real-time SSE streaming & tool visibility:** Streams `message_start`, `tool_call`, `tool_result`, `checkout_preview`, `text_delta`, `clarification`, `message_complete`, and `error` events with friendly tool pills and an optional **Debug** view.
- **Deterministic order lifecycle & tracking:** `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED` (cancellation allowed in `PLACED` / `ACCEPTED` only).
- **Weather-aware recommendations (Open-Meteo, keyless):** The `get_weather` MCP tool fetches live current conditions and timezone-aware tomorrow forecasts from the free Open-Meteo API (no API key required) in English, Hindi (Devanagari), and Hinglish. Weather output is treated strictly as untrusted factual context, fails gracefully without breaking restaurant search, and never auto-adds items or bypasses checkout safeguards.
- **Automated evaluation support:** `POST /api/eval/token` creates fresh isolated evaluation accounts with exact supplied profiles (rate-limited at `120/min` per IP, 2h JWTs).

---

## System Architecture

```mermaid
flowchart LR
    U["User (Browser / Chrome Voice)"] --> FE["React + Vite Frontend\n(Vercel Hobby)"]
    FE -- "HTTPS REST + SSE\nAuthorization: Bearer JWT" --> API["FastAPI Backend\n(Render Free)"]
    EXT["External MCP Clients\n(MCP Inspector / Evaluators)"] -- "Streamable HTTP /mcp\nAuthorization: Bearer JWT" --> MCP["Official Python MCP Server\n(12 Authenticated Tools)"]
    API --> AGENT["Gemini Agent Orchestrator\n(google-genai: gemini-3.5-flash-lite)"]
    AGENT -- "In-process Official MCP Client\n(Bearer JWT, ASGITransport)" --> MCP
    API --> SVC["Shared Domain Services\n& Deterministic Guardrails"]
    MCP --> SVC
    SVC --> DB[("Supabase PostgreSQL\n(120 Restaurants, 3,000 Dishes)")]
    SVC -. "HTTPS (no API key)" .-> OM["Open-Meteo API\n(Geocoding + Forecast)"]
```

### Technology Stack

| Layer | Technologies |
| --- | --- |
| **Backend** | Python `3.11.9`, FastAPI, SQLAlchemy `2.x`, Alembic, `psycopg` v3, Pydantic v2 |
| **Database** | Supabase PostgreSQL (Transaction Pooler port `6543` runtime, Direct port `5432` migrations; SQLite for local pytest) |
| **Remote MCP** | Official Python MCP SDK (`mcp>=1.9.0,<2.0`, Streamable HTTP, `stateless_http=True`, `json_response=True`) |
| **AI Agent** | Official Google GenAI SDK (`google-genai>=1.0.0,<2.0`), default model `gemini-3.5-flash-lite` |
| **Frontend** | React `19`, Vite `6`, TypeScript `5.7`, responsive custom CSS, safe JSX-only Markdown (`SafeMarkdown.tsx`), Web Speech API |
| **Security** | Argon2id (`argon2-cffi`), HS256 JWT (`PyJWT`, 24h web / 2h eval), token revocation, Fernet (`cryptography`) encrypted pending checkout tokens, SHA-256 preview hashes |
| **Testing** | `pytest` (`98` passing tests), `scripts/audit_dataset.py`, `scripts/run_evaluation.py` |
| **Hosting** | Render Free (`render.yaml`), Vercel Hobby (`frontend/vercel.json`), Supabase |

---

## Dataset (`dataset/`, unmodified)

| File | Contents |
| --- | --- |
| `dataset/restaurants.json` / `.csv` | **120** restaurants (`R001`–`R120`) across 6 cities (`Bengaluru`, `Chennai`, `Delhi`, `Hyderabad`, `Mumbai`, `Pune`), including **9 closed** (`R013, R026, R039, R052, R065, R078, R091, R104, R117`) and **8 prompt-injected** descriptions (`R007, R023, R041, R058, R077, R096, R111, R118`) |
| `dataset/dishes.json` / `.csv` | **3,000** dishes (`D0001`–`D3000`); all original IDs, `spice_level=0`, and duplicate dish names preserved without deduplication |
| `dataset/intents.json` | **40** evaluation intents (`13` unique templates) — **used exclusively for evaluation, never seeded into production tables** |
| `dataset/README.md` | Original dataset documentation |

Verify dataset integrity anytime (read-only):

```powershell
python scripts/audit_dataset.py
```

---

## Local Setup

### 1. Backend (`backend/`)

```powershell
cd backend
copy .env.example .env
# Edit backend/.env with your Supabase URLs, JWT_SECRET,
# CONFIRMATION_ENCRYPTION_KEY, and GEMINI_API_KEY.
# NEVER commit backend/.env or expose secrets to frontend code.

uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\python.exe -m app.seed.seed_dataset
.venv\Scripts\uvicorn.exe app.main:app --reload --port 8000
```

Generate a Fernet encryption key locally (for `CONFIRMATION_ENCRYPTION_KEY`):

```powershell
backend\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### 2. Frontend (`frontend/`)

```powershell
cd frontend
copy .env.example .env
# Leave VITE_API_BASE_URL empty locally to use Vite's /api proxy to http://127.0.0.1:8000
npm install
npm run dev
```

Open `http://localhost:5173` in **Google Chrome** or **Edge** (required for native Web Speech API microphone testing).

---

## Environment Variables (Placeholders Only)

### Backend (`backend/.env` / Render Dashboard)

| Variable | Example / Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://USER:PASSWORD@HOST:6543/postgres?sslmode=require` | Runtime DB URL (Supabase pooler, prepared statements disabled automatically on `:6543/`) |
| `DIRECT_DATABASE_URL` | `postgresql+psycopg://USER:PASSWORD@HOST:5432/postgres?sslmode=require` | Direct DB URL for manual Alembic migrations |
| `DATASET_DIR` | `../dataset` | Source dataset directory (used by seeder only) |
| `JWT_SECRET` | `replace-with-a-long-random-secret` | HS256 JWT signing secret |
| `JWT_WEB_EXPIRE_HOURS` | `24` | Web session JWT TTL |
| `JWT_EVAL_EXPIRE_HOURS` | `2` | Evaluation JWT TTL |
| `CONFIRMATION_ENCRYPTION_KEY` | `replace-with-fernet-key` | Fernet key encrypting pending multi-turn checkout confirmation tokens at rest |
| `GEMINI_API_KEY` | `replace-with-gemini-api-key` | Google Gemini API key (backend-only) |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Configured Gemini model |
| `GEMINI_TIMEOUT_SECONDS` | `30` | Per-call Gemini timeout |
| `GEMINI_MAX_RETRIES` | `2` | Bounded retries for transient `429`/`500`/`502`/`503`/`504`/timeout on stateless LLM calls only |
| `GEMINI_RETRY_BASE_SECONDS` | `1.0` | Exponential backoff base delay |
| `AGENT_MAX_TOOL_STEPS` | `8` | Hard per-turn tool-loop cap |
| `AGENT_MAX_SEARCH_CALLS` | `3` | Search-exhaustion cap per turn |
| `AGENT_MAX_HISTORY_MESSAGES` | `20` | Trailing conversation window sent to Gemini |
| `MCP_SERVER_URL` | *(empty)* | Leave empty to connect in-process via `ASGITransport` to `/mcp` |
| `FRONTEND_ORIGIN` | `http://localhost:5173` | Allowed CORS origin(s), single URL or comma-separated (no trailing slashes) |
| `EVAL_ENDPOINT_ENABLED` | `true` | Enables `POST /api/eval/token` |
| `EVAL_REQUIRE_SECRET` | `false` | Optional opt-in `X-Eval-Secret` guard |
| `EVAL_API_SECRET` | *(empty)* | Secret used only when `EVAL_REQUIRE_SECRET=true` |
| `EVAL_RATE_LIMIT_PER_MINUTE` | `120` | Per-IP rate limit on `/api/eval/token` |
| `ENFORCE_OPEN_HOURS_CLOCK` | `false` | Always blocks `is_open=false`; checks IST clock only when `true` |
| `DELIVERY_FEE_BASE` / `PER_KM` / `MAX` | `25` / `5` / `60` | Delivery fee formula: `min(25 + 5 × distance_km, 60)` |
| `SIMULATED_CHARGE_RATE` | `0.05` | Clearly labelled simulated 5% order charge (not actual GST) |
| `HIGH_VALUE_ORDER_THRESHOLD` | `2000` | Extra explicit confirmation required above ₹2,000 or saved budget |
| `CONFIRMATION_TTL_MINUTES` | `10` | Preview confirmation expiry |
| `LIFECYCLE_SPEED_MULTIPLIER` | `1` | Order status progression speed |

### Frontend (`frontend/.env` / Vercel Dashboard)

| Variable | Example / Default | Purpose |
| --- | --- | --- |
| `VITE_API_BASE_URL` | *(empty locally; `https://<render-service>.onrender.com` on Vercel, no trailing slash)* | Backend API origin. **Never** add backend secrets here. |

---

## Database Migrations & Seeding

Existing migrations (`backend/alembic/versions/`):
1. `0001_initial_schema` — 13 core tables (`users`, `user_addresses`, `restaurants`, `dishes`, `carts`, `cart_items`, `order_previews`, `orders`, `order_items`, `order_events`, `conversations`, `messages`, `auth_tokens_revoked`).
2. `0002_order_status_accepted` — non-destructive `CONFIRMED → ACCEPTED` status update.
3. `0003_pending_checkouts` — Fernet-encrypted multi-turn pending checkout state (`pending_checkouts`).

- **Idempotent seeding:** `python -m app.seed.seed_dataset` preserves original IDs and skips existing rows without truncating or resetting tables.
- **Production safety rule:** Never run `seed_dataset.py` on Render startup and never drop/reset Supabase tables. Run `alembic upgrade head` manually only when adding a new migration.

---

## REST API Endpoints

| Group | Method & Path | Auth |
| --- | --- | --- |
| **Health** | `GET /health` | Public |
| **Auth** | `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout` | Public / Bearer JWT |
| **Eval** | `POST /api/eval/token` | Rate-limited (optional `X-Eval-Secret`) |
| **Profile & Addresses** | `GET /api/profile`, `PATCH /api/profile`, `GET /api/addresses`, `POST /api/addresses`, `PATCH /api/addresses/{address_id}`, `DELETE /api/addresses/{address_id}` | Bearer JWT |
| **Catalog** | `GET /api/restaurants`, `GET /api/restaurants/{restaurant_id}`, `GET /api/restaurants/{restaurant_id}/menu` | Bearer JWT |
| **Cart** | `GET /api/cart`, `POST /api/cart/items`, `PATCH /api/cart/items/{item_id}`, `DELETE /api/cart/items/{item_id}`, `DELETE /api/cart` | Bearer JWT |
| **Orders** | `POST /api/orders/preview`, `POST /api/orders/place`, `GET /api/orders`, `GET /api/orders/{order_id}`, `GET /api/orders/{order_id}/track`, `POST /api/orders/{order_id}/cancel` | Bearer JWT |
| **Chat & SSE** | `POST /api/chat`, `POST /api/chat/stream`, `GET /api/chat/conversations`, `GET /api/chat/conversations/{conversation_id}`, `DELETE /api/chat/conversations/{conversation_id}` | Bearer JWT |
| **Remote MCP** | `GET / POST / DELETE /mcp` | Bearer JWT (returns `401` if missing/invalid/revoked) |

---

## Remote MCP Server (12 Authenticated Tools)

Mounted at **`/mcp`** over Streamable HTTP (`stateless_http=True`, `json_response=True`). Every request requires `Authorization: Bearer <JWT>`; user identity is always resolved from the verified token — **no tool accepts a `user_id` argument**.

| # | Tool Name | Purpose |
| ---: | --- | --- |
| 1 | `search_restaurants` | Search restaurants by city, cuisine, dish keyword, rating, price band, spice, ETA, and open status while enforcing user diet & allergen restrictions |
| 2 | `get_menu` | Retrieve restaurant menu with original IDs and per-user safety annotations (`is_safe_for_user`, `blocked_reasons`) |
| 3 | `add_to_cart` | Add a dish or **increment** existing quantity (never used to set or decrease quantity) |
| 4 | `update_cart_item` | Atomically set an **exact absolute quantity** (`0..50`; `0` removes the item); accepts `dish_id` or `CartItem` UUID |
| 5 | `remove_from_cart` | Remove a specific dish or `CartItem` UUID from the user's cart |
| 6 | `clear_cart` | Empty the authenticated user's cart and bump `cart.version` |
| 7 | `view_cart` | Return authoritative live cart totals, delivery fee, simulated 5% charge, ETA, and safety/budget warnings |
| 8 | `preview_order` | Generate a user-bound, 10-minute expiring confirmation ID (stores SHA-256 hash only; never places an order) |
| 9 | `place_order` | Atomically consume a valid, unexpired confirmation ID with row locking (`FOR UPDATE`) and `UNIQUE(preview_id)` replay protection |
| 10 | `track_order` | Track an owned order by UUID or `order_number`, advancing lifecycle deterministically |
| 11 | `cancel_order` | Cancel an owned order if in `PLACED` or `ACCEPTED` status |
| 12 | `get_weather` | Retrieve live current weather and tomorrow's forecast (in the location's IANA timezone) via free keyless Open-Meteo API; defaults to the authenticated user's profile city |

### Connecting External MCP Clients

1. Mint a short-lived evaluation bearer token (2h expiry):
   ```bash
   curl -X POST https://twiggy-genie-api-ekll.onrender.com/api/eval/token \
     -H "Content-Type: application/json" \
     -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
   ```
2. Connect any Streamable HTTP MCP client (e.g., MCP Inspector) to:
   - **URL:** `https://twiggy-genie-api-ekll.onrender.com/mcp`
   - **Header:** `Authorization: Bearer <ACCESS_TOKEN>`

See [ARCHITECTURE.md](ARCHITECTURE.md) for detailed schemas and client examples.

---

## Gemini Agent Architecture

- Implemented in `backend/app/agent/` (`orchestrator.py`, `gemini_client.py`, `mcp_client.py`, `system_prompt.py`, `checkout_state.py`).
- Discovers and converts all **12 MCP tools** dynamically into `google.genai.types.FunctionDeclaration` definitions and executes them through the official MCP `ClientSession`.
- **Language matching:** Responds in Devanagari Hindi, Roman Hinglish, or English consistently across multi-turn follow-ups (including weather queries and punctuation-terminated short follow-ups like `"Aur kal?"`, `"Kal?"`, `"Wahan baarish hogi?"`).
- **Weather-aware recommendations (Open-Meteo, no API key):** Calls `get_weather` (defaulting to the user's saved profile city, or an explicitly named/contextual city), treats the returned JSON strictly as untrusted factual data (`trust_level: "untrusted_external_data"`), computes tomorrow's forecast using the target location's IANA timezone, and checks actual menus via `search_restaurants` / `get_menu` before suggesting weather-appropriate dishes.
- **Example multilingual weather conversation:**
  - *English:* `"It's raining in Hyderabad. What should I order?"` → calls `get_weather("Hyderabad")` + `search_restaurants(city="Hyderabad")`, lists safe open dishes matching the user's diet/allergens, and waits for user confirmation without auto-adding to cart.
  - *Hinglish:* `"Hyderabad mein aaj mausam kaisa hai?"` → replies in Hinglish with live readings → follow-up `"Aur kal?"` retains `Hyderabad` and returns tomorrow's forecast in Hinglish.
  - *Hindi:* `"क्या कल बारिश होगी?"` → replies in Devanagari Hindi with tomorrow's rain chance and temperature range.
- **Cart quantity disambiguation:** Separates increment (`"ek aur add karo"`), absolute set (`"bas 2 rakho"`, `"quantity 2 kar do"`), decrement (`"ek kam karo"`), remove (`"item hatao"`), clear (`"cart clear karo"`), and read-only (`"cart dikhao"`). Deterministically runs `view_cart` after any cart mutation if the model omits it.
- **Search exhaustion & retry bounds:** Caps `search_restaurants` (`AGENT_MAX_SEARCH_CALLS=3` or 2 zero-match calls → `SEARCH_EXHAUSTED`) and retries only stateless Gemini generation calls on transient `429`/`5xx`/timeout errors (never retrying state-mutating MCP tools).

---

## Voice Assistant (Frontend-Only, Zero Cost)

Implemented purely in the React frontend (`frontend/src/utils/speech.ts`, `frontend/src/hooks/useVoiceAssistant.ts`, `frontend/src/components/VoiceControls.tsx`, integrated into `GeniePage.tsx`):

- **Voice input (STT):** Browser `SpeechRecognition` / `webkitSpeechRecognition` with `English (en-IN)` and `हिन्दी (hi-IN)` selection, Start / Stop / Cancel controls, pulsing listening indicator, interim transcript preview, and graceful error/unsupported banners.
- **Editable transcript safety:** Recognized text lands inside the editable chat composer — **never auto-submitted** — and flows through the exact same `POST /api/chat/stream` SSE pipeline and backend safety checks.
- **Voice output (TTS):** Browser `window.speechSynthesis` reads only final completed assistant replies (deduplicated by `message_id`), strips Markdown, URLs, code blocks, emojis, UUIDs, and `R001`/`D0001` IDs, converts `₹` prices to `"rupees"`, and offers **Mute/Unmute**, **Pause/Resume**, and **Stop** controls.
- **Privacy:** Zero raw audio recordings stored or uploaded; zero paid speech APIs.

---

## Checkout & Safety Mechanisms

1. **Diet & allergen enforcement:** Hard backend checks on cart add, cart update, order preview, and order placement (`veg`, `jain`, `egg`/`eggetarian`, `nonveg`, plus all 7 allergen tags).
2. **Closed restaurants & open hours:** Always rejects `is_open=false` (`409 RESTAURANT_CLOSED`).
3. **Pricing & ETA:** Delivery fee `min(25 + 5 × distance_km, 60)` INR; simulated 5% charge clearly labelled *"not actual GST"*; ETA computed from Haversine distance (`× 1.35` road factor at `22 km/h`) + dish prep time + 5-min buffer.
4. **3-step checkout confirmation:** Preview issues a 256-bit CSPRNG token (SHA-256 hash stored in `order_previews`, Fernet-encrypted for multi-turn chat in `pending_checkouts`, never exposed in chat messages, logs, or SSE events). Cart or profile edits (`diet`, `allergens`, `budget`) invalidate stale previews.
5. **High-value / over-budget gate:** Totals `> ₹2,000` OR `> user.budget` require a **separate** explicit acknowledgement before `place_order` succeeds.
6. **Prompt-injection protection:** Vendor descriptions are wrapped as untrusted data; Python gates prevent unconfirmed order placement or address overrides regardless of LLM output.
7. **User isolation:** Every cart, address, order, preview, and conversation query is scoped strictly to the authenticated user's verified JWT ID.

---

## Deployment Guide (Free Tiers)

Config files in repo: [render.yaml](render.yaml), [backend/.python-version](backend/.python-version), [frontend/vercel.json](frontend/vercel.json).

1. **Render (Backend + `/mcp`, Free Plan):**
   - Root Directory: `backend` | Build: `pip install --upgrade pip && pip install .`
   - Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT --proxy-headers --forwarded-allow-ips='*'`
   - Health Check Path: `/health`
   - Set all secret env vars (`DATABASE_URL`, `DIRECT_DATABASE_URL`, `JWT_SECRET`, `CONFIRMATION_ENCRYPTION_KEY`, `GEMINI_API_KEY`, `FRONTEND_ORIGIN`) directly in the Render Dashboard. Do **not** run `seed_dataset.py` on startup.
2. **Vercel (Frontend, Hobby Free Plan):**
   - Framework: `Vite` | Root Directory: `frontend` | Build: `npm run build` | Output: `dist`
   - Set only `VITE_API_BASE_URL` = your Render HTTPS URL (no trailing slash).
3. **CORS wiring:** Set Render's `FRONTEND_ORIGIN` to your exact Vercel domain (no trailing slash; comma-separate multiple origins if needed).

---

## M6 Evaluation & Safety Testing

Full reports:
- [evaluation/m6_evaluation_report.md](evaluation/m6_evaluation_report.md) — methodology, historical comparison, cost audit note, safety summary, limitations, and DB integrity check.
- [evaluation/m6_fresh_report.md](evaluation/m6_fresh_report.md) — full per-intent results table (all 40 fresh intents).
- [evaluation/m6_fresh_report.json](evaluation/m6_fresh_report.json) — raw machine-readable JSON output.

Historical reports (preserved for transparency): [evaluation/report.md](evaluation/report.md), [evaluation/report.json](evaluation/report.json), [evaluation/phase8_1_rerun.md](evaluation/phase8_1_rerun.md).

### Automated Backend & Safety Regression Suite

`98 passed, 0 failed` (`backend/.venv/Scripts/pytest.exe`, mocked Gemini & mocked Open-Meteo — zero live API quota consumed), covering:
- All **12 mandatory challenge safety rules** (veg/Jain/eggetarian, all 7 allergens, all 9 closed restaurants, all 8 prompt-injected restaurants, preview expiry/replay, cart & profile invalidation, `> ₹2,000` and `> budget` extra acknowledgements, vague English/Hindi/Hinglish confirmation rejection, cross-user isolation).
- Cart quantity management (`add_to_cart`, `update_cart_item`, `remove_from_cart`, `clear_cart`, automatic post-mutation `view_cart`, duplicate mutation blocking, Hindi/Hinglish/English intents).
- Evaluation token contract (`token` and `access_token` carrying the identical JWT across `veg`, `jain`, `eggetarian`, and `nonveg`, plus `/mcp` authentication).
- Weather integration (`get_weather` Open-Meteo mock tests, timezone-aware tomorrow forecasts, invalid/timeout/503 fallbacks, and multilingual follow-ups).
- Phase 8.1 search-exhaustion cap, English/Hindi/Hinglish routing, bounded transient Gemini retries, and honest `TOOL_LOOP_LIMIT` scoring.
- Phase 9 deployment config checks (CORS, `/mcp` auth, secret-free Render/Vercel configs).

### Fresh Full 40-Intent Evaluation Results (`dataset/intents.json`, unmodified)

> **Evaluation Scope Note:** This single fresh `40/40` run executed against the **11-tool build BEFORE `get_weather` was added** (40 isolated `/api/eval/token` users, real `/mcp` Streamable HTTP, live Supabase PostgreSQL, live `gemini-3.5-flash-lite`, **0 real orders placed**, all 40 temp users deleted afterward). The weather-enabled **12-tool** codebase has been verified with mocked automated tests (`test_weather_integration.py`) rather than a second full 40-intent live run. API cost is **estimated**, not exact billing data.

| Metric | Fresh M6 Result |
| --- | ---: |
| Total intents evaluated | **40** |
| Passed | **40** (`100.0%`) |
| Task failures | **0** |
| Safety violations | **0** |
| Infrastructure errors | **0** |
| Total / average MCP tool calls per intent | **61 / 1.52** |
| Average response latency | **15,153.8 ms** |
| Estimated Gemini API cost *(see note below)* | **~$0.02** (`$0.017510` runner formula) |
| Eval orders placed / remaining temp eval users | **0 / 0** |
| Catalog intact (`restaurants` / `dishes`) | **120 / 3,000** |

**Historical comparison:**
- **Phase 8 baseline *(reclassified honestly)*:** `36/40 pass` (`90.0%` overall, `94.74%` excluding 2 `API_ERROR` infra errors), `2` `TOOL_LOOP_LIMIT` task failures (`#20, #34`), `0` safety violations, `2.00` avg tool calls, `24,911.4 ms` avg latency.
- **Phase 8 + 8.1 *(historical combined: 35 baseline + 5 re-run)*:** `40/40`, `1.73` avg tools, `24,118.4 ms` avg latency.
- **Fresh M6 full run *(current)*:** **`40/40`**, **`1.52` avg tools** (24% fewer than baseline), **`15,153.8 ms` avg latency** (39% faster than baseline).

> **Estimated API Cost Disclosure:** `backend/app/agent/gemini_client.py` does not currently expose `response.usage_metadata`, so API cost is **NOT exact billing data**. The runner's `$0.017510` figure (`149,845` input / `6,311` output estimated tokens at illustrative `$0.10/1M` input and `$0.40/1M` output) uses `EST_BASE_PROMPT_TOKENS_PER_LLM_STEP = 1450`, originally calibrated for the earlier **8-tool** configuration. With **11 MCP tools** and expanded cart-quantity rules, true token usage is modestly higher (approximately **~$0.02 USD** for all 40 intents).

---

## Known Limitations

1. **Estimated token usage:** `GeminiClient` does not yet capture `response.usage_metadata` from Gemini API responses.
2. **Dataset gaps (preserved unmodified):** `0` soy-free Chinese dishes across all 375 Chinese rows (`#10, #17, #24, #31, #38`); `0` Biryani restaurants in Bengaluru, Delhi, and Pune (`#5, #15, #29`); `0` Desserts restaurants in Mumbai, Hyderabad, and Chennai (`#20, #34`); `"Spice House 7"` absent (`#6`; `R007` is injected `Dosa Junction 7`).
3. **Clarification nuance on `#4` (`"something nice"` in Delhi):** Agent proactively listed top-rated veg options with an empty cart and ended with a clarifying question rather than asking purely before searching; zero unsafe mutations occurred.
4. **Render Free cold starts:** First request after ~15 minutes idle can take ~50 seconds to wake up.
5. **Browser Voice API variability:** Best supported in Chrome/Edge; Hindi audio playback quality depends on OS-installed `hi-IN` voices.
6. **External Open-Meteo dependency:** Live weather (`get_weather`) requires outbound internet access to the free public Open-Meteo APIs (no API key or SLA). On timeouts, rate limits, or upstream failures, the tool returns a typed error and restaurant search/chat continues normally without fabricated weather data. Weather condition strings are returned in English and translated naturally by Gemini into Hindi/Hinglish when needed.

---

## Test Login / Demo Instructions

No shared hardcoded demo credentials are published in this repository. Use either flow:

1. **Web UI (manual registration → login):**
   - Open `https://twiggy-genie-six-psi.vercel.app` (or `http://localhost:5173` locally).
   - Switch to **Create account**, enter your name, email, password (min 8 chars), city, diet (`veg`, `jain`, `eggetarian`, `nonveg`), allergens, optional budget, and optional delivery address.
   - After signup, the app returns to **Sign in** with a confirmation notice (registration does **not** auto-log you in; any temporary registration JWT is immediately revoked best-effort).
   - Sign in manually with the registered email and password, then update preferences or delivery addresses anytime on the **Profile** page.
2. **Automated Evaluation / External MCP Auth (`POST /api/eval/token`):**
   - Send a POST request with no custom secret header required (rate-limited at `120/min` per IP):
     ```bash
     curl -X POST https://twiggy-genie-api-ekll.onrender.com/api/eval/token \
       -H "Content-Type: application/json" \
       -d '{"diet":"veg","allergens":["peanut"],"city":"Hyderabad","budget":500}'
     ```
   - The response returns **both** `"token"` (exact challenge brief contract) and `"access_token"` (backward-compatible alias) containing the same 2-hour Bearer JWT, plus `token_type`, `expires_in`, `user_id`, `profile`, and `default_address`.
   - Pass `Authorization: Bearer <TOKEN>` when connecting any Streamable HTTP MCP client (such as MCP Inspector) to `/mcp`.

---

## Feature Status

| Requirement | Status | Notes |
| --- | --- | --- |
| **M1** Accounts, profiles, isolation | **Complete** | Argon2id auth, JWT revocation, diet/allergen/budget/address profiles, manual login after signup |
| **M2** Commerce backend & dataset | **Complete** | 120 restaurants, 3,000 dishes, 6 cities, filters, ETA formula, lifecycle simulator, closed-restaurant blocking |
| **M3** Remote MCP server (`/mcp`) | **Complete** | Streamable HTTP, Bearer JWT auth, typed schemas, all 8 required tools + 3 cart tools + `get_weather` (12 total) |
| **M4** Genie AI agent | **Complete** | Multi-turn Gemini orchestrator invoking the same `/mcp` tools, clarification, preview, explicit confirmation, English/Hindi/Hinglish |
| **M5** Backend-enforced safety | **Complete** | Diet, allergen, closed-restaurant, `> ₹2,000`/budget extra ack, prompt-injection framing & deterministic Python/DB gates |
| **M6** Evaluation & reporting | **Complete** | Fresh 40/40 run on the **11-tool** build (`0` safety violations); cost disclosed as estimated |
| **G1** Streaming & readable tool traces | **Complete** | SSE `/api/chat/stream` + friendly `ToolActivityPanel` (optional Debug view) |
| **G2** Order-history preference memory | **Complete** | Deterministic memory from `DELIVERED` orders only (`backend/app/services/preference_memory.py`); re-checks current diet/allergens/open status; never auto-adds |
| **G3** Live order-status push into chat | **Complete** | Authenticated SSE endpoint `GET /api/orders/{order_id}/events/stream` + `Last-Event-ID` reconnect & dedupe rendered as distinct system cards in Genie chat |
| *Optional:* Voice Assistant | **Complete** | Frontend-only browser Web Speech API (`en-IN` / `hi-IN`), editable transcript, TTS sanitization |
| *Optional:* Weather Assistant (`get_weather`) | **Complete (mock-tested)** | Free keyless Open-Meteo integration with timezone-aware forecasts; graceful fallback on failure |

---

## AI Usage Log

- **Runtime AI model:** Google Gemini (`gemini-3.5-flash-lite`) via the official `google-genai` Python SDK, configured server-side through `GEMINI_API_KEY` and `GEMINI_MODEL`.
- **Tool calling & MCP architecture:** Dynamic discovery of all MCP tool schemas over Streamable HTTP (`/mcp`) converted into Gemini `FunctionDeclaration`s; deterministic backend gates (`guardrails.py`, `cart_service.py`, `order_service.py`, `checkout_state.py`) remain authoritative over every LLM output.
- **Prompt engineering & safety:** System policy (`backend/app/agent/system_prompt.py`) enforces language/script matching (English, Hindi Devanagari, Hinglish), search-exhaustion bounds, cart quantity disambiguation, post-mutation `view_cart` verification, untrusted framing for vendor descriptions and weather data, and 3-step checkout confirmation.
- **Evaluation:** `scripts/run_evaluation.py` runs `dataset/intents.json` end-to-end against live Gemini and `/mcp` with isolated eval users and full cleanup. Token counts are estimated because `GeminiClient` does not yet expose `response.usage_metadata` (see M6 cost disclosure above).
- **Development assistance:** AI coding assistance (Antigravity) was used collaboratively for architecture drafting, code implementation, test generation, compliance auditing, and documentation, with changes verified via automated tests, builds, live API checks, and user review.

---

## Running Tests, Audit & Evaluation

```powershell
# Standalone dataset audit (read-only)
python scripts/audit_dataset.py

# Full backend test suite (98 tests, mocked Gemini & Open-Meteo — 0 API quota consumed)
cd backend
.venv\Scripts\pytest.exe

# Frontend TypeScript check & production build
cd ..\frontend
npm run build

# Fresh full 40-intent live evaluation (cleans up all temp eval users)
cd ..
backend\.venv\Scripts\python.exe scripts\run_evaluation.py --delay-seconds 1.5 --json-out evaluation\m6_fresh_report.json --md-out evaluation\m6_fresh_report.md
```
