"""In-process speech recognition with sherpa-onnx SenseVoice.

Default STT engine. On a laptop CPU it was ~7x faster than Whisper small and
had less than half the character error rate on Chinese household commands
(clean, noisy, and far-field). Whisper stays available as STT_ENGINE=whisper.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import numpy as np

log = logging.getLogger("ha_agent_speaker.stt")

RATE = 16000
# SenseVoice languages; "auto" detects per utterance.
LANGUAGES = {"auto", "zh", "en", "ja", "ko", "yue"}


class SenseVoiceStt:
    def __init__(self, model_dir: Path, language: str = "zh", num_threads: int = 2) -> None:
        import sherpa_onnx

        model_dir = Path(model_dir)
        model = model_dir / "model.int8.onnx"
        if not model.is_file():
            model = model_dir / "model.onnx"
        tokens = model_dir / "tokens.txt"
        for path in (model, tokens):
            if not path.is_file():
                raise FileNotFoundError(path)
        language = language if language in LANGUAGES else "auto"
        self._rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model),
            tokens=str(tokens),
            num_threads=max(1, num_threads),
            language=language,
            use_itn=True,
        )
        # One recognizer, one decode at a time: turns are already serialized,
        # but selftest and the listener must never race on it.
        self._lock = threading.Lock()
        log.info("stt loaded: SenseVoice %s language=%s", model.name, language)

    def transcribe(self, pcm: bytes, rate: int = RATE) -> str:
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        if rate != RATE and samples.size:
            n = int(round(samples.size * RATE / rate))
            samples = np.interp(
                np.linspace(0, samples.size, n, endpoint=False),
                np.arange(samples.size),
                samples,
            ).astype(np.float32)
        if samples.size == 0:
            return ""
        with self._lock:
            stream = self._rec.create_stream()
            stream.accept_waveform(RATE, samples)
            self._rec.decode_stream(stream)
            return stream.result.text.strip()


_stt: SenseVoiceStt | None = None
_error: str | None = None
_load_lock = threading.Lock()


def get_stt(model_dir: Path, language: str, num_threads: int) -> SenseVoiceStt:
    """Load once. Raises RuntimeError with the reason if the model is missing."""

    global _stt, _error
    with _load_lock:
        if _stt is None:
            try:
                _stt = SenseVoiceStt(model_dir, language, num_threads)
                _error = None
            except Exception as exc:  # missing files, bad model
                _error = f"{type(exc).__name__}: {exc}"
                raise RuntimeError(f"STT model not loaded: {_error}") from exc
    return _stt


def stt_status() -> dict:
    return {"loaded": _stt is not None, "error": _error}
