# Compose and runtime notes

`compose/install-host.sh` copies the publishable sources into
`/srv/ha-agent-speaker`, detects the installing user's uid/gid/runtime directory,
downloads KWS data, and renders the systemd unit.

Runtime services use host networking because the gateway needs the logged-in
user's Pulse socket and may need to reach HA on localhost:

- Piper: `tcp://127.0.0.1:10200`
- Whisper (optional profile, `STT_ENGINE=whisper`): `tcp://127.0.0.1:10300`
- gateway HTTP: `http://127.0.0.1:18080`

The HTTP gateway binds localhost by default. If remote access is required, put
authentication/TLS in front of it; do not simply change it to `0.0.0.0` on an
untrusted network.

Piper and Whisper also bind to loopback despite using host networking. Debug
POST endpoints are disabled unless `GATEWAY_ENABLE_DEBUG_API=1`; the normal
always-on listener and `/health` do not require them.

Images currently use upstream `latest` tags. Review and pin tested digests in
environments that require reproducible/supply-chain-controlled deployment.
The KWS downloader uses a fixed upstream release URL over HTTPS, but the
repository does not currently pin an archive checksum; verify and pin one for
high-assurance deployments.

The filled `.env` exists only in the runtime directory and should be mode 600:

```bash
chmod 600 /srv/ha-agent-speaker/.env
```

Compose must never manage an existing Home Assistant or unrelated voice stack.
