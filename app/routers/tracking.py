import asyncio
import json
import time

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.db import SessionLocal
from app.delay import compute_eta
from app.deps import user_from_token
from app.errors import AppError
from app.models import Order, User, now
from app.routers.orders import is_party

router = APIRouter(prefix="/api/orders", tags=["tracking"])

TERMINAL = ("DELIVERED", "CANCELLED")


def snapshot(order_id: str):
    db = SessionLocal()
    try:
        order = db.get(Order, order_id)
        if order is None:
            return None
        rider = db.get(User, order.rider_id) if order.rider_id else None
        eta, basis = compute_eta(db, order, rider)
        return {
            "order_id": order.id,
            "status": order.status,
            "rider": (
                {"id": rider.id, "lat": rider.lat, "lng": rider.lng}
                if rider is not None
                else None
            ),
            "drop": {"lat": order.drop_lat, "lng": order.drop_lng},
            "eta_seconds": eta,
            "eta_basis": basis,
            "ts": now().isoformat(),
        }
    finally:
        db.close()


def change_key(snap: dict):
    rider = snap["rider"]
    return (
        snap["status"],
        rider["id"] if rider else None,
        rider["lat"] if rider else None,
        rider["lng"] if rider else None,
    )


@router.get("/{order_id}/track")
async def track(
    order_id: str,
    request: Request,
    token: str | None = Query(default=None),
):
    """Server-Sent Events. Send `Authorization: Bearer <jwt>` or `?token=<jwt>`
    (browsers' EventSource cannot set headers)."""
    header = request.headers.get("authorization", "")
    jwt_value = header[7:] if header.lower().startswith("bearer ") else token
    if not jwt_value:
        raise AppError(401, "unauthorized", "Missing bearer token")

    def check():
        db = SessionLocal()
        try:
            user = user_from_token(jwt_value, db)
            order = db.get(Order, order_id)
            if order is None:
                raise AppError(404, "not_found", "Order not found")
            if not is_party(user, order):
                raise AppError(403, "forbidden", "This is not your order")
        finally:
            db.close()

    await run_in_threadpool(check)

    async def stream():
        last_key = None
        last_send = time.monotonic()
        first = True
        while True:
            snap = await run_in_threadpool(snapshot, order_id)
            if snap is None:
                break
            key = change_key(snap)
            if key != last_key:
                snap["type"] = "snapshot" if first else "update"
                first = False
                last_key = key
                last_send = time.monotonic()
                yield f"data: {json.dumps(snap)}\n\n"
                if snap["status"] in TERMINAL:
                    break
            elif time.monotonic() - last_send > 15:
                last_send = time.monotonic()
                yield ": ping\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
