"""
Application settings.

Everything is optional with safe defaults so the app imports (and tests run) with no
environment at all. Missing *capabilities* are reported at the point of use
(e.g. WhatsApp send -> ``not_configured``), never as an import-time crash.

On AWS, secrets live in ONE Secrets Manager secret (``APP_SECRET_ARN``) whose JSON keys
override the matching settings at cold start; non-secret config comes from Lambda env vars.
"""
from __future__ import annotations

import json
import logging
import os
from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("pharmasense.config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: str = "development"                 # development | production
    log_level: str = "INFO"
    cors_origins: str = ""                       # comma separated; empty = same-origin only

    # --- database: Aurora Data API (AWS) or a plain Postgres URL (local/dev/tests) ---
    db_cluster_arn: str = ""
    db_secret_arn: str = ""
    db_name: str = "pharmasense"
    database_url: str = ""

    # --- auth ---
    jwt_secret: str = ""
    jwt_ttl_minutes: int = 12 * 60
    demo_password: str = ""                      # seeds the demo accounts
    demo_autofill: bool = False                  # DEMO ONLY: lets the login page's "Fill" buttons also fill this password (GET /auth/demo)

    # --- WhatsApp: ONE switch ---------------------------------------------------------
    #   pharmasense : Pharmasense's own Meta Cloud API number/app (default on AWS)
    #   munim       : delegate to Munim's WhatsApp Lambda (see docs/whatsapp.md)
    #   mock        : log only, never touches the network (tests / offline demo)
    #   wassap      : follow the wassap router's switch (SSM parameter below): munim | pharmasense; anything else -> mock
    whatsapp_provider: str = "mock"
    wassap_mode_param: str = ""                  # SSM parameter the router flips, e.g. /wassap/mode (used when provider = wassap)
    whatsapp_allowed_numbers: str = ""           # comma separated E.164 digits; send ONLY to these
    meta_api_version: str = "v21.0"
    meta_phone_number_id: str = ""
    meta_whatsapp_token: str = ""
    meta_app_secret: str = ""
    meta_verify_token: str = ""
    relay_shared_secret: str = ""                # HMAC secret for POST /whatsapp/relay
    munim_function_name: str = "munim-meta-webhook"
    munim_region: str = "ap-south-1"

    # --- briefs (LLM) ---
    brief_llm: str = "template"                  # bedrock | gemini | template
    # In ap-south-1 Nova Micro is only invocable through its cross-region inference profile (the bare model id is rejected).
    bedrock_model_id: str = "apac.amazon.nova-micro-v1:0"
    bedrock_region: str = "ap-south-1"
    google_gemini_api_key: str = ""

    # --- secrets bootstrap ---
    app_secret_arn: str = ""

    @property
    def allowed_numbers(self) -> set[str]:
        return {"".join(c for c in n if c.isdigit()) for n in self.whatsapp_allowed_numbers.split(",") if n.strip()}

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


def _load_app_secret(s: Settings) -> Settings:
    """Overlay keys from the Secrets Manager secret onto settings (AWS only)."""
    if not s.app_secret_arn:
        return s
    try:
        import boto3  # provided by the Lambda runtime

        raw = boto3.client("secretsmanager").get_secret_value(SecretId=s.app_secret_arn)["SecretString"]
        overrides = {k.lower(): v for k, v in json.loads(raw).items() if v not in (None, "")}
        known = {k: v for k, v in overrides.items() if k in Settings.model_fields}
        return s.model_copy(update=known)
    except Exception as exc:  # never crash the app because a secret could not be read
        log.error("could not load app secret: %s", exc)
        return s


@lru_cache
def get_settings() -> Settings:
    return _load_app_secret(Settings())


def reset_settings_cache() -> None:  # used by tests
    get_settings.cache_clear()
