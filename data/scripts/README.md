# Legacy ingestion scripts

These are the original Supabase-based loaders (`01`…`17`). They are kept as **documentation of where the data came from**
(EpiClim, NVBDCP, Census, ICMR rules) and are **not used by the deployed system**.

The current, self-contained pipeline is `data/build_seed.py` (reads the public datasets in `ml/data/`, writes `backend/seed/data/`),
loaded by `backend/seed/loader.py` through the same DB facade the API uses. The original system lives on the `legacy` branch.

Note: an earlier version of these scripts contained a database password in their usage text. It has been removed here, but it remains in
git history: if it was ever real, rotate it.
