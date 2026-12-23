import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.db import SessionLocal
from app.errors import AppError
from app.events import log_event
from app.models import Order, PaymentEvent

router = APIRouter(prefix="/api/payments", tags=["payments"])

TOLERANCE_SECONDS = 300


def parse_signature(header: str):
    parts = {}
    for piece in header.split(","):
        if "=" in piece:
            k, v = piece.strip().split("=", 1)
            parts[k] = v
    if "t" not in parts or "v1" not in parts:
        raise AppError(401, "invalid_signature", "Malformed signature header")
    try:
        ts = int(parts["t"])
    except ValueError:
        raise AppError(401, "invalid_signature", "Malformed signature timestamp")
    return ts, parts["v1"]


def amount_matches(total: float, amount: float) -> bool:
    # accept major units (500.00) or minor units (50000)
    return abs(total - amount) < 0.01 or abs(total * 100 - amount) < 0.5


def process(raw: bytes, header: str | None) -> dict:
    if not header:
        raise AppError(401, "invalid_signature", "Missing X-Signature header")
    ts, sig = parse_signature(header)
    if abs(time.time() - ts) > TOLERANCE_SECONDS:
        raise AppError(401, "stale_signature", "Signature timestamp is too old")
    expected = hmac.new(
        settings.webhook_secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, sig):
        raise AppError(401, "invalid_signature", "Signature does not match")

    try:
        event = json.loads(raw)
        event_id = str(event["id"])
        event_type = event["type"]
        order_id = event["data"]["order_id"]
        amount = float(event["data"]["amount"])
    except (ValueError, KeyError, TypeError):
        raise AppError(400, "bad_request", "Malformed webhook body")

    if event_type != "payment.succeeded":
        return {"status": "ignored"}

    db = SessionLocal()
    try:
        order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
        if order is None:
            raise AppError(404, "not_found", "Order not found")
        if not amount_matches(float(order.total), amount):
            raise AppError(400, "amount_mismatch", "Amount does not match order total")
        db.add(PaymentEvent(id=event_id, order_id=order_id))
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            return {"status": "duplicate"}
        if not order.paid:
            order.paid = True
            log_event(db, order.id, "paid", event_id=event_id)
        db.commit()
        return {"status": "processed"}
    finally:
        db.close()


@router.post("/webhook")
async def webhook(request: Request):
    raw = await request.body()
    header = request.headers.get("x-signature")
    return await run_in_threadpool(process, raw, header)
