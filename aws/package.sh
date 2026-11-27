#!/usr/bin/env bash
# Build the single deployment package: the exported web UI + the API + its dependencies  ->  aws/build/pharmasense-api.zip
# Needs: node 20+, python 3.10+ with pip (cross-installs Linux wheels, so it works from macOS/Windows/Linux alike).
set -euo pipefail
cd "$(dirname "$0")/.."
OUT=aws/build; PKG=$OUT/pkg
rm -rf "$OUT"; mkdir -p "$PKG"

echo "==> frontend (static export)"
( cd frontend && npm ci --no-audit --no-fund && npm run build )
rm -rf backend/frontend_dist && cp -r frontend/out backend/frontend_dist

echo "==> dependencies (Linux x86_64 wheels for the Lambda python3.13 runtime)"
python3 -m pip install --quiet --target "$PKG" --platform manylinux2014_x86_64 --implementation cp \
  --python-version 3.13 --only-binary=:all: --upgrade -r backend/requirements.txt

echo "==> application"
python3 - <<'PY'
import shutil
shutil.copytree("backend", "aws/build/pkg/backend", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
PY
find "$PKG" -name '__pycache__' -type d -prune -exec rm -rf {} +
find "$PKG" -name '*.dist-info' -type d -prune -exec rm -rf {} + 2>/dev/null || true

echo "==> zip"
( cd "$PKG" && python3 - <<'PY'
import os, zipfile
with zipfile.ZipFile("../pharmasense-api.zip", "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for root, _, files in os.walk("."):
        for f in files:
            p = os.path.join(root, f); z.write(p, os.path.relpath(p, "."))
PY
)
ls -lh "$OUT/pharmasense-api.zip"
python3 -c "
import zipfile; z=zipfile.ZipFile('$OUT/pharmasense-api.zip'); n=sum(i.file_size for i in z.infolist())
print(f'unzipped: {n/1e6:.1f} MB (Lambda limit 250 MB), files: {len(z.infolist())}')"
