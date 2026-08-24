from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import uvicorn

from .config import settings
from .listener import run_listener, status as listen_status
from .wake_kws import kws_status
from .pipeline import Pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("ha_agent_speaker")

pipe = Pipeline(settings)
_listen_task: asyncio.Task | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _listen_task
    if settings.listen_always:
        _listen_task = asyncio.create_task(run_listener(pipe, settings))
    try:
        yield
    finally:
        if _listen_task:
            _listen_task.cancel()
            try:
                await _listen_task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="ha-agent-speaker gateway", version="0.2.0", lifespan=lifespan)


class TurnBody(BaseModel):
    text: str = Field(..., min_length=1)
    play: bool = True


class ListenBody(BaseModel):
    seconds: float | None = None
    play: bool = True


class RoundtripBody(BaseModel):
    text: str = Field(..., min_length=1)


class FullChainBody(BaseModel):
    text: str = Field(..., min_length=1)
    play: bool = True


@app.get("/health")
def health() -> dict[str, Any]:
    listener_public = {
        key: listen_status.get(key)
        for key in (
            "running",
            "muted",
            "rms",
            "noise_floor",
            "speech_threshold",
            "last_speech_at",
            "utterances",
            "wakes",
        )
    }
    return {
        "ok": True,
        "model": settings.agent_model,
        "ha_tools": settings.ha_tools_enabled,
        "write_entity_count": len(settings.ha_allowed_entities),
        "listen_always": settings.listen_always,
        "command_window": pipe.command_until > time.monotonic(),
        "kws": kws_status(),
        "listener": listener_public,
    }


def _require_debug_api() -> None:
    if not settings.debug_api_enabled:
        raise HTTPException(status_code=404, detail="debug API is disabled")


@app.post("/v1/turn")
async def api_turn(body: TurnBody) -> dict[str, Any]:
    _require_debug_api()
    return await pipe.turn_text(body.text, play=body.play)


@app.post("/v1/listen")
async def api_listen(body: ListenBody) -> dict[str, Any]:
    _require_debug_api()
    return await pipe.turn_listen(seconds=body.seconds, play=body.play)


@app.post("/v1/roundtrip")
async def api_roundtrip(body: RoundtripBody) -> dict[str, Any]:
    _require_debug_api()
    return await pipe.roundtrip(body.text)


@app.post("/v1/full_chain")
async def api_full_chain(body: FullChainBody) -> dict[str, Any]:
    """Simulate spoken line: synthesize → STT (must hear 小爱同学) → command → reply."""
    _require_debug_api()
    return await pipe.full_chain(body.text, play_reply=body.play)


@app.post("/v1/selftest")
async def api_selftest() -> dict[str, Any]:
    """Closed-loop Piper→Whisper→agent→HA. Never plays to the speaker."""
    _require_debug_api()
    from .selftest import run_live

    return await run_live(pipe)


def _print(data: dict[str, Any]) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(prog="ha-agent-speaker")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("serve")

    p_turn = sub.add_parser("turn")
    p_turn.add_argument("--text", required=True)
    p_turn.add_argument("--no-play", action="store_true")

    p_listen = sub.add_parser("listen")
    p_listen.add_argument("--seconds", type=float, default=None)
    p_listen.add_argument("--no-play", action="store_true")

    p_rt = sub.add_parser("roundtrip")
    p_rt.add_argument("--text", required=True)

    args = parser.parse_args()
    if args.cmd == "serve":
        uvicorn.run(
            app,
            host=settings.listen_host,
            port=settings.listen_port,
            log_level="info",
        )
        return
    if args.cmd == "turn":
        _print(asyncio.run(pipe.turn_text(args.text, play=not args.no_play)))
        return
    if args.cmd == "listen":
        _print(
            asyncio.run(
                pipe.turn_listen(seconds=args.seconds, play=not args.no_play)
            )
        )
        return
    if args.cmd == "roundtrip":
        _print(asyncio.run(pipe.roundtrip(args.text)))


if __name__ == "__main__":
    main()
