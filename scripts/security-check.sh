#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
failed=0

check_names() {
  local matches
  matches="$(find "$ROOT" -type f \
    \( -name '.env' -o -name '*.pem' -o -name '*.key' -o -name '*.p12' \
       -o -name '*.wav' -o -name '*.pcm' -o -name '*.raw' -o -name '*.pyc' \) \
    -not -path '*/.git/*' -print)"
  if [[ -n "$matches" ]]; then
    echo "ERROR: private/generated files present:"
    echo "$matches"
    failed=1
  fi
}

check_pattern() {
  local label="$1"
  local pattern="$2"
  local files
  files="$(rg -l --hidden \
    -g '!**/.git/**' -g '!**/__pycache__/**' \
    -g '!scripts/security-check.sh' \
    "$pattern" "$ROOT" || true)"
  if [[ -n "$files" ]]; then
    echo "ERROR: $label pattern found in:"
    echo "$files"
    failed=1
  fi
}

check_names
check_pattern "private key" 'BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY'
check_pattern "provider credential" '(sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{20,}|AIza[A-Za-z0-9_-]{20,})'
check_pattern "private host fingerprint" '(/Users/[^/[:space:]]+|[A-Za-z0-9_-]+-Surface-Pro|192\.168\.[0-9]+\.[0-9]+|100\.[0-9]+\.[0-9]+\.[0-9]+)'
check_pattern "vendor device serial" '(xiaomi|yeelink|cuco|scdvb|miaomiao)[._-]?(cn[._-]?)?[0-9]{7,}'

if (( failed )); then
  exit 1
fi
echo "security-check: clean"
