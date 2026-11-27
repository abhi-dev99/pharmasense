"""
Follow the wassap router's switch.

With ``WHATSAPP_PROVIDER=wassap`` Pharmasense does not decide which WhatsApp implementation is live: it reads the SAME SSM
parameter the router flips (``/wassap/mode`` = ``munim`` | ``pharmasense``), so one flip moves inbound routing (router) and
outbound sending (this app) together.

Fails closed: if the parameter is missing, unreadable or holds anything else, the answer is ``None`` and the caller falls back to
the ``mock`` provider (nothing is sent). A successful read is cached for ``ttl`` seconds, a failed one for a few, so a flip takes
effect within seconds without an SSM call on every request.
"""
from __future__ import annotations

import logging
import time

log = logging.getLogger("pharmasense.whatsapp.switch")

MODES = ("munim", "pharmasense")
FAILURE_TTL = 5.0

_cache: dict[str, tuple[float, str | None]] = {}
_client = None


def reset_cache() -> None:
    _cache.clear()


def _ssm(region: str | None = None):
    global _client
    if _client is None:
        import boto3

        _client = boto3.client("ssm", region_name=region) if region else boto3.client("ssm")
    return _client


def read_mode(param: str, *, client=None, ttl: float = 15.0, now: float | None = None) -> str | None:
    """The router's current mode, or None when it cannot be determined."""
    if not param:
        return None
    t = time.time() if now is None else now
    hit = _cache.get(param)
    if hit and hit[0] > t:
        return hit[1]
    mode: str | None
    try:
        value = ((client or _ssm()).get_parameter(Name=param)["Parameter"]["Value"] or "").strip().lower()
        mode = value if value in MODES else None
        if mode is None:
            log.error("SSM %s holds %r, expected one of %s", param, value, MODES)
        _cache[param] = (t + ttl, mode)
    except Exception as exc:                                   # ParameterNotFound, AccessDenied, throttling, no network...
        log.error("could not read the wassap switch %s: %s", param, exc)
        mode = None
        _cache[param] = (t + FAILURE_TTL, None)
    return mode
