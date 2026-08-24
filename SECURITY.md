# Security policy

## Credentials

Keep `AGENT_API_KEY` and `HA_TOKEN` only in the host runtime file
`/srv/ha-agent-speaker/.env`, mode 600. Never commit a filled `.env`, paste a
token into logs/issues, or bake it into an image. The runtime `.dockerignore`
prevents `.env` from entering the Docker build context.

If a credential is ever committed or posted, revoke/rotate it immediately;
deleting the file from the latest commit is not sufficient because Git history
and caches retain it.

When extracting this project from a private repository or monorepo, publish a
clean snapshot as the new repository's first commit. Do not carry private Git
history into the public repository.

## Home Assistant

- Use a dedicated non-admin HA user and token so it can be revoked
  independently and does not inherit administrator configuration privileges.
- Keep the gateway HTTP API bound to localhost unless protected externally.
- Keep `GATEWAY_ENABLE_DEBUG_API=0`; POST diagnostics bypass the acoustic wake
  word and are only for short, supervised troubleshooting sessions.
- Health output intentionally excludes recent transcripts and entity IDs.
- Reads/search require `HA_READ_DOMAINS` and exclude sensitive domains in code.
- Writes require both `HA_ALLOWED_ENTITIES` and `HA_WRITE_DOMAINS`; the empty
  entity allow-list denies all writes.
- Locks, alarms, cameras, automations, scripts, media players, people, and
  device trackers are blocked in code.
- Use `HA_DENIED_ENTITIES` for deployment-specific devices that must remain
  blocked even if someone later edits the allow-list.
- Start with one harmless entity and verify before/after state.

## Reporting

Do not include live tokens, private hostnames/IPs, entity serial numbers, or
voice recordings in a vulnerability report. Share redacted logs only.
