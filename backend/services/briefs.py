"""Hospital executive brief. Provider order is configurable (BRIEF_LLM): bedrock | gemini | template. Never fails."""
from __future__ import annotations

import json
import logging
import urllib.request

from backend import repo
from backend.config import get_settings

log = logging.getLogger("pharmasense.brief")


def _prompt(ctx: dict) -> str:
    return (
        "You are Pharmasense, a health supply-chain analyst. Write ONE paragraph (max 80 words) for a hospital administrator: "
        "disease risk -> inventory gap -> one specific action. Use **bold** for key terms only. Use ONLY the facts below.\n\n"
        f"Hospital: {ctx['hospital']} ({ctx['district']}, {ctx['state']}), {ctx['beds']} beds\n"
        f"Malaria outlook: {ctx['malaria']}\nLowest-cover drugs: {ctx['low_stock']}\nData as of: {ctx['as_of']}"
    )


def _template(ctx: dict) -> str:
    t = f"**{ctx['district']}** malaria outlook: {ctx['malaria']}. "
    if ctx["low_items"]:
        d = ctx["low_items"][0]
        t += f"**{d['drug_name']}** has about **{d['days']:.0f} {'day' if round(d['days']) == 1 else 'days'}** of cover, below the 45-day threshold. "
    return t + "Review and approve the suggested purchase orders."


def _bedrock(prompt: str, s) -> str | None:
    try:
        import boto3

        r = boto3.client("bedrock-runtime", region_name=s.bedrock_region).converse(
            modelId=s.bedrock_model_id, messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"maxTokens": 200, "temperature": 0.2})
        return r["output"]["message"]["content"][0]["text"].strip()
    except Exception as exc:
        log.warning("bedrock brief failed: %s", exc)
        return None


def _gemini(prompt: str, s) -> str | None:
    if not s.google_gemini_api_key:
        return None
    try:
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={s.google_gemini_api_key}",
            data=json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read())["candidates"][0]["content"]["parts"][0]["text"].strip()
    except Exception as exc:
        log.warning("gemini brief failed: %s", exc)
        return None


def hospital_brief(hospital_id: str) -> dict | None:
    from backend.services.forecast import hospital_forecast

    h = repo.get_hospital(hospital_id)
    if h is None:
        return None
    fc = hospital_forecast(hospital_id) or {}
    out = fc.get("outlook", {})
    low = [{"drug_name": o["drug_name"], "days": o["weeks_of_cover"] * 7} for o in fc.get("orders", [])]
    ctx = {"hospital": h["name"], "district": h["district_name"], "state": h["state"], "beds": h["bed_count"],
           "malaria": f"~{out.get('district_malaria_cases', 0):,} district cases expected over the next {out.get('horizon_weeks', 4)} weeks ({out.get('model')})",
           "low_stock": "; ".join(f"{d['drug_name']} {d['days']:.0f}d" for d in low[:5]) or "none below threshold",
           "low_items": low, "as_of": fc.get("as_of") or "n/a"}
    s = get_settings()
    text, source = None, "template"
    if s.brief_llm == "bedrock":
        text, source = _bedrock(_prompt(ctx), s), "bedrock"
    elif s.brief_llm == "gemini":
        text, source = _gemini(_prompt(ctx), s), "gemini"
    if not text:
        text, source = _template(ctx), "template"
    return {"brief_markdown": text, "source": source, "cache_hit": False}
