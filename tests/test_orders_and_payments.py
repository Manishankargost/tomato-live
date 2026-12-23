import json
import time

from tests.conftest import NEAR, World, bearer, sign


def test_error_format_and_validation(client):
    r = client.post("/api/auth/register", json={"name": "", "email": "bad", "password": "1", "role": "admin"})
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "validation_error" and err["details"]
    r = client.get("/api/auth/me")
    assert r.status_code == 401 and r.json()["error"]["code"] == "unauthorized"


def test_roles_are_enforced(client, world):
    o = world.place()
    # a customer cannot accept an order
    r = world.status(o["id"], "ACCEPTED", who=world.cust)
    assert r.status_code == 403
    # a stranger cannot read it
    other = World(client)
    assert client.get(f"/api/orders/{o['id']}", headers=bearer(other.cust["token"])).status_code == 403


def test_idempotent_order_creation(client, world):
    a = world.place("same-key")
    b = world.place("same-key")
    assert a["id"] == b["id"]


def test_state_machine(client, world):
    o = world.place()
    assert o["status"] == "PLACED" and o["total"] == 200
    assert world.status(o["id"], "READY").status_code == 409          # skip a step
    assert world.status(o["id"], "ACCEPTED").status_code == 409        # not paid
    assert world.pay(o).status_code == 200
    assert world.status(o["id"], "ACCEPTED").status_code == 200
    assert world.status(o["id"], "ACCEPTED").status_code == 409        # twice
    assert world.status(o["id"], "CANCELLED").status_code == 200
    assert world.status(o["id"], "READY").status_code == 409           # after cancel


def test_webhook_forged_stale_and_replayed(client, world):
    o = world.place()
    body = {"id": f"evt_{time.time_ns()}", "type": "payment.succeeded",
            "data": {"order_id": o["id"], "amount": o["total"]}}
    raw = json.dumps(body).encode()

    forged = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(raw, secret="nope")})
    assert forged.status_code == 401
    stale = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(raw, ts=int(time.time()) - 3600)})
    assert stale.status_code == 401
    assert client.post("/api/payments/webhook", content=raw).status_code == 401
    assert client.get(f"/api/orders/{o['id']}", headers=bearer(world.cust["token"])).json()["paid"] is False

    ok = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(raw)})
    assert ok.status_code == 200 and ok.json()["status"] == "processed"
    again = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(raw)})
    assert again.status_code == 200 and again.json()["status"] == "duplicate"
    assert client.get(f"/api/orders/{o['id']}", headers=bearer(world.cust["token"])).json()["paid"] is True


def test_webhook_wrong_amount_rejected(client, world):
    o = world.place()
    body = {"id": f"evt_{time.time_ns()}", "type": "payment.succeeded",
            "data": {"order_id": o["id"], "amount": 1}}
    raw = json.dumps(body).encode()
    r = client.post("/api/payments/webhook", content=raw, headers={"X-Signature": sign(raw)})
    assert r.status_code == 400
