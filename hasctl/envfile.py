"""Edit the runtime .env in place, keeping comments, order, and mode 600."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

SECRET_KEYS = {"AGENT_API_KEY", "HA_TOKEN", "GATEWAY_ADMIN_TOKEN"}
_ASSIGN = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=(.*)$")


def _unquote(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    # Compose treats " #" as an inline comment in unquoted values.
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def _quote(value: str) -> str:
    if value == "" or not re.search(r"[\s#'\"\\$]", value):
        return value
    # Compose interpolates $ in unquoted and double-quoted env_file values;
    # single quotes are literal.
    if "'" not in value:
        return f"'{value}'"
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$") + '"'


def redact(key: str, value: str) -> str:
    if key in SECRET_KEYS and value:
        return f"<已设置，{len(value)} 字符>"
    return value


class EnvFile:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.lines: list[str] = (
            self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else []
        )

    def items(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for raw in self.lines:
            m = _ASSIGN.match(raw)
            if m and not raw.lstrip().startswith("#"):
                out[m.group(1)] = _unquote(m.group(2))
        return out

    def get(self, key: str, default: str = "") -> str:
        return self.items().get(key, default)

    def set(self, key: str, value: str) -> None:
        rendered = f"{key}={_quote(value)}"
        found = False
        kept: list[str] = []
        for raw in self.lines:
            m = _ASSIGN.match(raw)
            if m and not raw.lstrip().startswith("#") and m.group(1) == key:
                if not found:
                    kept.append(rendered)
                    found = True
                continue  # drop later duplicates so the file has one truth
            kept.append(raw)
        if not found:
            kept.append(rendered)
        self.lines = kept

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".env.", dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("\n".join(self.lines).rstrip("\n") + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def parse_entity_map(raw: str) -> dict[str, str]:
    """Same format as the gateway: entity_id[:label], comma separated."""

    out: dict[str, str] = {}
    for item in (raw or "").split(","):
        item = item.strip()
        if not item:
            continue
        if ":" in item:
            eid, label = item.split(":", 1)
            out[eid.strip()] = label.strip() or eid.strip()
        else:
            out[item] = item
    return out


def render_entity_map(entities: dict[str, str]) -> str:
    return ",".join(eid if label == eid else f"{eid}:{label}" for eid, label in entities.items())


def parse_csv(raw: str) -> list[str]:
    return [p.strip() for p in (raw or "").split(",") if p.strip()]
