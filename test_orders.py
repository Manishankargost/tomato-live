import json
import urllib.request
import urllib.error

B = "http://127.0.0.1:8000"


def call(method, path, body=None, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(B + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


_, a = call("POST", "/api/eval/actors", {
    "riders": 0, "restaurants": 1, "customers": 1,
    "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2,
})
cust = {"Authorization": "Bearer " + a["customers"][0]["token"], "Idempotency-Key": "test-key-1"}
rest = {"Authorization": "Bearer " + a["restaurants"][0]["token"]}
body = {"restaurant_id": a["restaurants"][0]["id"], "items": [{"name": "Biryani", "price": 250, "qty": 2}]}

c1, o1 = call("POST", "/api/orders", body, cust)
c2, o2 = call("POST", "/api/orders", body, cust)
print("Order 1:", c1, o1["status"], o1["total"])
print("Order 2 same key, same id?", c2, o1["id"] == o2["id"])
c3, e3 = call("POST", f"/api/orders/{o1['id']}/status", {"status": "READY"}, rest)
print("PLACED -> READY blocked:", c3, e3["error"]["code"])
c4, e4 = call("POST", f"/api/orders/{o1['id']}/status", {"status": "ACCEPTED"}, rest)
print("Accept before payment blocked:", c4, e4["error"]["code"])