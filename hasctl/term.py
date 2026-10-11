"""Terminal output and prompts. Colors honor NO_COLOR and non-TTY output."""

from __future__ import annotations

import getpass
import os
import sys
from typing import Sequence

_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR") and os.environ.get("TERM") != "dumb"


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def bold(text: str) -> str:
    return _c("1", text)


def dim(text: str) -> str:
    return _c("2", text)


def green(text: str) -> str:
    return _c("32", text)


def yellow(text: str) -> str:
    return _c("33", text)


def red(text: str) -> str:
    return _c("31", text)


def cyan(text: str) -> str:
    return _c("36", text)


MARK = {"ok": green("✓"), "warn": yellow("!"), "fail": red("✗"), "skip": dim("–"), "info": cyan("•")}


def line(kind: str, text: str, hint: str = "") -> None:
    print(f"  {MARK.get(kind, ' ')} {text}")
    if hint:
        for row in hint.splitlines():
            print(f"      {dim(row)}")


def heading(text: str) -> None:
    print()
    print(bold(text))


def die(text: str, code: int = 1) -> int:
    print(red("error: ") + text, file=sys.stderr)
    return code


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        value = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        value = ""
    return value or default


def ask_secret(prompt: str, has_current: bool) -> str:
    """Return a new secret, or "" to keep the current one. Never echoes."""

    suffix = " (回车保留当前值)" if has_current else ""
    try:
        return getpass.getpass(f"{prompt}{suffix}: ").strip()
    except EOFError:
        return ""


def confirm(prompt: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    try:
        value = input(f"{prompt} [{hint}]: ").strip().lower()
    except EOFError:
        return default
    if not value:
        return default
    return value in {"y", "yes", "是", "好"}


def choose(prompt: str, options: Sequence[str], default: int = 0) -> int:
    for i, option in enumerate(options, 1):
        marker = bold("›") if i - 1 == default else " "
        print(f"  {marker} {i}. {option}")
    while True:
        raw = ask(prompt, str(default + 1))
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return int(raw) - 1
        print(yellow(f"  请输入 1–{len(options)}"))


def choose_many(prompt: str, count: int) -> list[int]:
    """Parse "1,3,5-7" into zero-based indexes. Empty input selects nothing."""

    while True:
        raw = ask(prompt, "")
        if not raw:
            return []
        picked: list[int] = []
        try:
            for part in raw.replace("，", ",").split(","):
                part = part.strip()
                if not part:
                    continue
                if "-" in part:
                    lo, hi = part.split("-", 1)
                    picked.extend(range(int(lo), int(hi) + 1))
                else:
                    picked.append(int(part))
        except ValueError:
            print(yellow("  格式示例：1,3,5-7"))
            continue
        if all(1 <= n <= count for n in picked):
            return sorted({n - 1 for n in picked})
        print(yellow(f"  编号范围是 1–{count}"))


def table(rows: Sequence[Sequence[str]], header: Sequence[str] | None = None) -> None:
    import unicodedata

    def width(text: str) -> int:
        # Strip ANSI and count East Asian wide characters as two columns.
        import re

        plain = re.sub(r"\033\[[0-9;]*m", "", text)
        return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in plain)

    data = [list(map(str, r)) for r in rows]
    if header:
        data.insert(0, [bold(h) for h in header])
    if not data:
        return
    cols = max(len(r) for r in data)
    widths = [max((width(r[i]) for r in data if i < len(r)), default=0) for i in range(cols)]
    for r in data:
        cells = [cell + " " * (widths[i] - width(cell)) for i, cell in enumerate(r)]
        print("  " + "  ".join(cells).rstrip())
