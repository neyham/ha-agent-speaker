"""Locate the runtime directory and talk to its services (stdlib HTTP only)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .envfile import EnvFile

DEFAULT_HOME = Path("/srv/ha-agent-speaker")


def find_home(explicit: str | None = None) -> Path:
    """--home > $HAS_HOME > the runtime this launcher lives in > /srv default."""

    if explicit:
        return Path(explicit).expanduser()
    if os.environ.get("HAS_HOME"):
        return Path(os.environ["HAS_HOME"]).expanduser()
    here = Path(__file__).resolve().parent.parent
    if (here / "docker-compose.yml").is_file():
        return here
    return DEFAULT_HOME


class HttpError(RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status
        self.detail = detail


def http_json(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: Any = None,
    timeout: float = 10.0,
) -> Any:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
    req = urllib.request.Request(url, data=data, method=method)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            detail = json.loads(raw).get("detail") or json.loads(raw).get("error") or raw.decode()
        except Exception:
            detail = raw.decode(errors="replace")[:300]
        if isinstance(detail, dict):
            detail = detail.get("message") or json.dumps(detail, ensure_ascii=False)
        raise HttpError(exc.code, str(detail)[:500]) from None
    return json.loads(raw) if raw else {}


def tcp_ok(uri: str, timeout: float = 1.0) -> bool:
    parsed = urlparse(uri)
    if not parsed.hostname or not parsed.port:
        return False
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=timeout):
            return True
    except OSError:
        return False


@dataclass
class Runtime:
    home: Path

    @property
    def env_path(self) -> Path:
        return self.home / ".env"

    def env(self) -> EnvFile:
        return EnvFile(self.env_path)

    @property
    def gateway_url(self) -> str:
        env = self.env()
        host = env.get("GATEWAY_HOST", "127.0.0.1")
        if host in {"0.0.0.0", "::", ""}:
            host = "127.0.0.1"
        return f"http://{host}:{env.get('GATEWAY_PORT', '18080')}"

    def gateway(self, method: str, path: str, body: Any = None, timeout: float = 10.0) -> Any:
        token = self.env().get("GATEWAY_ADMIN_TOKEN")
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        return http_json(method, self.gateway_url + path, headers, body, timeout)

    def health(self, timeout: float = 3.0) -> dict[str, Any] | None:
        try:
            return http_json("GET", self.gateway_url + "/health", timeout=timeout)
        except (OSError, HttpError, ValueError):
            return None

    # ---- docker compose ------------------------------------------------

    def compose_cmd(self) -> list[str] | None:
        if shutil.which("docker"):
            return ["docker", "compose"]
        if shutil.which("docker-compose"):
            return ["docker-compose"]
        return None

    def compose(self, *args: str, capture: bool = False, check: bool = False) -> subprocess.CompletedProcess:
        base = self.compose_cmd()
        if base is None:
            raise RuntimeError("docker compose 未安装")
        return subprocess.run(
            [*base, *args],
            cwd=str(self.home),
            text=True,
            capture_output=capture,
            check=check,
        )

    def services(self) -> dict[str, str]:
        """service name → state, from `docker compose ps`."""
        try:
            proc = self.compose("ps", "--all", "--format", "json", capture=True)
        except RuntimeError:
            return {}
        if proc.returncode != 0:
            return {}
        out: dict[str, str] = {}
        text = proc.stdout.strip()
        rows: list[dict[str, Any]] = []
        if text.startswith("["):
            rows = json.loads(text)
        else:
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        for row in rows:
            name = row.get("Service") or row.get("Name")
            state = row.get("State") or row.get("Status") or "?"
            health = row.get("Health")
            out[str(name)] = f"{state} ({health})" if health else str(state)
        return out

    def stale_env_keys(self, service: str = "gateway") -> list[str] | None:
        """.env keys whose value differs inside the running container.

        Values are compared locally and never printed. None if unknown.
        """
        try:
            proc = self.compose("ps", "-q", service, capture=True)
            cid = proc.stdout.strip().splitlines()[0] if proc.stdout.strip() else ""
            if not cid:
                return None
            out = subprocess.run(
                ["docker", "inspect", "-f", "{{json .Config.Env}}", cid],
                capture_output=True, text=True, check=True,
            ).stdout
        except (RuntimeError, subprocess.CalledProcessError, IndexError):
            return None
        running = dict(item.split("=", 1) for item in json.loads(out) if "=" in item)
        # Compose's `environment:` block overrides these; they never match .env.
        overridden = {"XDG_RUNTIME_DIR", "PULSE_SERVER", "PYTHONPATH", "KWS_MODEL_DIR", "KWS_KEYWORDS"}
        return sorted(
            key
            for key, value in self.env().items().items()
            if key not in overridden and running.get(key, "") != value
        )

    def wait_healthy(self, seconds: float = 60.0) -> dict[str, Any] | None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            health = self.health(timeout=2)
            if health:
                return health
            time.sleep(1.5)
        return None


# ---- external APIs (used before the gateway is up) ------------------------


def ha_request(url: str, token: str, path: str, timeout: float = 8.0) -> Any:
    return http_json(
        "GET",
        url.rstrip("/") + path,
        {"Authorization": f"Bearer {token}"},
        timeout=timeout,
    )


THINKING_OFF = {"disabled", "off", "none", "0", "false"}
THINKING_OMIT = {"omit", "auto", ""}


def agent_ping(base_url: str, api_key: str, model: str, thinking: str = "disabled") -> dict[str, Any]:
    """One tiny chat completion: latency, reply, and reasoning leakage."""

    url = base_url.rstrip("/") + "/chat/completions"
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": "用一句很短的中文口语回答。"},
            {"role": "user", "content": "你好，听得到吗？"},
        ],
        "max_tokens": 40,
    }
    thinking = (thinking or "").strip().lower()
    if thinking not in THINKING_OMIT:
        body["thinking"] = {"type": "disabled" if thinking in THINKING_OFF else "enabled"}
    if thinking in THINKING_OFF | THINKING_OMIT:
        body["temperature"] = 0.2
    headers = {"Authorization": f"Bearer {api_key}"}
    t0 = time.perf_counter()
    try:
        data = http_json("POST", url, headers, body, timeout=30)
    except HttpError as exc:
        if exc.status == 400 and "thinking" in exc.detail.lower() and "thinking" in body:
            body.pop("thinking")
            t0 = time.perf_counter()
            data = http_json("POST", url, headers, body, timeout=30)
            data["_thinking_rejected"] = True
        else:
            raise
    seconds = time.perf_counter() - t0
    msg = (data.get("choices") or [{}])[0].get("message") or {}
    return {
        "seconds": round(seconds, 2),
        "reply": (msg.get("content") or "").strip(),
        "reasoning_chars": len(msg.get("reasoning_content") or ""),
        "thinking_rejected": bool(data.get("_thinking_rejected")),
    }
