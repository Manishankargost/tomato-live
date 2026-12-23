"""Facts about an order and a rule-based delay classifier.

Everything the support assistant says comes from order_facts() and
classify_delay(), which read the real database rows.
"""
from datetime import timedelta

from sqlalchemy import func, select

from app.config import settings
from app.geo import haversine_km, seconds_for
from app.models import Offer, Order, OrderEvent, User, now

TERMINAL = ("DELIVERED", "CANCELLED")

# minutes before we call each stage slow
LIMITS = {
    "PLACED_PAID": 5,
    "ACCEPTED": 25,
    "READY_NO_RIDER": 2,
    "READY_WITH_RIDER": 15,
    "PICKED_UP": 40,
}


def compute_eta(db, order: Order, rider: User | None):
    """Return (eta_seconds, basis)."""
    if order.status == "DELIVERED":
        return 0, "delivered"
    if order.status == "CANCELLED":
        return None, "cancelled"
    restaurant = db.get(User, order.restaurant_id)
    speed = settings.avg_speed_kmh
    rest_ok = restaurant is not None and restaurant.lat is not None and restaurant.lng is not None
    if rider is not None and rider.lat is not None and rider.lng is not None:
        to_drop = haversine_km(rider.lat, rider.lng, order.drop_lat, order.drop_lng)
        if order.status == "PICKED_UP" or not rest_ok:
            return seconds_for(to_drop, speed), "rider_to_customer"
        to_rest = haversine_km(rider.lat, rider.lng, restaurant.lat, restaurant.lng)
        rest_to_drop = haversine_km(restaurant.lat, restaurant.lng, order.drop_lat, order.drop_lng)
        return seconds_for(to_rest + rest_to_drop, speed), "rider_to_restaurant_to_customer"
    if rest_ok:
        km = haversine_km(restaurant.lat, restaurant.lng, order.drop_lat, order.drop_lng)
        return seconds_for(km, speed) + 300, "no_rider_yet_estimate"
    return None, "unknown"


def status_since(db, order: Order):
    ts = db.scalar(
        select(func.max(OrderEvent.created_at)).where(
            OrderEvent.order_id == order.id, OrderEvent.type == "status"
        )
    )
    return ts or order.created_at


def order_facts(db, order: Order) -> dict:
    rider = db.get(User, order.rider_id) if order.rider_id else None
    since = status_since(db, order)
    minutes = round((now() - since).total_seconds() / 60, 1)
    eta, basis = compute_eta(db, order, rider)
    online = None
    if rider is not None:
        cutoff = now() - timedelta(seconds=settings.rider_offline_seconds)
        online = rider.last_seen is not None and rider.last_seen > cutoff
    history = db.execute(
        select(OrderEvent.type, OrderEvent.data, OrderEvent.created_at)
        .where(OrderEvent.order_id == order.id)
        .order_by(OrderEvent.created_at)
    ).all()
    return {
        "order_id": order.id,
        "status": order.status,
        "paid": order.paid,
        "total": float(order.total),
        "created_at": order.created_at.isoformat(),
        "minutes_in_current_status": minutes,
        "rider_assigned": rider is not None,
        "rider_online": online,
        "rider_location": (
            {"lat": rider.lat, "lng": rider.lng} if rider is not None and rider.lat is not None else None
        ),
        "eta_seconds": eta,
        "eta_basis": basis,
        "history": [
            {"type": h.type, "data": h.data, "at": h.created_at.isoformat()} for h in history
        ],
    }


def classify_delay(db, order: Order) -> dict:
    facts = order_facts(db, order)
    minutes = facts["minutes_in_current_status"]
    status = order.status

    def result(reason, delayed, detail):
        return {
            "order_id": order.id,
            "status": status,
            "reason": reason,
            "delayed": delayed,
            "detail": detail,
            "minutes_in_current_status": minutes,
        }

    if status == "DELIVERED":
        return result("DELIVERED", False, "The order has been delivered.")
    if status == "CANCELLED":
        return result("CANCELLED", False, "The order was cancelled.")

    if status == "PLACED":
        if not order.paid:
            return result("AWAITING_PAYMENT", minutes > 2,
                          "Payment has not been confirmed yet, so the restaurant cannot accept the order.")
        return result("RESTAURANT_NOT_ACCEPTING", minutes > LIMITS["PLACED_PAID"],
                      "Payment is confirmed and we are waiting for the restaurant to accept.")

    if status == "ACCEPTED":
        slow = minutes > LIMITS["ACCEPTED"]
        return result("RESTAURANT_SLOW_PREP" if slow else "PREPARING", slow,
                      "The restaurant accepted the order and is preparing it.")

    if status == "READY":
        if order.rider_id is None:
            expired = db.scalar(
                select(func.count()).select_from(Offer).where(
                    Offer.order_id == order.id, Offer.status == "EXPIRED"
                )
            ) or 0
            pending = db.scalar(
                select(func.count()).select_from(Offer).where(
                    Offer.order_id == order.id, Offer.status == "PENDING", Offer.expires_at > now()
                )
            ) or 0
            if pending:
                return result("AWAITING_RIDER_ACCEPTANCE", minutes > LIMITS["READY_NO_RIDER"],
                              "A rider has been offered the order and has not accepted yet.")
            if expired or minutes > LIMITS["READY_NO_RIDER"]:
                return result("NO_RIDER_AVAILABLE", True,
                              f"The food is ready but no rider has accepted yet ({expired} offer(s) timed out).")
            return result("DISPATCHING", False, "The food is ready and we are finding a rider.")
        if facts["rider_online"] is False:
            return result("RIDER_OFFLINE", True,
                          "The assigned rider has stopped sending location updates.")
        slow = minutes > LIMITS["READY_WITH_RIDER"]
        return result("RIDER_SLOW_TO_PICKUP" if slow else "RIDER_EN_ROUTE_TO_RESTAURANT", slow,
                      "A rider is assigned and heading to the restaurant.")

    if status == "PICKED_UP":
        if facts["rider_online"] is False:
            return result("RIDER_OFFLINE", True,
                          "The rider has stopped sending location updates.")
        slow = minutes > LIMITS["PICKED_UP"]
        return result("DELIVERY_SLOW" if slow else "IN_TRANSIT", slow,
                      "The rider has the food and is on the way to the customer.")

    return result("UNKNOWN", False, "Status not recognised.")
