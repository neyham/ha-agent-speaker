from __future__ import annotations

from collections import deque


class NoiseTracker:
    """Estimate ambient energy without letting short speech spikes dominate."""

    def __init__(self, max_frames: int = 400, percentile: float = 0.2) -> None:
        self._values: deque[float] = deque(maxlen=max_frames)
        self.percentile = percentile

    def update(self, rms: float) -> None:
        if rms > 0:
            self._values.append(float(rms))

    @property
    def floor(self) -> float:
        if not self._values:
            return 0.0
        ordered = sorted(self._values)
        index = min(len(ordered) - 1, int((len(ordered) - 1) * self.percentile))
        return ordered[index]


def start_threshold(noise_floor: float) -> float:
    """Speech start threshold in the same s16 RMS domain as the microphone."""

    return max(700.0, min(12000.0, noise_floor * 1.25 + 150.0))


def end_threshold(noise_floor: float, speech_start_threshold: float) -> float:
    """Use startup calibration; ignore single-frame speech/onset spikes."""

    target = max(350.0, noise_floor * 1.25, speech_start_threshold * 0.92)
    return min(speech_start_threshold * 0.98, target)
