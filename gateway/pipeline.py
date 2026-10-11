from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .events import EventBus
from .filter import is_hallucination, normalize, split_wake
from .llm import Agent
from .privacy import MuteControl, redact
from .pulse import (
    ack_chime_wav,
    default_sink,
    pcm_to_wav,
    play_wav_async,
    record_wav,
    tmp_wav,
    wav_pcm16_mono,
)
from .stt_local import get_stt
from .wyoming_io import synthesize, transcribe_pcm

log = logging.getLogger("ha_agent_speaker.pipeline")

AGENT_ERROR_SPEECH = "抱歉，我暂时连不上，请稍后再试。"
AGENT_UNCONFIGURED_SPEECH = "我还没有配置大模型，请先运行 has setup。"
COMMAND_WINDOW_SECONDS = 8.0
# Per wake: one "didn't catch that" retry, and a bounded chain of follow-up
# questions. Unbounded re-listening let speaker echo/noise loop forever.
RETRIES_PER_WAKE = 1
MAX_FOLLOW_UPS = 3
# Bluetooth sinks keep playing after paplay returns; pactl reports 0 latency
# for them, so use a fixed tail when the default sink is bluez.
BLUETOOTH_TAIL_SECONDS = 0.6


def _ends_with_question(text: str) -> bool:
    return (text or "").rstrip().endswith(("？", "?", "吗", "呢"))


def _tool_summary(step: dict[str, Any]) -> dict[str, Any]:
    result = step.get("result") or {}
    return {
        "tool": step.get("tool"),
        "args": step.get("args"),
        "ok": bool(result.get("ok")),
        "error": result.get("error"),
        "seconds": step.get("seconds"),
    }


class Busy(RuntimeError):
    """Another voice turn is already using the microphone/speaker."""


class Pipeline:
    def __init__(self, settings: Settings, bus: EventBus | None = None) -> None:
        self.settings = settings
        self.bus = bus or EventBus(history=settings.history_turns)
        self.agent = Agent(settings)
        # Transient deafness while this machine is playing audio.
        self.listen_muted = False
        # Privacy mute (manual or scheduled): the listener closes the microphone.
        self.mute = MuteControl(settings.mute_schedule, settings.mute_state_file)
        self._mute_seen = self.mute.active()
        self.busy = False
        self.echo_until = 0.0
        self.last_spoken = ""
        self.last_wake_ack = 0.0
        self.command_until = 0.0
        self.retry_left = 0
        self.follow_ups = 0
        self._tail_cache: tuple[float, float] = (0.0, 0.0)

    # ---- state ---------------------------------------------------------

    def settle(self) -> None:
        """Publish the resting state after a step finishes."""

        if self.privacy_muted:
            self.bus.set_state("muted")
        elif self.busy:
            return
        elif time.monotonic() < self.command_until:
            self.bus.set_state("listening")
        else:
            self.bus.set_state("idle")

    @contextlib.asynccontextmanager
    async def exclusive(self):
        """Serialize turns: one wake/utterance/API request owns audio at a time."""

        if self.busy:
            raise Busy("a voice turn is already in progress")
        self.busy = True
        try:
            yield
        finally:
            self.busy = False
            self.settle()

    def start_session(self) -> None:
        """A fresh wake: reset the retry and follow-up budgets."""

        self.retry_left = RETRIES_PER_WAKE
        self.follow_ups = 0

    def take_retry(self) -> bool:
        if self.retry_left <= 0:
            return False
        self.retry_left -= 1
        return True

    async def playback_tail(self) -> float:
        """Extra deaf time after playback for sinks that report no latency."""

        configured = self.settings.playback_tail_ms
        if configured >= 0:
            return configured / 1000.0
        checked_at, value = self._tail_cache
        if time.monotonic() - checked_at < 10:
            return value
        sink = await asyncio.to_thread(default_sink, self.settings.pulse_server)
        value = BLUETOOTH_TAIL_SECONDS if sink.startswith("bluez_") else 0.0
        self._tail_cache = (time.monotonic(), value)
        return value

    def open_command_window(self, seconds: float = COMMAND_WINDOW_SECONDS) -> None:
        """Listen for a command without requiring a second wake phrase."""

        self.command_until = max(self.command_until, time.monotonic() + seconds)
        if not self.privacy_muted:
            self.bus.set_state("listening")

    def close_command_window(self) -> None:
        self.command_until = 0.0

    @property
    def privacy_muted(self) -> bool:
        return self.mute.active()

    def set_privacy_mute(self, muted: bool, seconds: float | None = None) -> None:
        if muted:
            self.mute.mute(seconds)
        else:
            self.mute.unmute()
        self.refresh_mute(force=True)

    def refresh_mute(self, force: bool = False) -> None:
        """Publish mute changes, including timer expiry and schedule edges."""

        muted = self.mute.active()
        if muted == self._mute_seen and not force:
            return
        self._mute_seen = muted
        if muted:
            self.close_command_window()
        self.bus.emit("mute", **self.mute.describe())
        self.settle()

    def log_text(self, text: str | None) -> str:
        return redact(text, self.settings.log_transcripts)

    @property
    def should_mute(self) -> bool:
        return self.listen_muted or time.monotonic() < self.echo_until

    def is_echo(self, transcript: str) -> bool:
        heard = normalize(transcript)
        said = normalize(self.last_spoken)
        if not heard or not said:
            return False
        # Substring matching silently discarded legitimate repetitions such as
        # a user repeating “打开书房灯” after hearing it in the reply. Physical
        # playback muting handles the broad echo case; text filtering stays
        # deliberately exact.
        return heard == said

    # ---- audio ---------------------------------------------------------

    async def acknowledge(self, play: bool = True) -> None:
        """A non-speech wake acknowledgement avoids contaminating STT."""

        if not play:
            return
        prev = self.listen_muted
        self.listen_muted = True
        wav = ack_chime_wav()
        try:
            await play_wav_async(wav, self.settings.pulse_server)
            self.last_spoken = ""
            self.echo_until = time.monotonic() + 0.18 + await self.playback_tail()
        finally:
            wav.unlink(missing_ok=True)
            self.listen_muted = prev

    async def speak(self, text: str, play: bool = True) -> dict[str, Any]:
        prev = self.listen_muted
        self.listen_muted = True
        t0 = time.perf_counter()
        wav: Path | None = None
        try:
            audio = await synthesize(
                self.settings.piper_uri, text, voice=self.settings.piper_voice
            )
            tts_seconds = time.perf_counter() - t0
            wav = tmp_wav()
            pcm_to_wav(
                audio.pcm,
                wav,
                rate=audio.rate,
                channels=audio.channels,
                width=audio.width,
            )
            play_seconds = 0.0
            if play:
                self.bus.set_state("speaking", text=text)
                t1 = time.perf_counter()
                await play_wav_async(wav, self.settings.pulse_server)
                play_seconds = time.perf_counter() - t1
                self.last_spoken = text
                # Speaker tail / no AEC: keep the mic deaf after playback.
                self.echo_until = time.monotonic() + 0.35 + await self.playback_tail()
            return {
                "speech": text,
                "wav": str(wav),
                "rate": audio.rate,
                "bytes": len(audio.pcm),
                "played": play,
                "tts_seconds": round(tts_seconds, 3),
                "play_seconds": round(play_seconds, 3),
            }
        except Exception:
            if wav is not None:
                wav.unlink(missing_ok=True)
            raise
        finally:
            self.listen_muted = prev

    async def say(self, text: str) -> dict[str, Any]:
        """Speak fixed text locally, no agent. Used by `has say` and the UI."""

        spoken = await self.speak(text, play=True)
        Path(spoken["wav"]).unlink(missing_ok=True)
        self.settle()
        return {k: v for k, v in spoken.items() if k != "wav"}

    async def transcribe_file(self, path: Path) -> str:
        pcm, rate = wav_pcm16_mono(path)
        s = self.settings
        if s.stt_engine == "whisper":
            return await transcribe_pcm(
                s.whisper_uri, pcm, rate, language=s.whisper_language, timeout=s.stt_timeout
            )
        stt = await asyncio.to_thread(get_stt, s.stt_model_dir, s.stt_language, s.stt_threads)
        # The decode thread cannot be cancelled, but the turn is not held hostage.
        return await asyncio.wait_for(
            asyncio.to_thread(stt.transcribe, pcm, rate), timeout=s.stt_timeout
        )

    async def roundtrip(self, text: str) -> dict[str, Any]:
        """Piper → STT, no LLM. Checks STT/TTS engines."""
        spoken = await self.speak(text, play=False)
        heard = await self.transcribe_file(Path(spoken["wav"]))
        Path(spoken["wav"]).unlink(missing_ok=True)
        return {"said": text, "heard": heard}

    # ---- turns ---------------------------------------------------------

    async def _ask_agent(self, text: str, isolated: bool = False) -> dict[str, Any]:
        loop = asyncio.get_running_loop()

        def on_tool(step: dict[str, Any]) -> None:
            loop.call_soon_threadsafe(
                lambda: self.bus.emit("tool", **_tool_summary(step))
            )

        # The OpenAI and HA clients are blocking; keep the listener loop live.
        return await asyncio.to_thread(self.agent.complete, text, on_tool, isolated)

    async def turn_text(
        self,
        text: str,
        play: bool = True,
        source: str = "api",
        meta: dict[str, Any] | None = None,
        isolated: bool = False,
    ) -> dict[str, Any]:
        """`isolated`: no conversation context and HA writes refused (selftest)."""

        text = (text or "").strip()
        meta = dict(meta or {})
        if not text:
            return {
                "transcript": text,
                "speech": "",
                "tools": [],
                "model": None,
                "played": False,
                "skipped": True,
                "reason": "empty_stt",
                "ha_tools": self.settings.ha_tools_enabled,
            }
        # KWS (or the authenticated API) already established that this is
        # addressed to the agent. Do not second-guess natural language here;
        # the model is better at variants, homophones, and open-ended requests.
        t0 = time.perf_counter()
        self.bus.set_state("thinking", text=text)
        error: str | None = None
        if not self.agent.configured:
            error = "agent not configured: set AGENT_BASE_URL and AGENT_API_KEY"
            log.warning(error)
            self.bus.emit("error", where="agent", message=error)
            llm = {"speech": AGENT_UNCONFIGURED_SPEECH, "tools": [], "model": self.settings.agent_model}
        else:
            try:
                llm = await self._ask_agent(text, isolated)
            except Exception as exc:
                log.exception("agent call failed")
                error = f"{type(exc).__name__}: {exc}"[:300]
                self.bus.emit("error", where="agent", message=error)
                llm = {"speech": AGENT_ERROR_SPEECH, "tools": [], "model": self.settings.agent_model}
        speech = llm["speech"]
        played = False
        timings: dict[str, float] = {
            k: v for k, v in (("stt", meta.pop("stt_seconds", None)),) if v is not None
        }
        timings["agent"] = round(time.perf_counter() - t0, 3)
        if "llm_seconds" in llm:
            timings["llm"] = llm["llm_seconds"]
        if speech:
            try:
                spoken = await self.speak(speech, play=play)
                Path(spoken["wav"]).unlink(missing_ok=True)
                timings["tts"] = spoken["tts_seconds"]
                timings["play"] = spoken["play_seconds"]
                played = play
            except Exception as exc:
                log.exception("speech output failed")
                error = error or f"tts/playback: {exc}"[:300]
                self.bus.emit("error", where="tts", message=str(exc)[:300])
        timings["total"] = round(time.perf_counter() - t0 + timings.get("stt", 0.0), 3)
        follow_up = bool(
            play
            and played
            and self.settings.follow_up
            and _ends_with_question(speech)
            and self.follow_ups < MAX_FOLLOW_UPS
        )
        if follow_up:
            self.follow_ups += 1
            # The answer to a question gets its own single retry.
            self.retry_left = RETRIES_PER_WAKE
            self.open_command_window()
        self.bus.add_turn(
            {
                "source": source,
                "transcript": meta.get("transcript", text),
                "command": text,
                "speech": speech,
                "tools": [_tool_summary(step) for step in llm["tools"]],
                "model": llm.get("model"),
                "seconds": timings,
                "follow_up": follow_up,
                "error": error,
            }
        )
        return {
            "transcript": text,
            "speech": speech,
            "tools": llm["tools"],
            "model": llm.get("model"),
            "played": played,
            "skipped": False,
            "follow_up": follow_up,
            "seconds": timings,
            "error": error,
            "ha_tools": self.settings.ha_tools_enabled,
        }

    async def turn_listen(self, seconds: float | None = None, play: bool = True) -> dict[str, Any]:
        seconds = seconds or self.settings.record_seconds
        wav = tmp_wav()
        try:
            await asyncio.to_thread(record_wav, wav, seconds, self.settings.pulse_server)
            transcript = await self.transcribe_file(wav)
        finally:
            wav.unlink(missing_ok=True)
        if not transcript:
            return {
                "transcript": "",
                "speech": "",
                "tools": [],
                "played": False,
                "skipped": True,
                "reason": "empty_stt",
            }
        return await self.turn_after_stt(transcript, play=play, require_wake=True)

    def _skip(self, transcript: str, reason: str, **extra: Any) -> dict[str, Any]:
        self.bus.emit("skip", reason=reason, transcript=transcript)
        return {
            "transcript": transcript,
            "command": extra.pop("command", transcript),
            "woke": extra.pop("woke", False),
            "speech": extra.pop("speech", ""),
            "tools": [],
            "played": extra.pop("played", False),
            "skipped": True,
            "reason": reason,
        }

    async def turn_after_stt(
        self,
        transcript: str,
        play: bool = True,
        require_wake: bool = True,
        stt_seconds: float | None = None,
    ) -> dict[str, Any]:
        transcript = (transcript or "").strip()
        woke, command = split_wake(transcript)
        if self.is_echo(transcript):
            log.info("ignore speaker echo %s", self.log_text(transcript))
            return self._skip(transcript, "echo")
        if is_hallucination(transcript):
            log.info("ignore Whisper silence hallucination %s", self.log_text(transcript))
            return self._skip(transcript, "asr_hallucination")
        if require_wake and not woke:
            log.info("no wake phrase in %s", self.log_text(transcript))
            return self._skip(transcript, "no_wake", command=command)
        if require_wake and not command:
            now = time.monotonic()
            if self.last_wake_ack and now - self.last_wake_ack < 10:
                self.open_command_window()
                log.info("debounce wake-only %s", self.log_text(transcript))
                return self._skip(transcript, "wake_debounce", command="", woke=True)
            self.last_wake_ack = now
            self.start_session()
            await self.acknowledge(play=play)
            self.open_command_window()
            return self._skip(
                transcript, "wake_only", command="", woke=True, speech="chime", played=play
            )
        command_text = command if require_wake else transcript
        meta: dict[str, Any] = {"transcript": transcript}
        if stt_seconds is not None:
            meta["stt_seconds"] = stt_seconds
        result = await self.turn_text(command_text, play=play, source="voice", meta=meta)
        result["transcript"] = transcript
        result["command"] = command_text
        result["woke"] = woke if require_wake else None
        return result

    async def full_chain(self, spoken_as: str, play_reply: bool = True) -> dict[str, Any]:
        """Wake+command audio → STT → agent → HA → local TTS. Times each stage."""
        t0 = time.perf_counter()
        marks: dict[str, float] = {}
        user = await self.speak(spoken_as, play=False)
        marks["tts_user_audio"] = round(time.perf_counter() - t0, 3)
        t1 = time.perf_counter()
        try:
            transcript = await self.transcribe_file(Path(user["wav"]))
        finally:
            Path(user["wav"]).unlink(missing_ok=True)
        marks["stt"] = round(time.perf_counter() - t1, 3)
        t2 = time.perf_counter()
        result = await self.turn_after_stt(transcript, play=play_reply, require_wake=True)
        marks["agent_ha_tts"] = round(time.perf_counter() - t2, 3)
        result["spoken_as"] = spoken_as
        result["seconds"] = {**marks, "total": round(time.perf_counter() - t0, 3)}
        return result
