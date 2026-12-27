<div align="center">

# HA Agent Speaker

**Turn any Linux box into an LLM-powered smart speaker — with Home Assistant as a guarded tool, not a gatekeeper.**

[![check](https://github.com/neyham/ha-agent-speaker/actions/workflows/check.yml/badge.svg)](https://github.com/neyham/ha-agent-speaker/actions/workflows/check.yml)
[![release](https://img.shields.io/github/v/release/neyham/ha-agent-speaker?sort=semver)](https://github.com/neyham/ha-agent-speaker/releases)
[![license](https://img.shields.io/badge/license-MITNC--1.0-blue)](LICENSE)
![python](https://img.shields.io/badge/python-3.12-3776AB)
![platform](https://img.shields.io/badge/platform-linux%20amd64%20%7C%20arm64-555)

English · [简体中文](README.zh-CN.md)

<img src="docs/images/web-console.png" alt="Web console: live microphone meter, component health, and recent turns with tool calls and per-stage timings" width="840">

</div>

---

An old laptop, a Surface, or a mini PC already has a microphone and a speaker.
HA Agent Speaker gives it an offline wake word, local speech recognition and
synthesis, and any OpenAI-compatible model as the brain. Home Assistant is an
optional set of tools the model can call, behind an allow-list that the
gateway enforces itself instead of trusting the prompt.

## Highlights

- **The device is the speaker.** Audio is captured and played on the Linux host's own PipeWire/PulseAudio. It does not go through HA Assist, ESPHome satellites, or network speakers.
- **Local voice stack.** [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) wake word and [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) STT run inside the gateway, and [Piper](https://github.com/rhasspy/wyoming-piper) TTS runs alongside it. Only the transcript text goes to the model. Whisper is an optional STT engine.
- **Any OpenAI-compatible model.** Built for flash-tier models with thinking disabled. A turn takes about 2–4 s end to end on a laptop CPU.
- **Safe by default.** HA writes are off until you allow-list entities. Each write must pass both an entity allow-list and a domain allow-list. Locks, alarms, cameras, scripts, and automations are blocked in code.
- **Natural conversation.** Short multi-turn memory handles follow-ups like "a bit warmer". When the reply is a question, the device keeps listening without a second wake word.
- **Privacy controls.** Transcripts stay out of logs by default. Privacy mute closes the microphone itself, survives restarts, and can run on a timer or a nightly schedule.
- **Three ways to operate it.** A `has` CLI, a live terminal dashboard (`has monitor`), and a token-protected web console.

## How it works

```mermaid
flowchart LR
    mic(["🎙 Microphone"]) --> kws["Wake word<br/>sherpa-onnx"]
    kws -->|after wake| stt["SenseVoice<br/>(local)"]
    stt -->|text| agent["LLM agent<br/>OpenAI-compatible"]
    agent <-->|"tools · allow-listed"| ha[("Home Assistant<br/>REST, optional")]
    agent -->|short reply| tts["Piper<br/>(local)"]
    tts --> spk(["🔊 Speaker"])
```

Two containers run with host networking bound to `127.0.0.1`: `piper` and `gateway` (plus `whisper` if you choose that engine).
The gateway owns the microphone loop, the turn state machine, the HA tool executor, and the admin API.
See [references/architecture.md](references/architecture.md).

## Requirements

| | |
|---|---|
| OS | Linux (amd64 / arm64) with a PipeWire or PulseAudio user session |
| Runtime | Docker Engine + Compose v2; the install user is in the `docker` group |
| Memory | 4 GB: the default stack uses about 0.6 GB (gateway with wake word and SenseVoice, plus Piper). Whisper `small` needs 8 GB |
| Model | Any OpenAI-compatible Chat Completions endpoint with tool calling |
| Optional | A running Home Assistant and a long-lived token for a non-admin user |

> The default voice stack is Chinese: wake phrase **小爱同学**, SenseVoice `zh`, and the Piper `zh_CN-huayan-medium` voice.
> SenseVoice also recognizes English, Japanese, Korean, and Cantonese (`STT_LANGUAGE`), and Piper has voices for many languages. The bundled wake-word model is Chinese-only.

## Quick start

```bash
git clone https://github.com/neyham/ha-agent-speaker.git && cd ha-agent-speaker
./compose/install-host.sh      # runtime in /srv/ha-agent-speaker, installs the `has` command
has setup                      # wizard: microphone → model → Home Assistant → allowed devices
has up                         # build and start
has doctor                     # checks every layer and prints a fix for each failure
```

Say **"小爱同学"**, wait for the chime, then give a command.

<details>
<summary>No passwordless sudo? Upgrading?</summary>

- Ask an admin to create a writable `/srv/ha-agent-speaker`, then run `./compose/install-host.sh --no-sudo`.
  `has` goes to `~/.local/bin`, and the installer prints the start-on-boot steps (systemd + linger) for you to run later.
- To upgrade, run `git pull && ./compose/install-host.sh && has up`. Your `.env` and mute state are kept.

</details>

## Usage

| Command | What it does |
|---|---|
| `has status` | One-screen status: containers, listener, mic level, last turn |
| `has monitor` | Live terminal dashboard. Keys: `w` wake, `a` ask, `m` mute |
| `has ui` | Prints the web-console link (with token) and the SSH tunnel command |
| `has ask "书房几度"` | Ask in text and hear the reply on the speaker; with no argument, opens a chat |
| `has say "…"` | Speak text without the model |
| `has wake` | Push-to-talk: chime, then listen for one command |
| `has mute [2h]` / `has unmute` | Privacy mute; optional timer; survives restarts |
| `has history` | Recent turns with tool calls and per-stage timings |
| `has selftest` | Silent end-to-end check; HA writes are refused |
| `has config set KEY=VALUE --apply` | Edit `.env` and recreate the gateway; secrets are redacted on display |
| `has entities` · `has allow` · `has disallow` | Browse HA entities and manage the write allow-list |
| `has audio test` | Record 3 s; report noise floor, peak, and clipping; play it back |
| `has logs -f` | Gateway logs |

To open the web console from another machine, run `has ui` on the device, then `ssh -L 18080:127.0.0.1:18080 user@device` from your machine, and open the printed link.

## Home Assistant

1. Create a **non-admin** HA user for voice and generate a long-lived token for it.
2. Run `has setup --only ha entities` to enter the URL and token and pick the devices voice may control.

```bash
has entities 书房 -w                          # find entities that can be added
has allow light.study_ceiling 书房灯 --apply   # entity id + spoken name
has disallow light.study_ceiling --apply
```

The gateway's tool executor enforces the policy. The prompt cannot loosen it.

| Operation | Allowed when |
|---|---|
| Read / search | The entity's domain is in `HA_READ_DOMAINS` (default `sensor,climate,light,fan`) |
| Write | The entity is in `HA_ALLOWED_ENTITIES` **and** its domain is in `HA_WRITE_DOMAINS` (default `light,climate,fan`) **and** the service is on a built-in list |
| Never | `lock`, `alarm_control_panel`, `camera`, `automation`, `script`, `media_player`, `person`, `device_tracker`, `remote`, `siren`, and anything in `HA_DENIED_ENTITIES` |

Each write checks the entity before and after dispatch. If the target state lags,
the gateway retries the read twice (200 ms, then 500 ms). An unconfirmed
write blocks repeat commands to that entity for the rest of the turn.
Cover motion confirms a start. A button press confirms dispatch only.
An empty domain list means none. It never falls back to the defaults.

## Privacy

| Stage | What happens to your voice |
|---|---|
| Before the wake word | Kept in memory for the local wake-word model only. Never recorded, uploaded, or written to disk. |
| After the wake word | That one utterance goes to a temporary WAV for local speech recognition and is deleted right after. Only the **text** is sent to `AGENT_BASE_URL`. |
| Logs | Record transcript length, not content (`stt=<6字>`). Set `LOG_TRANSCRIPTS=1` to log the text while debugging. |
| History | The last `HISTORY_TURNS` turns stay in memory and are cleared on restart. `0` keeps none. |
| Mute | `has mute` stops the capture process; it does not just ignore the audio. `MUTE_SCHEDULE=23:00-07:00` mutes nightly, and `has unmute` overrides only the current window. |

A false wake sends one overheard sentence to the model as text. If that matters to you, use a mute schedule.

## Configuration

All settings live in `/srv/ha-agent-speaker/.env`, mode 600. [`compose/env.example`](compose/env.example) documents each one. The main settings:

| Key | Default | Purpose |
|---|---|---|
| `AGENT_BASE_URL` / `AGENT_API_KEY` / `AGENT_MODEL` | — / — / `deepseek-v4-flash` | OpenAI-compatible endpoint |
| `AGENT_THINKING` | `disabled` | Keep reasoning off for voice; `omit` for providers without the field |
| `CONVERSATION_TTL` / `CONVERSATION_TURNS` | `120` / `4` | Multi-turn memory window |
| `FOLLOW_UP` | `1` | Keep listening after a question reply |
| `STT_ENGINE` / `STT_LANGUAGE` / `STT_TIMEOUT` | `sensevoice` / `zh` / `15` | Speech recognition; give up on a stalled transcription after this many seconds. `whisper` also needs `COMPOSE_PROFILES=whisper` |
| `PULSE_SOURCE` / `PULSE_SOURCE_VOLUME` | system default | Pin the microphone and its gain |
| `HA_ALLOWED_ENTITIES` | empty | `entity_id:spoken name,…` write allow-list |
| `HA_READ_DOMAINS` / `HA_WRITE_DOMAINS` | see above | Domain allow-lists |
| `LOG_TRANSCRIPTS` / `HISTORY_TURNS` / `MUTE_SCHEDULE` | `0` / `50` / empty | Privacy |
| `GATEWAY_ADMIN_TOKEN` | generated | Bearer token for the CLI, dashboard, and web console |

Model guidance: [references/models.md](references/models.md). Echo cancellation when the mic and speaker share a chassis: [references/aec.md](references/aec.md).

## Troubleshooting

Start with `has doctor`. It checks the runtime, audio, model files, containers, gateway, model endpoint, and Home Assistant, in that order, and prints a fix for each failure.

| Symptom | Likely cause |
|---|---|
| Wake word never triggers | Mic level stays below the threshold, or the wrong input is selected. Use `has monitor` and `has setup --only audio`. |
| Wakes, then misunderstands | Gain too high (laptop boost); `has doctor` flags clipping. Subtitle-style hallucinations ("字幕by…") are discarded automatically. |
| Recognition is suddenly slow | CPU throttling or swapping; `has doctor` flags a CPU running below its hardware minimum. Turns that stall longer than `STT_TIMEOUT` are cancelled and the speaker says so. |
| Chats fine, but cannot control devices | `has doctor` checks every allow-listed entity against HA and the policy. |

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -r tests/requirements.txt
./scripts/check.sh    # compile, unit tests, Compose validation, secret/privacy scan
```

```text
gateway/     FastAPI gateway: listener, pipeline, agent loop, HA executor, admin API, web console
hasctl/      the `has` CLI and curses dashboard (stdlib only)
compose/     Docker Compose stack, installer, env template, KWS and AEC helpers
references/  architecture, model, AEC, and Compose notes
tests/       unit tests (no audio hardware or credentials needed)
```

[CHANGELOG.md](CHANGELOG.md) lists each release's changes. To report a vulnerability, follow [SECURITY.md](SECURITY.md). AI coding agents installing this project should follow [AGENTS.md](AGENTS.md) and [SKILL.md](SKILL.md).

## Acknowledgements

[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) · [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) · [wyoming-faster-whisper](https://github.com/rhasspy/wyoming-faster-whisper) · [wyoming-piper](https://github.com/rhasspy/wyoming-piper) · [Home Assistant](https://www.home-assistant.io/)

## License

[MIT + NO CLAUDE (MITNC-1.0)](LICENSE) covers project code and documentation owned by neyham. Prior MIT grants and third-party terms remain in effect.
