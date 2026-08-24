from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from .config import Settings
from .filter import normalize, split_wake
from .llm import Agent
from .pulse import (
    pcm_to_wav,
    play_ack_chime,
    play_wav,
    record_wav,
    tmp_wav,
    wav_pcm16_mono,
)
from .wyoming_io import synthesize, transcribe_pcm

log = logging.getLogger("ha_agent_speaker.pipeline")


class Pipeline:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.agent = Agent(settings)
        self.listen_muted = False
        self.echo_until = 0.0
        self.last_spoken = ""
        self.last_wake_ack = 0.0
        self.command_until = 0.0

    def open_command_window(self, seconds: float = 8.0) -> None:
        """Listen for a command without requiring a second wake phrase."""

        self.command_until = max(
            self.command_until,
            time.monotonic() + seconds,
        )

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

    async def acknowledge(self, play: bool = True) -> None:
        """A non-speech wake acknowledgement avoids contaminating STT."""

        if not play:
            return
        prev = self.listen_muted
        self.listen_muted = True
        try:
            await asyncio.to_thread(play_ack_chime, self.settings.pulse_server)
            self.last_spoken = ""
            self.echo_until = time.monotonic() + 0.18
        finally:
            self.listen_muted = prev

    async def speak(self, text: str, play: bool = True) -> dict[str, Any]:
        prev = self.listen_muted
        self.listen_muted = True
        audio = await synthesize(
            self.settings.piper_uri, text, voice=self.settings.piper_voice
        )
        wav = tmp_wav()
        try:
            pcm_to_wav(
                audio.pcm,
                wav,
                rate=audio.rate,
                channels=audio.channels,
                width=audio.width,
            )
            if play:
                play_wav(wav, self.settings.pulse_server)
                self.last_spoken = text
                # Speaker tail / no AEC: keep the mic deaf after playback.
                self.echo_until = time.monotonic() + 0.35
            return {
                "speech": text,
                "wav": str(wav),
                "rate": audio.rate,
                "bytes": len(audio.pcm),
                "played": play,
            }
        except Exception:
            wav.unlink(missing_ok=True)
            raise
        finally:
            self.listen_muted = prev

    async def transcribe_file(self, path: Path) -> str:
        pcm, rate = wav_pcm16_mono(path)
        return await transcribe_pcm(
            self.settings.whisper_uri,
            pcm,
            rate,
            language=self.settings.whisper_language,
        )

    async def roundtrip(self, text: str) -> dict[str, Any]:
        """Piper → Whisper, no LLM. Checks STT/TTS engines."""
        spoken = await self.speak(text, play=False)
        heard = await self.transcribe_file(Path(spoken["wav"]))
        Path(spoken["wav"]).unlink(missing_ok=True)
        return {"said": text, "heard": heard}

    async def turn_text(self, text: str, play: bool = True) -> dict[str, Any]:
        text = (text or "").strip()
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
        # KWS (or the explicit HTTP endpoint) already established that this is
        # addressed to the agent. Do not second-guess natural language here;
        # the model is better at variants, homophones, and open-ended requests.
        llm = self.agent.complete(text)
        speech = llm["speech"]
        played = False
        if speech:
            spoken = await self.speak(speech, play=play)
            Path(spoken["wav"]).unlink(missing_ok=True)
            played = play
        return {
            "transcript": text,
            "speech": speech,
            "tools": llm["tools"],
            "model": llm["model"],
            "played": played,
            "skipped": False,
            "ha_tools": self.settings.ha_tools_enabled,
        }

    async def turn_listen(self, seconds: float | None = None, play: bool = True) -> dict[str, Any]:
        seconds = seconds or self.settings.record_seconds
        wav = tmp_wav()
        try:
            record_wav(wav, seconds, self.settings.pulse_server)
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

    async def turn_after_stt(
        self,
        transcript: str,
        play: bool = True,
        require_wake: bool = True,
    ) -> dict[str, Any]:
        transcript = (transcript or "").strip()
        woke, command = split_wake(transcript)
        if self.is_echo(transcript):
            log.info("ignore speaker echo %r", transcript)
            return {
                "transcript": transcript,
                "command": transcript,
                "woke": False,
                "speech": "",
                "tools": [],
                "played": False,
                "skipped": True,
                "reason": "echo",
            }
        if require_wake and not woke:
            log.info("no wake phrase in %r", transcript)
            return {
                "transcript": transcript,
                "command": command,
                "woke": False,
                "speech": "",
                "tools": [],
                "played": False,
                "skipped": True,
                "reason": "no_wake",
            }
        if require_wake and not command:
            now = time.monotonic()
            if self.last_wake_ack and now - self.last_wake_ack < 10:
                self.open_command_window()
                log.info("debounce wake-only %r", transcript)
                return {
                    "transcript": transcript,
                    "command": "",
                    "woke": True,
                    "speech": "",
                    "tools": [],
                    "played": False,
                    "skipped": True,
                    "reason": "wake_debounce",
                }
            self.last_wake_ack = now
            await self.acknowledge(play=play)
            self.open_command_window()
            return {
                "transcript": transcript,
                "command": "",
                "woke": True,
                "speech": "chime",
                "tools": [],
                "played": play,
                "skipped": True,
                "reason": "wake_only",
            }
        result = await self.turn_text(command if require_wake else transcript, play=play)
        result["transcript"] = transcript
        result["command"] = command if require_wake else transcript
        result["woke"] = woke if require_wake else None
        result["follow_up"] = False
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
