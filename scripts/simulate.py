"""Load simulator (G2).

Creates riders that ping their location and accept offers, then places orders
through the full flow: create -> pay (signed webhook) -> accept -> ready ->
offer -> accept -> pick up -> deliver. At the end it checks the safety rules.

    python scripts/simulate.py --base http://127.0.0.1:8000 --orders 200 --riders 100 --duration 60
"""
import argparse
import hashlib
import hmac
import json
import random
import statistics
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

SECRET = "whsec_aiopen_r2_test"
LAT, LNG = 12.9716, 77.5946


def make_caller(base):
    def call(method, path, body=None, token=None, headers=None, raw=None):
        h = {"Content-Type": "application/json"}
        if token:
            h["Authorization"] = "Bearer " + token
        h.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        req = urllib.request.Request(base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                return e.code, json.loads(e.read() or b"{}")
            except Exception:
                return e.code, {}
    return call


def sign(raw: bytes) -> str:
    ts = int(time.time())
    sig = hmac.new(SECRET.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--orders", type=int, default=200)
    ap.add_argument("--riders", type=int, default=100)
    ap.add_argument("--restaurants", type=int, default=10)
    ap.add_argument("--duration", type=int, default=60, help="seconds to spread order creation over")
    ap.add_argument("--capacity", type=int, default=2)
    ap.add_argument("--ping", type=float, default=5.0, help="seconds between rider pings")
    ap.add_argument("--poll", type=float, default=1.0, help="seconds between rider offer checks")
    args = ap.parse_args()
    call = make_caller(args.base)

    _, actors = call("POST", "/api/eval/actors", {
        "riders": args.riders, "restaurants": args.restaurants, "customers": 50,
        "near": {"lat": LAT, "lng": LNG}, "rider_capacity": args.capacity,
    })
    riders, rests, custs = actors["riders"], actors["restaurants"], actors["customers"]
    print(f"actors: {len(riders)} riders, {len(rests)} restaurants, {len(custs)} customers")

    stop = threading.Event()
    lock = threading.Lock()
    held = {r["id"]: 0 for r in riders}          # orders each rider holds right now
    max_held = {r["id"]: 0 for r in riders}
    accepted_by = {}                              # order_id -> [rider ids that got 200]
    accept_times = {}
    ready_times = {}
    late_accept_rejected = [0]
    stats = {"delivered": 0, "accept_409": 0}

    def rider_loop(r):
        rid, tok = r["id"], r["token"]
        lat, lng = LAT + random.uniform(-0.01, 0.01), LNG + random.uniform(-0.01, 0.01)
        last_ping = 0.0
        while not stop.is_set():
            if time.time() - last_ping >= args.ping:
                call("POST", f"/api/riders/{rid}/location", {"lat": lat, "lng": lng}, tok)
                last_ping = time.time()
            c, data = call("GET", f"/api/riders/{rid}/offers", token=tok)
            for offer in data.get("offers", []) if c == 200 else []:
                c2, res = call("POST", f"/api/riders/{rid}/offers/{offer['offer_id']}/accept", token=tok)
                if c2 == 200:
                    with lock:
                        accepted_by.setdefault(offer["order_id"], []).append(rid)
                        accept_times[offer["order_id"]] = time.time()
                        held[rid] += 1
                        max_held[rid] = max(max_held[rid], held[rid])
                    time.sleep(random.uniform(0.5, 1.5))
                    call("POST", f"/api/orders/{offer['order_id']}/status", {"status": "PICKED_UP"}, tok)
                    time.sleep(random.uniform(0.5, 2.0))
                    lat += random.uniform(-0.002, 0.002)
                    lng += random.uniform(-0.002, 0.002)
                    call("POST", f"/api/riders/{rid}/location", {"lat": lat, "lng": lng}, tok)
                    c3, _ = call("POST", f"/api/orders/{offer['order_id']}/status", {"status": "DELIVERED"}, tok)
                    with lock:
                        held[rid] -= 1
                        if c3 == 200:
                            stats["delivered"] += 1
                else:
                    with lock:
                        stats["accept_409"] += 1
            time.sleep(args.poll)

    threads = [threading.Thread(target=rider_loop, args=(r,), daemon=True) for r in riders]
    for t in threads:
        t.start()
    time.sleep(2)

    order_ids = []

    def place(i):
        time.sleep(random.uniform(0, args.duration))
        cust = random.choice(custs)
        rest = random.choice(rests)
        body = {"restaurant_id": rest["id"], "items": [{"name": "Biryani", "price": 250, "qty": 1}]}
        c, o = call("POST", "/api/orders", body, cust["token"], {"Idempotency-Key": f"sim-{time.time()}-{i}"})
        if c != 201:
            print("order create failed", c, o)
            return
        oid = o["id"]
        order_ids.append(oid)
        ev = {"id": f"evt_{oid}", "type": "payment.succeeded", "data": {"order_id": oid, "amount": o["total"]}}
        raw = json.dumps(ev).encode()
        call("POST", "/api/payments/webhook", headers={"X-Signature": sign(raw)}, raw=raw)
        call("POST", f"/api/orders/{oid}/status", {"status": "ACCEPTED"}, rest["token"])
        time.sleep(random.uniform(0.5, 2))
        with lock:
            ready_times[oid] = time.time()
        call("POST", f"/api/orders/{oid}/status", {"status": "READY"}, rest["token"])

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(50, args.orders)) as pool:
        list(pool.map(place, range(args.orders)))
    print(f"placed {len(order_ids)} orders in {time.time() - t0:.0f}s, waiting for deliveries...")

    deadline = time.time() + 120
    while time.time() < deadline and stats["delivered"] < len(order_ids):
        time.sleep(1)
    stop.set()

    # ---- checks ----
    double = {o: r for o, r in accepted_by.items() if len(r) > 1}
    over = {r: m for r, m in max_held.items() if m > args.capacity}
    waits = [accept_times[o] - ready_times[o] for o in accept_times if o in ready_times]
    print("-" * 50)
    print(f"orders placed         : {len(order_ids)}")
    print(f"orders delivered      : {stats['delivered']}")
    print(f"orders with 2 riders  : {len(double)}   (must be 0)")
    print(f"riders over capacity  : {len(over)}   (must be 0)")
    print(f"accept rejected (409) : {stats['accept_409']}")
    if waits:
        waits.sort()
        print(f"READY -> accepted     : median {statistics.median(waits):.1f}s, p95 {waits[int(len(waits) * 0.95) - 1]:.1f}s")
    ok = not double and not over and stats["delivered"] == len(order_ids)
    print("RESULT:", "PASS" if ok else "CHECK")


if __name__ == "__main__":
    main()
