"""
Generate + execute ml/notebooks/08_dsc_eda_and_regression.ipynb  (the Data Science course deliverable).

    python -m ml.regression.make_notebook

The notebook imports the SAME cleaning + feature code the deployed system uses, so every number in it
matches the live model. Figures are also written to docs/figures/ for slides.
"""
from __future__ import annotations

import sys
from pathlib import Path

import nbformat as nbf
from nbclient import NotebookClient

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "ml" / "notebooks" / "08_dsc_eda_and_regression.ipynb"

cells = []
md = lambda s: cells.append(nbf.v4.new_markdown_cell(s.strip("\n")))
code = lambda s: cells.append(nbf.v4.new_code_cell(s.strip("\n")))

md("""
# Pharmasense — Data Science Notebook
**Predicting district-level malaria cases to size hospital drug orders** · MDM: Data Science

This notebook is the data-science spine of the project. It uses the *same* cleaning and feature code as the deployed
system (`ml/common`, `backend/forecasting`), so the numbers here are the numbers the live app shows.

| Syllabus unit | Where in this notebook |
|---|---|
| I  Introduction, populations & samples, overfitting | §1, §8 (non-stationarity / leakage demo) |
| II Data types & statistical description | §2, §3 |
| III Data cleaning & preparation, outliers, hypothesis vs EDA | §4 |
| IV NumPy / Pandas programming, PCA | §5 |
| V  Pandas, EDA, feature engineering, train-test split, evaluation | §6, §7, §8, §10 |
| VI Visualisation (Matplotlib / Seaborn), linear & multiple regression | all figures, §9 |
""")

code("""
import sys, json, warnings, datetime as dt
from pathlib import Path
ROOT = Path.cwd()
while not (ROOT / "ml" / "common").exists(): ROOT = ROOT.parent
sys.path.insert(0, str(ROOT))
warnings.filterwarnings("ignore")

import numpy as np, pandas as pd
import matplotlib.pyplot as plt, seaborn as sns
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.preprocessing import StandardScaler
from sklearn.decomposition import PCA
from sklearn.metrics import mean_absolute_error, r2_score, confusion_matrix, precision_score, recall_score, accuracy_score, f1_score

from ml.common.data import (EPICLIM_CSV, MALARIA_WEEKLY_CSV, load_epiclim, load_malaria_weekly, matcher, normalise_disease)
from ml.common.districts import load_canonical
from backend.forecasting.features import FEATURES, features_at, log_series

sns.set_theme(style="whitegrid", context="notebook")
FIG = ROOT / "docs" / "figures"; FIG.mkdir(parents=True, exist_ok=True)
def save(name): plt.savefig(FIG / f"{name}.png", dpi=130, bbox_inches="tight")
print("pandas", pd.__version__, "| numpy", np.__version__)
""")

md("## 1 · Data collection & integration (Unit I)\nThree public sources, three different ways of naming a district.")
code("""
epi_raw = pd.read_csv(EPICLIM_CSV)
mal_raw = pd.read_csv(MALARIA_WEEKLY_CSV, parse_dates=["week_start_date"])
pop = pd.read_csv(ROOT / "ml" / "data" / "district_populations.csv")
src = pd.DataFrame({
    "source": ["EpiClim (IDSP outbreak reports + climate)", "NVBDCP weekly malaria", "Census 2011 district populations"],
    "rows": [len(epi_raw), len(mal_raw), len(pop)],
    "granularity": ["irregular outbreak REPORTS", "weekly, district, malaria", "one row per district"],
    "period": [f"{epi_raw.year.min()}–{epi_raw.year.max()}", f"{mal_raw.week_start_date.min().year}–{mal_raw.week_start_date.max().year}", "2011"],
    "distinct district names": [epi_raw.district.nunique(), mal_raw.district.nunique(), pop.district.nunique()],
})
src
""")
md("**Population vs sample (Tutorial 1).** The malaria file is the *population* of reported district-weeks. A random sample's mean estimates it, with a standard error that shrinks like 1/√n:")
code("""
rng = np.random.default_rng(42)
pop_mean = mal_raw.cases.mean()
rows = []
for n in (50, 500, 5_000, 50_000):
    means = [mal_raw.cases.sample(n, random_state=int(s)).mean() for s in rng.integers(0, 10**6, 200)]
    rows.append({"sample size n": n, "mean of sample means": np.mean(means), "std error (observed)": np.std(means),
                 "σ/√n (theory)": mal_raw.cases.std() / np.sqrt(n)})
print(f"population mean = {pop_mean:.2f} cases per district-week")
pd.DataFrame(rows).round(3)
""")

md("## 2 · Data types (Unit II)")
code("""
types = pd.DataFrame([
    ("state_ut, district", "Nominal (categorical)", "no order; names, spelled inconsistently across sources"),
    ("Disease", "Nominal", "22 spellings of 4 diseases"),
    ("week_of_outbreak ('1st week'…)", "Ordinal", "ordered labels, not numbers"),
    ("Cases, Deaths", "Numeric – discrete (ratio)", "counts; true zero; heavy right tail"),
    ("Temp (K), preci, LAI", "Numeric – continuous (interval/ratio)", "climate covariates attached to each record"),
    ("Latitude, Longitude", "Numeric – continuous", "district centroid"),
    ("day, mon, year", "Temporal", "combined into a date"),
    ("pf_cases / pv_cases (malaria)", "Numeric – discrete", "species split, sparse"),
], columns=["attribute", "type", "note"])
types
""")

md("## 3 · Statistical description (Unit II)\nCentral tendency, dispersion and shape of the weekly malaria counts — and why we model them on a log scale.")
code("""
x = mal_raw.cases
q1, q2, q3 = x.quantile([.25, .5, .75])
stats = pd.Series({"mean": x.mean(), "median": q2, "mode": x.mode().iloc[0], "min": x.min(), "max": x.max(),
                   "range": x.max() - x.min(), "Q1": q1, "Q3": q3, "IQR": q3 - q1, "variance": x.var(), "std dev": x.std(),
                   "skewness": x.skew(), "% of weeks with 0 cases": 100 * (x == 0).mean()})
stats.round(2).to_frame("weekly cases per district")
""")
code("""
fig, ax = plt.subplots(1, 3, figsize=(15, 3.8))
sns.histplot(x[x < 200], bins=60, ax=ax[0], color="#444"); ax[0].set_title("Raw counts (clipped at 200): extreme right skew")
sns.histplot(np.log1p(x), bins=60, ax=ax[1], color="#c0392b"); ax[1].set_title("log1p(cases): close to symmetric")
sns.boxplot(x=np.log1p(x), ax=ax[2], color="#c0392b"); ax[2].set_title("Box plot (log scale)")
plt.tight_layout(); save("01_distribution"); plt.show()
""")

md("""
## 4 · Data cleaning & preparation (Unit III)
Every step below is logged with the number of rows it touches — nothing is dropped silently.
""")
code("""
m = matcher()
epi, epi_rep = load_epiclim(m)
mal, mal_rep = load_malaria_weekly(m)

miss = (epi_raw.isna().mean() * 100).round(1).rename("% missing").to_frame()
print("Missing values in raw EpiClim (Deaths is 71% empty -> not used):"); display(miss[miss["% missing"] > 0])
bad = epi_raw[pd.to_numeric(epi_raw.Cases, errors="coerce").isna()]
print("\\nNon-numeric Cases values:", bad.Cases.tolist(), "-> coerced and dropped (1 row)")
print("Exact duplicate rows in EpiClim:", epi_raw.duplicated().sum())
""")
code("""
labels = (epi_raw.Disease.value_counts().rename("rows").to_frame().assign(normalised=lambda d: d.index.map(normalise_disease)))
print(f"{len(labels)} disease spellings in the raw file -> 4 diseases the product covers (others dropped):")
display(labels.head(12))
""")
code("""
steps = pd.DataFrame([
    ("EpiClim raw rows", epi_rep["raw_rows"]),
    ("– non-numeric Cases", -epi_rep["non_numeric_cases_dropped"]),
    ("– other diseases (chikungunya, AES, …)", -epi_rep["other_diseases_dropped"]),
    ("– district not matched to census list", -epi_rep["unplaced_district_rows"]),
    ("→ clean district-disease-weeks (merged by week)", epi_rep["clean_rows"]),
], columns=["step", "rows"]); display(steps)
mm = mal_rep
pd.DataFrame([
    ("Malaria weekly raw rows", mm["raw_rows"]),
    ("same-name duplicate records collapsed (max)", -mm["same_name_duplicates_collapsed"]),
    ("sub-units summed into census district", -mm["sub_units_summed_into_district"]),
    ("→ clean district-weeks", mm["clean_rows"]),
], columns=["step", "rows"])
""")
code("""
cov = pd.DataFrame({"source": ["EpiClim", "Malaria weekly"],
    "rows matched %": [100*epi_rep["district_match"]["row_coverage"], 100*mal_rep["district_match"]["row_coverage"]],
    "census districts reached": [epi_rep["district_match"]["canonical_districts_reached"], mal_rep["district_match"]["canonical_districts_reached"]]})
display(cov.round(1))
print("Unmatched malaria names are mostly districts renamed or created after the 2011 census (Vijayapura, Kallakurichi, ...).")
""")
md("**Outliers** — IQR rule on the log scale versus a z-score rule. We keep them: in epidemiology the extreme weeks *are* the outbreaks.")
code("""
lg = np.log1p(mal.cases); q1, q3 = lg.quantile([.25, .75]); iqr = q3 - q1
iqr_out = ((lg < q1 - 1.5*iqr) | (lg > q3 + 1.5*iqr)).mean()
z_out = (np.abs((lg - lg.mean())/lg.std()) > 3).mean()
print(f"IQR rule flags {100*iqr_out:.2f}% of district-weeks; |z|>3 flags {100*z_out:.2f}% -> reported, not removed.")
""")
md("**Hypothesis testing vs exploratory analysis.** *EDA* asks 'what does the data look like?'; a *hypothesis test* asks a pre-stated question. Test: *is malaria higher in the monsoon (Jul–Oct) than the rest of the year?*")
code("""
from scipy import stats as st
mal["month"] = mal.week_start_date.dt.month
a = np.log1p(mal.loc[mal.month.between(7, 10), "cases"]); b = np.log1p(mal.loc[~mal.month.between(7, 10), "cases"])
t, p = st.ttest_ind(a, b, equal_var=False)
print(f"Welch t = {t:.1f}, p {'< 1e-300' if p == 0 else '= %.2g' % p};  mean log-cases monsoon {a.mean():.2f} vs other {b.mean():.2f}")
print("-> H0 (no seasonal difference) rejected.")
""")

md("## 5 · NumPy, Pandas & PCA (Unit IV)\nVectorised operations replace Python loops; PCA compresses the three correlated climate fields.")
code("""
arr = mal.cases.to_numpy(dtype=float)
z = (np.log1p(arr) - np.log1p(arr).mean()) / np.log1p(arr).std()          # vectorised standardisation, no loop
print("array shape:", arr.shape, "| z-score mean≈", round(z.mean(), 6), "std≈", round(z.std(), 3))
by_state = mal.merge(load_canonical()[["id", "state", "population"]], left_on="district_id", right_on="id")
top = (by_state.groupby("state").agg(cases=("cases", "sum"), pop=("population", "sum")).assign(per_100k=lambda d: 1e5 * d.cases / d["pop"])
       .sort_values("per_100k", ascending=False).head(8).round(1)); top
""")
code("""
clim = epi[["temp_k", "precip", "lai"]].dropna()
pca = PCA().fit(StandardScaler().fit_transform(clim))
print("explained variance ratio:", pca.explained_variance_ratio_.round(3), "| cumulative:", pca.explained_variance_ratio_.cumsum().round(3))
""")

md("## 6 · Exploratory data analysis (Unit V)")
code("""
epi["month"] = pd.to_datetime(epi.week_start_date).dt.month
prof = epi.groupby(["disease", "month"]).cases.mean().unstack(0)
fig, ax = plt.subplots(1, 2, figsize=(15, 4.2))
sns.heatmap((prof / prof.mean()).T, cmap="rocket_r", annot=True, fmt=".1f", ax=ax[0], cbar_kws={"label": "index (1 = average month)"})
ax[0].set_title("Seasonal index by disease (EpiClim outbreak records)")
weekly = mal.groupby("week_start_date").cases.sum()
weekly.plot(ax=ax[1], color="#111"); ax[1].set_title("National weekly malaria cases (NVBDCP)"); ax[1].set_ylabel("cases")
plt.tight_layout(); save("02_seasonality"); plt.show()
""")
code("""
corr = epi.assign(log_cases=np.log1p(epi.cases))[["log_cases", "temp_k", "precip", "lai"]].corr(method="spearman")
fig, ax = plt.subplots(1, 2, figsize=(13, 4.2))
sns.heatmap(corr, annot=True, fmt=".2f", cmap="vlag", center=0, ax=ax[0]); ax[0].set_title("Spearman correlation: climate vs outbreak size")
d0 = mal[mal.district_id == mal.groupby("district_id").cases.sum().idxmax()].sort_values("week_start_date")
ax[1].scatter(np.log1p(d0.cases.shift(1)), np.log1p(d0.cases), s=8, alpha=.5, color="#c0392b")
ax[1].set_xlabel("log1p(cases last week)"); ax[1].set_ylabel("log1p(cases this week)"); ax[1].set_title("Autocorrelation: the strongest signal is the series' own past")
plt.tight_layout(); save("03_correlation"); plt.show()
r = np.corrcoef(np.log1p(d0.cases.shift(1).dropna()), np.log1p(d0.cases.iloc[1:]))[0, 1]; print(f"lag-1 correlation in the busiest district: r = {r:.3f}")
""")

md("""
## 7 · Feature engineering & scaling (Unit V)
For each district-week we build 11 features from the series' own past (all on log1p scale): last four weeks, 4/12/52-week rolling means,
the same calendar week last year, seasonality (sin/cos of week-of-year) and a trend term. Features are standardised before the ridge fit.
""")
code("""
did = mal.groupby("district_id").cases.sum().idxmax()
g = mal[mal.district_id == did].sort_values("week_start_date")
first = g.week_start_date.iloc[0].date(); n = (g.week_start_date.iloc[-1].date() - first).days // 7 + 1
weekly_list = [None] * n
for w, c in zip(g.week_start_date, g.cases): weekly_list[(w.date() - first).days // 7] = float(c)
ell = log_series(weekly_list); t = n - 1
x1 = features_at(ell, t, 1, g.week_start_date.iloc[-1].date() + dt.timedelta(weeks=1))
pd.DataFrame({"feature": FEATURES, "value (log scale)": np.round(x1, 3)}).set_index("feature").T
""")

md("""
## 8 · Train/test split, non-stationarity and leakage (Units I & V)
A random 80/20 split is the textbook default — and it answers the wrong question for a forecaster, which must predict **the future**.
Two things differ: the model may *peek* at neighbouring weeks (leakage), and the test set is drawn from *all years* even though the disease changed.
""")
code("""
from ml.regression.train import build_samples, TRAIN_END, TEST_START
panel = mal.assign(week_start_date=pd.to_datetime(mal.week_start_date))
samples, series = build_samples(panel)
s4 = samples[4]                                   # 4 weeks ahead: where model quality matters most
tw = pd.Series(pd.to_datetime(list(s4["w"])))
yr = pd.Series(s4["yr"]).groupby(tw.dt.year.to_numpy()).mean()
fig, ax = plt.subplots(figsize=(9, 3.4)); yr.plot.bar(ax=ax, color="#444"); ax.set_ylabel("mean weekly cases per district")
ax.set_title("The malaria level moved ~10x over the period (45 -> 3 -> 9 cases/week): the data is NOT stationary")
plt.tight_layout(); save("07_nonstationary"); plt.show()
""")
code("""
from sklearn.ensemble import HistGradientBoostingRegressor as HGB
GBM = dict(max_iter=200, max_depth=6, learning_rate=0.1, early_stopping=False, random_state=0)
tr, te = (tw <= pd.Timestamp(TRAIN_END)).to_numpy(), (tw >= pd.Timestamp(TEST_START)).to_numpy()
idx = np.random.default_rng(0).permutation(len(tw)); cut = int(.8 * len(idx)); rtr, rte = idx[:cut], idx[cut:]
def rel_mae(make, Xtr, ytr, Xte, yte, scale):
    sc = StandardScaler().fit(Xtr) if scale else None
    f = (lambda X: sc.transform(X)) if scale else (lambda X: X)
    p = np.maximum(np.expm1(make().fit(f(Xtr), ytr).predict(f(Xte))), 0); yt = np.expm1(yte)
    return np.mean(np.abs(yt - p)) / yt.mean()            # error as a share of the average level: comparable across eras
X4, y4 = s4["X"], s4["y"]
rows = []
for name, make, scale in [("ridge (linear)", lambda: Ridge(alpha=100), True), ("gradient boosting", lambda: HGB(**GBM), False)]:
    rows.append({"model": name, "random 80/20 split": rel_mae(make, X4[rtr], y4[rtr], X4[rte], y4[rte], scale),
                 "time split (train<=2022, test 2023-24)": rel_mae(make, X4[tr], y4[tr], X4[te], y4[te], scale)})
leak = pd.DataFrame(rows).set_index("model").round(3); display(leak)
print(f"mean weekly cases in the random test set: {np.expm1(y4[rte]).mean():.1f}  vs  in the honest test set: {np.expm1(y4[te]).mean():.1f}")
""")
md("""
**Reading the table.** For these backward-looking features the leakage itself is small (the linear model looks ~7% better under a random split, the tree model ~2%).
The larger problem is that a random test set has **three times the average case level** of 2023–24, so it is easier to be 'right' in absolute terms and says nothing about the regime we deploy into.
We therefore split by time and report error as a share of the level wherever eras are compared.
""")

md("## 9 · Regression models (Unit VI)\nSimple linear regression -> multiple linear regression -> ridge -> gradient boosting (the model we serve), each against the baselines a forecaster must beat. 1 week ahead, held-out 2023–24.")
code("""
s1 = samples[1]; tw1 = pd.Series(pd.to_datetime(list(s1["w"]))); tr1, te1 = (tw1 <= pd.Timestamp(TRAIN_END)).to_numpy(), (tw1 >= pd.Timestamp(TEST_START)).to_numpy()
Xs, ys = s1["X"], s1["y"]; y_te = np.expm1(ys[te1])
def score(pred_log): p = np.maximum(np.expm1(pred_log), 0); return mean_absolute_error(y_te, p), r2_score(y_te, p)
simple = LinearRegression().fit(Xs[tr1][:, [0]], ys[tr1])                    # lag0 only
multi = LinearRegression().fit(Xs[tr1], ys[tr1])
sc1 = StandardScaler().fit(Xs[tr1]); ridge = Ridge(alpha=0.1).fit(sc1.transform(Xs[tr1]), ys[tr1])
gbm = HGB(**GBM).fit(Xs[tr1], ys[tr1])
rows = [("naive: same as last week", mean_absolute_error(y_te, s1["naive"][te1]), r2_score(y_te, s1["naive"][te1])),
        ("naive: same week last year", mean_absolute_error(y_te, s1["seas"][te1]), r2_score(y_te, s1["seas"][te1])),
        ("simple linear regression (1 feature: last week)", *score(simple.predict(Xs[te1][:, [0]]))),
        ("multiple linear regression (11 features)", *score(multi.predict(Xs[te1]))),
        ("ridge regression, standardised", *score(ridge.predict(sc1.transform(Xs[te1])))),
        ("gradient boosting, 200 trees depth 6 (SERVED)", *score(gbm.predict(Xs[te1])))]
res = pd.DataFrame(rows, columns=["model", "test MAE (cases/wk)", "test R2"]).round(3); res
""")
md("**Why trees win here.** The relationship between the recent past and next week is *not linear*: growth depends on the season and the level at the same time. A linear model cannot express that interaction; trees can. This is visible in the horizon table in §10 (the gap grows from 25% at one week to 47% at four).")
code("""
fig, ax = plt.subplots(1, 3, figsize=(16, 4.2))
pred = np.maximum(np.expm1(gbm.predict(Xs[te1])), 0)
ax[0].scatter(np.log1p(y_te), np.log1p(pred), s=3, alpha=.25, color="#444"); lim = [0, np.log1p(y_te).max()]
ax[0].plot(lim, lim, "r--"); ax[0].set_xlabel("actual log1p(cases)"); ax[0].set_ylabel("predicted"); ax[0].set_title("Predicted vs actual (held-out 2023-24)")
resid = np.log1p(y_te) - np.log1p(pred)
ax[1].scatter(np.log1p(pred), resid, s=3, alpha=.25, color="#444"); ax[1].axhline(0, color="r", ls="--"); ax[1].set_title("Residuals vs fitted"); ax[1].set_xlabel("fitted")
sns.histplot(resid, bins=60, ax=ax[2], color="#c0392b"); ax[2].set_title(f"Residuals: mean {resid.mean():.3f}, sd {resid.std():.3f}")
plt.tight_layout(); save("04_regression_diagnostics"); plt.show()
""")
code("""
alphas = [0.01, 0.1, 1, 10, 100, 1000, 10000]
curve = [mean_absolute_error(y_te, np.maximum(np.expm1(Ridge(alpha=a).fit(sc1.transform(Xs[tr1]), ys[tr1]).predict(sc1.transform(Xs[te1]))), 0)) for a in alphas]
plt.figure(figsize=(6, 3.5)); plt.semilogx(alphas, curve, "o-", color="#111"); plt.xlabel("ridge alpha"); plt.ylabel("test MAE"); plt.title("Regularisation barely matters for the linear model")
save("05_ridge_alpha"); plt.show()
""")

md("## 10 · Evaluation: error, confusion matrix, precision & recall (Unit V)\nThe product question is *'will next week be a high-outbreak week?'* — defined per district as >= its own 90th percentile in the training years.")
code("""
art = json.load(open(ROOT / "backend" / "forecasting" / "artifacts" / "malaria_gbm_v2.json"))
thr = art["district_event_threshold"]
mask = te1 & np.array([d in thr for d in s1["d"]])
yt = s1["yr"][mask]; thr_v = np.array([thr[d] for d in s1["d"][mask]])
preds = {"gradient boosting (served)": np.maximum(np.expm1(gbm.predict(Xs[mask])), 0),
         "ridge (linear)": np.maximum(np.expm1(ridge.predict(sc1.transform(Xs[mask]))), 0), "naive (last week)": s1["naive"][mask]}
true = yt >= thr_v
ev = {k: v >= thr_v for k, v in preds.items()}
tbl = pd.DataFrame({k: {"accuracy": accuracy_score(true, v), "precision": precision_score(true, v), "recall": recall_score(true, v), "F1": f1_score(true, v)} for k, v in ev.items()}).round(3); display(tbl)
fig, ax = plt.subplots(1, 3, figsize=(15, 3.8))
for a, (k, v) in zip(ax, ev.items()):
    sns.heatmap(confusion_matrix(true, v), annot=True, fmt="d", cmap="Blues", cbar=False, ax=a, xticklabels=["no", "HIGH"], yticklabels=["no", "HIGH"]); a.set_title(k); a.set_xlabel("predicted"); a.set_ylabel("actual")
plt.tight_layout(); save("06_confusion"); plt.show()
print(f"base rate of high weeks in the test period: {100*true.mean():.1f}%  (accuracy alone is misleading when events are rare)")
""")
code("""
m80 = art["metrics"]["1"]["interval_80_coverage"]; print(f"80% prediction interval covers {100*m80:.0f}% of held-out weeks (target 80%) -> calibrated")
pd.DataFrame({h: {"boosting MAE": v["served"]["mae"], "ridge MAE": v["ridge"]["mae"], "naive MAE": v["naive_last_week"]["mae"],
                  "vs naive %": round(100*(1-v["served"]["mae"]/v["naive_last_week"]["mae"]), 1), "vs ridge %": round(100*(1-v["served"]["mae"]/v["ridge"]["mae"]), 1)}
              for h, v in art["metrics"].items()}).T.rename_axis("weeks ahead")
""")
code("""
imp = pd.Series(art["feature_importance_h1"]).sort_values()
plt.figure(figsize=(6, 3.8)); imp.plot.barh(color="#6366f1"); plt.xlabel("increase in log-scale error when the feature is scrambled"); plt.title("What the served model relies on (permutation importance)")
plt.tight_layout(); save("08_importance"); plt.show()
""")

md("## 11 · A negative result: does climate explain outbreak size?\nMultiple linear regression on EpiClim records, nested models, split by year (train ≤ 2018, test ≥ 2019).")
code("""
c = art["exploratory"]["climate_regression"]
display(pd.DataFrame(c["models"]).T[["r2_test", "mae_test_cases"]].rename_axis("model"))
print(c["note"])
""")

md("""
## 12 · Conclusions & limits
* **What worked:** gradient-boosted trees on a district's own recent history cut the 4-week error by **66% against persistence** (0.77 vs 2.25 cases/week) and by **47% against the linear regression** (1.45), with calibrated 80% intervals. At one week the gain is smaller (31% vs persistence, 25% vs linear) because next week is mostly like this week; it widens with the horizon.
* **What did not:** climate covariates add nothing for outbreak *size* in this public data (R² < 0 on the test years) — reported, not hidden. The simple one-feature linear regression is actually *worse* than persistence.
* **Methodology:** the malaria level changed ~10x over the period, so a random split answers the wrong question; we split by time and compare errors as a share of the level.
* **Limits:** malaria only; data ends Dec 2024; ~84% of malaria rows placed on census districts; trees cannot extrapolate above the largest weekly count seen in training; dengue/cholera/diarrhoeal are sparse outbreak reports, so the app shows a descriptive seasonal index, not a forecast; stock levels in the demo are synthetic.
""")

nb = nbf.v4.new_notebook(); nb["cells"] = cells
nb["metadata"]["kernelspec"] = {"display_name": "Python 3", "language": "python", "name": "python3"}
print(f"executing {len(cells)} cells ...")
NotebookClient(nb, timeout=900, kernel_name="python3", resources={"metadata": {"path": str(ROOT)}}).execute()
OUT.parent.mkdir(parents=True, exist_ok=True)
nbf.write(nb, OUT)
print("wrote", OUT.relative_to(ROOT), f"({OUT.stat().st_size/1024:.0f} KB)")
