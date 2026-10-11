#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PY_CACHE="$(mktemp -d)"
trap 'rm -rf "$PY_CACHE"' EXIT

cd "$ROOT"
export PYTHONPYCACHEPREFIX="$PY_CACHE"
if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x .venv/bin/python ]]; then
  PY=.venv/bin/python
else
  PY=python3
fi
if ! "$PY" -c 'import httpx, openai, numpy, fastapi' 2>/dev/null; then
  echo "ERROR: $PY lacks test dependencies. One-time setup:" >&2
  echo "  python3 -m venv .venv && .venv/bin/pip install -r tests/requirements.txt" >&2
  exit 1
fi
"$PY" -m compileall -q gateway hasctl tests
"$PY" -m py_compile bin/has
"$PY" -m unittest discover -s tests -v

for script in compose/*.sh scripts/*.sh; do
  bash -n "$script"
done

if rg -n -- '--uri tcp://0\.0\.0\.0' compose/docker-compose.yml; then
  echo "ERROR: local STT/TTS service is exposed on all interfaces" >&2
  exit 1
fi

if command -v docker >/dev/null 2>&1; then
  # Validate against env.example rendered the way install-host.sh renders it;
  # raw placeholders are not absolute paths and newer Compose rejects them.
  RENDERED_ENV="$PY_CACHE/env.rendered"
  sed \
    -e 's|__LVA_UID__|1000|g' \
    -e 's|__LVA_GID__|1000|g' \
    -e 's|__AUDIO_GID__|29|g' \
    -e 's|__XDG_RUNTIME_DIR__|/run/user/1000|g' \
    -e 's|__LVA_DEST__|/srv/ha-agent-speaker|g' \
    compose/env.example >"$RENDERED_ENV"
  ENV_FILE="$RENDERED_ENV" docker compose \
    --env-file "$RENDERED_ENV" \
    -f compose/docker-compose.yml \
    config >/dev/null
elif [[ -n "${CI:-}" ]]; then
  echo "ERROR: Docker CLI is required to validate the Compose template" >&2
  exit 1
else
  echo "WARNING: docker not found; skipped Compose template validation (required in CI)" >&2
fi

./scripts/security-check.sh
echo "check: all validations passed"
