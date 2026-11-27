"""ICMR translation layer: expected cases -> expected drug units, from data/icmr_rules.json."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

RULES = Path(__file__).resolve().parents[1] / "seed" / "data" / "icmr_rules.json"


@lru_cache
def _rules() -> dict:
    return json.loads(RULES.read_text())


@lru_cache
def units_per_case(disease: str) -> dict[str, float]:
    """Blended units of each drug consumed per case: severity split (default 80% mild / 20% severe) applied to the
    protocol blocks. Several mild blocks (e.g. P. vivax vs P. falciparum) are weighted equally - an ASSUMPTION."""
    r = _rules()
    block = r.get(disease)
    if not block:
        return {}
    split = r["_meta"].get("severity_default_split", {"mild_pct": 0.8, "severe_pct": 0.2})
    blocks = {k: v for k, v in block.items() if isinstance(v, dict)}
    mild = [b for k, b in blocks.items() if k != "severe"]
    severe = blocks.get("severe", {"drugs": {}})
    keys = {k for b in blocks.values() for k in b.get("drugs", {})}
    out = {}
    for k in keys:
        mild_dose = sum(b.get("drugs", {}).get(k, {}).get("dose_per_case", 0) for b in mild) / max(len(mild), 1)
        sev_dose = severe.get("drugs", {}).get(k, {}).get("dose_per_case", 0)
        out[k] = split["mild_pct"] * mild_dose + split["severe_pct"] * sev_dose
    return out
