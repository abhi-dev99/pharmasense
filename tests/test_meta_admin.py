"""Meta webhook administration: reads/sets the callback via the Graph API, never leaks a secret. No network (urlopen is faked)."""
import io
import json
import urllib.error
from urllib.parse import parse_qs, urlparse

import pytest

from backend.config import Settings
from backend.whatsapp import meta_admin

APP = "1785123875969436"
SECRET, TOKEN, VERIFY = "s3cr3t-app-secret", "EAAG-long-lived-token", "verify-me"


class Resp:
    def __init__(self, body):
        self._b = json.dumps(body).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def graph(monkeypatch):
    calls, plan = [], {"subs": {"data": [{"object": "whatsapp_business_account", "callback_url": "https://old.example/webhook", "active": True,
                                         "fields": [{"name": "messages", "version": "v21.0"}, {"name": "account_update", "version": "v21.0"}]}]}}

    def fake(req, *, timeout):          # keyword-only, like urllib.request.urlopen(url, data=None, timeout=...)
        u = urlparse(req.full_url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        form = {k: v[0] for k, v in parse_qs((req.data or b"").decode()).items()}
        calls.append({"method": req.get_method(), "path": u.path, "q": q, "form": form})
        if u.path.endswith("/subscriptions") and req.get_method() == "GET":
            return Resp(plan["subs"])
        if u.path.endswith("/subscriptions") and req.get_method() == "POST":
            if plan.get("reject"):
                raise urllib.error.HTTPError(req.full_url, 400, "Bad", {}, io.BytesIO(json.dumps({"error": {"message": "callback verification failed"}}).encode()))
            return Resp({"success": True})
        if u.path.endswith("/subscribed_apps"):
            return Resp({"data": [{"whatsapp_business_api_data": {"id": APP}, "override_callback_uri": None}]})
        if u.path.endswith("/debug_token"):
            return Resp({"data": {"is_valid": True, "type": "SYSTEM_USER", "app_id": APP, "expires_at": 0, "scopes": ["whatsapp_business_messaging"]}})
        raise AssertionError(u.path)

    monkeypatch.setattr(meta_admin, "_urlopen", fake)
    return calls, plan


def settings(**kw):
    return Settings(meta_app_secret=SECRET, meta_whatsapp_token=TOKEN, meta_verify_token=VERIFY, meta_api_version="v21.0", _env_file=None, **kw)


def test_read_returns_current_callback_fields_and_account_override(graph):
    out = meta_admin.read_webhook(settings(), APP, waba_id="999")
    assert out["app_callback"] == {"callback_url": "https://old.example/webhook", "active": True, "fields": ["messages", "account_update"]}
    assert out["account_override"] == {"999": [{"app_id": APP, "override_callback_uri": None}]}
    calls, _ = graph
    assert calls[0]["q"]["access_token"] == f"{APP}|{SECRET}"                  # app access token, sent only to Graph


def test_an_unreadable_account_override_never_hides_the_app_level_answer(graph, monkeypatch):
    real = meta_admin._urlopen

    def flaky(req, *, timeout):
        if "/subscribed_apps" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 400, "Bad", {}, io.BytesIO(json.dumps({"error": {"message": "nonexisting field"}}).encode()))
        return real(req, timeout=timeout)

    monkeypatch.setattr(meta_admin, "_urlopen", flaky)
    out = meta_admin.read_webhook(settings(), APP, waba_id=["111", "222"])
    assert out["app_callback"]["callback_url"] == "https://old.example/webhook"
    assert out["account_override"]["111"].startswith("unreadable:") and "nonexisting field" in out["account_override"]["222"]


def test_nothing_secret_is_ever_returned(graph):
    s = settings()
    blob = json.dumps([meta_admin.read_webhook(s, APP, "999"), meta_admin.inspect_token(s, APP),
                       meta_admin.set_webhook(s, APP, "https://new.example/webhook")])
    assert SECRET not in blob and TOKEN not in blob and VERIFY not in blob


def test_set_keeps_the_current_fields_by_default_and_uses_the_stored_verify_token(graph):
    calls, _ = graph
    out = meta_admin.set_webhook(settings(), APP, "https://new.example/webhook")
    post = [c for c in calls if c["method"] == "POST"][0]
    assert post["form"]["callback_url"] == "https://new.example/webhook" and post["form"]["verify_token"] == VERIFY
    assert post["form"]["object"] == "whatsapp_business_account" and post["form"]["fields"] == "messages,account_update"
    assert out == {"ok": True, "callback_url": "https://new.example/webhook", "fields": ["messages", "account_update"]}


def test_a_snapshot_can_be_restored_exactly(graph):
    s = settings()
    snap = meta_admin.read_webhook(s, APP)["app_callback"]
    meta_admin.set_webhook(s, APP, "https://new.example/webhook")
    calls, _ = graph
    n = len(calls)
    meta_admin.set_webhook(s, APP, snap["callback_url"], snap["fields"])
    post = [c for c in calls[n:] if c["method"] == "POST"][0]
    assert post["form"]["callback_url"] == "https://old.example/webhook" and post["form"]["fields"] == "messages,account_update"


def test_https_and_verify_token_are_required(graph):
    with pytest.raises(meta_admin.MetaAdminError, match="https"):
        meta_admin.set_webhook(settings(), APP, "http://insecure.example/webhook")
    with pytest.raises(meta_admin.MetaAdminError, match="VERIFY_TOKEN"):
        meta_admin.set_webhook(Settings(meta_app_secret=SECRET, _env_file=None), APP, "https://x.example/webhook")
    with pytest.raises(meta_admin.MetaAdminError, match="META_APP_SECRET"):
        meta_admin.read_webhook(Settings(_env_file=None), APP)


def test_meta_refusing_the_callback_is_reported_without_leaking_the_url_or_token(graph):
    _, plan = graph
    plan["reject"] = True
    with pytest.raises(meta_admin.MetaAdminError) as e:
        meta_admin.set_webhook(settings(), APP, "https://new.example/webhook")
    assert "callback verification failed" in str(e.value) and SECRET not in str(e.value) and TOKEN not in str(e.value)


def test_token_inspection_reports_kind_and_expiry_not_the_token(graph):
    t = meta_admin.inspect_token(settings(), APP)
    assert t["valid"] is True and t["type"] == "SYSTEM_USER" and t["expires_at"] == 0 and TOKEN not in json.dumps(t)
    assert meta_admin.inspect_token(Settings(_env_file=None), APP)["valid"] is False


def test_the_admin_task_is_not_reachable_over_http_and_unknown_ops_are_refused(graph, monkeypatch):
    from backend import lambda_handler as lh
    from backend.config import reset_settings_cache

    monkeypatch.setenv("META_APP_SECRET", SECRET)
    reset_settings_cache()
    assert lh.handler({"task": "meta_webhook", "op": "nope", "app_id": APP}, None) == {"error": "unknown op 'nope' (get | set | token)"}
    assert lh.handler({"task": "meta_webhook", "op": "get", "app_id": APP}, None)["app_callback"]["callback_url"] == "https://old.example/webhook"
    monkeypatch.setattr(lh, "_asgi", lambda event, context: {"routed_to": "web app"})
    monkeypatch.setattr(lh, "run_task", lambda event: pytest.fail("an HTTP request must never reach the admin dispatcher"))
    http = {"task": "meta_webhook", "op": "set", "callback_url": "https://evil.example/", "requestContext": {"http": {"method": "POST"}}}
    assert lh.handler(http, None) == {"routed_to": "web app"}                   # any request carrying requestContext goes to the web app
    reset_settings_cache()
