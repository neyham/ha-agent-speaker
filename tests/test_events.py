from __future__ import annotations

import time
import unittest

from gateway.events import EventBus
from gateway.llm import Conversation


class EventBusTests(unittest.IsolatedAsyncioTestCase):
    async def test_subscribers_receive_events_and_backlog_is_bounded(self) -> None:
        bus = EventBus(history=2, backlog=3)
        queue = bus.subscribe()
        for i in range(5):
            bus.emit("tick", n=i)
        self.assertEqual([e["n"] for e in bus.events], [2, 3, 4])
        self.assertEqual(queue.qsize(), 5)
        bus.unsubscribe(queue)
        bus.emit("tick", n=99)
        self.assertEqual(queue.qsize(), 5)

    async def test_since_returns_only_newer_events(self) -> None:
        bus = EventBus()
        first = bus.emit("a")
        bus.emit("b")
        self.assertEqual([e["type"] for e in bus.since(first["id"])], ["b"])

    async def test_transient_events_are_not_kept(self) -> None:
        bus = EventBus()
        queue = bus.subscribe()
        bus.transient("level", rms=1.0)
        self.assertEqual(len(bus.events), 0)
        self.assertEqual((await queue.get())["type"], "level")

    async def test_state_change_is_deduplicated(self) -> None:
        bus = EventBus()
        bus.set_state("idle")
        bus.set_state("idle")
        self.assertEqual(sum(1 for e in bus.events if e["type"] == "state"), 1)

    async def test_turn_history_keeps_latest(self) -> None:
        bus = EventBus(history=2)
        for text in ("一", "二", "三"):
            bus.add_turn({"transcript": text})
        self.assertEqual([t["transcript"] for t in bus.turns], ["二", "三"])


class ConversationTests(unittest.TestCase):
    def test_recent_turns_are_replayed_in_order(self) -> None:
        conv = Conversation(ttl=60, max_turns=2)
        now = time.monotonic()
        conv.remember("空调开到26度", "好，26度。", now)
        conv.remember("再高一点", "调到27度了。", now + 1)
        conv.remember("现在几度", "27度。", now + 2)
        msgs = conv.messages(now + 3)
        self.assertEqual([m["content"] for m in msgs], ["再高一点", "调到27度了。", "现在几度", "27度。"])

    def test_context_expires_as_a_whole(self) -> None:
        conv = Conversation(ttl=60, max_turns=4)
        now = time.monotonic()
        conv.remember("打开书房灯", "开了。", now)
        self.assertEqual(conv.messages(now + 61), [])
        self.assertEqual(len(conv), 0)

    def test_turns_keep_tool_calls_and_bound_tool_results(self) -> None:
        conv = Conversation(ttl=60, max_turns=2)
        turn = [
            {"role": "user", "content": "关灯"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function",
             "function": {"name": "ha_call", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "x" * 5000},
            {"role": "assistant", "content": "关了。"},
        ]
        conv.remember_turn(turn)
        msgs = conv.messages()
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant", "tool", "assistant"])
        self.assertIn("tool_calls", msgs[1])
        self.assertLess(len(msgs[2]["content"]), 1000)

    def test_disabled_memory_keeps_nothing(self) -> None:
        conv = Conversation(ttl=60, max_turns=0)
        conv.remember("a", "b")
        self.assertEqual(conv.messages(), [])


if __name__ == "__main__":
    unittest.main()
