from datetime import timedelta

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import dispatch
from app.config import settings
from app.deps import get_db, require_roles
from app.errors import AppError
from app.events import log_event
from app.models import Offer, Order, User, now

router = APIRouter(prefix="/api/riders", tags=["riders"])


class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


def own_rider(rider_id: str, user: User) -> None:
    if user.role != "admin" and user.id != rider_id:
        raise AppError(403, "forbidden", "This is not your rider account")


@router.post("/{rider_id}/location")
def post_location(
    rider_id: str,
    body: LocationIn,
    user: User = Depends(require_roles("rider", "admin")),
    db: Session = Depends(get_db),
):
    own_rider(rider_id, user)
    result = db.execute(
        update(User)
        .where(User.id == rider_id, User.role == "rider")
        .values(lat=body.lat, lng=body.lng, last_seen=now())
    )
    if result.rowcount == 0:
        raise AppError(404, "not_found", "Rider not found")
    db.commit()
    return {"status": "ok", "online": True}


@router.get("/{rider_id}")
def rider_status(
    rider_id: str,
    user: User = Depends(require_roles("rider", "admin")),
    db: Session = Depends(get_db),
):
    own_rider(rider_id, user)
    rider = db.get(User, rider_id)
    if rider is None or rider.role != "rider":
        raise AppError(404, "not_found", "Rider not found")
    cutoff = now() - timedelta(seconds=settings.rider_offline_seconds)
    online = rider.last_seen is not None and rider.last_seen > cutoff
    return {
        "id": rider.id,
        "online": online,
        "lat": rider.lat,
        "lng": rider.lng,
        "capacity": rider.capacity,
        "active_orders": dispatch.active_orders(db, rider.id),
    }


@router.get("/{rider_id}/offers")
def list_offers(
    rider_id: str,
    user: User = Depends(require_roles("rider", "admin")),
    db: Session = Depends(get_db),
):
    own_rider(rider_id, user)
    rows = db.scalars(
        select(Offer).where(
            Offer.rider_id == rider_id,
            Offer.status == "PENDING",
            Offer.expires_at > now(),
        )
    ).all()
    return {
        "offers": [
            {
                "offer_id": o.id,
                "order_id": o.order_id,
                "expires_at": o.expires_at.isoformat(),
            }
            for o in rows
        ]
    }


@router.post("/{rider_id}/offers/{offer_id}/accept")
def accept_offer(
    rider_id: str,
    offer_id: str,
    user: User = Depends(require_roles("rider", "admin")),
    db: Session = Depends(get_db),
):
    own_rider(rider_id, user)
    order_id = db.scalar(
        select(Offer.order_id).where(Offer.id == offer_id, Offer.rider_id == rider_id)
    )
    if order_id is None:
        raise AppError(404, "not_found", "Offer not found")

    fresh = {"populate_existing": True}
    # lock order, then rider, then offer: the same order everywhere
    order = db.scalar(
        select(Order).where(Order.id == order_id).with_for_update().execution_options(**fresh)
    )
    rider = db.scalar(
        select(User).where(User.id == rider_id).with_for_update().execution_options(**fresh)
    )
    offer = db.scalar(
        select(Offer).where(Offer.id == offer_id).with_for_update().execution_options(**fresh)
    )

    if offer.status == "ACCEPTED":
        return {"offer_id": offer.id, "order_id": order.id, "status": "ACCEPTED"}

    if offer.status == "EXPIRED":
        raise AppError(409, "offer_expired", "The 30 second window has passed")

    if offer.status != "PENDING":
        raise AppError(409, "offer_unavailable", f"Offer is {offer.status}")

    if offer.expires_at <= now():
        offer.status = "EXPIRED"
        log_event(db, order.id, "offer_expired", rider_id=rider_id, offer_id=offer.id, late_accept=True)
        db.commit()
        dispatch.wake.set()
        raise AppError(409, "offer_expired", "The 30 second window has passed")

    if order.status != "READY" or order.rider_id is not None:
        raise AppError(409, "order_unavailable", "Order is no longer available")

    if dispatch.active_orders(db, rider_id) >= rider.capacity:
        raise AppError(409, "capacity_exceeded", "You are carrying the maximum number of orders")

    offer.status = "ACCEPTED"
    order.rider_id = rider_id
    dispatch.finish_jobs(db, order.id)
    log_event(db, order.id, "assigned", rider_id=rider_id, offer_id=offer.id)
    db.commit()
    return {"offer_id": offer.id, "order_id": order.id, "status": "ACCEPTED"}
