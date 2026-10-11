"""`has monitor`: live curses dashboard over the gateway admin API."""

from __future__ import annotations

import curses
import locale
import time
import unicodedata
from typing import Any

from .runtime import HttpError, Runtime

STATE_LABEL = {
    "starting": "启动中",
    "idle": "待命",
    "listening": "聆听中",
    "transcribing": "识别中",
    "thinking": "思考中",
    "speaking": "播报中",
    "muted": "已静音",
    "error": "异常",
}
STATE_COLOR = {
    "idle": 0,
    "starting": 0,
    "listening": 1,
    "transcribing": 4,
    "thinking": 3,
    "speaking": 2,
    "muted": 5,
    "error": 5,
}


def _w(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


def width(text: str) -> int:
    return sum(_w(ch) for ch in text)


def clip(text: str, width: int) -> str:
    out, used = [], 0
    for ch in str(text).replace("\n", " "):
        w = _w(ch)
        if used + w > width:
            break
        out.append(ch)
        used += w
    return "".join(out)


def _fmt_dur(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s // 3600}h{s % 3600 // 60:02d}m"


def _event_text(ev: dict[str, Any]) -> str | None:
    t = ev.get("type")
    if t == "state":
        return f"状态 → {STATE_LABEL.get(ev.get('state'), ev.get('state'))}"
    if t == "wake":
        return f"唤醒 {ev.get('keyword', '')}"
    if t == "transcript":
        return f"识别 “{ev.get('text', '')}” ({ev.get('seconds')}s)"
    if t == "tool":
        target = (ev.get("args") or {}).get("entity_id") or (ev.get("args") or {}).get("query") or ""
        return f"{ev.get('tool')} {target} → {'ok' if ev.get('ok') else ev.get('error')}"
    if t == "skip":
        return f"跳过 {ev.get('reason')} “{ev.get('transcript', '')}”"
    if t == "error":
        return f"错误 [{ev.get('where')}] {ev.get('message')}"
    if t == "turn":
        return f"回复 “{(ev.get('turn') or {}).get('speech', '')}”"
    if t == "mute":
        return "麦克风已静音" if ev.get("muted") else "麦克风已开启"
    if t == "speech_start":
        return "检测到说话"
    if t == "conversation_reset":
        return "上下文已清空"
    return None


class Monitor:
    def __init__(self, rt: Runtime) -> None:
        self.rt = rt
        self.status: dict[str, Any] = {}
        self.turns: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.last_id = 0
        self.error = ""
        self.flash = ""
        self.flash_until = 0.0
        self.scale = 8000.0

    # ---- data ----------------------------------------------------------

    def poll_status(self) -> None:
        try:
            self.status = self.rt.gateway("GET", "/api/status", timeout=2)
            self.error = ""
        except HttpError as exc:
            self.error = str(exc)
        except OSError as exc:
            self.error = f"连不上网关 {self.rt.gateway_url}: {exc}"

    def poll_log(self) -> None:
        try:
            rows = self.rt.gateway("GET", f"/api/log?after={self.last_id}", timeout=2)["events"]
        except (HttpError, OSError, KeyError):
            return
        new_turn = False
        for ev in rows:
            self.last_id = max(self.last_id, ev.get("id", 0))
            if ev.get("type") == "turn":
                new_turn = True
            text = _event_text(ev)
            if text:
                self.events.append({"ts": ev.get("ts", time.time()), "type": ev.get("type"), "text": text})
        self.events = self.events[-200:]
        if new_turn or not self.turns:
            self.poll_turns()

    def poll_turns(self) -> None:
        try:
            self.turns = self.rt.gateway("GET", "/api/history?limit=20", timeout=2)["turns"]
        except (HttpError, OSError, KeyError):
            pass

    def act(self, method: str, path: str, body: Any = None, ok: str = "") -> None:
        try:
            self.rt.gateway(method, path, body, timeout=60)
            if ok:
                self.say(ok)
        except HttpError as exc:
            self.say(f"失败：{exc.detail}")
        except OSError as exc:
            self.say(f"失败：{exc}")

    def say(self, text: str) -> None:
        self.flash = text
        self.flash_until = time.monotonic() + 3

    # ---- drawing ---------------------------------------------------------

    def put(self, win, y: int, x: int, text: str, attr: int = 0) -> None:
        h, w = win.getmaxyx()
        if y >= h or x >= w - 1:
            return
        try:
            win.addstr(y, x, clip(text, w - 1 - x), attr)
        except curses.error:
            pass

    def draw(self, scr) -> None:
        scr.erase()
        h, w = scr.getmaxyx()
        s = self.status
        L = s.get("listener") or {}
        state = s.get("state", "?") if not self.error else "error"
        color = curses.color_pair(STATE_COLOR.get(state, 0)) if curses.has_colors() else 0
        y = 0
        self.put(scr, y, 0, f" HA Agent Speaker v{s.get('version', '?')} ", curses.A_BOLD | curses.A_REVERSE)
        label = STATE_LABEL.get(state, state)
        if s.get("command_window"):
            label += f" {s['command_window']}s"
        self.put(scr, y, 26, f"● {label}", color | curses.A_BOLD)
        right = f"{s.get('model', '')}  运行 {_fmt_dur(s.get('uptime', 0))}"
        self.put(scr, y, max(40, w - len(right) - 2), right, curses.A_DIM)
        y += 2
        if self.error:
            self.put(scr, y, 1, self.error, curses.color_pair(5) | curses.A_BOLD)
            y += 2

        # Mic meter with noise floor and speech threshold markers.
        rms = float(L.get("peak") or L.get("rms") or 0)
        floor = float(L.get("noise_floor") or 0)
        thr = float(L.get("speech_threshold") or 0)
        self.scale = max(4000.0, thr * 2.2, self.scale * 0.99)
        bar_w = max(10, w - 44)
        filled = min(bar_w, int(rms / self.scale * bar_w))
        cells = ["█"] * filled + ["·"] * (bar_w - filled)
        for value, mark in ((floor, "│"), (thr, "┃")):
            i = min(bar_w - 1, int(value / self.scale * bar_w))
            if i >= filled:
                cells[i] = mark
        self.put(scr, y, 1, "麦克风 ")
        meter_attr = curses.color_pair(1) if rms > thr > 0 else 0
        self.put(scr, y, 8, "".join(cells), meter_attr)
        self.put(scr, y, 9 + bar_w, f" {rms:5.0f} 底{floor:5.0f} 阈{thr:5.0f}", curses.A_DIM)
        y += 1
        svc = s.get("services") or {}
        parts = [
            ("麦克风", bool(L.get("mic_open"))),
            ("唤醒词", bool((s.get("kws") or {}).get("loaded"))),
            ("Whisper", bool(svc.get("whisper"))),
            ("Piper", bool(svc.get("piper"))),
            ("大模型", bool(s.get("agent_configured"))),
            ("HA", bool(s.get("ha_tools"))),
        ]
        x = 1
        for name, good in parts:
            mark = "✓" if good else "✗"
            attr = curses.color_pair(1 if good else 5)
            self.put(scr, y, x, f"{mark} {name}", attr)
            x += width(name) + 4
        self.put(
            scr,
            y,
            x + 2,
            f"唤醒 {L.get('wakes', 0)}  指令 {L.get('utterances', 0)}  上下文 {s.get('conversation_turns', 0)} 轮"
            + ("  [隐私静音]" if s.get("privacy_muted") else ""),
            curses.A_DIM,
        )
        y += 2

        # Turns and events split the remaining height.
        footer = h - 2
        avail = footer - y
        turn_rows = max(3, avail * 3 // 5)
        self.put(scr, y, 0, "─ 最近对话 " + "─" * max(0, w - 12), curses.A_DIM)
        y += 1
        rows: list[tuple[str, int]] = []
        for t in reversed(self.turns):
            when = time.strftime("%H:%M:%S", time.localtime(t.get("ts", 0)))
            src = {"voice": "语音", "api": "文字", "selftest": "自检"}.get(t.get("source"), "?")
            rows.append((f" {when} [{src}] {t.get('transcript') or t.get('command')}", curses.A_BOLD))
            sec = t.get("seconds") or {}
            timing = " ".join(f"{k} {sec[k]:.1f}s" for k in ("stt", "llm", "tts", "total") if k in sec)
            tools = " ".join(
                f"{x.get('tool')}{'' if x.get('ok') else '✗'}" for x in t.get("tools") or []
            )
            rows.append((f"          → {t.get('speech', '')}", curses.color_pair(3)))
            if tools or timing or t.get("error"):
                extra = "  ".join(p for p in (tools, timing, t.get("error") or "") if p)
                rows.append((f"            {extra}", curses.A_DIM))
            if len(rows) >= turn_rows:
                break
        if not rows:
            rows.append(("  还没有对话。说“小爱同学”，或按 a 输入文字。", curses.A_DIM))
        for text, attr in rows[:turn_rows]:
            self.put(scr, y, 0, text, attr)
            y += 1
        y = max(y, footer - (avail - turn_rows - 1))
        self.put(scr, y, 0, "─ 事件 " + "─" * max(0, w - 8), curses.A_DIM)
        y += 1
        for ev in reversed(self.events[-max(0, footer - y):]):
            if y >= footer:
                break
            when = time.strftime("%H:%M:%S", time.localtime(ev["ts"]))
            attr = curses.color_pair(5) if ev["type"] == "error" else (
                curses.color_pair(1) if ev["type"] == "wake" else curses.A_DIM
            )
            self.put(scr, y, 1, f"{when}  {ev['text']}", attr)
            y += 1

        keys = " w 唤醒  a 提问  s 朗读  m 静音  c 清上下文  t 自检  q 退出 "
        if self.flash and time.monotonic() < self.flash_until:
            keys = f" {self.flash} "
        self.put(scr, h - 1, 0, keys.ljust(w - 1), curses.A_REVERSE)
        scr.refresh()

    def prompt(self, scr, label: str) -> str:
        # Leave curses for line input: IMEs and CJK editing work properly.
        curses.def_prog_mode()
        curses.endwin()
        try:
            text = input(f"\n{label}: ").strip()
        except (EOFError, KeyboardInterrupt):
            text = ""
        curses.reset_prog_mode()
        scr.refresh()
        return text

    def loop(self, scr) -> None:
        curses.curs_set(0)
        if curses.has_colors():
            curses.use_default_colors()
            for i, c in enumerate(
                (curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_BLUE, curses.COLOR_MAGENTA, curses.COLOR_RED),
                1,
            ):
                curses.init_pair(i, c, -1)
        scr.timeout(120)
        next_log = 0.0
        while True:
            self.poll_status()
            now = time.monotonic()
            if now >= next_log:
                self.poll_log()
                next_log = now + 0.5
            self.draw(scr)
            key = scr.getch()
            if key in (ord("q"), 27):
                return
            if key == ord("w"):
                self.act("POST", "/api/wake", ok="请说出指令")
            elif key == ord("m"):
                muted = not self.status.get("privacy_muted")
                self.act("POST", "/api/mute", {"muted": muted}, ok="已静音" if muted else "已取消静音")
            elif key == ord("c"):
                self.act("POST", "/api/conversation/reset", ok="上下文已清空")
            elif key == ord("a"):
                text = self.prompt(scr, "问点什么（回车发送，空行取消）")
                if text:
                    self.say("思考中…")
                    self.draw(scr)
                    self.act("POST", "/api/ask", {"text": text, "play": True})
            elif key == ord("s"):
                text = self.prompt(scr, "要朗读的文字")
                if text:
                    self.act("POST", "/api/say", {"text": text})
            elif key == ord("t"):
                self.say("自检中，约 10–30 秒…")
                self.draw(scr)
                try:
                    res = self.rt.gateway("POST", "/api/selftest", timeout=180)
                    bad = [t["name"] for t in res.get("tests", []) if not t.get("ok")]
                    self.say("自检通过" if res.get("ok") else "自检失败：" + ", ".join(bad))
                except (HttpError, OSError) as exc:
                    self.say(f"自检失败：{exc}")


def run(rt: Runtime) -> int:
    locale.setlocale(locale.LC_ALL, "")
    if not rt.env().get("GATEWAY_ADMIN_TOKEN"):
        print("未设置 GATEWAY_ADMIN_TOKEN：运行 has setup 生成后 has up")
        return 1
    try:
        curses.wrapper(Monitor(rt).loop)
    except KeyboardInterrupt:
        pass
    return 0
