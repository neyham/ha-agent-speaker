"""Authenticated local admin API used by the `has` CLI, TUI, and web UI.

All routes need `Authorization: Bearer $GATEWAY_ADMIN_TOKEN`. The custom header
also means a random web page in a local browser cannot drive these endpoints
(no CORS is enabled), and the Host check in main.py blocks DNS rebinding.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import time
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import __version__
from .config import Settings
from .listener import status as listen_status
from .pipeline import Busy, Pipeline
from .stt_local import stt_status
from .wake_kws import kws_status

STARTED_AT = time.time()
_SERVICE_CACHE: dict[str, Any] = {"at": 0.0, "data": {}}


class AskBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=500)
    play: bool = True


class SayBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=300)


class MuteBody(BaseModel):
    muted: bool
    # Optional timer; omitted = until unmuted. Max one week.
    minutes: float | None = Field(None, gt=0, le=7 * 24 * 60)


async def _tcp_ok(uri: str, timeout: float = 0.6) -> bool:
    parsed = urlparse(uri)
    if not parsed.hostname or not parsed.port:
        return False
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(parsed.hostname, parsed.port), timeout
        )
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return True


async def service_status(settings: Settings) -> dict[str, Any]:
    now = time.monotonic()
    if now - _SERVICE_CACHE["at"] < 5:
        return _SERVICE_CACHE["data"]
    if settings.stt_engine == "whisper":
        stt, piper = await asyncio.gather(
            _tcp_ok(settings.whisper_uri), _tcp_ok(settings.piper_uri)
        )
    else:
        stt, piper = stt_status()["loaded"], await _tcp_ok(settings.piper_uri)
    data = {"stt": stt, "piper": piper, "stt_engine": settings.stt_engine}
    _SERVICE_CACHE.update(at=now, data=data)
    return data


def build_router(settings: Settings, pipe: Pipeline) -> APIRouter:
    def require_token(request: Request) -> None:
        token = settings.admin_token
        if not token:
            raise HTTPException(
                status_code=503,
                detail="admin API disabled: set GATEWAY_ADMIN_TOKEN (run `has setup`)",
            )
        header = request.headers.get("authorization", "")
        scheme, _, supplied = header.partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            supplied.strip().encode(), token.encode()
        ):
            raise HTTPException(status_code=401, detail="bad or missing admin token")

    router = APIRouter(prefix="/api", dependencies=[Depends(require_token)])

    @router.get("/status")
    async def api_status() -> dict[str, Any]:
        listener = {
            key: listen_status.get(key)
            for key in (
                "running",
                "mic_open",
                "muted",
                "rms",
                "peak",
                "noise_floor",
                "speech_threshold",
                "last_speech_at",
                "last_wake",
                "utterances",
                "wakes",
                "restarts",
            )
        }
        last_turn = pipe.bus.turns[-1] if pipe.bus.turns else None
        return {
            "version": __version__,
            "uptime": round(time.time() - STARTED_AT),
            "state": pipe.bus.state,
            "state_since": pipe.bus.state_since,
            "privacy_muted": pipe.privacy_muted,
            "mute": pipe.mute.describe(),
            "busy": pipe.busy,
            "command_window": max(0.0, round(pipe.command_until - time.monotonic(), 1)),
            "conversation_turns": len(pipe.agent.conversation),
            "model": settings.agent_model,
            "agent_configured": pipe.agent.configured,
            "ha_tools": settings.ha_tools_enabled,
            "write_entity_count": len(settings.ha_allowed_entities),
            "kws": kws_status(),
            "listener": listener,
            "services": await service_status(settings),
            "last_event_id": pipe.bus.events[-1]["id"] if pipe.bus.events else 0,
            "last_turn": last_turn,
        }

    @router.get("/config")
    def api_config() -> dict[str, Any]:
        return settings.public_summary()

    @router.get("/history")
    def api_history(limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
        return {"turns": list(pipe.bus.turns)[-limit:]}

    @router.get("/log")
    def api_log(after: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=300)) -> dict[str, Any]:
        """Polling alternative to /events for the curses TUI."""
        return {"events": pipe.bus.since(after, limit)}

    @router.get("/events")
    async def api_events(request: Request) -> StreamingResponse:
        queue = pipe.bus.subscribe()

        async def stream():
            try:
                hello = {"type": "hello", "state": pipe.bus.state, "ts": time.time()}
                yield f"data: {json.dumps(hello, ensure_ascii=False)}\n\n"
                for event in pipe.bus.since(0, 50):
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                while not await request.is_disconnected():
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            finally:
                pipe.bus.unsubscribe(queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.post("/ask")
    async def api_ask(body: AskBody) -> dict[str, Any]:
        try:
            async with pipe.exclusive():
                return await pipe.turn_text(body.text, play=body.play, source="api")
        except Busy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/say")
    async def api_say(body: SayBody) -> dict[str, Any]:
        try:
            async with pipe.exclusive():
                return await pipe.say(body.text)
        except Busy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/wake")
    async def api_wake() -> dict[str, Any]:
        """Push-to-talk: chime, then listen for one command without the wake word."""
        if pipe.privacy_muted:
            raise HTTPException(status_code=409, detail="microphone is privacy-muted")
        try:
            async with pipe.exclusive():
                pipe.bus.emit("wake", keyword="(manual)")
                pipe.last_wake_ack = time.monotonic()
                pipe.start_session()
                await pipe.acknowledge(play=True)
                pipe.open_command_window()
        except Busy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"ok": True, "listening_seconds": round(pipe.command_until - time.monotonic(), 1)}

    @router.post("/mute")
    def api_mute(body: MuteBody) -> dict[str, Any]:
        seconds = body.minutes * 60 if body.minutes else None
        pipe.set_privacy_mute(body.muted, seconds)
        return {"ok": True, "privacy_muted": pipe.privacy_muted, "mute": pipe.mute.describe()}

    @router.post("/conversation/reset")
    def api_reset() -> dict[str, Any]:
        pipe.agent.conversation.reset()
        pipe.bus.emit("conversation_reset")
        return {"ok": True}

    @router.post("/selftest")
    async def api_selftest() -> dict[str, Any]:
        from .selftest import run_live

        try:
            async with pipe.exclusive():
                return await run_live(pipe)
        except Busy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return router
