# Tomato Live: order dispatch and live tracking backend

FastAPI + PostgreSQL. One deployable, clear modules. API docs at `/docs`.

## Architecture

```
HTTP API (FastAPI) ──> PostgreSQL <── dispatch worker (background thread, same deployable)
   │                       ▲
   └── SSE tracking ───────┘  (reads state, pushes changes)
```

| Module | What it does |
|---|---|
| `app/routers/auth.py`, `deps.py`, `security.py` | JWT auth, roles (customer, restaurant, rider, admin), PBKDF2 password hashes |
| `app/errors.py` | One error format: `{"error": {"code", "message", "details"}}` |
| `app/routers/orders.py` | Order API, state machine, `Idempotency-Key` |
| `app/routers/payments.py` | Signed webhook, replay protection |
| `app/routers/riders.py` | Location pings, offers list, accept |
| `app/dispatch.py` | Queue-driven dispatch worker |
| `app/routers/tracking.py` | Live tracking over SSE with ETA |
| `app/routers/support.py`, `app/delay.py` | AI support, delay classification for ops |
| `app/routers/eval_hooks.py` | Test hook, only when `ENABLE_EVAL=true` |

## Endpoints

| Method and path | Who |
|---|---|
| `POST /api/auth/register`, `POST /api/auth/login`, `GET /api/auth/me` | anyone / logged in |
| `POST /api/orders` (header `Idempotency-Key` required) | customer |
| `GET /api/orders/:id` | customer, restaurant, assigned rider, admin |
| `POST /api/orders/:id/status` `{"status": "ACCEPTED"}` | by role, see below |
| `GET /api/orders/:id/track` | SSE stream |
| `POST /api/riders/:id/location` `{"lat","lng"}` | rider |
| `GET /api/riders/:id/offers` | rider |
| `POST /api/riders/:id/offers/:offerId/accept` | rider |
| `POST /api/payments/webhook` | mock payment provider |
| `POST /api/support/ask` `{"question", "order_id"?}` | customer, admin |
| `GET /api/ops/delays` | admin |
| `POST /api/eval/actors` | test hook |

### State machine

`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`

- ACCEPTED, READY: restaurant (or admin). ACCEPTED also needs `paid = true`, otherwise `409 payment_required`.
- PICKED_UP, DELIVERED: the assigned rider (or admin).
- CANCELLED: customer or restaurant from PLACED or ACCEPTED; admin also from READY.
- Anything else: `409 illegal_transition`. The order row is locked (`SELECT ... FOR UPDATE`) while the status changes.

### Live tracking

`GET /api/orders/:id/track` is Server-Sent Events. Send `Authorization: Bearer <jwt>`, or `?token=<jwt>` for browsers.
Each message is `data: {json}` with `type` (`snapshot` first, then `update`), `status`, `rider {id, lat, lng}`, `drop`, `eta_seconds`, `eta_basis`, `ts`.
A message is sent whenever the status or the rider position changes; `: ping` comments keep the connection alive. The stream closes after DELIVERED or CANCELLED.
ETA = straight-line distance at 20 km/h (rider to restaurant to customer before pickup, rider to customer after). It changes with every location ping.

## How dispatch avoids double assignment (walkthrough notes)

1. **Queue, not the request.** Marking an order READY only inserts a row in `dispatch_jobs`. A worker loop turns jobs into offers. Several workers can run: jobs are claimed with `FOR UPDATE SKIP LOCKED`.
2. **One live offer per order**, enforced by the database: a partial unique index on `offers(order_id) WHERE status IN ('PENDING','ACCEPTED')`.
3. **Accept** locks order, then rider, then offer (always this order, so no deadlock) and checks inside one transaction: offer still PENDING and not expired, order still READY with no rider, rider below capacity. Only then the order gets `rider_id`.
4. **Capacity**: active orders (READY or PICKED_UP, assigned to the rider) plus pending offers must stay below capacity. It is checked with the rider row locked, when offering and again when accepting.
5. **Timeout**: offers live 30 seconds. The worker marks expired offers and offers the order to the next nearest rider who has not had a turn. A rider who accepts after the timeout gets `409 offer_expired`; the order is not affected.
6. Riders silent for 60 seconds are offline and never receive offers.

## Rider locations: how writes scale

Each ping is one indexed single-row `UPDATE` (lat, lng, last_seen) on the rider row, no history rows, so 100 riders at one ping per 5 seconds is about 20 writes per second. Nearest-rider search uses a bounding box on lat/lng, then haversine distance. If volume grows, the next step is Redis GEO (`GEOADD`, `GEOSEARCH`) with a key expiry for the 60 second offline rule; dispatch only needs the `ranked_riders()` function replaced.

## Payments

`POST /api/payments/webhook` checks `X-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>` with a constant-time compare, rejects timestamps older than 5 minutes, checks the amount against the order total, and stores the event id (primary key) so a replay returns `duplicate` and changes nothing. Orders cannot be ACCEPTED until paid.

## AI support

`POST /api/support/ask` finds the customer's order (a customer can only ask about their own), then answers from two tools that read the database: `get_order_status` and `get_delay_analysis`.
- With `ANTHROPIC_API_KEY` set, Claude calls those tools and writes the answer; the system prompt forbids facts the tools did not return.
- Without a key, or if the call fails, a rule-based answer is built from the same data. The response says which one was used (`source`).
- Delay reasons (`AWAITING_PAYMENT`, `RESTAURANT_SLOW_PREP`, `NO_RIDER_AVAILABLE`, `RIDER_OFFLINE`, `DELIVERY_SLOW`, ...) come from `app/delay.py`; ops can list them with `GET /api/ops/delays`.

## Run locally

```
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip
cp .env.example .env                              # fill DATABASE_URL and JWT_SECRET
.venv/bin/uvicorn app.main:app --reload
```

Tables are created on startup. Environment variables: see `.env.example`
(`WEBHOOK_SECRET=whsec_aiopen_r2_test` and `ENABLE_EVAL=true` for the test hooks).

## Deploy

Any host that runs a Dockerfile or `uvicorn` works. Set `DATABASE_URL`, `JWT_SECRET`, `ENABLE_EVAL=true`, `WEBHOOK_SECRET=whsec_aiopen_r2_test`. The host must keep the process running (the dispatch worker lives in it); do not use a platform that sleeps idle services during the evaluation.

## Tests and simulator

```
pytest                                                     # integration tests, needs DATABASE_URL
python scripts/simulate.py --base http://127.0.0.1:8000 --orders 300 --riders 100 --duration 120
```

Tests cover: error format, roles, idempotency, state machine, forged/stale/replayed webhooks, nearest rider, 10 parallel accepts of one offer, capacity, late accept, offline riders, SSE, support answers.
Simulator result on a local run (300 orders, 100 riders, capacity 2): 300 delivered, 0 orders with two riders, 0 riders over capacity, median 1.0 s from READY to accepted.

## Not done

Batching two orders on one route, surge-aware assignment, rate limiting.

## Live link

https://tomato-live-ko92.onrender.com (API docs at /docs)
