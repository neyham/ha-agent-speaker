# Architecture

The Linux host is the physical voice endpoint. The agent is the brain. Home
Assistant is a tool bus, not the speech router.

```text
microphone → KWS → command recorder → Whisper → gateway → fast agent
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
| Wyoming Whisper | Chinese command transcription after wake |
| gateway | State machine, agent tool loop, HA safety, local playback |
| OpenAI-compatible flash model | Language understanding and tool selection |
| Wyoming Piper | Short local Chinese speech synthesis |
| Home Assistant | Optional devices and sensor state |

The default runtime lives at `/srv/ha-agent-speaker`; publishable templates stay
in the repository.
