from __future__ import annotations

import array
import asyncio
from collections import deque
import logging
import math
from pathlib import Path
import time
from typing import Any

from .config import Settings
from .pipeline import Pipeline
from .pulse import _env, pcm_to_wav, prepare_capture, tmp_wav
from .wake_kws import get_kws, kws_status
from .vad import NoiseTracker, end_threshold, start_threshold

log = logging.getLogger("ha_agent_speaker.listener")

RATE = 16000
WIDTH = 2
CHANNELS = 1
CHUNK_MS = 30
CHUNK_SAMPLES = RATE * CHUNK_MS // 1000
CHUNK_BYTES = CHUNK_SAMPLES * WIDTH * CHANNELS
CMD_MAX_SECONDS = 5.5
CMD_MIN_SECONDS = 0.30
CMD_PRE_ROLL_SECONDS = 0.42
CMD_PRE_ROLL_CHUNKS = max(1, int(CMD_PRE_ROLL_SECONDS * 1000 / CHUNK_MS))
CMD_END_SILENCE = max(6, int(0.70 * 1000 / CHUNK_MS))
KWS_MS = 160
KWS_BYTES = RATE * WIDTH * KWS_MS // 1000
_busy = False

status: dict[str, Any] = {
    "running": False,
    "muted": False,
    "rms": 0.0,
    "noise_floor": 0.0,
    "speech_threshold": 0.0,
    "last_speech_at": None,
    "last_transcript": None,
    "last_result": None,
    "last_wake": None,
    "utterances": 0,
    "wakes": 0,
    "kws": {},
}


def _rms(chunk: bytes) -> float:
    if len(chunk) < 2:
        return 0.0
    n = len(chunk) // 2
    samples = array.array("h")
    samples.frombytes(chunk[: n * 2])
    if not samples:
        return 0.0
    acc = 0
    for x in samples:
        acc += x * x
    return math.sqrt(acc / len(samples))


async def _parecord(settings: Settings) -> asyncio.subprocess.Process:
    env = _env(settings.pulse_server)
    cmd = [
        "parecord",
        "--rate",
        str(RATE),
        "--channels",
        "1",
        "--format",
        "s16le",
        "--raw",
    ]
    if settings.pulse_source:
        cmd.extend(["--device", settings.pulse_source])
    return await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )


async def _stop_parecord(proc: asyncio.subprocess.Process | None) -> None:
    if proc is None or proc.returncode is not None:
        return
    proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()


async def run_listener(pipe: Pipeline, settings: Settings) -> None:
    status["running"] = True
    log.info("listener started (KWS wake, Whisper after)")
    while True:
        proc: asyncio.subprocess.Process | None = None
        try:
            kws = get_kws(settings)
            status["kws"] = kws_status()
            if kws is None:
                log.error("KWS not loaded; retry in 5s")
                await asyncio.sleep(5)
                continue
            # Set the hardware gain before capture so old clipped frames do not
            # poison the rolling noise estimate during startup.
            prepare_capture(settings.pulse_server, settings.pulse_source_volume)
            proc = await _parecord(settings)
            assert proc.stdout is not None
            log.info("parecord pid=%s source=%s", proc.pid, settings.pulse_source or "default")
            kws.reset()
            cmd_active = False
            capture = bytearray()
            silence_chunks = 0
            command_end_threshold = 0.0
            buf = bytearray()
            kws_buf = bytearray()
            pre_roll: deque[bytes] = deque(maxlen=CMD_PRE_ROLL_CHUNKS)
            noise = NoiseTracker()
            was_muted = False
            loud = False
            quiet_chunks = 0
            while True:
                chunk = await proc.stdout.read(CHUNK_BYTES)
                if not chunk:
                    raise RuntimeError("parecord stdout closed")
                buf.extend(chunk)
                while len(buf) >= CHUNK_BYTES:
                    frame = bytes(buf[:CHUNK_BYTES])
                    del buf[:CHUNK_BYTES]
                    rms = _rms(frame)
                    status["rms"] = round(rms, 1)
                    muted = pipe.should_mute or _busy
                    status["muted"] = muted
                    now = time.monotonic()
                    listening_cmd = now < pipe.command_until
                    if muted:
                        if not was_muted:
                            kws.reset()
                            kws_buf.clear()
                            was_muted = True
                        continue
                    was_muted = False
                    if not cmd_active and not listening_cmd:
                        noise.update(rms)
                    floor = noise.floor
                    threshold = start_threshold(floor)
                    status["noise_floor"] = round(floor, 1)
                    status["speech_threshold"] = round(threshold, 1)
                    kws_buf.extend(frame)
                    hit = None
                    if len(kws_buf) >= KWS_BYTES:
                        hit = kws.push(bytes(kws_buf), RATE)
                        kws_buf.clear()
                    if rms > threshold:
                        loud = True
                        quiet_chunks = 0
                    elif loud:
                        quiet_chunks += 1
                        if quiet_chunks == int(0.20 * 1000 / CHUNK_MS):
                            hit = kws.push(b"\x00" * (RATE * WIDTH // 2), RATE) or hit
                            loud = False
                    if hit and not cmd_active and not listening_cmd:
                        status["wakes"] += 1
                        status["last_wake"] = hit
                        log.info("wake %r rms=%.0f — ack then listen for command", hit, rms)
                        asyncio.create_task(_ack_only(pipe, status))
                        pre_roll.clear()
                        continue
                    if not cmd_active:
                        if listening_cmd:
                            pre_roll.append(frame)
                        if listening_cmd and rms > threshold:
                            cmd_active = True
                            capture.clear()
                            for prior in pre_roll:
                                capture.extend(prior)
                            pre_roll.clear()
                            silence_chunks = 0
                            command_end_threshold = end_threshold(floor, threshold)
                            log.info(
                                "command speech start rms=%.0f floor=%.0f start=%.0f end=%.0f",
                                rms,
                                floor,
                                threshold,
                                command_end_threshold,
                            )
                        continue
                    capture.extend(frame)
                    if rms > command_end_threshold:
                        silence_chunks = 0
                    else:
                        silence_chunks += 1
                    too_long = len(capture) / (RATE * WIDTH) >= CMD_MAX_SECONDS
                    ended = silence_chunks >= CMD_END_SILENCE or too_long
                    if not ended:
                        continue
                    utter = bytes(capture)
                    cmd_active = False
                    pipe.command_until = 0.0
                    capture.clear()
                    pre_roll.clear()
                    silence_chunks = 0
                    dur = len(utter) / (RATE * WIDTH)
                    status["last_speech_at"] = time.strftime("%H:%M:%S")
                    status["utterances"] += 1
                    log.info("command audio dur=%.2fs bytes=%s", dur, len(utter))
                    kws.reset()
                    if dur < CMD_MIN_SECONDS:
                        pipe.open_command_window()
                        log.info("drop short command; listening for retry until +8s")
                    else:
                        asyncio.create_task(
                            _handle_utterance(pipe, utter, status, already_woke=True)
                        )
        except asyncio.CancelledError:
            status["running"] = False
            await _stop_parecord(proc)
            raise
        except Exception:
            status["running"] = False
            log.exception("listener crashed; restart in 2s")
            await _stop_parecord(proc)
            await asyncio.sleep(2)
            status["running"] = True


async def _ack_only(pipe: Pipeline, st: dict[str, Any]) -> None:
    global _busy
    if _busy:
        return
    now = time.monotonic()
    if pipe.last_wake_ack and now - pipe.last_wake_ack < 6:
        pipe.open_command_window()
        st["last_result"] = {
            "woke": True,
            "reason": "wake_debounce_listening",
            "speech": "",
        }
        log.info("repeat wake debounced; listening for command until +8s")
        return
    _busy = True
    try:
        pipe.last_wake_ack = time.monotonic()
        await pipe.acknowledge(play=True)
        # Listen for the actual command AFTER the ack, not during it.
        pipe.open_command_window()
        st["last_result"] = {"woke": True, "reason": "wake_only", "speech": "chime"}
        log.info("listening for command until +8s")
    except Exception:
        log.exception("wake ack failed")
    finally:
        _busy = False


async def _handle_utterance(
    pipe: Pipeline, pcm: bytes, st: dict[str, Any], already_woke: bool = False
) -> None:
    global _busy
    if _busy:
        log.info("drop overlapping utterance")
        return
    _busy = True
    wav = tmp_wav()
    try:
        pcm_to_wav(pcm, wav, rate=RATE, width=WIDTH, channels=CHANNELS)
        transcript = await pipe.transcribe_file(wav)
        st["last_transcript"] = transcript
        log.info("listener stt=%r", transcript)
        result = await pipe.turn_after_stt(
            transcript, play=True, require_wake=not already_woke
        )
        if already_woke and result.get("skipped"):
            await _prompt_retry(pipe, result)
        st["last_result"] = {
            "woke": result.get("woke"),
            "skipped": result.get("skipped"),
            "reason": result.get("reason"),
            "command": result.get("command"),
            "speech": result.get("speech"),
        }
        log.info(
            "handled woke=%s skipped=%s speech=%r",
            result.get("woke"),
            result.get("skipped"),
            result.get("speech"),
        )
    except Exception:
        log.exception("utterance failed")
    finally:
        wav.unlink(missing_ok=True)
        _busy = False


async def _prompt_retry(pipe: Pipeline, result: dict[str, Any]) -> None:
    """Ask once for a retry and reopen listening after playback completes."""

    retry = await pipe.speak("没听清，请再说一遍", play=True)
    Path(retry["wav"]).unlink(missing_ok=True)
    result["speech"] = "没听清，请再说一遍"
    result["reason"] = "stt_unusable"
    pipe.open_command_window()
    log.info("STT unusable; listening for retry until +8s")
