"""Pharmasense API (FastAPI). Also serves the exported frontend when a ``frontend_dist`` folder is packaged beside it."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from backend.api import auth, data, orders, whatsapp
from backend.config import get_settings
from backend.db import db
from backend.forecasting.model import load_artifact

logging.basicConfig(level=get_settings().log_level, format="%(levelname)s %(name)s %(message)s")

app = FastAPI(title="Pharmasense", version="2.0.0", docs_url=None if get_settings().is_production else "/docs", redoc_url=None)

for r in (auth.router, data.router, orders.router, whatsapp.router):
    app.include_router(r, prefix="/api/v1")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path.startswith("/api/"):
        resp.headers.setdefault("Cache-Control", "no-store")
    return resp


@app.get("/health")
def health():
    s = get_settings()
    state = "unconfigured"
    if db.configured:
        try:
            db.fetch_one("SELECT 1 AS ok")
            state = "up"
        except Exception:
            state = "down"
    art = load_artifact()
    return {"status": "ok" if state in ("up", "unconfigured") else "degraded", "db": state, "whatsapp_provider": s.whatsapp_provider,
            "models": {"malaria": art["version"] if art else None}}


_dist = Path(__file__).with_name("frontend_dist")
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
