import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text

from app.db import SessionLocal
from tests.conftest import World, bearer


def test_nearest_rider_gets_the_offer(client):
    w = World(client, riders=2)
    near, far = w.riders
    w.ping(near, w.near["lat"], w.near["lng"])
    w.ping(far, w.near["lat"] + 0.03, w.near["lng"])
    o = w.ready_order()
    got = w.wait_offer(near, order_id=o["id"])
    assert got is not None
    assert w.wait_offer(far, timeout=1.5, order_id=o["id"]) is None


def test_accept_assigns_one_rider_even_with_many_parallel_accepts(client):
    w = World(client, riders=1)
    rider = w.riders[0]
    w.ping(rider)
    o = w.ready_order()
    offer = w.wait_offer(rider, order_id=o["id"])
    assert offer

    def accept(_):
        return client.post(
            f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",
            headers=bearer(rider["token"]),
        ).status_code

    with ThreadPoolExecutor(max_workers=10) as pool:
        codes = list(pool.map(accept, range(10)))
    assert set(codes) == {200}
    order = client.get(f"/api/orders/{o['id']}", headers=bearer(w.rest["token"])).json()
    assert order["rider_id"] == rider["id"]
    db = SessionLocal()
    try:
        n = db.execute(text("select count(*) from offers where order_id=:o and status='ACCEPTED'"), {"o": o["id"]}).scalar()
    finally:
        db.close()
    assert n == 1


def test_capacity_is_never_exceeded(client):
    w = World(client, riders=1, capacity=1)
    rider = w.riders[0]
    w.ping(rider)
    o1, o2 = w.ready_order(), w.ready_order()
    first = w.wait_offer(rider)
    assert first
    time.sleep(1.5)  # give the worker time to (wrongly) offer the second order
    offers = client.get(f"/api/riders/{rider['id']}/offers", headers=bearer(rider["token"])).json()["offers"]
    assert len(offers) == 1
    assert client.post(f"/api/riders/{rider['id']}/offers/{first['offer_id']}/accept",
                       headers=bearer(rider["token"])).status_code == 200
    time.sleep(1.5)
    offers = client.get(f"/api/riders/{rider['id']}/offers", headers=bearer(rider["token"])).json()["offers"]
    assert offers == []   # still carrying one order, capacity 1


def test_late_accept_is_rejected_and_order_moves_on(client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "offer_ttl_seconds", 2)
    w = World(client, riders=2)
    a, b = w.riders
    w.ping(a, w.near["lat"], w.near["lng"])
    w.ping(b, w.near["lat"] + 0.01, w.near["lng"])
    o = w.ready_order()
    first = w.wait_offer(a, order_id=o["id"])
    assert first
    time.sleep(2.5)
    late = client.post(f"/api/riders/{a['id']}/offers/{first['offer_id']}/accept", headers=bearer(a["token"]))
    assert late.status_code == 409 and late.json()["error"]["code"] == "offer_expired"
    w.ping(a, w.near["lat"], w.near["lng"]); w.ping(b, w.near["lat"] + 0.01, w.near["lng"])
    second = w.wait_offer(b, order_id=o["id"], timeout=8)
    assert second, "order should move to the next rider"


def test_silent_rider_goes_offline(client):
    from app.config import settings
    w = World(client, riders=1)
    rider = w.riders[0]
    db = SessionLocal()
    try:
        db.execute(text("update users set last_seen = now() - interval '61 seconds' where id=:i"), {"i": rider["id"]})
        db.commit()
    finally:
        db.close()
    r = client.get(f"/api/riders/{rider['id']}", headers=bearer(rider["token"])).json()
    assert r["online"] is False
    o = w.ready_order()
    assert w.wait_offer(rider, timeout=2, order_id=o["id"]) is None
    w.ping(rider)
    assert w.wait_offer(rider, order_id=o["id"]) is not None
