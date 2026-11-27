"""
Loading + cleaning of the two epidemiological sources, shared by the seed builder,
the model training script and the EDA notebook (one implementation, no drift).

* ``epiclim_clean.csv``  - IDSP outbreak REPORTS (sparse, irregular) with climate covariates.
* ``malaria_weekly.csv.gz`` - NVBDCP-derived DENSE weekly district series, 2010-2024.
"""
from __future__ import annotations

import pandas as pd

from .districts import REPO_ROOT, DistrictMatcher, load_canonical

EPICLIM_CSV = REPO_ROOT / "ml" / "data" / "epiclim_clean.csv"
MALARIA_WEEKLY_CSV = REPO_ROOT / "ml" / "data" / "malaria_weekly.csv.gz"

DISEASES = ("dengue", "malaria", "cholera", "acute_diarrhoeal_disease")


def normalise_disease(label: str) -> str | None:
    """22 spellings in the raw file -> 4 diseases the product covers (else None)."""
    d = str(label).lower()
    if "malaria" in d and "dengue" not in d:
        return "malaria"
    if "dengue" in d and "chik" not in d and "malaria" not in d:
        return "dengue"
    if "cholera" in d:
        return "cholera"
    if "diarr" in d or "gastro" in d:
        return "acute_diarrhoeal_disease"
    return None


def monday(dates: pd.Series) -> pd.Series:
    return (dates - pd.to_timedelta(dates.dt.dayofweek, unit="D")).dt.normalize()


def matcher() -> DistrictMatcher:
    return DistrictMatcher(load_canonical())


def load_epiclim(m: DistrictMatcher | None = None) -> tuple[pd.DataFrame, dict]:
    """Clean EpiClim. Returns (rows keyed by canonical district id, cleaning report)."""
    m = m or matcher()
    raw = pd.read_csv(EPICLIM_CSV)
    report = {"raw_rows": len(raw)}

    df = raw.copy()
    df["cases"] = pd.to_numeric(df["Cases"], errors="coerce")           # one row holds '3/1'
    report["non_numeric_cases_dropped"] = int(df["cases"].isna().sum())
    df = df.dropna(subset=["cases"])
    df["date"] = pd.to_datetime(dict(year=df.year, month=df.mon, day=df.day), errors="coerce")
    report["bad_dates_dropped"] = int(df["date"].isna().sum())
    df = df.dropna(subset=["date"])
    df["disease"] = df["Disease"].map(normalise_disease)
    report["other_diseases_dropped"] = int(df["disease"].isna().sum())
    df = df.dropna(subset=["disease"])
    report["disease_variants_merged"] = int(raw["Disease"].nunique())

    df["district_id"] = [m.match(s, d) for s, d in zip(df.state_ut, df.district)]
    report["unplaced_district_rows"] = int(df["district_id"].isna().sum())
    report["district_match"] = m.coverage(df, "state_ut", "district")
    df = df.dropna(subset=["district_id"])

    df["week_start_date"] = monday(df["date"])
    out = (
        df.groupby(["district_id", "disease", "week_start_date"], as_index=False)
        .agg(cases=("cases", "sum"), temp_k=("Temp", "mean"), precip=("preci", "mean"),
             lai=("LAI", "mean"), lat=("Latitude", "mean"), lon=("Longitude", "mean"))
    )
    report["clean_rows"] = len(out)
    return out, report


def load_malaria_weekly(m: DistrictMatcher | None = None) -> tuple[pd.DataFrame, dict]:
    """Clean the dense malaria weekly series onto canonical district ids."""
    m = m or matcher()
    raw = pd.read_csv(MALARIA_WEEKLY_CSV, parse_dates=["week_start_date"])
    report = {"raw_rows": len(raw), "date_min": str(raw.week_start_date.min().date()),
              "date_max": str(raw.week_start_date.max().date())}
    df = raw.copy()
    report["negative_or_null_dropped"] = int(((df.cases < 0) | df.cases.isna()).sum())
    df = df[(df.cases >= 0) & df.cases.notna()]
    report["district_match"] = m.coverage(df, "state", "district")
    df["district_id"] = [m.match(s, d) for s, d in zip(df.state, df.district)]
    df = df.dropna(subset=["district_id"])
    df["week_start_date"] = monday(df["week_start_date"])
    # 1) The SAME reported unit listed twice in a week is a duplicate record: keep the larger.
    before = len(df)
    df = df.groupby(["state", "district", "district_id", "week_start_date"], as_index=False).agg(cases=("cases", "max"))
    report["same_name_duplicates_collapsed"] = int(before - len(df))
    # 2) DIFFERENT reported units that roll up to one census district (municipal corporation + rural,
    #    split districts, e.g. Kamrup Metro/Rural) are complementary parts: sum them.
    out = df.groupby(["district_id", "week_start_date"], as_index=False).agg(cases=("cases", "sum"))
    report["sub_units_summed_into_district"] = int(len(df) - len(out))
    report["clean_rows"] = len(out)
    return out, report
