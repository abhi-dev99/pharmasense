from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from backend import repo
from backend.api.deps import current_user
from backend.auth import tokens
from backend.auth.passwords import verify_password
from backend.config import get_settings

router = APIRouter(prefix="/auth", tags=["auth"])

# Per-container throttle (a speed bump, not a substitute for scrypt's cost): 8 FAILED attempts / 5 min per ip+email.
# Only failures count and a success clears the slate, so a legitimate user can never lock themselves out by logging in often.
_attempts: dict[str, deque] = defaultdict(deque)
_DUMMY = "scrypt$16384$8$1$AAAAAAAAAAAAAAAAAAAAAA==$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="


class LoginRequest(BaseModel):
    email: str
    password: str


def _locked(key: str) -> bool:
    q, now = _attempts[key], time.time()
    while q and now - q[0] > 300:
        q.popleft()
    return len(q) >= 8


@router.post("/login")
def login(req: LoginRequest, request: Request):
    s = get_settings()
    ip = request.client.host if request.client else "?"
    key = f"{ip}:{req.email.lower()}"
    if _locked(key):
        raise HTTPException(status_code=429, detail="Too many failed attempts. Try again in a few minutes.")
    user = repo.get_user(req.email)
    ok = verify_password(req.password, user["password_hash"] if user else _DUMMY)   # same cost whether or not the user exists
    if not (user and ok):
        _attempts[key].append(time.time())
        raise HTTPException(status_code=401, detail="Invalid email or password")
    _attempts.pop(key, None)
    token = tokens.issue({"sub": user["email"], "hid": user["hospital_id"], "role": user["role"]}, s.jwt_secret, s.jwt_ttl_minutes * 60)
    return {"token": token, "user": {"email": user["email"], "facility": user["facility"], "hospital_id": user["hospital_id"], "role": user["role"]}}


@router.get("/demo")
def demo_hint():
    """The shared demo password, for the login page's "Fill" buttons. Closed (404, same as any unknown route) unless the deployment opts in with
    DEMO_AUTOFILL=true. This makes the demo accounts' password public by design, so it is meant for a presentation and should be switched off after."""
    s = get_settings()
    if not (s.demo_autofill and s.demo_password):
        raise HTTPException(status_code=404, detail="Not Found")
    return {"password": s.demo_password}


@router.get("/me")
def me(user: dict = Depends(current_user)):
    return {"email": user["sub"], "hospital_id": user.get("hid"), "role": user.get("role")}
