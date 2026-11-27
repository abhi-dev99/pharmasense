import time

from backend.auth import tokens
from backend.auth.passwords import hash_password, verify_password


def test_password_roundtrip_and_salting():
    h1, h2 = hash_password("correct horse"), hash_password("correct horse")
    assert h1 != h2                                  # unique salts
    assert verify_password("correct horse", h1)
    assert not verify_password("wrong", h1)
    assert not verify_password("x", "garbage")       # malformed hash never raises


def test_jwt_valid_expired_tampered_and_alg_none():
    s = "k" * 32
    t = tokens.issue({"sub": "a@b.c", "hid": "h1"}, s, 60)
    assert tokens.verify(t, s)["sub"] == "a@b.c"
    assert tokens.verify(t, "other-secret") is None
    assert tokens.verify(t[:-2] + "xx", s) is None
    expired = tokens.issue({"sub": "a"}, s, -1)
    assert tokens.verify(expired, s) is None
    import base64, json
    none_head = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).rstrip(b"=").decode()
    body = t.split(".")[1]
    assert tokens.verify(f"{none_head}.{body}.", s) is None
    assert tokens.verify(t, "") is None              # unconfigured secret never validates


def test_login_and_scoping(client, rajiv):
    headers, user = rajiv
    assert user["facility"].startswith("Rajiv Gandhi")
    assert client.get("/api/v1/auth/me", headers=headers).json()["hospital_id"] == user["hospital_id"]
    assert client.get("/api/v1/auth/me").status_code == 401                                   # no token
    assert client.post("/api/v1/auth/login", json={"email": "rajivgandhi@pharmasense.in", "password": "nope"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"email": "ghost@x.in", "password": "nope"}).status_code == 401
    # a pharmacist can see their own hospital but not another's
    other = "b1234567-0000-0000-0000-000000000002"
    assert client.get(f"/api/v1/hospitals/{user['hospital_id']}", headers=headers).status_code == 200
    assert client.get(f"/api/v1/hospitals/{other}", headers=headers).status_code == 403
    assert client.get(f"/api/v1/forecast/hospital/{other}", headers=headers).status_code == 403
    assert client.get(f"/api/v1/hospitals/{user['hospital_id']}").status_code == 401


def test_login_throttle(client):
    from backend.api import auth
    auth._attempts.clear()
    codes = [client.post("/api/v1/auth/login", json={"email": "throttle@x.in", "password": "bad"}).status_code for _ in range(10)]
    assert codes[:8] == [401] * 8 and codes[8] == 429
    auth._attempts.clear()


def test_throttle_counts_failures_only_and_success_clears(client):
    from backend.api import auth
    auth._attempts.clear()
    for _ in range(20):                                    # 20 successful logins never lock anyone out
        assert client.post("/api/v1/auth/login", json={"email": "kem.mumbai@pharmasense.in", "password": "demo-pass-123"}).status_code == 200
    for _ in range(7):
        client.post("/api/v1/auth/login", json={"email": "kem.mumbai@pharmasense.in", "password": "bad"})
    assert client.post("/api/v1/auth/login", json={"email": "kem.mumbai@pharmasense.in", "password": "demo-pass-123"}).status_code == 200
    for _ in range(8):                                     # ...and a success wiped the 7 failures, so 8 more are needed to lock
        client.post("/api/v1/auth/login", json={"email": "kem.mumbai@pharmasense.in", "password": "bad"})
    assert client.post("/api/v1/auth/login", json={"email": "kem.mumbai@pharmasense.in", "password": "demo-pass-123"}).status_code == 429
    auth._attempts.clear()
