"""Pharmasense API (FastAPI). Also serves the exported frontend when a ``frontend_dist`` folder is packaged beside it."""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response

from backend.api import auth, data, orders, whatsapp
from backend.config import get_settings
from backend.db import db
from backend.forecasting.model import load_artifact
from backend.whatsapp import effective_provider_name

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
    return {"status": "ok" if state in ("up", "unconfigured") else "degraded", "db": state,
            "whatsapp_provider": effective_provider_name(s), "whatsapp_setting": s.whatsapp_provider,     # what is live / what is configured
            "models": {"malaria": art["version"] if art else None}}


_dist = Path(__file__).with_name("frontend_dist")
if _dist.is_dir():
    # The exported site is served by an explicit file-resolving route instead of StaticFiles(html=True). StaticFiles redirects
    # "/page" -> "/page/" whenever the ASGI path lacks a trailing slash, and behind a Lambda Function URL it always does, which
    # produced an infinite redirect loop. Resolving the file ourselves is correct with or without the slash.
    _root = _dist.resolve()

    def _resolve(rel: str) -> Path | None:
        rel = rel.strip("/")
        base = (_root / rel).resolve()
        if base != _root and _root not in base.parents:        # never serve anything outside the exported site
            return None
        for cand in (base, base.with_name(base.name + ".html") if rel else None, base / "index.html"):
            if cand is not None and cand.is_file():
                return cand
        return None

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)   # Next.js prefetches pages with HEAD
    def frontend(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        f = _resolve(path)
        if f is None:
            page = _root / "404.html"
            return FileResponse(page, status_code=404) if page.is_file() else Response(status_code=404)
        immutable = path.startswith("_next/static/")             # content-hashed build assets
        return FileResponse(f, headers={"Cache-Control": "public, max-age=31536000, immutable" if immutable else "no-cache"})
