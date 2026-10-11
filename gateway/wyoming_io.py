from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from wyoming.asr import Transcribe, Transcript
from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncClient
from wyoming.tts import Synthesize, SynthesizeVoice

log = logging.getLogger("ha_agent_speaker.wyoming")

CHUNK = 4096


@dataclass
class TtsAudio:
    pcm: bytes
    rate: int
    width: int
    channels: int


async def transcribe_pcm(
    uri: str,
    pcm: bytes,
    rate: int,
    language: str = "zh",
    timeout: float = 90.0,
) -> str:
    async def _run() -> str:
        client = AsyncClient.from_uri(uri)
        await client.connect()
        try:
            await client.write_event(Transcribe(language=language).event())
            await client.write_event(
                AudioStart(rate=rate, width=2, channels=1).event()
            )
            for i in range(0, len(pcm), CHUNK):
                await client.write_event(
                    AudioChunk(
                        rate=rate,
                        width=2,
                        channels=1,
                        audio=pcm[i : i + CHUNK],
                    ).event()
                )
            await client.write_event(AudioStop().event())
            while True:
                event = await client.read_event()
                if event is None:
                    raise RuntimeError("whisper connection closed")
                if Transcript.is_type(event.type):
                    text = Transcript.from_event(event).text.strip()
                    log.debug("stt: %d chars", len(text))
                    return text
        finally:
            await client.disconnect()

    return await asyncio.wait_for(_run(), timeout=timeout)


async def synthesize(
    uri: str,
    text: str,
    voice: str | None = None,
    timeout: float = 60.0,
) -> TtsAudio:
    async def _run() -> TtsAudio:
        client = AsyncClient.from_uri(uri)
        await client.connect()
        try:
            syn_voice = SynthesizeVoice(name=voice) if voice else None
            await client.write_event(Synthesize(text=text, voice=syn_voice).event())
            chunks: list[bytes] = []
            rate, width, channels = 22050, 2, 1
            while True:
                event = await client.read_event()
                if event is None:
                    break
                if AudioStart.is_type(event.type):
                    start = AudioStart.from_event(event)
                    rate, width, channels = start.rate, start.width, start.channels
                elif AudioChunk.is_type(event.type):
                    chunks.append(AudioChunk.from_event(event).audio)
                elif AudioStop.is_type(event.type):
                    break
            pcm = b"".join(chunks)
            if not pcm:
                raise RuntimeError("piper returned no audio")
            return TtsAudio(pcm=pcm, rate=rate, width=width, channels=channels)
        finally:
            await client.disconnect()

    return await asyncio.wait_for(_run(), timeout=timeout)
