"""HS256 JWTs with the standard library only (fixed algorithm, constant-time compare, mandatory expiry)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def issue(claims: dict, secret: str, ttl_seconds: int) -> str:
    if not secret:
        raise RuntimeError("JWT_SECRET is not configured")
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps({**claims, "iat": int(time.time()), "exp": int(time.time()) + ttl_seconds}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(secret.encode(), f"{head}.{body}".encode(), hashlib.sha256).digest())
    return f"{head}.{body}.{sig}"


def verify(token: str, secret: str) -> dict | None:
    """Return the claims if the token is valid and unexpired, else None."""
    try:
        head_b64, body_b64, sig_b64 = token.split(".")
        if json.loads(_unb64(head_b64)).get("alg") != "HS256" or not secret:
            return None
        expected = hmac.new(secret.encode(), f"{head_b64}.{body_b64}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(sig_b64)):
            return None
        claims = json.loads(_unb64(body_b64))
        return claims if int(claims.get("exp", 0)) > time.time() else None
    except Exception:
        return None
