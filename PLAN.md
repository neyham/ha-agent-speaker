# Installation plan

This is the ordered checklist for a human or installation agent. Do not skip
forward: most apparent model problems are actually audio or STT failures.

## P0 — Local voice channel, no HA writes

1. Read `README.md` and `references/architecture.md`.
2. Confirm Docker Compose, PipeWire/PulseAudio, microphone, and speaker.
3. Record and play back a real three-second sample on the Linux host.
4. Run `compose/install-host.sh`; edit `/srv/ha-agent-speaker/.env`.
5. Configure a flash/low-latency agent model with thinking disabled.
6. Start the Compose stack and confirm `/health` reports KWS and listener up.
7. Say the wake phrase and a harmless general question. Require a real
   transcript and reply from the local speaker.

Do not configure HA writes until P0 succeeds.

## P1 — Home Assistant

1. If HA is absent, install it from <https://www.home-assistant.io/installation/>
   and verify its UI/API before continuing.
2. Create a dedicated non-admin HA user and long-lived access token. Store it
   only in the runtime `.env`; never paste it into an issue, chat transcript,
   or commit.
3. Set `HA_URL` and `HA_TOKEN`. Keep the default low-risk
   `HA_READ_DOMAINS`; leave `HA_ALLOWED_ENTITIES` empty.
4. Test a read-only question and confirm an HA tool call with a live state.
5. In HA Developer Tools → States, identify one harmless light or climate
   entity. Add only that verified ID to `HA_ALLOWED_ENTITIES`. Confirm its
   domain is intentionally present in `HA_WRITE_DOMAINS`.
6. Restart only the gateway. Test one explicit command and capture state before
   and after. Do not use locks, security systems, or power-cutting plugs.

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
