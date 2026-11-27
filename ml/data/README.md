# ml/data � Pharmasense Training Datasets

These public datasets feed the data pipeline (`ml/common`, `data/build_seed.py`) and the served malaria forecaster (`ml/regression/train.py`).
The older Colab notebooks in `ml/notebooks/01-07` are offline experiments; only `08_dsc_eda_and_regression.ipynb` matches the deployed system.

| File | Description | Rows | Source |
|---|---|---|---|
| malaria_2010_2024.csv | District-level annual malaria cases | 10,071 | NVBDCP Annual Reports + WHO API-derived 2017/18 |
| epiclim_clean.csv | Multi-disease weekly outbreaks with climate features | 8,985 | EpiClim IDSP (climate-imputed) |
| disease_drug_map.csv | Disease-to-drug treatment mapping | 23 | India National Treatment Guidelines (NVBDCP, DGHS, RNTCP, NPCDCS) |
| district_index.json | Spatial graph (641 nodes, 3482 edges) | � | Census 2011 GeoJSON adjacency |

Last updated: 2026-06-04
