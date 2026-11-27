#!/usr/bin/env bash
# Package the wassap router (one stdlib-only file; boto3 comes with the Lambda runtime) -> aws/build/wassap-router.zip
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p aws/build
python3 - <<'PY'
import zipfile
with zipfile.ZipFile("aws/build/wassap-router.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.write("aws/wassap/router.py", "router.py")
PY
ls -lh aws/build/wassap-router.zip
