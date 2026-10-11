# Installation plan

This is the ordered checklist for a human or installation agent. Do not skip
forward: most apparent model problems are actually audio or STT failures.

## P0 — Local voice channel, no HA writes

1. Read `README.md` and `references/architecture.md`.
2. Confirm Docker Compose, PipeWire/PulseAudio, microphone, and speaker.
3. Run `compose/install-host.sh` (`--no-sudo` without passwordless sudo).
4. `has setup --only audio`: pin the real microphone (not a webcam/capture
   card or a `.monitor`), record and play back a three-second sample. Fix
   clipping with `PULSE_SOURCE_VOLUME` before going further.
5. `has setup --only agent`: a flash/low-latency model with thinking disabled.
6. `has up`, then `has doctor` until audio, containers, gateway, and agent pass.
7. Say the wake phrase and a harmless general question. Require a real
   transcript and reply from the local speaker (`has history` shows both).

Do not configure HA writes until P0 succeeds.

## P1 — Home Assistant

1. If HA is absent, install it from <https://www.home-assistant.io/installation/>
   and verify its UI/API before continuing.
2. Create a dedicated non-admin HA user and long-lived access token. Store it
   only in the runtime `.env`; never paste it into an issue, chat transcript,
   or commit.
3. Set `HA_URL` and `HA_TOKEN`. Keep the default low-risk
   `HA_READ_DOMAINS`; leave `HA_ALLOWED_ENTITIES` empty.
4. Test a read-only question and confirm an HA tool call with a live state
   (`has history` lists tool calls).
5. Identify one harmless light or climate entity (`has entities -w`). Add only
   that verified ID: `has allow <entity_id> <口语名> --apply`. Confirm its
   domain is intentionally present in `HA_WRITE_DOMAINS`.
6. Test one explicit command and capture state before and after. Do not use
   locks, security systems, or power-cutting plugs.

## P2 — Always-on and acoustic robustness

1. On an integrated laptop/Surface, test two minutes with local media playing
   and evaluate AEC before acceptance. On other hosts, follow
   `references/aec.md` if the speaker wakes or transcribes itself.
2. Start `ha-agent-speaker.service` only after manual P0/P1 verification.
3. Reboot once and verify PipeWire, listener health, and local playback.

## Release check

Run:

```bash
./scripts/check.sh
git status --short
```

Review every changed file. A public tree must not contain `.env`, tokens,
private keys, hostnames/IPs, device serial IDs, recordings, or `__pycache__`.
