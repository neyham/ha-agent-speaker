#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY_CACHE="$(mktemp -d)"
trap 'rm -rf "$PY_CACHE"' EXIT

cd "$ROOT"
export PYTHONPYCACHEPREFIX="$PY_CACHE"
python3 -m compileall -q gateway tests
python3 -m unittest discover -s tests -v

for script in compose/*.sh scripts/*.sh; do
  bash -n "$script"
done

if rg -n -- '--uri tcp://0\.0\.0\.0' compose/docker-compose.yml; then
  echo "ERROR: local STT/TTS service is exposed on all interfaces" >&2
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker CLI is required to validate the Compose template" >&2
  exit 1
fi
docker compose \
  --env-file compose/env.example \
  -f compose/docker-compose.yml \
  config >/dev/null

./scripts/security-check.sh
echo "check: all validations passed"
