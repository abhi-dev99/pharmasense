from __future__ import annotations

from fastapi import Depends, HTTPException, Request

from backend.auth import tokens
from backend.config import get_settings


def current_user(request: Request) -> dict:
    header = request.headers.get("authorization", "")
    token = header[7:] if header.lower().startswith("bearer ") else ""
    claims = tokens.verify(token, get_settings().jwt_secret) if token else None
    if not claims:
        raise HTTPException(status_code=401, detail="Not authenticated", headers={"WWW-Authenticate": "Bearer"})
    return claims


def hospital_scope(hospital_id: str, user: dict = Depends(current_user)) -> dict:
    """A pharmacist may only touch their own hospital (the 'micro' level of the README's access model)."""
    if user.get("role") != "admin" and user.get("hid") != hospital_id:
        raise HTTPException(status_code=403, detail="You do not have access to this hospital")
    return user
