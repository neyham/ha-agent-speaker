#!/usr/bin/env bash
# Download the Chinese zipformer KWS model (once) into the runtime dir.
set -euo pipefail
DEST="${1:-/srv/ha-agent-speaker/kws}"
ROOT="$(cd "$(dirname "$0")" && pwd)"
NAME="sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/${NAME}.tar.bz2"
mkdir -p "$DEST"
if [[ ! -f "$DEST/$NAME/tokens.txt" ]]; then
  ARCHIVE="$(mktemp "/tmp/ha-agent-speaker-kws.XXXXXX.tar.bz2")"
  trap 'rm -f "$ARCHIVE"' EXIT
  echo "Downloading $NAME ..."
  curl -fL "$URL" -o "$ARCHIVE"
  tar -xjf "$ARCHIVE" -C "$DEST"
  rm -f "$ARCHIVE"
  trap - EXIT
fi
cp "$ROOT/kws-keywords.txt" "$DEST/keywords.txt"
ln -sfn "$NAME" "$DEST/model"
echo "KWS ready at $DEST/model"
ls -l "$DEST/model" | head
