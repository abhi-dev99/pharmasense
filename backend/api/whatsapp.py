"""
WhatsApp ingress. Two routes, one decision path (services.approvals.process_inbound):

  /whatsapp/webhook  Meta -> us. Only active when WHATSAPP_PROVIDER=pharmasense (our own Meta app owns the webhook).
  /whatsapp/relay    anything -> us, HMAC-signed. This is where Munim forwards replies when WHATSAPP_PROVIDER=munim.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, HTTPException, Request, Response

from backend.config import get_settings
from backend.services.approvals import process_inbound
from backend.whatsapp import InboundMessage, effective_provider_name, meta_cloud
from backend.whatsapp.base import digits

log = logging.getLogger("pharmasense.whatsapp.api")
router = APIRouter(prefix="/whatsapp", tags=["whatsapp"])


def _require_own_webhook(*, messages: bool) -> None:
    """Two different questions.

    * GET (Meta's verify handshake, and the wassap router's pre-flip liveness probe): answered whenever this deployment is MEANT to own the
      webhook, i.e. it is set to 'pharmasense' or is following the router ('wassap'). It only ever echoes a challenge to the right verify
      token, so it is harmless, and it lets the router confirm we are reachable BEFORE it switches traffic to us.
    * POST (real messages): processed only while we are the ACTIVE provider right now; otherwise 404 and the router fails over to Munim.
    """
    setting = (get_settings().whatsapp_provider or "").lower()
    if messages:
        if effective_provider_name() != "pharmasense":
            raise HTTPException(404, "This deployment does not own the Meta webhook right now (the WhatsApp provider in force is not 'pharmasense')")
    elif setting not in ("pharmasense", "wassap"):
        raise HTTPException(404, "This deployment does not own the Meta webhook (WHATSAPP_PROVIDER is not 'pharmasense' or 'wassap')")


@router.get("/webhook")
def verify(request: Request):
    _require_own_webhook(messages=False)
    q = request.query_params
    s = get_settings()
    if s.meta_verify_token and q.get("hub.mode") == "subscribe" and hmac.compare_digest(q.get("hub.verify_token", ""), s.meta_verify_token):
        return Response(content=q.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(403, "Verification failed")


@router.post("/webhook")
async def receive(request: Request):
    _require_own_webhook(messages=True)
    raw = await request.body()
    if not meta_cloud.verify_signature(get_settings().meta_app_secret, raw, request.headers.get("x-hub-signature-256")):
        raise HTTPException(403, "Invalid signature")
    try:
        msgs = meta_cloud.parse_inbound(json.loads(raw), "pharmasense")
    except json.JSONDecodeError:
        raise HTTPException(400, "Invalid JSON")
    for m in msgs:
        try:
            process_inbound(m)
        except Exception:                      # one bad message must never make Meta retry the whole batch
            log.exception("failed to process inbound message %s", m.wamid)
    return {"status": "ok"}                    # always a fast 200 after the signature is verified


@router.post("/relay")
async def relay(request: Request):
    secret = get_settings().relay_shared_secret
    raw = await request.body()
    sig = request.headers.get("x-pharmasense-signature", "")
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest() if secret else ""
    if not secret or not hmac.compare_digest(expected, sig):          # fails closed if no secret is configured
        raise HTTPException(403, "Invalid signature")
    try:
        d = json.loads(raw)
        reaction = d.get("reaction") or {}
        msg = InboundMessage(wamid=str(d["wamid"]), sender=digits(d["from"]), provider="munim", reply_to=d.get("reply_to"),
                             kind="reaction" if reaction else "text", text=d.get("text"),
                             reaction_emoji=reaction.get("emoji"), reaction_to=reaction.get("message_id"))
    except (KeyError, ValueError, TypeError, json.JSONDecodeError):
        raise HTTPException(400, "Expected JSON: {wamid, from, text?, reply_to?, reaction?: {emoji, message_id}}")
    return process_inbound(msg)
