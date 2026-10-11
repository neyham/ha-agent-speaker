"""Non-destructive gateway checks. Never plays audio or calls HA write services."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .filter import split_wake


def _row(name: str, ok: bool, detail: Any = None) -> dict[str, Any]:
    return {"name": name, "ok": bool(ok), "detail": detail}


async def run_live(pipe: Any) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    previous_mute = pipe.listen_muted
    previous_window = pipe.command_until
    previous_ack = pipe.last_wake_ack
    pipe.listen_muted = True
    try:
        woke, command = split_wake("小爱同学，请回答一加一")
        rows.append(_row("wake_split", woke and bool(command), command))

        pipe.last_spoken = "在"
        rows.append(
            _row(
                "short_echo_is_exact_only",
                pipe.is_echo("在") and not pipe.is_echo("在客厅吗"),
            )
        )
        pipe.last_spoken = ""

        pipe.last_wake_ack = 0.0
        first = await pipe.turn_after_stt("小爱同学", play=False, require_wake=True)
        second = await pipe.turn_after_stt("小爱同学", play=False, require_wake=True)
        rows.append(
            _row(
                "wake_debounce",
                first.get("reason") == "wake_only"
                and first.get("speech") == "chime"
                and second.get("reason") == "wake_debounce",
            )
        )

        rows.append(await _roundtrip(pipe, "小爱同学", ("小爱", "小艾", "同学", "同學")))
        rows.append(await _roundtrip(pipe, "今天天气不错", ("今天", "天气", "天氣")))
        rows.append(await _agent_basic(pipe))
        rows.append(await _kws(pipe))
        rows.append(_ha_read_check(pipe))
    except Exception as exc:
        rows.append(_row("crash", False, str(exc)))
    finally:
        pipe.listen_muted = previous_mute
        # The synthetic wake must not leave the real microphone listening.
        pipe.command_until = previous_window
        pipe.last_wake_ack = previous_ack

    failed = [row for row in rows if not row["ok"]]
    return {
        "ok": not failed,
        "passed": len(rows) - len(failed),
        "failed": len(failed),
        "tests": rows,
    }


async def _roundtrip(
    pipe: Any, text: str, expected_parts: tuple[str, ...]
) -> dict[str, Any]:
    result = await pipe.roundtrip(text)
    heard = result.get("heard") or ""
    return _row(
        f"piper_whisper:{text}",
        any(part in heard for part in expected_parts),
        {"heard": heard},
    )


async def _agent_basic(pipe: Any) -> dict[str, Any]:
    result = await pipe.turn_text(
        "一加一等于几？", play=False, source="selftest", isolated=True
    )
    return _row(
        "agent_basic",
        not result.get("skipped") and not result.get("error") and bool(result.get("speech")),
        {
            "speech": result.get("speech"),
            "model": result.get("model"),
            "error": result.get("error"),
            "seconds": result.get("seconds"),
        },
    )


async def _kws(pipe: Any) -> dict[str, Any]:
    from .pulse import wav_pcm16_mono
    from .wake_kws import get_kws

    kws = get_kws(pipe.settings)
    if kws is None:
        return _row("kws_xiaoai", False, "KWS model not loaded")
    # Piper adds random variation (noise_scale), so one synthetic sample can
    # land just under the KWS threshold. A real failure misses both attempts.
    attempts: list[list[str]] = []
    for _ in range(2):
        spoken = await pipe.speak("小爱同学", play=False)
        path = Path(spoken["wav"])
        try:
            pcm, rate = wav_pcm16_mono(path)
        finally:
            path.unlink(missing_ok=True)
        hits = kws.detect_all(pcm, rate)
        attempts.append(hits)
        if "小爱同学" in " ".join(hits):
            break
    return _row(
        "kws_xiaoai",
        "小爱同学" in " ".join(attempts[-1]),
        {"hits": attempts[-1], "attempts": len(attempts)},
    )


def _ha_read_check(pipe: Any) -> dict[str, Any]:
    if not pipe.agent.ha:
        return _row("ha_read", True, "skipped: HA_TOKEN is not configured")
    readable = [
        eid
        for eid in pipe.settings.ha_allowed_entities
        if eid.split(".", 1)[0] in pipe.settings.ha_read_domains
    ]
    if not readable:
        return _row(
            "ha_read",
            True,
            "skipped: no HA_ALLOWED_ENTITIES entry in HA_READ_DOMAINS",
        )
    result = pipe.agent.ha.get_state(readable[0])
    return _row("ha_read", bool(result.get("ok")), result)
