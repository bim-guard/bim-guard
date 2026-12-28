#!/usr/bin/env bash
# Shared local / CI quality gate for BIM-Guard (Phase 2 W3).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

UVX="${UVX:-/Users/sam/.local/bin/uvx}"
if ! command -v "$UVX" >/dev/null 2>&1; then
  UVX="uvx"
fi

echo "==> 1. Ruff syntax/undefined-name checks"
"$UVX" ruff check --select E9,F app/ tests/

echo "==> 2. Architectural import-linter contracts"
"$UVX" --from import-linter lint-imports

echo "==> 3. Entrypoint no-socket import check"
SUPABASE_URL="" SUPABASE_KEY="" .venv/bin/pytest tests/test_no_import_network.py -q --tb=short

echo "==> 4. Offline unit test suite"
SUPABASE_URL="" SUPABASE_KEY="" .venv/bin/pytest tests/ -m "not e2e and not slow" --ignore=tests/e2e -o addopts="" -q --tb=short
