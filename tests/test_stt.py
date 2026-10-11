from __future__ import annotations

import asyncio
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from gateway import pipeline as pipeline_mod
from gateway.config import Settings
from gateway.pipeline import Pipeline
from gateway.stt_local import get_stt, stt_status
from hasctl.doctor import container_names


def _wav(path: Path, rate: int = 16000) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * (rate // 10))
    return path


class FakeStt:
    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.calls: list[int] = []

    def transcribe(self, pcm: bytes, rate: int = 16000) -> str:
        import time

        time.sleep(self.delay)
        self.calls.append(rate)
        return "打开次卧空调"


class EngineDispatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.wav = _wav(Path(self.tmp.name) / "a.wav")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _pipe(self, **kw) -> Pipeline:
        return Pipeline(Settings(mute_state_file=Path(self.tmp.name) / "mute.json", **kw))

    def test_default_engine_is_in_process_sensevoice(self) -> None:
        fake = FakeStt()
        pipe = self._pipe()
        self.assertEqual(pipe.settings.stt_engine, "sensevoice")
        with mock.patch.object(pipeline_mod, "get_stt", return_value=fake), \
             mock.patch.object(pipeline_mod, "transcribe_pcm") as whisper:
            text = asyncio.run(pipe.transcribe_file(self.wav))
        self.assertEqual(text, "打开次卧空调")
        self.assertEqual(fake.calls, [16000])
        whisper.assert_not_called()

    def test_whisper_engine_uses_wyoming(self) -> None:
        pipe = self._pipe(stt_engine="whisper")

        async def fake_whisper(uri, pcm, rate, language="zh", timeout=0):
            return "whisper"

        with mock.patch.object(pipeline_mod, "transcribe_pcm", side_effect=fake_whisper) as whisper, \
             mock.patch.object(pipeline_mod, "get_stt") as local:
            self.assertEqual(asyncio.run(pipe.transcribe_file(self.wav)), "whisper")
        self.assertEqual(whisper.call_args.args[0], pipe.settings.whisper_uri)
        local.assert_not_called()

    def test_stalled_local_stt_times_out(self) -> None:
        pipe = self._pipe(stt_timeout=0.05)
        with mock.patch.object(pipeline_mod, "get_stt", return_value=FakeStt(delay=0.5)):
            with self.assertRaises(asyncio.TimeoutError):
                asyncio.run(pipe.transcribe_file(self.wav))


class ModelLoadTests(unittest.TestCase):
    def test_missing_model_is_a_clear_error(self) -> None:
        try:
            import sherpa_onnx  # noqa: F401
        except ImportError:
            self.skipTest("sherpa-onnx not installed")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError) as ctx:
                get_stt(Path(tmp), "zh", 1)
        self.assertIn("STT model not loaded", str(ctx.exception))
        self.assertFalse(stt_status()["loaded"])


class ContainerListTests(unittest.TestCase):
    def test_whisper_container_only_when_selected(self) -> None:
        self.assertEqual(container_names({}), ("piper", "gateway"))
        self.assertEqual(container_names({"STT_ENGINE": "whisper"}), ("whisper", "piper", "gateway"))


if __name__ == "__main__":
    unittest.main()
