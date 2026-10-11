"""Privacy controls: transcript redaction in logs and the microphone mute.

Two sources close the microphone:
- manual: `has mute [30m]`, indefinite or until a deadline;
- schedule: MUTE_SCHEDULE such as "23:00-07:00" (local time);
Manual unmute during a schedule window overrides it until the window ends.
Manual state is saved to MUTE_STATE_FILE so a restart does not reopen the mic.
"""

from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("ha_agent_speaker.privacy")


def redact(text: str | None, enabled: bool) -> str:
    """Log-safe form of a transcript or reply."""

    if enabled:
        return repr(text)
    return f"<{len(text or '')}字>"


def parse_schedule(raw: str) -> list[tuple[int, int]]:
    """"23:00-07:00,12:30-13:30" → [(1380, 420), (750, 810)] minutes of day."""

    windows: list[tuple[int, int]] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            start, end = (_minutes(x) for x in part.split("-", 1))
        except ValueError:
            raise ValueError(f"bad MUTE_SCHEDULE window {part!r}; use HH:MM-HH:MM") from None
        if start != end:
            windows.append((start, end))
    return windows


def _minutes(hhmm: str) -> int:
    hours, minutes = hhmm.strip().split(":", 1)
    h, m = int(hours), int(minutes)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(hhmm)
    return h * 60 + m


def _window_end(now: float, windows: list[tuple[int, int]]) -> float | None:
    """Epoch seconds when the active schedule window ends, or None if outside."""

    lt = time.localtime(now)
    minute = lt.tm_hour * 60 + lt.tm_min
    midnight = now - (lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec)
    for start, end in windows:
        if start < end and start <= minute < end:
            return midnight + end * 60
        if start > end and (minute >= start or minute < end):
            # Overnight window: ends today if we are past midnight, else tomorrow.
            return midnight + end * 60 + (0 if minute < end else 86400)
    return None


class MuteControl:
    def __init__(self, schedule: str = "", state_path: Path | None = None) -> None:
        self.windows = parse_schedule(schedule)
        self.state_path = state_path
        self.manual_until: float | None = None  # math.inf = until unmuted
        self.override_until = 0.0  # manual unmute inside a schedule window
        self._load()

    # ---- queries -------------------------------------------------------

    def describe(self, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        if self.manual_until is not None and now < self.manual_until:
            until = None if math.isinf(self.manual_until) else self.manual_until
            return {"muted": True, "reason": "manual", "until": until}
        end = _window_end(now, self.windows)
        if end is not None and now >= self.override_until:
            return {"muted": True, "reason": "schedule", "until": end}
        return {"muted": False, "reason": None, "until": None}

    def active(self, now: float | None = None) -> bool:
        return self.describe(now)["muted"]

    # ---- changes -------------------------------------------------------

    def mute(self, seconds: float | None = None, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.manual_until = math.inf if not seconds else now + seconds
        self.override_until = 0.0
        self._save()

    def unmute(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.manual_until = None
        end = _window_end(now, self.windows)
        self.override_until = end or 0.0
        self._save()

    # ---- persistence ---------------------------------------------------

    def _load(self) -> None:
        if not self.state_path or not self.state_path.is_file():
            return
        try:
            data = json.loads(self.state_path.read_text())
        except (OSError, ValueError) as exc:
            log.warning("ignoring unreadable mute state: %s", exc)
            return
        if data.get("forever"):
            self.manual_until = math.inf
        elif isinstance(data.get("until"), (int, float)):
            self.manual_until = float(data["until"])
        if isinstance(data.get("override_until"), (int, float)):
            self.override_until = float(data["override_until"])

    def _save(self) -> None:
        if not self.state_path:
            return
        forever = self.manual_until is not None and math.isinf(self.manual_until)
        data = {
            "forever": forever,
            "until": None if forever else self.manual_until,
            "override_until": self.override_until,
        }
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(data))
        except OSError as exc:
            # Still muted in memory; only persistence across restarts is lost.
            log.warning("cannot save mute state to %s: %s", self.state_path, exc)
