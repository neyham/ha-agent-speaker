"""Mirror of the gateway's hard safety policy, for validating CLI edits early.

The gateway executor stays authoritative; tests keep these lists in sync.
"""

from __future__ import annotations

import re

DENIED_PREFIXES = (
    "lock.",
    "alarm_control_panel.",
    "person.",
    "device_tracker.",
    "camera.",
    "automation.",
    "script.",
    "media_player.",
    "remote.",
    "siren.",
)
WRITABLE_DOMAINS = {"light", "switch", "climate", "cover", "fan", "button"}
HIGH_RISK_DOMAINS = {"switch", "cover", "button"}
_ENTITY_ID = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")


def entity_problem(entity_id: str, write_domains: set[str], denied: set[str]) -> str | None:
    """Why this entity can never be written by voice, or None if it can."""

    if not _ENTITY_ID.fullmatch(entity_id or ""):
        return "不是合法的 entity_id（形如 light.study）"
    if entity_id.startswith(DENIED_PREFIXES):
        return "属于硬封禁的敏感域（门锁/安防/摄像头/脚本/媒体等），永远不能语音控制"
    if entity_id in denied:
        return "在 HA_DENIED_ENTITIES 部署黑名单中"
    domain = entity_id.split(".", 1)[0]
    if domain not in WRITABLE_DOMAINS:
        return f"{domain} 域没有任何允许语音调用的服务"
    if domain not in write_domains:
        return f"{domain} 不在 HA_WRITE_DOMAINS 中"
    return None
