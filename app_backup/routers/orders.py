from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.deps import current_user, get_db, require_roles
from app.errors import AppError
from app.models import Order, User

router = APIRouter(prefix="/api/orders", tags=["orders"])


class Item(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    price: float = Field(gt=0, le=100000)
    qty: int = Field(ge=1, le=50)


class Drop(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class OrderIn(BaseModel):
    restaurant_id: str = Field(min_length=1, max_length=32)
    items: list[Item] | None = None
    total: float | None = Field(default=None, gt=0, le=1000000)
    drop: Drop | None = None

    @model_validator(mode="after")
    def need_items_or_total(self):
        if not self.items and self.total is None:
            raise ValueError("send either items or total")
        return self


class StatusIn(BaseModel):
    status: Literal["ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


# target status -> (allowed current statuses, roles that can do it)
MOVES = {
    "ACCEPTED": ({"PLACED"}, {"restaurant", "admin"}),
    "READY": ({"ACCEPTED"}, {"restaurant", "admin"}),
    "PICKED_UP": ({"READY"}, {"rider", "admin"}),
    "DELIVERED": ({"PICKED_UP"}, {"rider", "admin"}),
}


def serialize(o: Order) -> dict:
    return {
        "id": o.id,
        "status": o.status,
        "total": float(o.total),
        "paid": o.paid,
        "customer_id": o.customer_id,
        "restaurant_id": o.restaurant_id,
        "rider_id": o.rider_id,
        "drop": {"lat": o.drop_lat, "lng": o.drop_lng},
        "created_at": o.created_at.isoformat() if isinstance(o.created_at, datetime) else None,
    }


def is_party(user: User, o: Order) -> bool:
    return (
        user.role == "admin"
        or user.id == o.customer_id
        or user.id == o.restaurant_id
        or user.id == o.rider_id
    )


@router.post("", status_code=201)
def create_order(
    body: OrderIn,
    response: Response,
    idempotency_key: str | None = Header(default=None),
    user: User = Depends(require_roles("customer")),
    db: Session = Depends(get_db),
):
    if not idempotency_key or len(idempotency_key) > 100:
        raise AppError(400, "bad_request", "Idempotency-Key header is required (max 100 chars)")

    def existing():
        return db.scalar(
            select(Order).where(
                Order.customer_id == user.id,
                Order.idempotency_key == idempotency_key,
            )
        )

    found = existing()
    if found:
        response.status_code = 200
        return serialize(found)

    restaurant = db.get(User, body.restaurant_id)
    if restaurant is None or restaurant.role != "restaurant":
        raise AppError(404, "not_found", "Restaurant not found")

    drop = body.drop
    if drop is None:
        if user.lat is None or user.lng is None:
            raise AppError(422, "validation_error", "drop location is required")
        drop = Drop(lat=user.lat, lng=user.lng)

    total = (
        round(sum(i.price * i.qty for i in body.items), 2)
        if body.items
        else round(body.total, 2)
    )

    order = Order(
        customer_id=user.id,
        restaurant_id=restaurant.id,
        total=total,
        drop_lat=drop.lat,
        drop_lng=drop.lng,
        idempotency_key=idempotency_key,
    )
    db.add(order)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        response.status_code = 200
        return serialize(existing())
    db.refresh(order)
    return serialize(order)


@router.get("/{order_id}")
def get_order(
    order_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    order = db.get(Order, order_id)
    if order is None:
        raise AppError(404, "not_found", "Order not found")
    if not is_party(user, order):
        raise AppError(403, "forbidden", "This is not your order")
    return serialize(order)


@router.post("/{order_id}/status")
def change_status(
    order_id: str,
    body: StatusIn,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise AppError(404, "not_found", "Order not found")
    if not is_party(user, order):
        raise AppError(403, "forbidden", "This is not your order")

    target = body.status
    if target == "CANCELLED":
        if user.role == "rider":
            raise AppError(403, "forbidden", "Riders cannot cancel orders")
        allowed_from = {"PLACED", "ACCEPTED"}
        if user.role == "admin":
            allowed_from = allowed_from | {"READY"}
        if order.status not in allowed_from:
            raise AppError(409, "illegal_transition", f"Cannot cancel an order that is {order.status}")
    else:
        from_states, roles = MOVES[target]
        if user.role not in roles:
            raise AppError(403, "forbidden", "Your role cannot do this change")
        if order.status not in from_states:
            raise AppError(409, "illegal_transition", f"Cannot go from {order.status} to {target}")
        if target == "ACCEPTED" and not order.paid:
            raise AppError(409, "payment_required", "Order is not paid yet")

    order.status = target
    db.commit()
    db.refresh(order)
    return serialize(order)
