#!/usr/bin/env bash
# Download the SenseVoice int8 STT model (once) into the runtime dir.
set -euo pipefail
DEST="${1:-/srv/ha-agent-speaker/stt}"
NAME="sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09"
URL="https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/${NAME}.tar.bz2"
mkdir -p "$DEST"
if [[ ! -f "$DEST/$NAME/model.int8.onnx" ]]; then
  ARCHIVE="$(mktemp "/tmp/ha-agent-speaker-stt.XXXXXX.tar.bz2")"
  trap 'rm -f "$ARCHIVE"' EXIT
  echo "Downloading $NAME (~160 MB) ..."
  curl -fL "$URL" -o "$ARCHIVE"
  tar -xjf "$ARCHIVE" -C "$DEST"
  rm -f "$ARCHIVE"
  trap - EXIT
fi
ln -sfn "$NAME" "$DEST/model"
echo "STT ready at $DEST/model"
