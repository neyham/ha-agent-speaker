# Agent instructions — ha-agent-speaker

This repository installs a Linux-local voice channel. The Linux machine's
microphone and speaker are the ears and mouth; an OpenAI-compatible agent is
the brain; Home Assistant (HA) is an optional tool bus for home control.

For installation, use `SKILL.md`, the setup sections of `README.md`, and
the applicable phase of `PLAN.md`. Read `references/architecture.md` when
changing audio routing, agent integration, or HA tool boundaries.

## Required behavior

- Do not stop, replace, or reconfigure an existing Home Assistant deployment.
- Do not route TTS through HA media players. Playback is the Linux host's
  current PipeWire/PulseAudio default sink only.
- Recommend a flash/low-latency model and disable thinking/reasoning for voice
  home control. Do not use a slow reasoning model for a light switch.
- Keep credentials only in `/srv/ha-agent-speaker/.env`; never print, commit, or
  paste `AGENT_API_KEY` or `HA_TOKEN` into logs or documentation.
- Treat `HA_ALLOWED_ENTITIES` as the explicit write allow-list. It is empty by
  default. A write must also pass `HA_WRITE_DOMAINS`; reads must pass
  `HA_READ_DOMAINS`. Never weaken hard sensitive-domain blocks or a configured
  `HA_DENIED_ENTITIES` deployment deny-list.
- Verify audio before Docker, voice chat before HA writes, and one harmless
  allow-listed entity before claiming installation success.

## Forbidden shortcuts

- Do not implement this as an HA Assist/ESPHome satellite.
- Do not send replies to Xiaomi or other network speakers.
- Do not add local keyword/intent routing in front of the agent. After a valid
  wake, pass the transcript to the agent; keep safety in the tool executor.
- Do not use Whisper `medium` or `large` on a small 8 GB host.
- Do not add an ASR initial prompt containing household commands.

## Acceptance evidence

Use the evidence below for the installation phase or behavior being changed.
Documentation-only edits do not require live microphone or HA operations.

1. Wake log, real microphone transcript, agent reply, local speaker playback.
2. For HA read: transcript, tool call, and live state.
3. For HA write: explicit allow-list, state before and after, and no protected
   entity access.
4. `./scripts/check.sh` passes without a filled `.env` in the repository.
