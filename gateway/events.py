"""In-process event bus: live state, recent turns, and SSE fan-out.

Everything here is in memory only. Restarting the gateway clears history; no
transcript is written to disk. With history=0 nothing that carries user text
is kept at all: live viewers still see it, but the backlog drops it.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from collections import deque
from typing import Any

STATES = (
    "starting",
    "idle",
    "listening",
    "transcribing",
    "thinking",
    "speaking",
    "muted",
    "error",
)

# Event types that are only about what was said or answered.
TEXT_EVENTS = {"turn", "transcript", "skip"}
# Fields on other events that can carry user text or tool arguments
# (state "thinking"/"speaking" carry text; tool events carry args).
TEXT_FIELDS = {"text", "transcript", "speech", "args"}


class EventBus:
    def __init__(self, history: int = 50, backlog: int = 300) -> None:
        self.state = "starting"
        self.state_since = time.time()
        self._seq = itertools.count(1)
        self.keep_text = history > 0
        self.events: deque[dict[str, Any]] = deque(maxlen=backlog)
        self.turns: deque[dict[str, Any]] = deque(maxlen=max(history, 0))
        self._subs: set[asyncio.Queue[dict[str, Any]]] = set()

    def _fanout(self, event: dict[str, Any]) -> None:
        for queue in list(self._subs):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                # A stalled browser tab must never block the voice loop.
                pass

    def emit(self, kind: str, **data: Any) -> dict[str, Any]:
        event = {"id": next(self._seq), "ts": time.time(), "type": kind, **data}
        if self.keep_text:
            self.events.append(event)
        elif kind not in TEXT_EVENTS:
            self.events.append({k: v for k, v in event.items() if k not in TEXT_FIELDS})
        self._fanout(event)
        return event

    def transient(self, kind: str, **data: Any) -> None:
        """High-rate data (mic level) for live viewers; never kept in backlog."""

        if self._subs:
            self._fanout({"id": 0, "ts": time.time(), "type": kind, **data})

    def set_state(self, state: str, **data: Any) -> None:
        if state == self.state and not data:
            return
        self.state = state
        self.state_since = time.time()
        self.emit("state", state=state, **data)

    def add_turn(self, turn: dict[str, Any]) -> dict[str, Any]:
        turn = {"ts": time.time(), **turn}
        if self.keep_text:
            self.turns.append(turn)
        self.emit("turn", turn=turn)
        return turn

    def since(self, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        rows = [event for event in self.events if event["id"] > after]
        return rows[-limit:]

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subs.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subs.discard(queue)

