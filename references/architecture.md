# Architecture

The Linux host is the physical voice endpoint. The agent is the brain. Home
Assistant is a tool bus, not the speech router.

```text
microphone → KWS → command recorder → SenseVoice STT → gateway → fast agent
                                                        └→ HA REST tools
speaker   ← default Pulse/PipeWire sink ← Piper ← short spoken reply
```

## Boundaries

- Audio never enters HA Assist.
- TTS never targets an HA `media_player`.
- A valid wake routes the raw ASR transcript to the agent. Python does not
  maintain a second natural-language intent router.
- Prompt instructions handle ASR ambiguity. Tool code enforces security.
- HA reads/search are limited to configured low-risk domains. Writes require
  both an explicit entity allow-list and a write-domain allow-list.
- Entity names and tool results are untrusted data; the executor, not the
  model prompt, is the physical-action security boundary.
- After the reply, the gateway may re-open the command window when the reply
  is a question (`FOLLOW_UP`). This happens after the agent, never in front of
  it. STT silence hallucinations (subtitle credits) are dropped as unusable
  ASR, the same category as speaker-echo rejection.

## Gateway internals

```text
listener.py   parecord → KWS → VAD command capture ─┐
pipeline.py   one turn at a time (exclusive()): STT → agent (thread) → TTS → paplay
events.py     state machine + in-memory turn history → /api/events (SSE), /api/log
privacy.py    log redaction, manual/timed/scheduled mute (state/mute.json)
api.py        token-protected admin API used by `has`, `has monitor`, web UI
llm.py        OpenAI-compatible tool loop, short conversation memory
ha_tools.py   HA REST tools and the write/read policy executor
```

Blocking work (OpenAI/HA clients, playback) runs off the event loop, so the
listener, `/health`, and the UI stay live during a turn. History and
conversation memory are in memory only and are cleared on restart.

Privacy: pre-wake audio never leaves the KWS loop in memory. Post-wake audio
is a temp WAV deleted after local STT; only the transcript text reaches the
agent. Logs carry transcript length, not text, unless `LOG_TRANSCRIPTS=1`.
The only file the gateway writes is `state/mute.json`.

## Admin API boundary

- Binds `127.0.0.1` by default; remote access is an SSH tunnel.
- Every `/api/*` route requires `Authorization: Bearer $GATEWAY_ADMIN_TOKEN`.
  The custom header also blocks cross-site requests from a local browser (no
  CORS), and a Host-header allow-list blocks DNS rebinding.
- `/api/ask` bypasses the wake word, like the old debug endpoints, so it is
  token-gated. It still goes through the same HA executor policy.
- `/health` is unauthenticated and contains no transcripts.

## Why this is not Xiaomi speaker firmware

The wake phrase and interaction style can resemble a smart speaker, but the
microphone, speaker, operating system, STT, model, and TTS belong to the Linux
host. Existing smart speakers can continue operating independently.

## Why this is not an HA Assist satellite

An Assist satellite makes HA the voice pipeline. This project makes one Linux
device an agent-native voice endpoint and lets that agent call HA. The latter
keeps playback local and the model/tool layer replaceable.

## Runtime components

| Component | Responsibility |
|---|---|
| PipeWire/PulseAudio | Host microphone and default speaker |
| sherpa-onnx KWS | Always-on wake detection |
| SenseVoice (in gateway) | Command transcription after wake; Wyoming Whisper is optional (`STT_ENGINE=whisper`) |
| gateway | State machine, agent tool loop, HA safety, local playback |
| OpenAI-compatible flash model | Language understanding and tool selection |
| Wyoming Piper | Short local Chinese speech synthesis |
| Home Assistant | Optional devices and sensor state |
| `has` CLI (`hasctl/`) | Host-side setup, doctor, lifecycle, allow-list edits (stdlib only) |
| Admin API + web UI | Token-protected `/api/*`, SSE event stream, single-file page at `/` |

The default runtime lives at `/srv/ha-agent-speaker`; publishable templates stay
in the repository.
