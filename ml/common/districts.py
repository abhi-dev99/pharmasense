"""
District identity across the three public sources used by Pharmasense.

The sources name districts differently (2011 census names, post-2011 renames, spelling
variants, districts created after 2014). This module maps all of them onto ONE canonical
list (the 640 census districts in ``ml/data/district_populations.csv``) and reports how
much of each source it could place. Nothing is guessed silently: unmatched names are
returned as ``None`` and counted.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
from rapidfuzz import fuzz, process

REPO_ROOT = Path(__file__).resolve().parents[2]
POPULATIONS_CSV = REPO_ROOT / "ml" / "data" / "district_populations.csv"

# --- states -----------------------------------------------------------------------
_STATE_ALIAS = {
    "orissa": "odisha",
    "uttaranchal": "uttarakhand",
    "pondicherry": "puducherry",
    "nct of delhi": "delhi",
    "andaman and nicobar": "andaman and nicobar islands",
    "dadra and nagar haveli and daman and diu": "dnh_dd",
}
# States/UTs created after the 2011 census: their districts sit under the parent state in the census list.
_STATE_FALLBACK = {
    "telangana": ["andhra pradesh"],
    "ladakh": ["jammu and kashmir"],
    "dnh_dd": ["dadra and nagar haveli", "daman and diu"],
}

# --- known renames / spelling variants (normalised name -> census name) -------------
_DISTRICT_ALIAS = {
    "ballari": "bellary", "vijayapura": "bijapur", "kalaburagi": "gulbarga", "shivamogga": "shimoga",
    "tumakuru": "tumkur", "belagavi": "belgaum", "mysuru": "mysore", "chikkamagaluru": "chikmagalur",
    "bengaluru urban": "bangalore", "bengaluru rural": "bangalore rural", "chamarajanagara": "chamarajanagar",
    "gurugram": "gurgaon", "prayagraj": "allahabad", "ayodhya": "faizabad", "poonch": "punch",
    "dangs": "the dangs", "korea": "koriya", "west singhbhum": "pashchimi singhbhum",
    "east singhbhum": "purbi singhbhum", "raigad": "raigarh", "kadapa": "cuddapah", "y s r kadapa": "cuddapah",
    "sri potti sriramulu nellore": "nellore", "bhadohi": "sant ravidas nagar bhadohi",
    "kanchipuram": "kancheepuram", "thoothukkudi": "tuticorin", "tiruchirappalli": "tiruchirappalli",
    "viluppuram": "villupuram", "kheri": "lakhimpur kheri", "sonepur": "subarnapur", "baudh": "boudh",
    "jajapur": "jajpur", "debagarh": "deogarh", "nabarangpur": "nabarangapur", "anugul": "angul",
    "bardhaman": "barddhaman", "purba bardhaman": "barddhaman", "paschim bardhaman": "barddhaman",
    "north twenty four parganas": "north 24 parganas", "south twenty four parganas": "south 24 parganas",
    "medinipur west": "paschim medinipur", "west midnapore": "paschim medinipur", "east midnapore": "purba medinipur",
    "darjiling": "darjeeling", "koch bihar": "cooch behar", "hugli": "hooghly", "haora": "howrah",
    "ahmadabad": "ahmedabad", "banas kantha": "banaskantha", "sabar kantha": "sabarkantha",
    "panch mahals": "panchmahal", "kachchh": "kutch", "dohad": "dahod", "narmada": "narmada",
    "faridabad": "faridabad", "mewat": "mewat", "nuh": "mewat", "ri bhoi": "ribhoi",
}


def norm_state(s: str) -> str:
    s = re.sub(r"\s+", " ", str(s).strip().lower().replace("&", "and"))
    return _STATE_ALIAS.get(s, s)


def norm_district(s: str) -> str:
    s = str(s).lower().replace("&", "and")
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\b(district|dist|urban|rural)\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return _DISTRICT_ALIAS.get(s, s)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


def load_canonical(path: Path = POPULATIONS_CSV) -> pd.DataFrame:
    """Canonical district table: id, name, state, population (+ normalised keys)."""
    pop = pd.read_csv(path)
    pop["id"] = [f"{slug(s)}__{slug(d)}" for s, d in zip(pop.state, pop.district)]
    pop = pop.rename(columns={"district": "name"})
    pop["_s"] = pop.state.map(norm_state)
    pop["_d"] = pop.name.map(lambda x: norm_district(x))
    return pop.drop_duplicates("id").reset_index(drop=True)


@dataclass
class DistrictMatcher:
    """Maps (state, district) names from any source onto canonical district ids."""
    canon: pd.DataFrame
    threshold: int = 85
    _cache: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self._by_state = {s: g for s, g in self.canon.groupby("_s")}

    def _candidates(self, s: str) -> pd.DataFrame | None:
        if s in self._by_state:
            return self._by_state[s]
        fallback = _STATE_FALLBACK.get(s)
        if fallback:
            return pd.concat([self._by_state[f] for f in fallback if f in self._by_state])
        return None

    def match(self, state: str, district: str) -> str | None:
        key = (str(state), str(district))
        if key in self._cache:
            return self._cache[key]
        s, d = norm_state(state), norm_district(district)
        cand = self._candidates(s)
        result = None
        if cand is not None and len(cand):
            exact = cand[cand._d == d]
            if len(exact):
                result = exact.iloc[0].id
            else:
                m = process.extractOne(d, cand._d.tolist(), scorer=fuzz.token_sort_ratio)
                if m and m[1] >= self.threshold:
                    result = cand.iloc[m[2]].id
        self._cache[key] = result
        return result

    def coverage(self, df: pd.DataFrame, state_col: str, district_col: str) -> dict:
        """How much of a source could be placed (by distinct name pair and by row)."""
        pairs = df[[state_col, district_col]].drop_duplicates()
        hit = {(s, d): self.match(s, d) for s, d in pairs.itertuples(index=False)}
        placed = df.apply(lambda r: hit[(r[state_col], r[district_col])] is not None, axis=1)
        reached = {v for v in hit.values() if v}
        return {
            "name_pairs": len(pairs),
            "name_pairs_matched": sum(v is not None for v in hit.values()),
            "rows": len(df),
            "rows_matched": int(placed.sum()),
            "row_coverage": round(float(placed.mean()), 4),
            "canonical_districts_reached": len(reached),
            "canonical_districts_total": len(self.canon),
        }
