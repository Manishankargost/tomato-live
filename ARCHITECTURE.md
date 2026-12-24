# Architecture

Tomato Live is one FastAPI service backed by PostgreSQL. The HTTP API, the dispatch worker and the live tracking stream run in the same deployable, split into modules.

```
 customer / restaurant / rider / admin
              │  HTTPS, JWT
              ▼
   ┌──────────────────────────┐        ┌──────────────────────────┐
   │ FastAPI (app/main.py)    │        │ Dispatch worker thread   │
   │  auth, orders, riders,   │        │ (app/dispatch.py)        │
   │  payments, tracking,     │        │  expires offers          │
   │  support                 │        │  turns jobs into offers  │
   └───────────┬──────────────┘        └────────────┬─────────────┘
               │                                    │
               └───────────────┬────────────────────┘
                               ▼
                        PostgreSQL (Neon)
        users · orders · offers · dispatch_jobs · order_events · payment_events
```

## Modules

| Module | Responsibility |
|---|---|
| `app/routers/auth.py`, `deps.py`, `security.py` | Register, login, JWT (HS256), role checks, PBKDF2 password hashes. A small in-process cache avoids a database read per request. |
| `app/errors.py` | One error shape for every failure: `{"error": {"code", "message", "details"}}`. |
| `app/routers/orders.py` | Create order (idempotent), read order, status changes through a state machine. |
| `app/routers/payments.py` | Signed webhook with replay protection. |
| `app/routers/riders.py` | Location pings, offers list, accept offer. |
| `app/dispatch.py` | Background loop that creates and expires offers. |
| `app/routers/tracking.py` | Server-Sent Events stream with rider position and ETA. |
| `app/delay.py`, `app/routers/support.py` | Order facts, delay classification, support answers, ops report. |
| `app/routers/eval_hooks.py` | Test data hook, only mounted when `ENABLE_EVAL=true`. |

## Data model

- `users`: one table for all roles. Riders also carry `lat`, `lng`, `last_seen`, `capacity`.
- `orders`: status, total, `paid`, drop location, `rider_id`, `idempotency_key`. Unique index on `(customer_id, idempotency_key)`.
- `offers`: one row per offer made to a rider, with status `PENDING`, `ACCEPTED`, `EXPIRED` or `CANCELLED` and `expires_at`. A **partial unique index** on `order_id` where status is `PENDING` or `ACCEPTED` means the database itself refuses a second live offer for an order.
- `dispatch_jobs`: the queue. One row per order that needs a rider.
- `order_events`: append-only history (status changes, payment, offers, assignment). It feeds delay classification and support answers.
- `payment_events`: webhook event ids, primary key, so a replayed event cannot be applied twice.

## Main flows

**Placing and paying.** A customer posts an order with an `Idempotency-Key`. The same key from the same customer returns the same order. The payment provider calls the webhook; once the signature, timestamp and amount check out, `paid` becomes true. The restaurant can only move PLACED to ACCEPTED when `paid` is true.

**Dispatch.** When the restaurant sets READY, the request only inserts a `dispatch_jobs` row and returns. The worker then:
1. expires offers past their 30 second window,
2. picks jobs that have no live offer,
3. locks the order row, finds online riders inside the radius ordered by distance (riders who already had a turn go last), locks the rider row with `SKIP LOCKED`, checks capacity, and inserts an offer.

**Accepting.** The accept endpoint locks order, then rider, then offer, always in that order. Inside that transaction it checks the offer is still PENDING and not expired, the order is still READY and unassigned, and the rider is below capacity. Then the order gets its `rider_id`.

**Tracking.** The SSE endpoint reads the order and rider every second and sends an event when the status or the rider position changes. ETA is straight-line distance at 20 km/h: rider to restaurant to customer before pickup, rider to customer after.

## Why double assignment cannot happen

1. The partial unique index allows only one live offer per order.
2. Accept holds row locks on the order and the rider, so two accepts for the same order are serialised and the second sees the order is taken.
3. Capacity (assigned active orders plus pending offers) is checked while the rider row is locked.
4. Several workers may run at once: jobs are claimed with `FOR UPDATE SKIP LOCKED`, and lock order is the same everywhere, so there is no deadlock.

A rider who accepts after 30 seconds gets `409 offer_expired`. The order stays READY and moves to the next rider.

## Rider locations

A ping is one single-row `UPDATE` (lat, lng, last_seen). No history is stored, so 100 riders pinging every 5 seconds is about 20 small writes per second. A rider is online if `last_seen` is within 60 seconds. Nearest search uses a bounding box and then haversine distance. Index on `(role, last_seen)`.

## Decisions and trade-offs

- **PostgreSQL as the queue.** One less service to run and deploy, and job claiming is transactional with the order lock. The cost is polling (about once a second) instead of push, and more load on the database than a real broker would give.
- **Locations in PostgreSQL, not Redis.** Simple and correct at this size. The next step at higher volume is Redis GEO with key expiry for the offline rule; only `ranked_riders()` in `dispatch.py` would change.
- **SSE instead of WebSocket.** One-way updates only, works through plain HTTP, easy to test.
- **Polling inside the stream.** Each open stream reads the database once a second. Fine for tens of streams, not for thousands; the fix is a pub/sub channel.
- **Worker inside the web process.** One deployable, as the brief allows. On a host that sleeps idle services the worker sleeps too.
- **AI support grounded in tools.** The model can only call `get_order_status` and `get_delay_analysis`, which read the database. Without an API key, or if the call fails, a rule-based answer is built from the same data.

## Known limits

- The free hosting tier has little CPU; throughput is limited by it, not by the design.
- Straight-line ETA ignores roads and traffic.
- No rate limiting, no order batching, no surge pricing.
- No refund flow after a paid order is cancelled.
- JWT secret is a single shared key, no rotation.
