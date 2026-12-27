from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from .config import Settings
from .privacy import redact

log = logging.getLogger("ha_agent_speaker.ha")

# Security-sensitive entities are hidden even from reads. All writes also need
# explicit membership in HA_ALLOWED_ENTITIES.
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
WRITE_SERVICES = {
    ("light", "turn_on"),
    ("light", "turn_off"),
    ("light", "toggle"),
    ("switch", "turn_on"),
    ("switch", "turn_off"),
    ("switch", "toggle"),
    ("climate", "turn_on"),
    ("climate", "turn_off"),
    ("climate", "set_hvac_mode"),
    ("climate", "set_temperature"),
    ("cover", "open_cover"),
    ("cover", "close_cover"),
    ("cover", "stop_cover"),
    ("fan", "turn_on"),
    ("fan", "turn_off"),
    ("button", "press"),
}

ATTR_KEYS = (
    "temperature",
    "current_temperature",
    "hvac_action",
    "fan_mode",
    "friendly_name",
    "unit_of_measurement",
    "humidity",
    "current_humidity",
)


def tools_for(settings: Settings) -> list[dict]:
    hints = ", ".join(
        f"{label}={eid}"
        for eid, label in settings.ha_entity_map.items()
        if eid not in settings.ha_denied_entities
        and not any(eid.startswith(prefix) for prefix in DENIED_PREFIXES)
    ) or "(none; writes are disabled until HA_ALLOWED_ENTITIES is configured)"
    return [
        {
            "type": "function",
            "function": {
                "name": "ha_search",
                "description": (
                    "Find permitted Home Assistant entities by Chinese name or topic "
                    "(房间、温度、空调、灯、湿度). Use this instead of inventing IDs. "
                    f"Readable domains: {', '.join(sorted(settings.ha_read_domains))}. "
                    f"Common shortcuts: {hints}"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "ha_get_state",
                "description": (
                    "Read live state. Prefer an entity_id from ha_search or the "
                    f"shortcut list: {hints}"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {"entity_id": {"type": "string"}},
                    "required": ["entity_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "ha_call",
                "description": (
                    "Control an explicitly allow-listed device. Never invent entity_id. "
                    "domain is always the entity_id prefix before the dot, whatever the "
                    "device is called (a lamp on switch.x uses domain switch). "
                    "Lights/switches/fans: turn_on/turn_off. AC: climate.set_hvac_mode "
                    "data.hvac_mode=cool (heat if asked) or climate.turn_off. "
                    "Security-sensitive entities are always blocked. "
                    f"Shortcuts: {hints}"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "domain": {"type": "string"},
                        "service": {"type": "string"},
                        "entity_id": {"type": "string"},
                        "data": {
                            "type": "object",
                            "description": "Optional service data (hvac_mode, temperature).",
                        },
                    },
                    "required": ["domain", "service", "entity_id"],
                },
            },
        },
    ]


def _read_blocked(
    entity_id: str,
    allowed_domains: set[str] | None = None,
    denied_entities: set[str] | None = None,
) -> str | None:
    eid = (entity_id or "").strip()
    if not eid:
        return "missing entity_id"
    if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", eid):
        return "invalid entity_id"
    if any(eid.startswith(p) for p in DENIED_PREFIXES):
        return "entity is blocked by safety policy"
    if denied_entities and eid in denied_entities:
        return "entity is blocked by deployment safety policy"
    domain = eid.split(".", 1)[0] if "." in eid else ""
    # No exemption for write-allow-listed entities: reads go through
    # HA_READ_DOMAINS only. ha_call checks its own entity's state internally.
    if allowed_domains is not None and domain not in allowed_domains:
        return "entity domain is not readable by voice"
    return None


def _write_blocked(
    entity_id: str,
    allowed: set[str],
    denied_entities: set[str] | None = None,
) -> str | None:
    err = _read_blocked(entity_id, denied_entities=denied_entities)
    if err:
        return err
    eid = entity_id.strip()
    if eid not in allowed:
        return "entity is not in HA_ALLOWED_ENTITIES"
    return None


def _compact(text: str) -> str:
    return re.sub(r"[\s_\-，,。．.！!？?、]+", "", (text or "")).lower()


def _confirmed(domain: str, service: str, payload: dict, before: dict, after: dict) -> bool:
    state = after.get("state")
    if not state or state in ("unknown", "unavailable"):
        return False
    if service == "toggle":
        return (before.get("state"), state) in (("on", "off"), ("off", "on"))
    if service == "set_temperature":
        try:
            return abs(float(after["temperature"]) - payload["temperature"]) < 0.01
        except (TypeError, ValueError, KeyError):
            return False
    if service == "set_hvac_mode":
        return state == payload["hvac_mode"]
    if service == "turn_on" and domain == "climate":
        return state in {"heat", "cool", "heat_cool", "dry", "fan_only", "auto", "on"}
    return state in {
        "turn_on": ("on",), "turn_off": ("off",),
        "open_cover": ("opening", "open"), "close_cover": ("closing", "closed"),
        "stop_cover": ("open", "closed"),
    }.get(service, ())


class HomeAssistant:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.settings.ha_token}",
            "Content-Type": "application/json",
        }

    def _read_error(self, entity_id: str) -> str | None:
        return _read_blocked(
            entity_id,
            allowed_domains=self.settings.ha_read_domains,
            denied_entities=self.settings.ha_denied_entities,
        )

    def _summarize(self, data: dict[str, Any]) -> dict[str, Any]:
        attrs = data.get("attributes") or {}
        out: dict[str, Any] = {
            "ok": True,
            "entity_id": data.get("entity_id"),
            "state": data.get("state"),
        }
        for key in ATTR_KEYS:
            if key in attrs:
                out[key] = attrs[key]
        return out

    def search(self, query: str) -> dict[str, Any]:
        q = _compact(query)
        if len(q) < 1:
            return {"ok": False, "error": "empty query"}
        url = f"{self.settings.ha_url}/api/states"
        try:
            with httpx.Client(timeout=12.0) as client:
                r = client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            log.warning("ha_search request failed: %s", exc)
            return {"ok": False, "error": f"HA unreachable ({exc.__class__.__name__})"}
        if r.status_code >= 400:
            return {"ok": False, "error": f"HA HTTP {r.status_code}"}
        want_temp = any(w in q for w in ("温度", "多少度", "几度", "室温", "室内"))
        hits: list[tuple[int, dict[str, Any]]] = []
        for ent in r.json():
            eid = str(ent.get("entity_id") or "")
            if self._read_error(eid):
                continue
            name = str((ent.get("attributes") or {}).get("friendly_name") or "")
            blob = _compact(eid + name)
            score = 0
            if q and q in blob:
                score = 80
            else:
                for i in range(len(q)):
                    for j in range(i + 2, min(len(q), i + 6) + 1):
                        part = q[i:j]
                        if part and part in blob:
                            score += j - i
            unit = (ent.get("attributes") or {}).get("unit_of_measurement")
            if want_temp:
                if eid.startswith("sensor.") and unit in {"°C", "℃", "C"}:
                    score += 40
                if "temperature" in eid or "温度" in name:
                    score += 25
                if eid.startswith("climate."):
                    score += 10
            if score <= 0:
                continue
            row = {
                "entity_id": eid,
                "name": name,
                "state": ent.get("state"),
            }
            if unit:
                row["unit"] = unit
            cur = (ent.get("attributes") or {}).get("current_temperature")
            if cur is not None:
                row["current_temperature"] = cur
            hits.append((score, row))
        hits.sort(key=lambda x: -x[0])
        matches = [h[1] for h in hits[:8]]
        log.info(
            "ha_search %s -> %s hits",
            redact(query, self.settings.log_transcripts), len(matches),
        )
        return {"ok": True, "matches": matches}

    def get_state(self, entity_id: str) -> dict[str, Any]:
        err = self._read_error(entity_id)
        if err:
            return {"ok": False, "error": err}
        return self._fetch_state(entity_id)

    def _fetch_state(self, entity_id: str) -> dict[str, Any]:
        """Unchecked read. Only for ha_call's before/after of a vetted entity."""
        url = f"{self.settings.ha_url}/api/states/{entity_id}"
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.get(url, headers=self._headers())
        except httpx.HTTPError as exc:
            log.warning("ha_get_state %s failed: %s", entity_id, exc)
            return {"ok": False, "error": f"HA unreachable ({exc.__class__.__name__})"}
        if r.status_code >= 400:
            return {"ok": False, "error": f"HA HTTP {r.status_code}"}
        return self._summarize(r.json())

    def call(
        self,
        domain: str,
        service: str,
        entity_id: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        err = _write_blocked(
            entity_id,
            set(self.settings.ha_allowed_entities),
            self.settings.ha_denied_entities,
        )
        if err:
            return {"ok": False, "error": err}
        domain = (domain or "").strip()
        service = (service or "").strip()
        if domain not in self.settings.ha_write_domains:
            return {"ok": False, "error": "domain is not enabled for voice writes"}
        if (domain, service) not in WRITE_SERVICES:
            return {"ok": False, "error": "service not allowed for voice"}
        if not entity_id.startswith(domain + "."):
            return {"ok": False, "error": "entity domain mismatch"}
        payload: dict[str, Any] = {"entity_id": entity_id}
        extra = data if isinstance(data, dict) else {}
        if domain == "climate" and service == "set_hvac_mode":
            mode = str(extra.get("hvac_mode") or "cool").strip()
            if mode not in {"cool", "heat", "fan_only", "dry", "off", "auto"}:
                return {"ok": False, "error": "bad hvac_mode"}
            payload["hvac_mode"] = mode
        if domain == "climate" and service == "set_temperature":
            try:
                temp = float(extra.get("temperature"))
            except (TypeError, ValueError):
                return {"ok": False, "error": "temperature required"}
            if not 16 <= temp <= 32:
                return {"ok": False, "error": "temperature out of range"}
            payload["temperature"] = temp
        before = self._fetch_state(entity_id)
        if not before.get("ok"):
            return {**before, "before": before}
        if before.get("state") == "unavailable":
            # HA still answers 200 to a service call on an offline device, so
            # an ok here would let the agent claim a change that never happened.
            return {
                "ok": False,
                "error": "device is offline (unavailable in Home Assistant); nothing was changed",
                "before": before,
            }
        if service == "toggle" and before.get("state") not in ("on", "off"):
            return {"ok": False, "error": "cannot toggle from an unknown state", "before": before}
        url = f"{self.settings.ha_url}/api/services/{domain}/{service}"
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.post(
                    url,
                    headers=self._headers(),
                    json=payload,
                )
        except httpx.HTTPError as exc:
            log.warning("ha_call %s.%s %s failed: %s", domain, service, entity_id, exc)
            return {
                "ok": False,
                "error": f"HA unreachable ({exc.__class__.__name__})",
                "unconfirmed": True,
                "before": before,
            }
        if not r.is_success:
            return {
                "ok": False,
                "error": f"HA HTTP {r.status_code}",
                "before": before,
            }
        # A 2xx response acknowledges dispatch. Only repeat reads, never the write.
        for delay in (0, 0.2, 0.5):
            if delay:
                time.sleep(delay)
            after = self._fetch_state(entity_id)
            if not after.get("ok") or after.get("state") == "unavailable":
                break
            if service == "press":
                # Buttons expose a last-pressed timestamp, not the effect of the automation.
                return {"ok": True, "dispatched_only": True, "before": before, "after": after}
            if _confirmed(domain, service, payload, before, after):
                return {"ok": True, "before": before, "after": after}
        return {
            "ok": False, "unconfirmed": True,
            "error": after.get("error") or "target state not confirmed; do not repeat the command",
            "before": before, "after": after,
        }

    def dispatch(
        self, name: str, args: dict[str, Any], allow_write: bool = True
    ) -> dict[str, Any]:
        if name == "ha_call" and not allow_write:
            return {"ok": False, "error": "writes are disabled for this request"}
        if name == "ha_search":
            return self.search(str(args.get("query", "")))
        if name == "ha_get_state":
            return self.get_state(str(args.get("entity_id", "")))
        if name == "ha_call":
            extra = args.get("data")
            return self.call(
                str(args.get("domain", "")),
                str(args.get("service", "")),
                str(args.get("entity_id", "")),
                extra if isinstance(extra, dict) else None,
            )
        return {"ok": False, "error": f"unknown tool {name}"}
