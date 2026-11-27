"""
Meta app webhook administration over the Graph API (standard library only).

Why this exists: the callback URL of a Meta app is a single global setting, so pointing it somewhere new (for example at the
wassap router) must be REVERSIBLE. The hosted WhatsApp tooling can set a callback but cannot read the old one or undo a change.
This module can read the current configuration, set a new one, and set the old one back, using only the app id plus the app
secret that already live in Secrets Manager. Nothing here ever returns or logs a secret.

Used only through the direct-invoke admin task ``meta_webhook`` (see lambda_handler.py): not reachable from the internet.
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from backend.config import Settings

log = logging.getLogger("pharmasense.whatsapp.meta_admin")

GRAPH = "https://graph.facebook.com"
OBJECT = "whatsapp_business_account"
_urlopen = urllib.request.urlopen          # indirection so tests never touch the network


class MetaAdminError(RuntimeError):
    pass


def _app_token(s: Settings, app_id: str) -> str:
    if not (app_id and s.meta_app_secret):
        raise MetaAdminError("META_APP_SECRET and an app id are required")
    return f"{app_id}|{s.meta_app_secret}"          # Meta's "app access token"; only ever sent to graph.facebook.com


def _graph(s: Settings, method: str, path: str, *, params: dict | None = None, form: dict | None = None, timeout: float = 15):
    url = f"{GRAPH}/{s.meta_api_version}/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with _urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            err = (json.loads(body).get("error") or {})
        except ValueError:
            err = {}
        raise MetaAdminError(f"Graph {exc.code}: {err.get('message', body[:200])}") from None      # never the URL: it can hold a token
    except Exception as exc:
        raise MetaAdminError(f"Graph request failed: {type(exc).__name__}") from None


def read_webhook(s: Settings, app_id: str, waba_id: str | list[str] | None = None) -> dict:
    """The app-level callback + subscribed fields, and (best effort) any per-account override, which would take precedence over it."""
    subs = _graph(s, "GET", f"{app_id}/subscriptions", params={"access_token": _app_token(s, app_id)}).get("data", [])
    mine = next((d for d in subs if d.get("object") == OBJECT), None)
    out: dict = {"app_id": app_id,
                 "app_callback": ({"callback_url": mine.get("callback_url"), "active": mine.get("active"),
                                   "fields": [f.get("name") for f in mine.get("fields", [])]} if mine else None)}
    if waba_id:
        out["account_override"] = {}
        for wid in ([waba_id] if isinstance(waba_id, str) else list(waba_id)):
            if not s.meta_whatsapp_token:
                out["account_override"][wid] = "unknown: META_WHATSAPP_TOKEN not set"
                continue
            try:                                              # informational: never let it hide the app-level answer
                apps = _graph(s, "GET", f"{wid}/subscribed_apps", params={"access_token": s.meta_whatsapp_token}).get("data", [])
                out["account_override"][wid] = [{"app_id": (a.get("whatsapp_business_api_data") or {}).get("id"),
                                                 "override_callback_uri": a.get("override_callback_uri")} for a in apps]
            except MetaAdminError as exc:
                out["account_override"][wid] = f"unreadable: {exc}"
    return out


def set_webhook(s: Settings, app_id: str, callback_url: str, fields: list[str] | None = None) -> dict:
    """Point the app's WhatsApp callback at ``callback_url`` using the stored verify token. Meta verifies it live before saving."""
    if not callback_url.startswith("https://"):
        raise MetaAdminError("callback_url must be https")
    if not s.meta_verify_token:
        raise MetaAdminError("META_VERIFY_TOKEN is not set")
    if fields is None:
        cur = read_webhook(s, app_id)["app_callback"]
        fields = (cur or {}).get("fields") or ["messages"]
    res = _graph(s, "POST", f"{app_id}/subscriptions", form={
        "object": OBJECT, "callback_url": callback_url, "verify_token": s.meta_verify_token,
        "fields": ",".join(fields), "access_token": _app_token(s, app_id)})
    return {"ok": bool(res.get("success")), "callback_url": callback_url, "fields": fields}


def inspect_token(s: Settings, app_id: str) -> dict:
    """What kind of token is META_WHATSAPP_TOKEN (permanent system-user vs expiring), its scopes and expiry. Never the token itself."""
    if not s.meta_whatsapp_token:
        return {"valid": False, "reason": "META_WHATSAPP_TOKEN not set"}
    d = _graph(s, "GET", "debug_token", params={"input_token": s.meta_whatsapp_token, "access_token": _app_token(s, app_id)}).get("data", {})
    return {"valid": d.get("is_valid"), "type": d.get("type"), "app_id": d.get("app_id"),
            "expires_at": d.get("expires_at"),                              # 0 = never expires (a system-user token)
            "data_access_expires_at": d.get("data_access_expires_at"), "scopes": d.get("scopes")}
