from __future__ import annotations

import contextlib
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

from gateway.events import EventBus
from gateway.listener import _ack_only, _handle_utterance, _prompt_retry
from gateway.pipeline import Busy, Pipeline, RETRIES_PER_WAKE


class FakePipe:
    def __init__(self) -> None:
        self.last_wake_ack = 0.0
        self.command_until = 0.0
        self.acks = 0
        self.spoken: list[str] = []
        self.busy = False
        self.bus = EventBus()
        self.retry_left = 0

    def log_text(self, text: str | None) -> str:
        return repr(text)

    @contextlib.asynccontextmanager
    async def exclusive(self):
        if self.busy:
            raise Busy("busy")
        self.busy = True
        try:
            yield
        finally:
            self.busy = False

    def start_session(self) -> None:
        self.retry_left = RETRIES_PER_WAKE

    def take_retry(self) -> bool:
        if self.retry_left <= 0:
            return False
        self.retry_left -= 1
        return True

    def close_command_window(self) -> None:
        self.command_until = 0.0

    def settle(self) -> None:
        pass

    async def transcribe_file(self, path) -> str:
        return "字幕by索兰娅"

    async def turn_after_stt(self, transcript: str, **kwargs) -> dict:
        return {"skipped": True, "reason": "asr_hallucination", "speech": ""}

    def open_command_window(self, seconds: float = 8.0) -> None:
        self.command_until = max(self.command_until, time.monotonic() + seconds)

    async def acknowledge(self, play: bool = True) -> None:
        self.acks += int(play)

    async def speak(self, text: str, play: bool = True) -> dict[str, str]:
        self.spoken.append(text)
        return {"wav": "/tmp/ha-agent-speaker-nonexistent-test.wav"}


class StateMachineTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_unusable_speech_retries_once_then_stops(self) -> None:
        # Regression: echo/noise → "没听清" → reopen → echo … looped forever.
        pipe = FakePipe()
        await _ack_only(pipe, {})  # type: ignore[arg-type]
        pcm = b"\x00\x00" * 16000
        await _handle_utterance(pipe, pcm, {}, already_woke=True)  # type: ignore[arg-type]
        self.assertEqual(pipe.spoken, ["没听清，请再说一遍"])
        self.assertGreater(pipe.command_until, time.monotonic())
        await _handle_utterance(pipe, pcm, {}, already_woke=True)  # type: ignore[arg-type]
        self.assertEqual(pipe.spoken, ["没听清，请再说一遍"])
        self.assertEqual(pipe.command_until, 0.0)

    async def test_stalled_stt_is_spoken_not_silent(self) -> None:
        import asyncio

        pipe = FakePipe()

        async def stall(path):
            raise asyncio.TimeoutError()

        pipe.transcribe_file = stall  # type: ignore[assignment]
        pipe.open_command_window()
        await _handle_utterance(pipe, b"\x00\x00" * 16000, {}, already_woke=True)  # type: ignore[arg-type]
        self.assertEqual(pipe.spoken, ["我这边有点卡，请稍后再试。"])
        self.assertEqual(pipe.command_until, 0.0)

    async def test_busy_pipe_drops_wake_without_ack(self) -> None:
        pipe = FakePipe()
        pipe.busy = True
        state: dict = {}
        await _ack_only(pipe, state)  # type: ignore[arg-type]
        self.assertEqual(pipe.acks, 0)
        self.assertNotIn("last_result", state)

    async def test_echo_matching_is_exact_not_substring(self) -> None:
        pipe = object.__new__(Pipeline)
        pipe.last_spoken = "好的，已经打开书房灯"
        self.assertTrue(pipe.is_echo("好的，已经打开书房灯"))
        self.assertFalse(pipe.is_echo("打开书房灯"))


class HallucinationFilterTests(unittest.TestCase):
    def test_subtitle_credits_are_rejected_but_real_speech_passes(self) -> None:
        from gateway.filter import is_hallucination

        for text in ("字幕by索兰娅", "請不吝點讚 訂閱 轉發 打賞支持明鏡與點點欄目", "谢谢观看！", "感謝觀看"):
            with self.subTest(text=text):
                self.assertTrue(is_hallucination(text))
        for text in ("打开书房灯", "谢谢", "今天天气怎么样", "字幕太小了"):
            with self.subTest(text=text):
                self.assertFalse(is_hallucination(text))


if __name__ == "__main__":
    unittest.main()
