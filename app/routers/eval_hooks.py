import random

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.deps import get_db
from app.models import User, now
from app.security import create_token

router = APIRouter(prefix="/api/eval", tags=["eval"])


class Near(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ActorsIn(BaseModel):
    riders: int = Field(default=0, ge=0, le=1000)
    restaurants: int = Field(default=0, ge=0, le=1000)
    customers: int = Field(default=0, ge=0, le=2000)
    near: Near
    rider_capacity: int = Field(default=2, ge=1, le=10)


def spread(value: float) -> float:
    return value + random.uniform(-0.01, 0.01)


def make_users(db: Session, role: str, count: int, near: Near, capacity: int = 2):
    users = []
    for i in range(count):
        user = User(
            role=role,
            name=f"eval {role} {i + 1}",
            lat=spread(near.lat),
            lng=spread(near.lng),
            capacity=capacity,
            last_seen=now() if role == "rider" else None,
        )
        db.add(user)
        users.append(user)
    db.flush()
    return users


@router.post("/actors")
def create_actors(body: ActorsIn, db: Session = Depends(get_db)):
    riders = make_users(db, "rider", body.riders, body.near, body.rider_capacity)
    restaurants = make_users(db, "restaurant", body.restaurants, body.near)
    customers = make_users(db, "customer", body.customers, body.near)
    result = {
        "riders": [
            {"id": u.id, "token": create_token(u.id, u.role), "capacity": u.capacity}
            for u in riders
        ],
        "restaurants": [
            {"id": u.id, "token": create_token(u.id, u.role)} for u in restaurants
        ],
        "customers": [
            {"id": u.id, "token": create_token(u.id, u.role)} for u in customers
        ],
    }
    db.commit()
    return result
