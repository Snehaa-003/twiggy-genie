# Twiggy Genie

An MCP-powered AI food ordering platform for India with backend-enforced dietary/allergen guardrails, secure multi-step checkout, real-time order tracking, and Gemini natural-language orchestration.

> **Current Status:** Phases 1–6 (Backend, Supabase PostgreSQL, Auth/Profiles, Commerce REST API, Remote `/mcp` Server, and Gemini Chat/SSE Agent) are complete. Frontend, voice, and deployment follow in later phases.

## Architecture Overview

- **Backend:** Python 3.11+, FastAPI, SQLAlchemy 2.x, Alembic, `psycopg` v3
- **Database:** Supabase PostgreSQL (`restaurants`: 120, `dishes`: 3,000; `dataset/intents.json` is evaluation-only)
- **Remote MCP Server:** Official Python MCP SDK (`mcp==1.30.0`), Streamable HTTP at **`/mcp`** (`stateless_http=True`, Bearer JWT auth)
- **AI Agent:** Official Google GenAI SDK (`google-genai`), invoking all 8 MCP tools through an official MCP `ClientSession` connected to `/mcp` with the authenticated user's Bearer token
- **Security:** Argon2id password hashing, HS256 JWTs (24h web, 2h eval), token revocation, Fernet-encrypted pending checkout tokens, backend-enforced diet/allergen/closed-restaurant/high-value checks, and untrusted vendor-text framing

See [ARCHITECTURE.md](ARCHITECTURE.md) for full schema, MCP tool contracts, security design, and client guides.

## Local Setup

```powershell
cd backend
copy .env.example .env
# Populate DATABASE_URL, DIRECT_DATABASE_URL, JWT_SECRET,
# CONFIRMATION_ENCRYPTION_KEY, and GEMINI_API_KEY in backend/.env.
# Never commit backend/.env or expose secrets to frontend code.

uv venv .venv --python 3.11
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\python.exe -m app.seed.seed_dataset
.venv\Scripts\uvicorn.exe app.main:app --reload
```

### Generate Required Keys Locally
```powershell
# Fernet encryption key for pending multi-turn checkout tokens
backend\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

### Environment Variables (`backend/.env`)
- `DATABASE_URL` / `DIRECT_DATABASE_URL` — Supabase pooler (`6543`) and direct (`5432`) URLs with `sslmode=require`
- `JWT_SECRET`, `JWT_WEB_EXPIRE_HOURS=24`, `JWT_EVAL_EXPIRE_HOURS=2`
- `GEMINI_API_KEY`, `GEMINI_MODEL=gemini-3.5-flash-lite`, `GEMINI_TIMEOUT_SECONDS=30`
- `AGENT_MAX_TOOL_STEPS=8`, `AGENT_MAX_HISTORY_MESSAGES=20`
- `MCP_SERVER_URL` *(optional; leave empty to connect in-process to `/mcp`)*
- `CONFIRMATION_ENCRYPTION_KEY` — Fernet base64 key for encrypting pending confirmation IDs at rest
- `ENFORCE_OPEN_HOURS_CLOCK=false`, `DELIVERY_FEE_BASE=25`, `DELIVERY_FEE_PER_KM=5`, `DELIVERY_FEE_MAX=60`, `SIMULATED_CHARGE_RATE=0.05`, `HIGH_VALUE_ORDER_THRESHOLD=2000`

*(Note: Gemini free-tier quotas vary by project and may return HTTP `429`. The backend handles quota errors gracefully and caps tool steps per turn.)*

## Key Endpoints

- **Health:** `GET /health`
- **Auth & Eval:** `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/eval/token`
- **Profile & Addresses:** `GET/PATCH /api/profile`, `GET/POST /api/addresses`, `PATCH/DELETE /api/addresses/{id}`
- **Catalog:** `GET /api/restaurants`, `GET /api/restaurants/{id}`, `GET /api/restaurants/{id}/menu`
- **Cart:** `GET /api/cart`, `POST /api/cart/items`, `PATCH/DELETE /api/cart/items/{item_id}`, `DELETE /api/cart`
- **Orders:** `POST /api/orders/preview`, `POST /api/orders/place`, `GET /api/orders`, `GET /api/orders/{id}`, `GET /api/orders/{id}/track`, `POST /api/orders/{id}/cancel`
- **Gemini Chat & SSE:** `POST /api/chat`, `POST /api/chat/stream`, `GET /api/chat/conversations`, `GET/DELETE /api/chat/conversations/{id}`
- **Remote MCP:** `POST/GET/DELETE /mcp` (Streamable HTTP, `Authorization: Bearer <JWT>`)

### Example Chat Request
```bash
curl -X POST http://127.0.0.1:8000/api/chat \
  -H "Authorization: Bearer <YOUR_JWT>" \
  -H "Content-Type: application/json" \
  -d '{"message":"Find good vegetarian restaurants in Hyderabad"}'
```

## Running Tests & Dataset Audit

```powershell
# Standalone dataset audit (read-only)
python scripts/audit_dataset.py

# Full backend test suite (uses mocked Gemini — 0 API quota consumed)
cd backend
.venv\Scripts\pytest.exe
```
