#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/python ] || [ ! -f .venv/bin/activate ]; then
  rm -rf .venv
  python3 -m venv .venv
fi

# Hash-checked dependencies and build backend (locks/, generated from uv.lock), then the
# project itself, built without network.
.venv/bin/python -m pip install --require-hashes -r locks/requirements-test-docs.txt
.venv/bin/python -m pip install --no-deps --no-build-isolation -e .
