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


# Whisper emits these on silence/noise: they come from subtitle credits in its
# training data, not from the user. Rejecting them is ASR-quality filtering
# (like echo rejection), not intent routing; real speech never matches.
_HALLUCINATION_MARKERS = (
    "字幕by",
    "字幕由",
    "字幕志愿者",
    "索兰娅",
    "请不吝点赞",
    "订阅转发",
    "打赏支持明镜",
    "明镜与点点",
    "感谢观看",
    "谢谢观看",
    "谢谢大家观看",
    "amaraorg",
    # Traditional forms, which Whisper often prefers for these credits.
    "請不吝點贊",
    "請不吝點讚",
    "訂閱轉發",
    "打賞支持明鏡",
    "明鏡與點點",
    "感謝觀看",
    "謝謝觀看",
    "謝謝大家觀看",
)


def is_hallucination(text: str) -> bool:
    compact = normalize(text)
    if not compact:
        return False
    return any(marker in compact for marker in _HALLUCINATION_MARKERS)
