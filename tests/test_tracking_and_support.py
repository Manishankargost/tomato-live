import json
import time

from tests.conftest import World, bearer


def read_events(client, order_id, token, want, timeout=15):
    events = []
    with client.stream("GET", f"/api/orders/{order_id}/track", headers=bearer(token)) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        start = time.time()
        for line in r.iter_lines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:]))
                if want(events):
                    break
            if time.time() - start > timeout:
                break
    return events


def test_track_requires_access(client, world):
    o = world.place()
    assert client.get(f"/api/orders/{o['id']}/track").status_code == 401
    other = World(client)
    assert client.get(f"/api/orders/{o['id']}/track", headers=bearer(other.cust["token"])).status_code == 403


def test_track_sends_status_location_and_eta(client):
    w = World(client, riders=1)
    rider = w.riders[0]
    w.ping(rider)
    o = w.ready_order()
    offer = w.wait_offer(rider, order_id=o["id"])
    client.post(f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept", headers=bearer(rider["token"]))
    client.post(f"/api/orders/{o['id']}/status", json={"status": "PICKED_UP"}, headers=bearer(rider["token"]))

    import threading
    def move():
        time.sleep(1.5)
        w.ping(rider, w.near["lat"] + 0.004, w.near["lng"])
    threading.Thread(target=move).start()

    events = read_events(client, o["id"], w.cust["token"],
                         want=lambda ev: len(ev) >= 2)
    assert events[0]["type"] == "snapshot" and events[0]["status"] == "PICKED_UP"
    assert events[0]["rider"]["id"] == rider["id"]
    assert events[0]["eta_seconds"] is not None
    assert events[1]["rider"]["lat"] != events[0]["rider"]["lat"]
    assert events[1]["eta_seconds"] != events[0]["eta_seconds"]


def test_support_answers_from_real_data(client, world):
    o = world.place()
    h = bearer(world.cust["token"])
    r = client.post("/api/support/ask", json={"question": "Where is my order?", "order_id": o["id"]}, headers=h).json()
    assert o["id"] in r["answer"] and "waiting for the restaurant" in r["answer"]
    assert r["facts"]["status"] == "PLACED"

    r = client.post("/api/support/ask", json={"question": "Why is it late?"}, headers=h).json()
    assert r["order_id"] == o["id"]
    assert r["delay"]["reason"] == "AWAITING_PAYMENT"

    # cannot ask about someone else's order
    other = World(client)
    r = client.post("/api/support/ask", json={"question": "where?", "order_id": o["id"]},
                    headers=bearer(other.cust["token"]))
    assert r.status_code == 403
    # unknown order: no invented status
    r = client.post("/api/support/ask", json={"question": "where?", "order_id": "doesnotexist"}, headers=h).json()
    assert r["order_id"] is None and r["facts"] is None
