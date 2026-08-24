#!/usr/bin/env bash
# Copy skill templates to the Linux host runtime dir. Run from the skill root.
set -euo pipefail
DEST="${1:-/srv/ha-agent-speaker}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
INSTALL_USER="${SUDO_USER:-$USER}"
INSTALL_UID="$(id -u "$INSTALL_USER")"
INSTALL_GID="$(id -g "$INSTALL_USER")"
XDG_DIR="/run/user/$INSTALL_UID"
AUDIO_GROUP_ID="$(getent group audio 2>/dev/null | cut -d: -f3 || true)"
AUDIO_GROUP_ID="${AUDIO_GROUP_ID:-29}"

sudo install -d -o "$INSTALL_USER" -g "$INSTALL_GID" "$DEST"
cp -a "$ROOT/compose/docker-compose.yml" "$ROOT/compose/Dockerfile.gateway" "$DEST/"
cp "$ROOT/compose/dockerignore" "$DEST/.dockerignore"
cp -a "$ROOT/compose/fetch-kws.sh" "$ROOT/compose/enable-aec.sh" \
  "$ROOT/compose/kws-keywords.txt" "$DEST/"
cp -a "$ROOT/gateway" "$ROOT/prompts" "$DEST/"
if [[ ! -f "$DEST/.env" ]]; then
  cp "$ROOT/compose/env.example" "$DEST/.env"
  sed -i \
    -e "s|__LVA_UID__|$INSTALL_UID|g" \
    -e "s|__LVA_GID__|$INSTALL_GID|g" \
    -e "s|__AUDIO_GID__|$AUDIO_GROUP_ID|g" \
    -e "s|__XDG_RUNTIME_DIR__|$XDG_DIR|g" \
    -e "s|__LVA_DEST__|$DEST|g" \
    "$DEST/.env"
  chmod 600 "$DEST/.env"
  echo "Wrote $DEST/.env from example — fill AGENT_API_KEY (and HA_TOKEN for P1)."
fi
chmod 600 "$DEST/.env"
if [[ -f "$ROOT/compose/ha-agent-speaker.service" ]]; then
  UNIT_TMP="$(mktemp)"
  sed \
    -e "s|__LVA_USER__|$INSTALL_USER|g" \
    -e "s|__XDG_RUNTIME_DIR__|$XDG_DIR|g" \
    -e "s|__LVA_DEST__|$DEST|g" \
    "$ROOT/compose/ha-agent-speaker.service" >"$UNIT_TMP"
  sudo install -m 644 "$UNIT_TMP" /etc/systemd/system/ha-agent-speaker.service
  rm -f "$UNIT_TMP"
  sudo systemctl daemon-reload
  sudo systemctl enable ha-agent-speaker.service
fi
if command -v loginctl >/dev/null 2>&1; then
  sudo loginctl enable-linger "$INSTALL_USER"
fi
"$DEST/fetch-kws.sh" "$DEST/kws"
echo "Runtime is $DEST"
echo "Linger + systemd enabled so listen survives reboot (PipeWire user session + compose)."
echo "Edit $DEST/.env before starting. Writes remain disabled until HA_ALLOWED_ENTITIES is set."
echo "cd $DEST && docker compose up -d --build"
