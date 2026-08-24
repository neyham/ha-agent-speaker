# Acoustic echo cancellation

First establish that the microphone can capture unclipped speech. On an
integrated laptop/Surface, evaluate AEC before accepting P0; on external-headset
or acoustically isolated hosts, enable it only when the Linux speaker or local
media is repeatedly detected by the same machine's microphone.

The included helper loads PipeWire's WebRTC echo-cancel module:

```bash
cd /srv/ha-agent-speaker
./enable-aec.sh
pactl list short sources
pactl list short sinks
```

The helper changes the current user's default sink to the generated
`aec_sink`, so gateway TTS and local media provide the reference signal while
still playing through the machine's default sink. Set the resulting
echo-cancelled source in `.env`, commonly:

```dotenv
PULSE_SOURCE=aec_mic
```

Then recreate only the gateway:

```bash
docker compose up -d --build gateway
```

Acceptance test: play local media for two minutes, speak several real wake
turns, and check for false wakes and speaker text in STT logs. Do not claim AEC
success from a synthetic Piper→Whisper roundtrip.

The helper loads a session module; persistence differs across PipeWire
distributions. After every reboot, verify that both `aec_mic` and `aec_sink`
exist and that `aec_sink` is still the default. Do not claim reboot-safe AEC
until that host-specific check passes.

Upstream background:
<https://github.com/OHF-Voice/linux-voice-assistant/blob/main/docs/enabling_aec.md>
