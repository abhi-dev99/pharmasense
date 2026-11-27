"""
Build the self-contained seed files that ship with the backend (dev-time tool; needs pandas).

    python data/build_seed.py

Reads the public datasets already in ``ml/data/`` and writes ``backend/seed/data/``:
  districts.csv, epid_weekly.csv.gz, hospitals.csv, drugs.csv, icmr_rules.json, build_report.json

Nothing here touches a network or a database. The runtime loader (backend/seed/loader.py)
then needs only the standard library.
"""
from __future__ import annotations

import csv
import gzip
import json
import shutil
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.seed.sources import DRUGS, HOSPITALS, drug_id, hospital_id  # noqa: E402
from ml.common.data import load_epiclim, load_malaria_weekly, matcher  # noqa: E402
from ml.common.districts import load_canonical  # noqa: E402

OUT = ROOT / "backend" / "seed" / "data"
MALARIA_WEEKS_KEPT = 104  # the serving DB keeps ~2 years; the full 15 years stay in ml/data for training


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    m = matcher()
    canon = load_canonical()
    epi, epi_report = load_epiclim(m)
    mal, mal_report = load_malaria_weekly(m)

    # ---- districts (+ centroid from EpiClim coordinates where we have them) ----------
    cent = epi.groupby("district_id")[["lat", "lon"]].mean().round(5)
    d = canon[["id", "name", "state", "population"]].merge(cent, left_on="id", right_index=True, how="left")
    # hospitals give a trustworthy centroid for their own district
    h_rows = []
    for name, dist, state, lat, lon, tier, beds, fixed in HOSPITALS:
        did = m.match(state, dist)
        if did is None:
            print(f"  ! no district for hospital {name} ({dist}, {state}) - skipped")
            continue
        h_rows.append((hospital_id(name, fixed), name, did, lat, lon, tier, beds))
        missing = d.loc[d.id == did, "lat"].isna()
        if missing.any():
            d.loc[d.id == did, ["lat", "lon"]] = (lat, lon)
    d = d.rename(columns={"lat": "centroid_lat", "lon": "centroid_lon"})
    d.to_csv(OUT / "districts.csv", index=False)

    # ---- epid_weekly -----------------------------------------------------------------
    cutoff = mal.week_start_date.max() - pd.Timedelta(weeks=MALARIA_WEEKS_KEPT - 1)
    mal_recent = mal[mal.week_start_date >= cutoff].assign(disease="malaria")
    epi_other = epi[epi.disease != "malaria"][["district_id", "disease", "week_start_date", "cases"]]
    ep = pd.concat([mal_recent[["district_id", "disease", "week_start_date", "cases"]], epi_other], ignore_index=True)
    ep["cases"] = ep["cases"].round().astype(int)
    ep["week_start_date"] = ep["week_start_date"].dt.strftime("%Y-%m-%d")
    ep = ep.sort_values(["disease", "district_id", "week_start_date"])
    with gzip.open(OUT / "epid_weekly.csv.gz", "wt", newline="") as f:
        ep.to_csv(f, index=False)

    # ---- hospitals / drugs / rules --------------------------------------------------
    with open(OUT / "hospitals.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["id", "name", "district_id", "lat", "lon", "tier", "bed_count"]); w.writerows(h_rows)
    with open(OUT / "drugs.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "icmr_key", "name", "generic_name", "dose_mg", "formulation_type", "price_inr", "icmr_diseases", "baseline_per_bed_day"])
        for key, (name, generic, dose, form, price, dz, base) in DRUGS.items():
            w.writerow([drug_id(key), key, name, generic, "" if dose is None else dose, form, price, "|".join(dz), base])
    shutil.copy(ROOT / "data" / "icmr_rules.json", OUT / "icmr_rules.json")

    report = {
        "districts": {"canonical": len(d), "with_centroid": int(d.centroid_lat.notna().sum()), "with_population": int(d.population.notna().sum())},
        "epiclim": epi_report, "malaria_weekly": mal_report,
        "epid_weekly_rows": {"total": len(ep), **ep.groupby("disease").size().to_dict()},
        "malaria_window": {"from": str(cutoff.date()), "to": str(mal.week_start_date.max().date())},
        "hospitals": len(h_rows), "drugs": len(DRUGS),
    }
    (OUT / "build_report.json").write_text(json.dumps(report, indent=2, default=str))
    print(json.dumps({k: report[k] for k in ("districts", "epid_weekly_rows", "malaria_window", "hospitals", "drugs")}, indent=2))
    for p in sorted(OUT.iterdir()):
        print(f"  {p.name:22s} {p.stat().st_size/1024:8.1f} KB")


if __name__ == "__main__":
    main()
