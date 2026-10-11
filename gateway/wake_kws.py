"""Dedicated keyword spotter (LVA-style). Whisper is not the wake engine."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger("ha_agent_speaker.kws")

TARGET_RATE = 16000


def _s16_to_f32(pcm: bytes) -> np.ndarray:
    if not pcm:
        return np.zeros((0,), dtype=np.float32)
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def _resample_s16(pcm: bytes, src_rate: int, dst_rate: int = TARGET_RATE) -> bytes:
    if src_rate == dst_rate or not pcm:
        return pcm
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    n = max(1, int(round(len(x) * dst_rate / src_rate)))
    t = np.linspace(0.0, 1.0, num=len(x), endpoint=False)
    t2 = np.linspace(0.0, 1.0, num=n, endpoint=False)
    y = np.interp(t2, t, x)
    return np.clip(y, -32768, 32767).astype(np.int16).tobytes()


class SherpaKws:
    def __init__(
        self,
        model_dir: Path,
        keywords_file: Path,
        threshold: float = 0.04,
        num_threads: int = 1,
    ):
        import sherpa_onnx

        model_dir = Path(model_dir)
        keywords_file = Path(keywords_file)
        encoder = model_dir / "encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
        decoder = model_dir / "decoder-epoch-12-avg-2-chunk-16-left-64.onnx"
        joiner = model_dir / "joiner-epoch-12-avg-2-chunk-16-left-64.onnx"
        tokens = model_dir / "tokens.txt"
        if not tokens.is_file():
            raise FileNotFoundError(tokens)
        for p in (encoder, decoder, joiner, keywords_file):
            if not p.is_file():
                raise FileNotFoundError(p)
        self._spotter = sherpa_onnx.KeywordSpotter(
            tokens=str(tokens),
            encoder=str(encoder),
            decoder=str(decoder),
            joiner=str(joiner),
            # One thread: the 3.3M model needs no pool, and onnxruntime pool
            # workers spin-wait, burning a full core each while idle.
            num_threads=max(1, num_threads),
            sample_rate=TARGET_RATE,
            feature_dim=80,
            max_active_paths=4,
            keywords_file=str(keywords_file),
            keywords_score=1.0,
            keywords_threshold=threshold,
            num_trailing_blanks=4,
            provider="cpu",
        )
        self._stream = self._spotter.create_stream()
        log.info("kws loaded from %s keywords=%s thresh=%s", model_dir, keywords_file, threshold)

    def reset(self) -> None:
        self._stream = self._spotter.create_stream()

    def _decode(self, stream) -> str | None:
        while self._spotter.is_ready(stream):
            self._spotter.decode_stream(stream)
        result = self._spotter.get_result(stream)
        if not result:
            return None
        self._spotter.reset_stream(stream)
        text = getattr(result, "keyword", None) or str(result)
        text = str(text).strip()
        if "/" in text:
            text = text.split("/", 1)[0]
        if not text:
            return None
        log.info("kws hit %r", text)
        return text

    def push(self, pcm: bytes, rate: int = TARGET_RATE) -> str | None:
        # Preserve stable gain across the streaming KWS input. Per-window peak
        # normalization pumps quiet-room noise and cannot recover clipped audio.
        pcm = _resample_s16(pcm, rate, TARGET_RATE)
        samples = _s16_to_f32(pcm)
        if samples.size == 0:
            return None
        self._stream.accept_waveform(TARGET_RATE, samples)
        return self._decode(self._stream)

    def detect_all(self, pcm: bytes, rate: int = TARGET_RATE) -> list[str]:
        """Offline check on a private stream. Does not touch the live mic stream."""
        pcm = _resample_s16(pcm, rate, TARGET_RATE)
        stream = self._spotter.create_stream()
        hits: list[str] = []
        step = TARGET_RATE * 2 // 10  # 100ms of s16le
        for i in range(0, max(len(pcm), 1), max(step, 2)):
            samples = _s16_to_f32(pcm[i : i + step])
            if samples.size == 0:
                continue
            stream.accept_waveform(TARGET_RATE, samples)
            hit = self._decode(stream)
            if hit:
                hits.append(hit)
                stream = self._spotter.create_stream()
        stream.accept_waveform(TARGET_RATE, np.zeros(int(TARGET_RATE * 0.5), dtype=np.float32))
        hit = self._decode(stream)
        if hit:
            hits.append(hit)
        return hits


_singleton: SherpaKws | None = None
_load_error: str | None = None


def get_kws(settings: Any) -> SherpaKws | None:
    global _singleton, _load_error
    if _singleton is not None:
        return _singleton
    model_dir = Path(getattr(settings, "kws_model_dir", "/app/kws/model"))
    keywords = Path(getattr(settings, "kws_keywords", "/app/kws/keywords.txt"))
    try:
        _singleton = SherpaKws(
            model_dir, keywords, num_threads=int(getattr(settings, "kws_threads", 1))
        )
        _load_error = None
        return _singleton
    except Exception as exc:
        _load_error = str(exc)
        log.exception("kws unavailable: %s", exc)
        return None


def kws_status() -> dict[str, Any]:
    return {
        "loaded": _singleton is not None,
        "error": _load_error,
    }
