from __future__ import annotations

import time
import sys
import types
import unittest

# Unit-test the state machine without requiring the runtime Wyoming package on
# the repository-checking host. These functions are never called in this file.
wyoming_stub = types.ModuleType("gateway.wyoming_io")
wyoming_stub.synthesize = None  # type: ignore[attr-defined]
wyoming_stub.transcribe_pcm = None  # type: ignore[attr-defined]
sys.modules.setdefault("gateway.wyoming_io", wyoming_stub)

from gateway import listener
from gateway.listener import _ack_only, _prompt_retry
from gateway.pipeline import Pipeline


class FakePipe:
    def __init__(self) -> None:
        self.last_wake_ack = 0.0
        self.command_until = 0.0
        self.acks = 0
        self.spoken: list[str] = []

    def open_command_window(self, seconds: float = 8.0) -> None:
        self.command_until = max(self.command_until, time.monotonic() + seconds)

    async def acknowledge(self, play: bool = True) -> None:
        self.acks += int(play)

    async def speak(self, text: str, play: bool = True) -> dict[str, str]:
        self.spoken.append(text)
        return {"wav": "/tmp/ha-agent-speaker-nonexistent-test.wav"}


class StateMachineTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        listener._busy = False

    async def asyncTearDown(self) -> None:
        listener._busy = False

    async def test_first_wake_acknowledges_and_opens_listening(self) -> None:
        pipe = FakePipe()
        state: dict = {}
        await _ack_only(pipe, state)  # type: ignore[arg-type]
        self.assertEqual(pipe.acks, 1)
        self.assertGreater(pipe.command_until, time.monotonic())
        self.assertEqual(state["last_result"]["reason"], "wake_only")

    async def test_repeat_wake_is_silent_but_reopens_listening(self) -> None:
        pipe = FakePipe()
        pipe.last_wake_ack = time.monotonic()
        state: dict = {}
        await _ack_only(pipe, state)  # type: ignore[arg-type]
        self.assertEqual(pipe.acks, 0)
        self.assertGreater(pipe.command_until, time.monotonic())
        self.assertEqual(
            state["last_result"]["reason"],
            "wake_debounce_listening",
        )

    async def test_retry_prompt_reopens_listening_after_playback(self) -> None:
        pipe = FakePipe()
        result = {"skipped": True}
        await _prompt_retry(pipe, result)  # type: ignore[arg-type]
        self.assertEqual(pipe.spoken, ["没听清，请再说一遍"])
        self.assertGreater(pipe.command_until, time.monotonic())
        self.assertEqual(result["reason"], "stt_unusable")

    async def test_echo_matching_is_exact_not_substring(self) -> None:
        pipe = object.__new__(Pipeline)
        pipe.last_spoken = "好的，已经打开书房灯"
        self.assertTrue(pipe.is_echo("好的，已经打开书房灯"))
        self.assertFalse(pipe.is_echo("打开书房灯"))


if __name__ == "__main__":
    unittest.main()
