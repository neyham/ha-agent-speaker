---
name: ha-agent-speaker
description: >
  Turn a Linux machine with a microphone and speaker into a local wake-word
  voice agent with Whisper STT, Piper TTS, an OpenAI-compatible fast model,
  and optional Home Assistant tools. Use for Linux 小爱同学, a Surface or PC
  acting like a smart speaker, local voice home control, or installing this
  repository. This is not Xiaomi firmware and not an HA Assist satellite.
---

# HA Agent Speaker

Use the Linux device itself as a smart-speaker-like voice endpoint:

```text
local mic → 小爱同学 KWS → Whisper → fast agent → Piper → local speaker
                                      └→ Home Assistant REST tools (optional)
```

The project does **not** modify a Xiaomi speaker. It makes a Linux machine
(laptop, Surface, mini PC, kiosk) behave like one while keeping the brain and
tools replaceable.

## Before installation

Read `README.md` and follow `PLAN.md` in order.

Required:

- Linux with a working microphone and speaker
- PipeWire/PulseAudio user session
- Docker Engine with Compose v2
- OpenAI-compatible Chat Completions endpoint and API key

For home control, Home Assistant is also required. If the user does not have
HA, stop before P1 and direct them to the official installation documentation:
<https://www.home-assistant.io/installation/>. Voice chat can be tested without
HA, but lights, climate, sensors, and other home entities cannot.

## Model rule

Use a fast/flash model and disable thinking:

```dotenv
AGENT_BASE_URL=https://api.deepseek.com
AGENT_API_KEY=replace-on-host-only
AGENT_MODEL=deepseek-v4-flash
AGENT_THINKING=disabled
```

An equivalent low-latency OpenAI-compatible model is fine. Avoid Pro,
reasoning, or high-thinking variants for routine voice control.

## Safety rule

`HA_ALLOWED_ENTITIES` is an explicit **write allow-list** and is empty by
default. Reads/search are restricted by `HA_READ_DOMAINS`; writes must pass
both the entity allow-list and `HA_WRITE_DOMAINS`. High-consequence domains
such as switches, buttons, and covers are not write-enabled by default. Locks,
alarms, cameras, automations, scripts, media players, people, and device
trackers remain blocked. Use `HA_DENIED_ENTITIES` for deployment-specific
devices that voice must never control.

Never place credentials in this repository. Runtime is
`/srv/ha-agent-speaker/`; the filled `.env` stays there only.

## Verification

- P0: real wake → transcript → agent → local speaker
- P1 read: real voice → HA tool → live state → spoken answer
- P1 write: harmless allow-listed entity → before/after state
- P0 on integrated laptops: test AEC before acceptance if speaker audio feeds
  back into the built-in microphone

Run `./scripts/check.sh` before publishing or handing the repository to
another installer.
