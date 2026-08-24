from __future__ import annotations

import re


def normalize(text: str) -> str:
    """Normalize punctuation for echo comparison, not intent routing."""

    text = re.sub(r"[。．.！!？?，,、\s]+", "", (text or "").strip())
    return text.lower()


_WAKE_PHRASES = (
    "小爱同学",
    "小愛同學",
    "小艾同学",
    "小艾同學",
    "晓爱同学",
    "小爱同鞋",
    "xiaoai",
)


def split_wake(text: str) -> tuple[bool, str]:
    """Split a wake phrase from a one-shot Whisper transcript."""

    raw = (text or "").strip()
    if not raw:
        return False, ""
    compact = re.sub(r"[\s，,。．.！!？?、]+", "", raw)
    for phrase in _WAKE_PHRASES:
        if phrase in compact:
            command = compact.replace(phrase, "", 1)
            command = re.sub(r"^[哦啊嗯呀吧]+", "", command)
            return True, command
    return False, raw
