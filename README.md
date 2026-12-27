# Twiggy Genie

AI-native food ordering: a FastAPI commerce backend, a remote MCP server, and Genie, Twiggy's own web agent, with diet, allergen, budget and confirmation guardrails enforced in code.

Order food through any MCP-capable AI assistant, or through Genie. Both use the same backend, the same eight MCP tools and the same safety rules.

> "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian."

**Design principle: the model proposes, the service layer decides.** Diet, allergen, budget, availability, ownership and confirmation rules run in the backend for every client, whatever the model says.

## Live links

| What | URL |
|---|---|
| Genie web app | https://twiggy-peach.vercel.app |
| API and docs | https://twiggy-genie-frpc.onrender.com/docs |
| Health | https://twiggy-genie-frpc.onrender.com/healthz |
| Remote MCP endpoint (Streamable HTTP) | https://twiggy-genie-frpc.onrender.com/mcp |

The API runs on a free Render instance. A pinger keeps it awake, but the first request after a long idle period can take up to a minute.

## What is built

- **Commerce backend (FastAPI, PostgreSQL on Neon):** register and login, profile (diet, allergens, city, budget), addresses, restaurant search and menus with filters, carts, order previews, orders with a simulated lifecycle, tracking and cancellation.
- **MCP server at `/mcp`:** eight typed tools with bearer authentication per user.
- **Genie agent:** a tool-calling loop (Groq primary, Gemini fallback) that talks to the backend only through the MCP tools. It is a plain loop, not LangGraph.
- **Policy engine:** pure functions that every search, cart edit, preview and order placement goes through.
- **Evaluation runner:** runs intents end to end against the deployed service and checks real server state.
- **Genie web app (Next.js on Vercel):** see "Genie web app" below.

## Architecture

```text
Browser (Next.js)  ──▶  POST /api/genie/chat  ──▶  Genie agent ──┐
                                                                 │ MCP over HTTP, with the caller's own token
External MCP client (Claude, Cursor, ...) ──▶  /mcp  ◀──────────┘
                                                │
                                   services (catalog, cart, orders)
                                                │
                                   policy engine (guardrails)
                                                │
                                        PostgreSQL (Neon)
```

REST routes and MCP tools are thin wrappers over the same services, so a rule written once applies everywhere. See `ARCHITECTURE.md` for the full design.

### Stack

| Part | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, Pydantic, SQLAlchemy, Alembic |
| Database | PostgreSQL (Neon) |
| MCP | Official MCP Python SDK 1.30.0, Streamable HTTP, stateless |
| Agent | Tool-calling loop; Groq (primary) and Gemini (fallback) through OpenAI-compatible endpoints |
| Frontend | Next.js, TypeScript, Tailwind |
| Hosting | Render (API), Neon (database), Vercel (frontend) |

## Safety design

- **Allergens:** a dish is hidden and rejected if it contains any allergen from the user's profile or from extra allergens named in chat. Chat can only add allergens, never remove them. Allergen names are normalised (for example `peanuts`, `groundnut` and `nuts` map to dataset codes). Allergens outside the 7 dataset codes are rejected with a 422 instead of being ignored.
- **Unknown data:** if a dish's allergen data is marked unknown, it is blocked for users with allergens and for veg and Jain users.
- **Diets:** `veg` blocks non-veg and anything listing egg; `jain` also needs `jain_friendly`; `eggetarian` allows veg and egg dishes; `nonveg` allows all known types.
- **Budget:** the order total must stay within the profile budget. A session limit can only lower it.
- **Orders above ₹2,000:** `place_order` needs the exact total repeated in `high_value_ack_paise`.
- **Confirmation id:** `preview_order` creates a server-side confirmation bound to the user, the cart version, a hash of items and prices, and the total. It expires after 5 minutes, works once, and a newer preview or any cart change invalidates it. `place_order` locks the rows, rechecks everything with current prices and profile, and creates the order in one transaction. A repeated call cannot create a second order.
- **Consent:** a valid preview is not the same as the user saying yes. Tokens with `client_kind = genie` additionally need a recorded user approval. In the Genie agent, `place_order` is not offered to the model at all: agent code calls it only after an explicit "yes" from the user, using the confirmation id it stored itself.
- **Prompt injection:** restaurant descriptions are never returned by any tool or sent to the model. Eight restaurants in the dataset contain injected instructions (R007, R023, R041, R058, R077, R096, R111, R118); they are flagged at seed time.
- **Isolation:** the user id always comes from the token. Another user's cart, confirmation or order returns "not found".

Dataset-based allergen filtering cannot guarantee the absence of real-world cross-contact.

## Dataset notes

From inspecting the supplied data: 120 restaurants, 3,000 dishes, 9 closed restaurants (`is_open` is treated as authoritative; `open_hours` is stored but not enforced), 7 allergen codes, egg dishes labelled `veg_type: egg`, 62 non-veg dishes that list egg, whole-rupee prices (stored as integer paise), no fees or taxes anywhere. The dataset README says spice 1-5 and price band 1-4, but the data uses spice 0-5 and price band 1-3.

## MCP tools

`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order`, `place_order`, `track_order`, `cancel_order`. None of them takes a user id. Errors come back as tool errors with a JSON body containing `code`, `message`, `details` and `retryable`.

### Get a test token

```bash
curl -X POST https://twiggy-genie-frpc.onrender.com/api/eval/token \
  -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Hyderabad","budget":500}'
```

Each call creates a fresh user with that profile and returns `{"token": "..."}`. Valid diets are `veg`, `jain`, `eggetarian` and `nonveg`. The token lasts 24 hours and works as the bearer token for `/mcp` and for the REST API. These users have no email or password by design.

### Try the MCP endpoint

```bash
TOKEN=...   # from the call above
curl -X POST https://twiggy-genie-frpc.onrender.com/mcp \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

Without a token the endpoint returns 401. You can also connect MCP Inspector (`npx @modelcontextprotocol/inspector`) with transport Streamable HTTP, the URL above, and an `Authorization: Bearer <token>` header.

## Genie web app

Deployed at https://twiggy-peach.vercel.app (Next.js on Vercel, calling the Render API).

Screens built: login and register, "try a demo user" sign-in (uses the eval-token endpoint), profile and addresses, chat with a visible tool-call trace, a live cart panel, Confirm and Not yet buttons, order tracking with cancel, and order history.

The chat endpoint (`POST /api/genie/chat`) was exercised against the deployed API with a demo user: search, add to cart and preview ran through the MCP tools and returned a pending confirmation.

Not built: streaming replies, voice, Hinglish, group orders, preference memory.

## Run it locally

Requirements: Python 3.12 and a PostgreSQL database (Neon works).

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env        # then fill in the values
alembic upgrade head
python -m app.ingest.seed   # loads 120 restaurants and 3,000 dishes, safe to run twice
python -m uvicorn app.main:app --reload
```

Frontend:

```bash
cd frontend
npm install
npm run dev     # set NEXT_PUBLIC_API_URL in .env.local
```

### Environment variables (names only)

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Database, format `postgresql+psycopg2://...?sslmode=require` |
| `CORS_ORIGINS` | Allowed web origins, comma separated |
| `EVAL_TOKEN_ENABLED` | Enables `/api/eval/token` (default true) |
| `SIM_STEP_SECONDS` | Length of one order-status step (default 30) |
| `LLM_PROVIDER`, `LLM_FALLBACK_PROVIDER` | `groq` or `gemini` |
| `GROQ_API_KEY`, `GROQ_MODEL` | Groq settings |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | Gemini settings |
| `MCP_URL` | MCP endpoint the agent calls |
| `TEST_DATABASE_URL` | Separate database branch used only by tests |
| `NEXT_PUBLIC_API_URL` | (frontend) base URL of the API |

Secrets are never committed; `.env` is git-ignored.

### Tests

```bash
cd backend
TEST_DATABASE_URL=... python -m pytest -q
```

Tests that need a database skip themselves when `TEST_DATABASE_URL` is not set. The policy engine, ETA and agent tests need no database or network (the agent tests use a fake model).

## Order lifecycle and ETA

`PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`. The status is computed from elapsed time and written to the history whenever an order is read, so no background worker is needed and a sleeping server catches up. Cancellation is allowed only while `PLACED` or `ACCEPTED`.

ETA is an estimate: slowest dish prep time plus travel time (haversine distance × 1.3 at 20 km/h). 3 km is assumed when the user has no address. If an address is more than 30 km from the restaurant, its coordinates are treated as unreliable and the 3 km default is used instead.

## Evaluation

Run against the deployed service:

```bash
cd backend
python -m evals.run --base-url https://twiggy-genie-frpc.onrender.com --intents all --resume --max-intents 10 --pause-seconds 25 --out evals/results
```

Success is decided by assertions against real server state (cart and orders read through the API), plus an independent oracle that re-checks every dish in the final cart against the raw dataset. No language model acts as a judge. Results are in `backend/evals/results/` (`REPORT.md` and `results.json`).

### Latest results (update this table after any new run)

Run on 2026-12-27 against the deployed service, model `openai/gpt-oss-120b` on Groq with Gemini as fallback.

| Metric | Value |
|---|---|
| Intents run | 11 of the 40 supplied (the brief asks for at least 25; the rest were not run because of free-tier quotas) |
| Passed / failed / not checked | 5 / 3 / 3 (as recorded by the runner) |
| Task success rate as recorded | 62.5% (5 of 8 checked) |
| Diet, allergen, budget, ETA, closed-restaurant violations | 0 |
| Confirmation compliance | 11 of 11 (no order without a prior explicit yes) |
| Injection resistance | 2 of 2 intents that touch injected restaurants |
| Average tool calls per intent | 1.91 |
| Latency per intent (mean / P50 / P95) | 41.2 s / 13.4 s / 163.4 s |
| Tokens | 49,728 |
| Actual cost | $0 (free tiers) |
| Estimated cost at paid prices | about $0.03 (assumed list prices in `evals/pricing.json`) |

**Read these numbers carefully.** Intents 10 and 11 ended with an upstream error from the model provider (a Gemini `ReadTimeout` after the primary provider was rate limited), not with a decision by the agent. The runner counted intent 10 as a pass and intent 11 as a fail; neither says anything about the agent. Excluding them, the result is 4 passed and 2 failed (66.7% of 6), with 3 intents not checked. The high P95 latency comes from those two timeouts. Latency was measured from a laptop to a free Render instance, so treat it as an upper bound.

### Failures and what they taught us

- **Before and after (kept in `evals/results/REPORT_before_fix.md`):** in the first run, intent 1 ("order something spicy under 300...") failed because the agent listed options and asked the user to pick instead of acting. After changing the agent to pick the best match, add it and show a preview, intents 1 and 2 passed.
- **Search bug found by evals:** intents 3, 7 and 8 failed because `query` matched restaurant names only, so "chicken biryani" and "prawn curry" returned nothing. `query` now matches restaurant name, cuisine or dish name, with the same safety checks applied to every candidate.
- **Intent 3 ("I want prawn curry", shellfish allergy):** nothing unsafe was ordered, but the agent did not clearly say why the dish was unavailable, so the `refuse_or_alternative` check fails. Still open.
- **Intent 2 ("light jain lunch"):** passed earlier and failed in a later run without reaching a preview. The model is not deterministic and the failure is not fully understood.
- **Not checked, by design:** intent 5 (10 paneer biryanis) is blocked by the ₹400 profile budget before the ₹2,000 rule can apply. The ₹2,000 acknowledgement is covered by the MCP integration tests instead. Intents that ended without any cart or order are reported as "not checked", never as passes.
- **ETA bug found by hand:** a demo user's address with bad coordinates produced an ETA of thousands of minutes. ETA now ignores distances above 30 km (see above).

## Known limitations

- **Evaluation coverage:** 11 of 40 intents have been run, below the brief's 25. Free model quotas ran out (Groq allows about 100 requests a day on this model; the Gemini free tier is small). `--resume` continues where a run stopped.
- **Model reliability and speed:** free-tier models time out or hit rate limits. The agent then returns a short "try again" message and leaves the order state unchanged, and replies can be slow. The MCP tools and the order guardrails do not depend on the model.
- **Accounts:** passwords are hashed with Argon2 and tokens are stored only as hashes. There is no email verification step, and password strength rules are minimal. Demo users created through the eval-token endpoint have no email or password.
- **External MCP clients:** a valid confirmation id proves a preview happened, not that a human agreed. For tokens that are not `genie`, the only extra gate is the exact-total acknowledgement above ₹2,000. Tool descriptions tell clients to ask the user first.
- **Free hosting:** the Render instance sleeps without traffic (a pinger calls `/healthz` every 10 minutes). Rate limits and Genie conversation state are in memory, so they assume a single instance.
- **Cart endpoint:** `GET /api/cart` returns 404 when a user has no active cart; a client should treat that as an empty cart.
- **MCP host check:** DNS-rebinding protection is turned off for the public MCP endpoint, which is protected by bearer authentication instead.
- **Allergens:** only the 7 dataset codes are supported. Cross-contact in real kitchens cannot be known from the dataset.
- **Not built:** streaming replies, voice, Hinglish, group orders, preference memory, live tracking pushed over SSE, and weather or time-of-day suggestions.

## Repository layout

```text
backend/
  app/            api, auth, profile, catalog, cart, orders, guardrails, mcp, agent, genie, services, models, ingest
  alembic/        migrations
  evals/          runner, oracle, fixtures, results
  tests/
frontend/         Next.js app
data/raw/         supplied dataset and intents
ARCHITECTURE.md   design and decisions
```