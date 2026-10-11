from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from gateway.events import EventBus
from gateway.privacy import MuteControl, parse_schedule, redact


def at(hour: int, minute: int = 0) -> float:
    """Epoch seconds for a fixed local date and time."""
    return time.mktime((2026, 10, 11, hour, minute, 0, 0, 0, -1))


class RedactTests(unittest.TestCase):
    def test_logs_only_length_by_default(self) -> None:
        self.assertEqual(redact("打开空调", False), "<4字>")
        self.assertNotIn("空调", redact("打开空调", False))
        self.assertEqual(redact(None, False), "<0字>")

    def test_opt_in_shows_text(self) -> None:
        self.assertIn("空调", redact("打开空调", True))


class ScheduleTests(unittest.TestCase):
    def test_parse(self) -> None:
        self.assertEqual(parse_schedule("23:00-07:00, 12:30-13:30"), [(1380, 420), (750, 810)])
        self.assertEqual(parse_schedule(""), [])
        with self.assertRaises(ValueError):
            parse_schedule("23-7")
        with self.assertRaises(ValueError):
            parse_schedule("25:00-07:00")

    def test_overnight_window(self) -> None:
        mute = MuteControl("23:00-07:00")
        self.assertFalse(mute.active(at(22, 59)))
        self.assertTrue(mute.active(at(23, 0)))
        self.assertTrue(mute.active(at(3, 0)))
        self.assertFalse(mute.active(at(7, 0)))
        state = mute.describe(at(23, 30))
        self.assertEqual(state["reason"], "schedule")
        self.assertEqual(time.localtime(state["until"]).tm_hour, 7)
        self.assertEqual(state["until"] - at(23, 30), 7.5 * 3600)

    def test_unmute_overrides_only_the_current_window(self) -> None:
        mute = MuteControl("23:00-07:00")
        mute.unmute(now=at(23, 30))
        self.assertFalse(mute.active(at(23, 45)))
        self.assertFalse(mute.active(at(6, 59) + 86400))
        # The next night mutes again.
        self.assertTrue(mute.active(at(23, 30) + 86400))


class ManualMuteTests(unittest.TestCase):
    def test_timed_mute_expires(self) -> None:
        mute = MuteControl()
        mute.mute(1800, now=at(12))
        self.assertTrue(mute.active(at(12, 29)))
        self.assertEqual(mute.describe(at(12, 1))["until"], at(12, 30))
        self.assertFalse(mute.active(at(12, 30)))

    def test_indefinite_mute_survives_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "mute.json"
            MuteControl(state_path=path).mute()
            again = MuteControl(state_path=path)
            self.assertTrue(again.active())
            self.assertIsNone(again.describe()["until"])
            again.unmute()
            self.assertFalse(MuteControl(state_path=path).active())

    def test_manual_mute_beats_schedule_override(self) -> None:
        mute = MuteControl("23:00-07:00")
        mute.unmute(now=at(23, 10))
        mute.mute(now=at(23, 20))
        self.assertTrue(mute.active(at(23, 30)))

    def test_unreadable_state_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mute.json"
            path.write_text("{not json")
            self.assertFalse(MuteControl(state_path=path).active())


class HistoryOffTests(unittest.TestCase):
    def test_zero_history_keeps_no_text(self) -> None:
        bus = EventBus(history=0)
        queue = bus.subscribe()
        bus.emit("transcript", text="打开空调")
        bus.add_turn({"transcript": "打开空调", "speech": "好的"})
        bus.emit("state", state="idle")
        self.assertEqual(list(bus.turns), [])
        self.assertEqual([e["type"] for e in bus.since(0)], ["state"])
        # Live viewers still see the turn as it happens.
        self.assertEqual(queue.qsize(), 3)


if __name__ == "__main__":
    unittest.main()
