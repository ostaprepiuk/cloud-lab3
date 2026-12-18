#!/usr/bin/env bash
# Linux/macOS version of build-layer.ps1
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
LAYER="$REPO/build/layer/python"
rm -rf "$REPO/build/layer" && mkdir -p "$LAYER"
python3 -m pip install --no-cache-dir --no-compile --only-binary=:all: -r "$REPO/functions/requirements-layer.txt" --target "$LAYER"
curl -fsSL https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem -o "$LAYER/rds-ca-bundle.pem"
(cd "$REPO/build/layer" && rm -f ../layer.zip && zip -qr ../layer.zip python)
echo "Layer ready: $REPO/build/layer.zip"
