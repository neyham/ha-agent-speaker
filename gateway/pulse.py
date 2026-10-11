from __future__ import annotations

import array
import asyncio
import math
import os
import subprocess
import tempfile
import wave
from pathlib import Path


def _env(pulse_server: str) -> dict[str, str]:
    env = os.environ.copy()
    if pulse_server:
        env["PULSE_SERVER"] = pulse_server
        if pulse_server.startswith("unix:"):
            path = pulse_server.removeprefix("unix:")
            runtime = str(Path(path).parent.parent)
            env.setdefault("XDG_RUNTIME_DIR", runtime)
    return env


def record_wav(
    dest: Path,
    seconds: float,
    pulse_server: str,
    rate: int = 16000,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "parecord",
        "--rate",
        str(rate),
        "--channels",
        "1",
        "--format",
        "s16le",
        "--file-format=wav",
        str(dest),
    ]
    proc = subprocess.Popen(cmd, env=_env(pulse_server))
    try:
        proc.wait(timeout=seconds + 0.4)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
    if not dest.is_file() or dest.stat().st_size < 44:
        raise RuntimeError("parecord produced no audio (check Pulse/PipeWire)")
    return dest


def prepare_capture(pulse_server: str, source_volume: str = "", source: str = "") -> None:
    """Unmute (and optionally set gain on) the source the listener records from."""

    env = _env(pulse_server)
    target = source or "@DEFAULT_SOURCE@"
    subprocess.run(
        ["pactl", "set-source-mute", target, "0"],
        env=env,
        timeout=5,
        check=False,
    )
    if source_volume:
        subprocess.run(
            ["pactl", "set-source-volume", target, source_volume],
            env=env,
            timeout=5,
            check=False,
        )


def play_wav(path: Path, pulse_server: str) -> None:
    env = _env(pulse_server)
    subprocess.run(
        ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
        env=env,
        timeout=5,
        check=False,
    )
    cmd = ["paplay", "--volume=65536", str(path)]
    subprocess.run(cmd, check=True, env=env, timeout=60)


def default_sink(pulse_server: str) -> str:
    try:
        proc = subprocess.run(
            ["pactl", "get-default-sink"],
            env=_env(pulse_server),
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


async def play_wav_async(path: Path, pulse_server: str, timeout: float = 60.0) -> None:
    """Play without blocking the event loop (listener, /health, UI stay live)."""

    env = _env(pulse_server)
    unmute = await asyncio.create_subprocess_exec(
        "pactl", "set-sink-mute", "@DEFAULT_SINK@", "0",
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await unmute.wait()
    proc = await asyncio.create_subprocess_exec(
        "paplay", "--volume=65536", str(path),
        env=env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError("paplay timed out")
    if proc.returncode != 0:
        raise RuntimeError(f"paplay failed: {err.decode(errors='replace').strip()}")


def ack_chime_wav() -> Path:
    """Write a short non-speech acknowledgement that Whisper cannot prepend."""

    rate = 16000
    duration = 0.11
    count = int(rate * duration)
    samples = array.array("h")
    for i in range(count):
        # Gentle attack/release avoids a click on the built-in speakers.
        edge = min(1.0, i / 160.0, (count - i - 1) / 160.0)
        value = int(6500 * max(0.0, edge) * math.sin(2 * math.pi * 880 * i / rate))
        samples.append(value)
    wav = tmp_wav()
    pcm_to_wav(samples.tobytes(), wav, rate=rate)
    return wav


def pcm_to_wav(
    pcm: bytes,
    dest: Path,
    rate: int,
    channels: int = 1,
    width: int = 2,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(width)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return dest


def wav_pcm16_mono(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as wf:
        rate = wf.getframerate()
        channels = wf.getnchannels()
        width = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if width != 2:
        raise RuntimeError(f"need 16-bit wav, got width={width}")
    if channels == 2:
        stereo = array.array("h")
        stereo.frombytes(frames)
        mono = array.array("h", (stereo[i] // 2 + stereo[i + 1] // 2 for i in range(0, len(stereo), 2)))
        frames = mono.tobytes()
    elif channels != 1:
        raise RuntimeError(f"unsupported channels={channels}")
    return frames, rate


def tmp_wav(suffix: str = ".wav") -> Path:
    fd, name = tempfile.mkstemp(prefix="ha-agent-speaker-", suffix=suffix)
    os.close(fd)
    return Path(name)
