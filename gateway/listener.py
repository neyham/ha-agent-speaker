from __future__ import annotations

import asyncio
from collections import deque
import logging
from pathlib import Path
import time
from typing import Any

import numpy as np

from .config import Settings
from .pipeline import Busy, Pipeline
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
LEVEL_EVERY_S = 0.1
RETRY_SPEECH = "没听清，请再说一遍"
STT_FAILED_SPEECH = "我这边有点卡，请稍后再试。"

status: dict[str, Any] = {
    "running": False,
    "mic_open": False,
    "muted": False,
    "rms": 0.0,
    "peak": 0.0,
    "noise_floor": 0.0,
    "speech_threshold": 0.0,
    "last_speech_at": None,
    "last_transcript": None,
    "last_result": None,
    "last_wake": None,
    "utterances": 0,
    "wakes": 0,
    "restarts": 0,
    "kws": {},
}


def _rms(chunk: bytes) -> float:
    if len(chunk) < 2:
        return 0.0
    samples = np.frombuffer(chunk[: len(chunk) // 2 * 2], dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples)))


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
        # Without an explicit latency PipeWire-pulse delivers capture in
        # 2-second fragments, delaying wake and end-of-speech detection.
        f"--latency-msec={CHUNK_MS}",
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
    status["mic_open"] = False
    if proc is None or proc.returncode is not None:
        return
    proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()


class _PrivacyPause(Exception):
    """Raised inside the capture loop to close the microphone."""


async def _wait_for_unmute(pipe: Pipeline) -> None:
    log.info("privacy mute: microphone closed")
    pipe.settle()
    while pipe.privacy_muted:
        await asyncio.sleep(0.2)
    log.info("privacy mute released: reopening microphone")


async def run_listener(pipe: Pipeline, settings: Settings) -> None:
    status["running"] = True
    log.info("listener started (KWS wake, Whisper after)")
    while True:
        proc: asyncio.subprocess.Process | None = None
        try:
            if pipe.privacy_muted:
                await _wait_for_unmute(pipe)
            # Model load can take seconds on a busy host; keep HTTP responsive.
            kws = await asyncio.to_thread(get_kws, settings)
            status["kws"] = kws_status()
            if kws is None:
                pipe.bus.set_state("error", message="KWS model not loaded")
                log.error("KWS not loaded; retry in 5s")
                await asyncio.sleep(5)
                continue
            # Set the hardware gain before capture so old clipped frames do not
            # poison the rolling noise estimate during startup.
            await asyncio.to_thread(
                prepare_capture,
                settings.pulse_server,
                settings.pulse_source_volume,
                settings.pulse_source,
            )
            proc = await _parecord(settings)
            assert proc.stdout is not None
            status["mic_open"] = True
            log.info("parecord pid=%s source=%s", proc.pid, settings.pulse_source or "default")
            kws.reset()
            pipe.settle()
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
            level_at = 0.0
            peak = 0.0
            while True:
                chunk = await proc.stdout.read(CHUNK_BYTES)
                if not chunk:
                    err = b""
                    if proc.stderr is not None:
                        try:
                            err = await asyncio.wait_for(proc.stderr.read(400), 0.5)
                        except asyncio.TimeoutError:
                            pass
                    raise RuntimeError(
                        "parecord stdout closed: " + err.decode(errors="replace").strip()
                    )
                if pipe.privacy_muted:
                    raise _PrivacyPause()
                # StreamReader.read() returns buffered audio without
                # suspending; when the host is loaded and we fall behind
                # real-time, yield so /health and the UI are never starved.
                await asyncio.sleep(0)
                buf.extend(chunk)
                while len(buf) >= CHUNK_BYTES:
                    frame = bytes(buf[:CHUNK_BYTES])
                    del buf[:CHUNK_BYTES]
                    rms = _rms(frame)
                    status["rms"] = round(rms, 1)
                    peak = max(peak, rms)
                    muted = pipe.should_mute or pipe.busy
                    status["muted"] = muted
                    now = time.monotonic()
                    if now - level_at >= LEVEL_EVERY_S:
                        level_at = now
                        status["peak"] = round(peak, 1)
                        pipe.bus.transient(
                            "level",
                            rms=round(peak, 1),
                            floor=status["noise_floor"],
                            threshold=status["speech_threshold"],
                            muted=muted,
                        )
                        peak = 0.0
                    listening_cmd = now < pipe.command_until
                    if (
                        not listening_cmd
                        and not cmd_active
                        and not pipe.busy
                        and pipe.bus.state == "listening"
                    ):
                        pipe.settle()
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
                        pipe.bus.emit("wake", keyword=hit, rms=round(rms))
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
                            pipe.bus.emit("speech_start", rms=round(rms))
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
                    pipe.close_command_window()
                    capture.clear()
                    pre_roll.clear()
                    silence_chunks = 0
                    dur = len(utter) / (RATE * WIDTH)
                    status["last_speech_at"] = time.strftime("%H:%M:%S")
                    status["utterances"] += 1
                    log.info("command audio dur=%.2fs bytes=%s", dur, len(utter))
                    kws.reset()
                    if dur < CMD_MIN_SECONDS:
                        if pipe.take_retry():
                            pipe.open_command_window()
                            log.info("drop short command; listening for retry until +8s")
                        else:
                            log.info("drop short command; retry budget used, back to wake word")
                            pipe.settle()
                    else:
                        asyncio.create_task(
                            _handle_utterance(pipe, utter, status, already_woke=True)
                        )
        except asyncio.CancelledError:
            status["running"] = False
            await _stop_parecord(proc)
            raise
        except _PrivacyPause:
            await _stop_parecord(proc)
        except Exception as exc:
            status["restarts"] += 1
            log.exception("listener crashed; restart in 2s")
            pipe.bus.emit("error", where="listener", message=str(exc)[:300])
            await _stop_parecord(proc)
            await asyncio.sleep(2)


async def _ack_only(pipe: Pipeline, st: dict[str, Any]) -> None:
    if pipe.busy:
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
    try:
        async with pipe.exclusive():
            pipe.last_wake_ack = time.monotonic()
            pipe.start_session()
            await pipe.acknowledge(play=True)
            # Listen for the actual command AFTER the ack, not during it.
            pipe.open_command_window()
            st["last_result"] = {"woke": True, "reason": "wake_only", "speech": "chime"}
            log.info("listening for command until +8s")
    except Busy:
        return
    except Exception:
        log.exception("wake ack failed")


async def _handle_utterance(
    pipe: Pipeline, pcm: bytes, st: dict[str, Any], already_woke: bool = False
) -> None:
    try:
        async with pipe.exclusive():
            wav = tmp_wav()
            try:
                pipe.bus.set_state("transcribing")
                pcm_to_wav(pcm, wav, rate=RATE, width=WIDTH, channels=CHANNELS)
                t0 = time.perf_counter()
                try:
                    transcript = await pipe.transcribe_file(wav)
                except (asyncio.TimeoutError, OSError, RuntimeError) as exc:
                    # Never leave the user in silence: a stalled Whisper (CPU
                    # throttled, swapping) used to hold the turn for 90 s.
                    seconds = time.perf_counter() - t0
                    reason = "timeout" if isinstance(exc, asyncio.TimeoutError) else str(exc)[:200]
                    log.warning("STT failed after %.1fs: %s", seconds, reason)
                    pipe.bus.emit("error", where="stt", message=f"{reason} after {seconds:.1f}s")
                    pipe.close_command_window()
                    spoken = await pipe.speak(STT_FAILED_SPEECH, play=True)
                    Path(spoken["wav"]).unlink(missing_ok=True)
                    return
                stt_seconds = round(time.perf_counter() - t0, 3)
                if pipe.bus.keep_text:
                    st["last_transcript"] = transcript
                log.info("listener stt=%s (%.2fs)", pipe.log_text(transcript), stt_seconds)
                pipe.bus.emit("transcript", text=transcript, seconds=stt_seconds)
                result = await pipe.turn_after_stt(
                    transcript,
                    play=True,
                    require_wake=not already_woke,
                    stt_seconds=stt_seconds,
                )
                if already_woke and result.get("skipped"):
                    if pipe.take_retry():
                        await _prompt_retry(pipe, result)
                    else:
                        # Already asked once: go quiet instead of looping on
                        # noise or our own echo. The next wake starts fresh.
                        pipe.close_command_window()
                        log.info("STT unusable again; back to wake word")
                st["last_result"] = {
                    "woke": result.get("woke"),
                    "skipped": result.get("skipped"),
                    "reason": result.get("reason"),
                    "command": result.get("command"),
                    "speech": result.get("speech"),
                }
                log.info(
                    "handled woke=%s skipped=%s speech=%s",
                    result.get("woke"),
                    result.get("skipped"),
                    pipe.log_text(result.get("speech")),
                )
            finally:
                wav.unlink(missing_ok=True)
    except Busy:
        log.info("drop overlapping utterance")
    except Exception as exc:
        log.exception("utterance failed")
        pipe.bus.emit("error", where="utterance", message=str(exc)[:300])


async def _prompt_retry(pipe: Pipeline, result: dict[str, Any]) -> None:
    """Ask once for a retry and reopen listening after playback completes."""

    retry = await pipe.speak(RETRY_SPEECH, play=True)
    Path(retry["wav"]).unlink(missing_ok=True)
    result["speech"] = RETRY_SPEECH
    result["reason"] = "stt_unusable"
    pipe.open_command_window()
    log.info("STT unusable; listening for retry until +8s")
