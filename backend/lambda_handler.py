"""
AWS Lambda entry point.

* HTTP (Function URL)  -> the FastAPI app via Mangum.
* Direct invoke / EventBridge  {"task": "migrate" | "seed" | "reset_demo_password" | "daily_batch" | "selftest"}  -> admin tasks.
  An HTTP request always carries ``requestContext``, so these tasks are NOT reachable from the internet;
  they need IAM permission to invoke the function.
"""
from __future__ import annotations

import logging

from mangum import Mangum

from backend.main import app

log = logging.getLogger("pharmasense.lambda")
_asgi = Mangum(app, lifespan="off")


def run_task(event: dict) -> dict:
    from backend.config import get_settings

    task = event.get("task")
    if task == "migrate":
        from backend.db.migrate import apply_schema
        return {"migrated": apply_schema()}
    if task == "seed":
        from backend.seed.loader import seed_all
        # Stops cleanly before the function timeout. While "epid_remaining" > 0, invoke again with {"task": "seed", "offset": <epid_next_offset>}.
        return seed_all(demo_password=get_settings().demo_password, force_epid=bool(event.get("force")),
                        budget_seconds=float(event.get("budget", 55)), epid_offset=int(event.get("offset", 0)))
    if task == "reset_demo_password":
        from backend.seed.loader import reset_demo_password
        return {"accounts_updated": reset_demo_password(get_settings().demo_password)}
    if task == "daily_batch":
        from backend.services.batch import run_daily_batch
        return run_daily_batch()
    if task == "selftest":
        from backend.db import db
        from backend.forecasting.model import load_artifact
        from backend.whatsapp import effective_provider_name

        s = get_settings()
        checks = {"db": False, "model": load_artifact() is not None, "jwt_secret": bool(s.jwt_secret),
                  "whatsapp_provider": effective_provider_name(s), "whatsapp_setting": s.whatsapp_provider,
                  "meta_configured": bool(s.meta_phone_number_id and s.meta_whatsapp_token and s.meta_app_secret),
                  "allowed_numbers": len(s.allowed_numbers)}
        try:
            checks["db"] = db.fetch_one("SELECT count(*) AS n FROM districts")["n"] > 0
        except Exception as exc:
            checks["db_error"] = str(exc)[:200]
        return checks
    return {"error": f"unknown task {task!r}"}


def handler(event, context):
    if isinstance(event, dict) and "task" in event and "requestContext" not in event:
        try:
            return run_task(event)
        except Exception as exc:                      # surface the reason in the invoke response, not just in the logs
            log.exception("task %s failed", event.get("task"))
            return {"error": f"{type(exc).__name__}: {str(exc)[:500]}"}
    return _asgi(event, context)
