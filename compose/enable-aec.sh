#!/usr/bin/env bash
# Same AEC path as OHF linux-voice-assistant: PipeWire webrtc echo-cancel.
set -euo pipefail
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
if pw-cli ls Module 2>/dev/null | grep -q echo-cancel; then
  echo "AEC module already loaded"
else
  pw-cli load-module libpipewire-module-echo-cancel '{ aec.method=webrtc source.props={ node.name=aec_mic node.description="Echo Cancelled Mic" } sink.props={ node.name=aec_sink } }'
fi
sleep 1
AEC_SOURCE="$(pactl list short sources 2>/dev/null | awk '$2 ~ /aec_mic/ {print $2; exit}')"
AEC_SINK="$(pactl list short sinks 2>/dev/null | awk '$2 ~ /aec_sink/ {print $2; exit}')"
if [[ -z "$AEC_SOURCE" || -z "$AEC_SINK" ]]; then
  echo "AEC source/sink not found after module load" >&2
  exit 1
fi
pactl set-default-sink "$AEC_SINK"
echo "AEC source: $AEC_SOURCE"
echo "Default sink now routes playback through: $AEC_SINK"
echo "Set PULSE_SOURCE=$AEC_SOURCE in .env. Recheck both after every reboot."
