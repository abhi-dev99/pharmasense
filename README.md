<div align="center">
  <h1>Pharmasense</h1>
  <p><b>Forecast district malaria cases, translate them into drug quantities, and let a pharmacist approve the order from WhatsApp.</b></p>
</div>

A data-science project for India's public-health supply chain. It cleans two public epidemiological datasets, trains a malaria forecaster
that is evaluated on weeks it never saw, converts forecast cases into drug units with ICMR treatment rules, sizes a purchase order against a
hospital's stock, and lets the pharmacist approve or reject it by replying on WhatsApp.

> **Status: a demo, stated honestly.** The forecaster is real and evaluated; the stock levels are synthetic; the epidemiological data ends in Dec 2024
> (a replay, not a live feed); only malaria is forecast. See [Limits](#limits).

## What it does

```mermaid
flowchart LR
  A[EpiClim + NVBDCP<br/>public data] --> B[clean + match<br/>640 census districts]
  B --> C[gradient-boosted forecaster<br/>1-4 weeks, 80% intervals]
  C --> D[ICMR rules<br/>cases → drug units]
  D --> E[order sized vs stock<br/>and budget]
  E --> F{{WhatsApp alert}}
  F -->|approve / reject / 👍| G[(Aurora PostgreSQL)]
```

| Piece | Where |
|---|---|
| Cleaning, district matching, coverage report | `ml/common/` |
| Forecaster training + held-out evaluation | `ml/regression/train.py` → `backend/forecasting/artifacts/` |
| **Course notebook** (EDA, cleaning, regression, evaluation, mapped to the syllabus) | `ml/notebooks/08_dsc_eda_and_regression.ipynb`, figures in `docs/figures/` |
| API (FastAPI) + web UI (Next.js, exported static) | `backend/`, `frontend/` |
| **WhatsApp: one switch** (`pharmasense` / `munim` / `mock` / `wassap`) | `backend/whatsapp/`, [`docs/whatsapp.md`](docs/whatsapp.md) |
| **wassap router**: one Meta webhook, flip Munim ⇄ Pharmasense, Google sign-in | `aws/wassap/`, [`docs/wassap.md`](docs/wassap.md) |
| AWS infrastructure (one CloudFormation stack) | `aws/`, [`aws/README.md`](aws/README.md) |

## The model, measured

Time-based split: trained on data to 2022-12, **evaluated on 2023–2024** (47,000+ held-out predictions per horizon, 597 districts).

| Weeks ahead | Gradient boosting (served) | Linear regression | "Same as last week" |
|---|---|---|---|
| 1 | **0.56** | 0.75 | 0.82 |
| 2 | **0.64** | 0.98 | 1.29 |
| 3 | **0.71** | 1.22 | 1.77 |
| 4 | **0.77** | 1.45 | 2.25 |

*Mean absolute error, cases per district-week.* The served model beats persistence by 31% at one week and **66% at four weeks**, and the linear
regression it replaced by 25–47%. Its 80% prediction intervals cover 78–80% of held-out weeks. "High-outbreak week" F1: 0.88 vs 0.82 for persistence.

Also reported, because they are true: climate covariates add **nothing** for outbreak size in this data (R² < 0 on test years); a random train/test
split would have answered the wrong question because the malaria level moved ~10× over the period. Details and plots: the notebook, or
`GET /api/v1/model/evaluation`, or **Intelligence → Model Evidence** in the app.

## Run it locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
docker compose up -d db                                   # PostgreSQL 16 on :5432   (or point DATABASE_URL at any Postgres)
export DATABASE_URL=postgresql://pharma:pharma@127.0.0.1:5432/pharmasense JWT_SECRET=dev-secret-dev-secret-dev-secret-1234 DEMO_PASSWORD=demo-pass-123
python -c "from backend.db.migrate import apply_schema; from backend.seed.loader import seed_all; apply_schema(); print(seed_all(demo_password='demo-pass-123'))"
uvicorn backend.main:app --port 8000 &                    # API
cd frontend && npm ci && npm run dev                      # UI on :3000, proxies /api to :8000
```

Sign in as `godda@pharmasense.in` / `demo-pass-123` (Sadar Hospital Godda: a real malaria surge).

```bash
docker compose exec db createdb -U pharma pharmasense_test          # tests rebuild the schema, so they need their own empty database
TEST_DATABASE_URL=postgresql://pharma:pharma@127.0.0.1:5432/pharmasense_test pytest
python data/build_seed.py          # regenerate backend/seed/data from ml/data
python -m ml.regression.train      # retrain + re-evaluate (≈35 s)
python -m ml.regression.make_notebook   # re-execute the notebook
```

## Deploy

One command sequence, one stack: [`aws/README.md`](aws/README.md). The whole system is a single Lambda (API + web app), Aurora Serverless v2 (scales to zero),
and Secrets Manager: a few dollars a month idle.

## WhatsApp

```text
WHATSAPP_PROVIDER = mock         log only (default)
                  = pharmasense  Pharmasense's own Meta WhatsApp Cloud API app
                  = munim        Munim's WhatsApp Lambda (adapter ready; needs the small hook described in docs/whatsapp.md)
                  = wassap       follow the wassap.munim.online router's flip switch (docs/wassap.md)
```

Real providers send only to an allow-list, verify every inbound signature (failing closed), and a reply can only act on an alert that was sent to that same number.

## Limits

* **Only malaria is forecast.** Dengue, cholera and diarrhoeal disease exist as sparse outbreak *reports*, so the app shows a descriptive seasonal index and says so.
* **Data ends 2024-12-23**, so "now" in the app is a replay as of that date. ~84% of malaria rows could be matched to 2011-census districts; renamed or new districts are excluded.
* **Stock levels, prices and consumption rates are synthetic/assumed** (and labelled as such in the UI). The hospital's share of district cases is an assumption by tier.
* Tree models cannot extrapolate above the largest weekly count seen in training.
* The shared demo password is a demo credential, not a user-management system.

## History

The first version (Go gateway, Kafka, Redis, gRPC, Twilio, Supabase, and models that were placeholders in the serving path) is preserved on the
[`legacy`](../../tree/legacy) branch. This branch replaces it with working, tested code.
