"""The wassap router: faithful forwarding, a flip protected by Sign-in-with-Google, and safe failure. No network, no AWS (fakes injected).

Google ID tokens are real RS256 JWTs signed with a throw-away RSA key whose public half is served as a fake JWKS, so the router's own
stdlib signature check is exercised end to end."""
import base64
import hashlib
import hmac
import importlib.util
import io
import json
import time
import urllib.error
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

SPEC = importlib.util.spec_from_file_location("wassap_router", Path(__file__).resolve().parents[1] / "aws" / "wassap" / "router.py")
router = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(router)

MUNIM, PHARMA = "https://munim.example/prod/webhook", "https://pharma.example/api/v1/whatsapp/webhook"
CLIENT_ID = "1234567890-abc.apps.googleusercontent.com"
ADMIN = "owner@example.com"
JWKS_URL = "https://www.googleapis.com/oauth2/v3/certs"


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _int_b64(i: int) -> str:
    return _b64(i.to_bytes((i.bit_length() + 7) // 8, "big"))


KEY, OTHER_KEY = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


def jwk(key, kid):
    n = key.public_key().public_numbers()
    return {"kty": "RSA", "alg": "RS256", "use": "sig", "kid": kid, "n": _int_b64(n.n), "e": _int_b64(n.e)}


def google_token(key=KEY, kid="k1", alg="RS256", sign=True, **over):
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "sub": "1", "email": ADMIN, "email_verified": True,
              "iat": now - 5, "exp": now + 3600, **over}
    head = _b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256()) if sign else b"x" * 256
    return f"{head}.{body}.{_b64(sig)}"


class ParameterNotFound(Exception):
    pass


class FakeSSM:
    def __init__(self, initial=None):
        self.store = dict(initial or {})
        self.puts = []

    def get_parameter(self, Name):
        if Name not in self.store:
            raise ParameterNotFound(Name)
        return {"Parameter": {"Value": self.store[Name]}}

    def put_parameter(self, Name, Value, Type="String", Overwrite=False, **kw):
        if Name in self.store and not Overwrite:
            raise Exception("ParameterAlreadyExists")
        self.store[Name] = Value
        self.puts.append((Name, Value))


class FakeResponse:
    def __init__(self, status=200, body=b"OK", ctype="text/plain"):
        self.status, self._body, self.headers = status, body, {"Content-Type": ctype}

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def rt(monkeypatch):
    monkeypatch.setattr(router, "TARGETS", {"munim": MUNIM, "pharmasense": PHARMA})
    monkeypatch.setattr(router, "GOOGLE_CLIENT_ID", CLIENT_ID)
    monkeypatch.setattr(router, "ADMIN_EMAILS", {ADMIN})
    ssm = FakeSSM()
    router.configure(ssm=ssm)
    sent = []
    plan = {"response": FakeResponse(), "exc": None, "jwks": [jwk(KEY, "k1")], "jwks_fetches": 0, "by_url": {}}

    def fake_urlopen(req, timeout):
        if req.full_url == JWKS_URL:
            plan["jwks_fetches"] += 1
            return FakeResponse(200, json.dumps({"keys": plan["jwks"]}).encode(), "application/json")
        sent.append({"url": req.full_url, "method": req.get_method(), "data": req.data, "headers": {k.lower(): v for k, v in req.header_items()}})
        for prefix, (resp, exc) in plan["by_url"].items():                  # per-backend behaviour, e.g. Pharmasense down while Munim is fine
            if req.full_url.startswith(prefix):
                if exc:
                    raise exc
                return resp
        if plan["exc"]:
            raise plan["exc"]
        return plan["response"]

    monkeypatch.setattr(router, "_urlopen", fake_urlopen)
    router.ssm, router.sent, router.plan = ssm, sent, plan
    yield router
    router.configure()


def ev(method, path, body=None, headers=None, qs="", b64=False, ip="9.9.9.9"):
    return {"rawPath": path, "rawQueryString": qs, "headers": {k.lower(): v for k, v in (headers or {}).items()},
            "body": body, "isBase64Encoded": b64, "requestContext": {"http": {"method": method, "path": path, "sourceIp": ip}}}


def bearer(t=None):
    return {"Authorization": f"Bearer {t or google_token()}"}


def flip(rt, mode, token=None, ip="9.9.9.9"):
    return rt.handler(ev("POST", "/api/mode", json.dumps({"mode": mode}), bearer(token), ip=ip), None)


# ------------------------------------------------------------------ the mode
def status(rt, token=None, ip="9.9.9.9"):
    return rt.handler(ev("GET", "/api/mode", headers=bearer(token), ip=ip), None)


def test_default_mode_is_munim_and_is_created_safely(rt):
    r = status(rt)
    j = json.loads(r["body"])
    assert r["statusCode"] == 200 and j["mode"] == "munim" and j["webhook"] == "https://wassap.munim.online/webhook"
    assert rt.ssm.store["/wassap/mode"] == "munim"                      # lazily created with the safe default
    assert "secret" not in r["body"].lower() and j["targets"] == {"munim": "munim.example", "pharmasense": "pharma.example"}   # hosts only


def test_corrupt_parameter_fails_back_to_munim(rt):
    rt.ssm.store["/wassap/mode"] = "something-else"
    assert json.loads(status(rt)["body"])["mode"] == "munim"


# ------------------------------------------------------------------ forwarding
def test_post_is_forwarded_byte_for_byte_so_the_meta_signature_still_verifies(rt):
    body = json.dumps({"entry": [{"changes": [{"value": {"messages": [{"id": "wamid.1", "text": {"body": "héllo ✅"}}]}}]}]}, ensure_ascii=False)
    sig = "sha256=" + hmac.new(b"appsecret", body.encode(), hashlib.sha256).hexdigest()
    rt.plan["response"] = FakeResponse(200, b"EVENT_RECEIVED")
    r = rt.handler(ev("POST", "/webhook", body, {"X-Hub-Signature-256": sig, "Content-Type": "application/json", "Authorization": "leak-me", "Cookie": "x=1"}), None)
    out = rt.sent[0]
    assert out["url"] == MUNIM and out["method"] == "POST" and out["data"] == body.encode("utf-8")
    assert out["headers"]["x-hub-signature-256"] == sig and out["headers"]["content-type"] == "application/json"
    assert "authorization" not in out["headers"] and "cookie" not in out["headers"]          # only what the backend needs
    assert hmac.compare_digest("sha256=" + hmac.new(b"appsecret", out["data"], hashlib.sha256).hexdigest(), out["headers"]["x-hub-signature-256"])
    assert r["statusCode"] == 200 and r["body"] == "EVENT_RECEIVED"


def test_base64_bodies_are_decoded_to_the_original_bytes(rt):
    raw = '{"a":"b"}'.encode()
    rt.handler(ev("POST", "/webhook", base64.b64encode(raw).decode(), {"x-hub-signature-256": "sha256=00"}, b64=True), None)
    assert rt.sent[0]["data"] == raw


def test_verification_handshake_keeps_its_query_string_and_the_backends_answer(rt):
    qs = "hub.mode=subscribe&hub.verify_token=abc%20123&hub.challenge=987654"
    rt.plan["response"] = FakeResponse(200, b"987654")
    r = rt.handler(ev("GET", "/webhook", qs=qs), None)
    assert rt.sent[0]["url"] == MUNIM + "?" + qs and rt.sent[0]["data"] is None and r["body"] == "987654"
    rt.plan["exc"] = urllib.error.HTTPError(MUNIM, 403, "Forbidden", {"Content-Type": "text/plain"}, io.BytesIO(b"Verification failed"))
    r = rt.handler(ev("GET", "/webhook", qs="hub.verify_token=wrong"), None)
    assert r["statusCode"] == 403 and r["body"] == "rejected"                               # the STATUS is relayed (Meta retries on 5xx) but not the backend's wording
    assert "Verification failed" not in json.dumps(r)                                       # so the answer cannot fingerprint which product is live


def test_backend_down_returns_5xx_so_meta_retries(rt):
    rt.plan["exc"] = TimeoutError("slow")
    assert rt.handler(ev("POST", "/webhook", "{}", {"x-hub-signature-256": "x"}), None)["statusCode"] == 502


def test_unconfigured_target_is_a_clear_503_not_a_crash(rt, monkeypatch):
    monkeypatch.setattr(router, "TARGETS", {"munim": "", "pharmasense": PHARMA})
    assert rt.handler(ev("POST", "/webhook", "{}"), None)["statusCode"] == 503


# ------------------------------------------------------------------ the flip (Sign in with Google)
def test_flip_requires_a_google_sign_in(rt):
    assert rt.handler(ev("POST", "/api/mode", '{"mode":"pharmasense"}'), None)["statusCode"] == 401
    assert flip(rt, "pharmasense", token="not.a.jwt")["statusCode"] == 401
    assert rt.ssm.puts == []                                                                # nothing was written by a refused flip
    assert json.loads(status(rt)["body"])["mode"] == "munim"


def test_allowed_google_account_can_flip_and_is_recorded_as_the_actor(rt):
    r = flip(rt, "pharmasense")
    assert r["statusCode"] == 200 and json.loads(r["body"])["mode"] == "pharmasense"
    assert json.loads(rt.ssm.store["/wassap/mode_changed"])["by"] == ADMIN


def test_a_valid_google_account_that_is_not_on_the_list_gets_403_and_changes_nothing(rt):
    r = flip(rt, "pharmasense", token=google_token(email="stranger@example.com"))
    assert r["statusCode"] == 403 and "stranger@example.com" in json.loads(r["body"])["error"]
    assert rt.ssm.puts == []


def test_email_match_is_case_insensitive(rt):
    assert flip(rt, "pharmasense", token=google_token(email=ADMIN.upper()))["statusCode"] == 200


@pytest.mark.parametrize("over", [
    {"aud": "someone-elses-client.apps.googleusercontent.com"},          # a token minted for another app
    {"iss": "https://evil.example"},
    {"exp": int(time.time()) - 600},                                      # expired
    {"iat": int(time.time()) + 3600},                                     # issued in the future
    {"email_verified": False},
    {"email": ""},
])
def test_tokens_with_wrong_claims_are_rejected(rt, over):
    assert flip(rt, "pharmasense", token=google_token(**over))["statusCode"] == 401
    assert rt.ssm.puts == []


def test_bad_signatures_and_algorithms_are_rejected(rt):
    assert flip(rt, "pharmasense", token=google_token(key=OTHER_KEY))["statusCode"] == 401        # signed by a key Google never published
    assert flip(rt, "pharmasense", token=google_token(sign=False))["statusCode"] == 401           # garbage signature
    assert flip(rt, "pharmasense", token=google_token(alg="HS256"))["statusCode"] == 401          # no algorithm confusion
    head = _b64(json.dumps({"alg": "none", "kid": "k1"}).encode())
    body = google_token().split(".")[1]
    assert flip(rt, "pharmasense", token=f"{head}.{body}.")["statusCode"] == 401                  # alg=none
    t = google_token().split(".")
    forged = _b64(json.dumps({"iss": "accounts.google.com", "aud": CLIENT_ID, "email": "attacker@example.com", "email_verified": True,
                              "iat": int(time.time()), "exp": int(time.time()) + 3600}).encode())
    assert flip(rt, "pharmasense", token=f"{t[0]}.{forged}.{t[2]}")["statusCode"] == 401          # payload swapped under a valid signature
    assert rt.ssm.puts == []


def test_google_rotating_its_keys_is_handled_by_one_refresh(rt):
    rt.plan["jwks"] = [jwk(OTHER_KEY, "old")]
    assert flip(rt, "pharmasense")["statusCode"] == 401                                       # kid k1 unknown, even after a refresh
    rt.plan["jwks"] = [jwk(OTHER_KEY, "old"), jwk(KEY, "k1")]                                 # Google publishes the new key
    assert flip(rt, "pharmasense", ip="8.8.8.8")["statusCode"] == 200                         # the cached set missed, one refresh found it


def test_signing_keys_are_cached_between_requests(rt):
    flip(rt, "pharmasense")
    flip(rt, "munim")
    assert rt.plan["jwks_fetches"] == 1


def test_if_google_keys_cannot_be_fetched_nobody_can_flip(rt):
    rt.plan["exc_jwks"] = True
    router._cache.update(jwks=None, jwks_at=0.0)
    orig = router._urlopen

    def failing(req, timeout):
        if req.full_url == JWKS_URL:
            raise OSError("no route to google")
        return orig(req, timeout)
    router._urlopen = failing
    try:
        assert flip(rt, "pharmasense")["statusCode"] == 401
    finally:
        router._urlopen = orig
    assert rt.ssm.puts == []


def test_without_a_client_id_nobody_can_flip_or_read_the_status(rt, monkeypatch):
    monkeypatch.setattr(router, "GOOGLE_CLIENT_ID", "")
    assert flip(rt, "pharmasense")["statusCode"] == 503
    assert status(rt)["statusCode"] == 503                                   # closed, not public: the webhook still routes by the stored mode
    assert rt.handler(ev("POST", "/webhook", "{}", {"x-hub-signature-256": "s"}), None)["statusCode"] == 200


def test_an_empty_admin_list_means_nobody_can_flip(rt, monkeypatch):
    monkeypatch.setattr(router, "ADMIN_EMAILS", set())
    assert flip(rt, "pharmasense")["statusCode"] == 403


def test_flip_routes_the_very_next_webhook_to_pharmasense_and_back(rt):
    r = flip(rt, "pharmasense")
    j = json.loads(r["body"])
    assert r["statusCode"] == 200 and j["mode"] == "pharmasense" and j["result"]["from"] == "munim" and j["result"]["to"] == "pharmasense"
    rt.handler(ev("POST", "/webhook", "{}", {"x-hub-signature-256": "s"}), None)
    assert rt.sent[-1]["url"] == PHARMA
    flip(rt, "munim")
    rt.handler(ev("POST", "/webhook", "{}", {"x-hub-signature-256": "s"}), None)
    assert rt.sent[-1]["url"] == MUNIM
    assert json.loads(rt.ssm.store["/wassap/mode_changed"])["to"] == "munim"               # audit metadata recorded


def test_invalid_modes_and_bodies_are_rejected_without_changing_anything(rt):
    for bad in ('{"mode":"twilio"}', '{"mode":""}', "{}", "not json"):
        assert rt.handler(ev("POST", "/api/mode", bad, bearer()), None)["statusCode"] == 400
    assert rt.ssm.store.get("/wassap/mode", "munim") == "munim"


def test_repeated_failed_attempts_lock_out_that_address_but_not_others(rt):
    for _ in range(8):
        assert flip(rt, "pharmasense", token="guess", ip="6.6.6.6")["statusCode"] == 401
    assert flip(rt, "pharmasense", ip="6.6.6.6")["statusCode"] == 429          # even a valid sign-in is refused while locked
    assert flip(rt, "pharmasense", ip="7.7.7.7")["statusCode"] == 200


def test_a_successful_sign_in_clears_earlier_failures(rt):
    for _ in range(5):
        flip(rt, "pharmasense", token="guess", ip="5.5.5.5")
    assert flip(rt, "pharmasense", ip="5.5.5.5")["statusCode"] == 200
    for _ in range(5):
        assert flip(rt, "munim", token="guess", ip="5.5.5.5")["statusCode"] == 401   # counter restarted, so no lockout yet


def test_probe_is_protected_and_uses_a_deliberately_wrong_verify_token(rt):
    assert rt.handler(ev("POST", "/api/probe"), None)["statusCode"] == 401
    assert rt.handler(ev("POST", "/api/probe", headers=bearer(google_token(email="stranger@example.com"))), None)["statusCode"] == 403
    rt.plan["exc"] = urllib.error.HTTPError(MUNIM, 403, "Forbidden", {}, io.BytesIO(b""))
    r = rt.handler(ev("POST", "/api/probe", headers=bearer()), None)
    j = json.loads(r["body"])["probe"]
    assert r["statusCode"] == 200 and j["munim"]["reachable"] and j["munim"]["status"] == 403
    assert all("verify_token=wassap-probe" in s["url"] and s["method"] == "GET" and s["data"] is None for s in rt.sent)   # no side effects


# ------------------------------------------------------------------ page & hygiene
def test_homepage_is_a_public_landing_with_a_sign_in_and_nothing_else(rt):
    # make the state as revealing as it can be, then prove none of it reaches an anonymous visitor
    rt.ssm.store["/wassap/mode"] = "pharmasense"
    rt.ssm.store["/wassap/mode_changed"] = json.dumps({"at": "2026-01-01T00:00:00Z", "by": "owner@example.com", "from": "munim", "to": "pharmasense"})
    r = rt.handler(ev("GET", "/"), None)
    body = r["body"]
    assert r["statusCode"] == 200 and "accounts.google.com/gsi/client" in body
    for secret in ("munim.example", "pharma.example", "owner@example.com", "2026-01-01", MUNIM, PHARMA, "wassap.munim.online/webhook", "ADMIN", "arn:aws"):
        assert secret not in body, f"{secret!r} leaked to an anonymous visitor"
    assert 'id="panel" hidden' in body and 'id="gate"' in body                     # the control panel markup starts hidden
    assert r["headers"]["x-frame-options"] == "DENY" and r["headers"]["cache-control"] == "no-store"
    assert "connect-src 'self'" in r["headers"]["content-security-policy"]
    assert "https://accounts.google.com/gsi/client" in body and CLIENT_ID in body                # the Google button, with our public client id
    assert "https://accounts.google.com/gsi/client" in r["headers"]["content-security-policy"]
    assert "__GOOGLE_CLIENT_ID__" not in body and "__HOST__" not in body and "noindex" in body


def test_status_api_is_closed_to_anonymous_and_to_other_google_accounts(rt):
    anon = rt.handler(ev("GET", "/api/mode"), None)
    assert anon["statusCode"] == 401 and "munim.example" not in anon["body"] and "mode" not in json.loads(anon["body"])
    other = status(rt, token=google_token(email="stranger@example.com"))
    assert other["statusCode"] == 403 and "munim.example" not in other["body"] and "pharma.example" not in other["body"]
    ok = status(rt)
    assert ok["statusCode"] == 200 and json.loads(ok["body"])["targets"] == {"munim": "munim.example", "pharmasense": "pharma.example"}


def test_guessing_tokens_against_the_status_api_is_rate_limited_too(rt):
    for _ in range(8):
        assert status(rt, token="guess", ip="4.4.4.4")["statusCode"] == 401
    assert status(rt, ip="4.4.4.4")["statusCode"] == 429
    assert status(rt, ip="3.3.3.3")["statusCode"] == 200


def test_health_is_liveness_only(rt):
    r = rt.handler(ev("GET", "/health"), None)
    assert r["statusCode"] == 200 and json.loads(r["body"]) == {"status": "ok"}              # never the mode or the targets


def test_a_malformed_client_id_is_never_injected_into_the_page(rt, monkeypatch):
    monkeypatch.setattr(router, "GOOGLE_CLIENT_ID", '";alert(1);//')
    assert "alert(1)" not in rt.handler(ev("GET", "/"), None)["body"]


def test_unknown_paths_and_methods(rt):
    assert rt.handler(ev("GET", "/nope"), None)["statusCode"] == 404
    assert rt.handler(ev("DELETE", "/webhook"), None)["statusCode"] == 405
    assert rt.handler(ev("GET", "/health"), None)["statusCode"] == 200
    assert rt.handler(ev("GET", "/webhook/"), None)["statusCode"] == 200            # trailing slash tolerated


# ------------------------------------------------------------------ safety nets: flip guard + failover
def closed(url):
    return urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"nope"))


def test_flip_to_pharmasense_is_refused_while_its_webhook_is_closed_and_nothing_changes(rt):
    rt.plan["by_url"][PHARMA] = (None, closed(PHARMA))
    r = flip(rt, "pharmasense")
    assert r["statusCode"] == 409 and "not accepting WhatsApp" in json.loads(r["body"])["error"]
    assert all(v != "pharmasense" for _, v in rt.ssm.puts) and json.loads(status(rt)["body"])["mode"] == "munim"


def test_flip_to_pharmasense_is_refused_when_it_is_unreachable(rt):
    rt.plan["by_url"][PHARMA] = (None, TimeoutError("down"))
    assert flip(rt, "pharmasense")["statusCode"] == 409 and all(v != "pharmasense" for _, v in rt.ssm.puts)


def test_flip_to_pharmasense_is_allowed_when_its_webhook_is_open_and_flip_back_never_needs_a_probe(rt):
    rt.plan["by_url"][PHARMA] = (None, urllib.error.HTTPError(PHARMA, 403, "Forbidden", {}, io.BytesIO(b"x")))   # open: rejects the wrong probe token
    assert flip(rt, "pharmasense")["statusCode"] == 200
    rt.plan["by_url"][PHARMA] = (None, TimeoutError("now down"))
    assert flip(rt, "munim")["statusCode"] == 200                                    # returning to Munim must always work, even if Pharmasense is down


def test_when_pharmasense_is_down_the_same_request_fails_over_to_munim(rt):
    flip(rt, "pharmasense")
    rt.sent.clear()
    rt.plan["by_url"][PHARMA] = (None, TimeoutError("down"))
    rt.plan["by_url"][MUNIM] = (FakeResponse(200, b"EVENT_RECEIVED"), None)
    body = '{"entry":[]}'
    r = rt.handler(ev("POST", "/webhook", body, {"x-hub-signature-256": "sha256=ab", "content-type": "application/json"}), None)
    assert [u["url"] for u in rt.sent] == [PHARMA, MUNIM] and rt.sent[1]["data"] == body.encode()   # same bytes, same signature
    assert r["statusCode"] == 200 and r["body"] == "EVENT_RECEIVED"
    assert json.loads(status(rt)["body"])["mode"] == "pharmasense"                   # the switch itself is untouched; only this request was rescued


@pytest.mark.parametrize("pharma_answer", [closed(PHARMA), urllib.error.HTTPError(PHARMA, 500, "err", {}, io.BytesIO(b"x")), urllib.error.HTTPError(PHARMA, 503, "err", {}, io.BytesIO(b"x"))])
def test_a_closed_or_erroring_pharmasense_also_fails_over(rt, pharma_answer):
    flip(rt, "pharmasense")
    rt.sent.clear()
    rt.plan["by_url"][PHARMA] = (None, pharma_answer)
    rt.plan["by_url"][MUNIM] = (FakeResponse(200, b"ok"), None)
    assert rt.handler(ev("POST", "/webhook", "{}", {"x-hub-signature-256": "s"}), None)["statusCode"] == 200 and rt.sent[-1]["url"] == MUNIM


def test_a_refusal_is_not_an_outage_no_failover_on_a_bad_signature(rt):
    flip(rt, "pharmasense")
    rt.sent.clear()
    rt.plan["by_url"][PHARMA] = (None, urllib.error.HTTPError(PHARMA, 403, "Forbidden", {}, io.BytesIO(b"bad sig")))
    r = rt.handler(ev("POST", "/webhook", "{}", {"x-hub-signature-256": "forged"}), None)
    assert r["statusCode"] == 403 and [u["url"] for u in rt.sent] == [PHARMA]        # Munim never sees a forged request that Pharmasense rejected


def test_no_failover_loop_when_munim_itself_is_down(rt):
    rt.plan["by_url"][MUNIM] = (None, TimeoutError("down"))
    r = rt.handler(ev("POST", "/webhook", "{}", {"x-hub-signature-256": "s"}), None)
    assert r["statusCode"] == 502 and len(rt.sent) == 1                               # in munim mode there is nowhere to fail over to; Meta retries
