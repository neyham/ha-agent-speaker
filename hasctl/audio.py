"""Host PipeWire/PulseAudio helpers via pactl/parecord/paplay."""

from __future__ import annotations

import array
import json
import math
import os
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Device:
    name: str
    description: str
    state: str = ""
    is_default: bool = False
    is_monitor: bool = False


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


def available() -> bool:
    return shutil.which("pactl") is not None


def pactl(*args: str, timeout: float = 5.0) -> str:
    proc = subprocess.run(
        ["pactl", *args], capture_output=True, text=True, timeout=timeout, env=_env()
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"pactl {' '.join(args)} failed")
    return proc.stdout


def info() -> dict[str, str]:
    out: dict[str, str] = {}
    for row in pactl("info").splitlines():
        if ":" in row:
            key, value = row.split(":", 1)
            out[key.strip()] = value.strip()
    return out


def _devices(kind: str) -> list[Device]:
    default_key = "Default Source" if kind == "sources" else "Default Sink"
    try:
        default = info().get(default_key, "")
    except RuntimeError:
        default = ""
    devices: list[Device] = []
    try:
        rows = json.loads(pactl("-f", "json", "list", kind))
        for row in rows:
            name = row.get("name", "")
            devices.append(
                Device(
                    name=name,
                    description=row.get("description") or name,
                    state=str(row.get("state", "")).lower(),
                    is_default=name == default,
                    is_monitor=bool(row.get("monitor_of_sink")) and row.get("monitor_of_sink") != "n/a"
                    or name.endswith(".monitor"),
                )
            )
        return devices
    except (RuntimeError, ValueError):
        pass
    for row in pactl("list", "short", kind).splitlines():
        parts = row.split("\t")
        if len(parts) < 2:
            continue
        name = parts[1]
        devices.append(
            Device(
                name=name,
                description=name,
                state=parts[-1].lower() if len(parts) > 4 else "",
                is_default=name == default,
                is_monitor=name.endswith(".monitor"),
            )
        )
    return devices


def sources(include_monitors: bool = False) -> list[Device]:
    return [d for d in _devices("sources") if include_monitors or not d.is_monitor]


def sinks() -> list[Device]:
    return _devices("sinks")


def source_muted(name: str) -> bool | None:
    try:
        out = pactl("get-source-mute", name or "@DEFAULT_SOURCE@")
    except RuntimeError:
        return None
    return "yes" in out.lower()


def record(seconds: float, source: str = "") -> Path:
    fd, name = tempfile.mkstemp(prefix="has-mic-", suffix=".wav")
    os.close(fd)
    path = Path(name)
    cmd = ["parecord", "--rate=16000", "--channels=1", "--format=s16le", "--file-format=wav"]
    if source:
        cmd.append(f"--device={source}")
    cmd.append(str(path))
    proc = subprocess.Popen(cmd, env=_env(), stderr=subprocess.PIPE)
    try:
        proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        proc.terminate()
        proc.wait(timeout=3)
    return path


def play(path: Path) -> None:
    subprocess.run(["paplay", str(path)], env=_env(), check=True, timeout=60)


def levels(path: Path) -> dict[str, float]:
    """RMS / peak of a 16-bit WAV, in the same s16 units the gateway logs."""

    with wave.open(str(path), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    samples = array.array("h")
    samples.frombytes(frames[: len(frames) // 2 * 2])
    if not samples:
        return {"floor": 0.0, "rms": 0.0, "peak": 0.0, "clipped": 0.0}
    window = 480  # 30 ms at 16 kHz, like the listener
    rms_values = []
    for i in range(0, len(samples) - window + 1, window):
        chunk = samples[i : i + window]
        rms_values.append(math.sqrt(sum(x * x for x in chunk) / window))
    clipped = sum(1 for x in samples if abs(x) >= 32000) / len(samples)
    rms_values.sort()
    return {
        "floor": round(rms_values[len(rms_values) // 5], 1) if rms_values else 0.0,
        "rms": round(math.sqrt(sum(x * x for x in samples) / len(samples)), 1),
        "peak": round(rms_values[-1], 1) if rms_values else 0.0,
        "clipped": round(clipped * 100, 2),
    }


def chime() -> Path:
    rate = 16000
    count = int(rate * 0.25)
    samples = array.array("h")
    for i in range(count):
        edge = min(1.0, i / 200.0, (count - i - 1) / 200.0)
        freq = 660 if i < count // 2 else 880
        samples.append(int(7000 * max(0.0, edge) * math.sin(2 * math.pi * freq * i / rate)))
    fd, name = tempfile.mkstemp(prefix="has-chime-", suffix=".wav")
    os.close(fd)
    with wave.open(name, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(samples.tobytes())
    return Path(name)
