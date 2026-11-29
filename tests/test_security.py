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


def test_epid_seed_is_resumable_with_an_explicit_cursor():
    """An interrupted load is finished by following next_offset; a complete table is a no-op; nothing is lost or duplicated."""
    from backend.db import db
    from backend.seed import loader
    total = db.fetch_one("SELECT count(*) AS n FROM epid_weekly")["n"]
    assert loader.seed_epid(db)["remaining"] == 0                               # already complete -> immediate no-op
    # delete rows from the MIDDLE of the table (not a file prefix): the old count-based cursor would loop forever here
    db.execute("DELETE FROM epid_weekly WHERE (district_id, disease, week_start_date) IN "
               "(SELECT district_id, disease, week_start_date FROM epid_weekly ORDER BY week_start_date DESC, district_id LIMIT 5000)")
    assert db.fetch_one("SELECT count(*) AS n FROM epid_weekly")["n"] == total - 5000
    r = loader.seed_epid(db, budget_seconds=0)                                   # budget 0 -> exactly one batch, then a clean stop
    assert r["loaded"] == loader.EPID_BATCH and r["remaining"] > 0 and r["next_offset"] == loader.EPID_BATCH
    for _ in range(200):                                                         # bounded: a bug must fail, never hang
        if r["remaining"] == 0:
            break
        r = loader.seed_epid(db, budget_seconds=0, offset=r["next_offset"])
    assert r["remaining"] == 0
    assert db.fetch_one("SELECT count(*) AS n FROM epid_weekly")["n"] == total


# ---------------------------------------------------------------- demo autofill (opt-in, presentation only)
def test_demo_password_hint_is_closed_by_default(client):
    assert client.get("/api/v1/auth/demo").status_code == 404


def test_demo_password_hint_opens_only_when_the_deployment_opts_in(client, cfg):
    from tests.conftest import DEMO_PASSWORD, login

    cfg(demo_autofill="true", demo_password=DEMO_PASSWORD)
    r = client.get("/api/v1/auth/demo")
    assert r.status_code == 200 and r.json() == {"password": DEMO_PASSWORD}
    assert login(client, "godda@pharmasense.in", r.json()["password"])[1]["email"] == "godda@pharmasense.in"   # and it is the real one
    cfg(demo_autofill="false")
    assert client.get("/api/v1/auth/demo").status_code == 404                       # switching it off closes it again


def test_an_empty_demo_password_is_never_served_even_when_autofill_is_on(client, cfg):
    cfg(demo_autofill="true", demo_password="")
    assert client.get("/api/v1/auth/demo").status_code == 404
