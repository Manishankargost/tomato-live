import hashlib
import hmac
import json
import os
import time

import random

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("ENABLE_EVAL", "true")
os.environ.setdefault("JWT_SECRET", "test-secret")

from app.main import app  # noqa: E402

SECRET = os.environ.get("WEBHOOK_SECRET", "whsec_aiopen_r2_test")
NEAR = {"lat": 12.9716, "lng": 77.5946}


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def bearer(token):
    return {"Authorization": "Bearer " + token}


def sign(raw: bytes, ts=None, secret=SECRET):
    ts = int(time.time()) if ts is None else ts
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


class World:
    def __init__(self, client, riders=1, capacity=2):
        self.c = client
        # every test world lives in its own patch of the map, so leftover
        # orders from other tests can never compete for these riders
        self.near = {"lat": round(random.uniform(-60, 60), 3), "lng": round(random.uniform(-170, 170), 3)}
        r = client.post("/api/eval/actors", json={
            "riders": riders, "restaurants": 1, "customers": 1,
            "near": self.near, "rider_capacity": capacity,
        }).json()
        self.riders = r["riders"]
        self.rest = r["restaurants"][0]
        self.cust = r["customers"][0]

    def place(self, key=None):
        r = self.c.post(
            "/api/orders",
            json={"restaurant_id": self.rest["id"], "items": [{"name": "Dosa", "price": 100, "qty": 2}]},
            headers={**bearer(self.cust["token"]), "Idempotency-Key": key or f"k-{time.time_ns()}"},
        )
        assert r.status_code in (200, 201), r.text
        return r.json()

    def pay(self, order, event_id=None):
        body = {
            "id": event_id or f"evt_{time.time_ns()}",
            "type": "payment.succeeded",
            "data": {"order_id": order["id"], "amount": order["total"]},
        }
        raw = json.dumps(body).encode()
        return self.c.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(raw)})

    def status(self, order_id, status, who=None):
        who = who or self.rest
        return self.c.post(f"/api/orders/{order_id}/status", json={"status": status}, headers=bearer(who["token"]))

    def ready_order(self):
        o = self.place()
        assert self.pay(o).status_code == 200
        assert self.status(o["id"], "ACCEPTED").status_code == 200
        assert self.status(o["id"], "READY").status_code == 200
        return o

    def ping(self, rider, lat=None, lng=None):
        return self.c.post(
            f"/api/riders/{rider['id']}/location",
            json={"lat": lat if lat is not None else self.near["lat"], "lng": lng if lng is not None else self.near["lng"]},
            headers=bearer(rider["token"]),
        )

    def wait_offer(self, rider, timeout=8, order_id=None):
        end = time.time() + timeout
        while time.time() < end:
            offers = self.c.get(f"/api/riders/{rider['id']}/offers", headers=bearer(rider["token"])).json()["offers"]
            for o in offers:
                if order_id is None or o["order_id"] == order_id:
                    return o
            time.sleep(0.3)
        return None


@pytest.fixture()
def world(client):
    return World(client)
