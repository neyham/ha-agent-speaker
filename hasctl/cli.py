"""`has` command-line entry point."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from typing import Any

from . import __version__, audio
from .envfile import SECRET_KEYS, parse_csv, parse_entity_map, redact, render_entity_map
from .policy import DENIED_PREFIXES, HIGH_RISK_DOMAINS, entity_problem
from .runtime import HttpError, Runtime, find_home, ha_request
from .doctor import container_names
from .term import bold, die, dim, green, heading, line, red, table, yellow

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


def _gateway(rt: Runtime, method: str, path: str, body: Any = None, timeout: float = 60) -> Any:
    try:
        return rt.gateway(method, path, body, timeout=timeout)
    except HttpError as exc:
        if exc.status == 503:
            raise SystemExit(die("管理 API 未启用：has setup 生成令牌后 has up"))
        if exc.status == 401:
            raise SystemExit(die("令牌不匹配：.env 改过后需要 has up 重建 gateway"))
        raise SystemExit(die(exc.detail))
    except OSError as exc:
        raise SystemExit(die(f"连不上网关 {rt.gateway_url}（{exc}）。has ps / has logs 看看"))


def _restart_hint(rt: Runtime, apply: bool) -> int:
    if apply:
        print(dim("  应用配置：docker compose up -d gateway"))
        return rt.compose("up", "-d", "gateway").returncode
    print(dim(f"  配置已保存。运行 {bold('has up')} 生效。"))
    return 0


# ---- service lifecycle -----------------------------------------------------


def _wait_ready(rt: Runtime) -> None:
    print(dim("  等待网关就绪…"))
    health = rt.wait_healthy(90)
    if health:
        print(green("  ✓ 网关已就绪") + f"  状态 {STATE_LABEL.get(health.get('state'), health.get('state'))}")
    else:
        print(yellow("  ! 网关 90 秒内未就绪，首次启动下载模型可能更久：has logs -f"))


def cmd_up(rt: Runtime, args: argparse.Namespace) -> int:
    code = rt.compose("up", "-d", "--build", *args.services).returncode
    if code == 0 and not args.services:
        _wait_ready(rt)
    return code


def cmd_down(rt: Runtime, args: argparse.Namespace) -> int:
    return rt.compose("down").returncode


def cmd_restart(rt: Runtime, args: argparse.Namespace) -> int:
    # `up -d` (not `restart`) so .env changes are picked up.
    services = args.services or ["gateway"]
    code = rt.compose("up", "-d", "--force-recreate", *services).returncode
    if code == 0 and "gateway" in services:
        _wait_ready(rt)
    return code


def cmd_logs(rt: Runtime, args: argparse.Namespace) -> int:
    extra = ["-f"] if args.follow else []
    try:
        return rt.compose("logs", "--tail", str(args.tail), *extra, *(args.services or ["gateway"])).returncode
    except KeyboardInterrupt:
        return 0


def cmd_ps(rt: Runtime, args: argparse.Namespace) -> int:
    return rt.compose("ps").returncode


# ---- status ------------------------------------------------------------------


def cmd_status(rt: Runtime, args: argparse.Namespace) -> int:
    health = rt.health()
    if args.json:
        print(json.dumps(health or {"ok": False}, ensure_ascii=False, indent=2))
        return 0 if health else 1
    print(bold("ha-agent-speaker") + dim(f"  {rt.home}"))
    services = rt.services()
    for name in container_names(rt.env()):
        state = services.get(name, "未创建")
        line("ok" if state.startswith("running") else "fail", f"{name:<8} {state}")
    if not health:
        line("fail", f"网关无响应 {rt.gateway_url}")
        return 1
    L = health.get("listener") or {}
    print()
    print(f"  状态    {bold(STATE_LABEL.get(health.get('state'), str(health.get('state'))))}")
    print(f"  模型    {health.get('model')}" + ("" if health.get("agent_configured") else red("  (未配置)")))
    print(f"  唤醒词  {'已加载' if (health.get('kws') or {}).get('loaded') else red('未加载')}")
    print(f"  麦克风  电平 {L.get('rms')}  噪声底 {L.get('noise_floor')}  阈值 {L.get('speech_threshold')}")
    print(f"  统计    唤醒 {L.get('wakes')}  指令 {L.get('utterances')}")
    print(f"  HA      {'已接入' if health.get('ha_tools') else '未接入'}，可写实体 {health.get('write_entity_count')}")
    if rt.env().get("GATEWAY_ADMIN_TOKEN"):
        try:
            s = rt.gateway("GET", "/api/status", timeout=3)
            last = s.get("last_turn")
            if last:
                when = time.strftime("%H:%M:%S", time.localtime(last["ts"]))
                print(f"  最近    {when} “{last.get('transcript')}” → {last.get('speech')}")
            if s.get("privacy_muted"):
                print(yellow(f"  {describe_mute(s.get('mute'))}"))
        except (HttpError, OSError):
            pass
    return 0


def cmd_doctor(rt: Runtime, args: argparse.Namespace) -> int:
    from . import doctor

    return doctor.run(rt, offline=args.offline)


def cmd_setup(rt: Runtime, args: argparse.Namespace) -> int:
    from . import setup

    return setup.run(rt, args.only)


def cmd_monitor(rt: Runtime, args: argparse.Namespace) -> int:
    from . import monitor

    return monitor.run(rt)


# ---- talking ---------------------------------------------------------------


def _print_turn(res: dict[str, Any]) -> None:
    for step in res.get("tools") or []:
        result = step.get("result") or {}
        ok = result.get("ok")
        target = (step.get("args") or {}).get("entity_id") or (step.get("args") or {}).get("query") or ""
        detail = "" if ok else f" {red(str(result.get('error')))}"
        print(dim(f"  ⚙ {step.get('tool')} {target}") + detail)
    if res.get("error"):
        print(red(f"  ✗ {res['error']}"))
    print(f"  🔊 {bold(res.get('speech') or '(无回复)')}")
    sec = res.get("seconds") or {}
    timing = "  ".join(f"{k} {v:.2f}s" for k, v in sec.items())
    if timing:
        print(dim(f"  {timing}"))
    if res.get("follow_up"):
        print(dim("  （回复是问句，正在聆听追问）"))


def cmd_ask(rt: Runtime, args: argparse.Namespace) -> int:
    text = " ".join(args.text).strip()
    if not text:
        if sys.stdin.isatty():
            return _chat(rt, args)
        text = sys.stdin.read().strip()
    res = _gateway(rt, "POST", "/api/ask", {"text": text, "play": not args.no_play}, timeout=120)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        _print_turn(res)
    return 0 if not res.get("error") else 1


def _chat(rt: Runtime, args: argparse.Namespace) -> int:
    print(dim("文字对话（有上下文）。空行或 Ctrl-D 退出。"))
    while True:
        try:
            text = input(bold("你> ")).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not text:
            return 0
        _print_turn(_gateway(rt, "POST", "/api/ask", {"text": text, "play": not args.no_play}, timeout=120))


def cmd_say(rt: Runtime, args: argparse.Namespace) -> int:
    res = _gateway(rt, "POST", "/api/say", {"text": " ".join(args.text)})
    print(dim(f"  合成 {res.get('tts_seconds')}s  播放 {res.get('play_seconds')}s"))
    return 0


def cmd_wake(rt: Runtime, args: argparse.Namespace) -> int:
    res = _gateway(rt, "POST", "/api/wake")
    print(f"  🎙 请说出指令（{res.get('listening_seconds')}s 内）")
    return 0


def parse_duration(text: str) -> float:
    """"30m" / "2h" / "1d" / "45" (minutes) → minutes."""

    text = text.strip().lower()
    units = {"m": 1, "h": 60, "d": 1440}
    scale = units.get(text[-1:], None)
    number = text[:-1] if scale else text
    try:
        minutes = float(number) * (scale or 1)
    except ValueError:
        raise ValueError(f"看不懂的时长 {text!r}，例如 30m、2h、1d") from None
    if not 0 < minutes <= 7 * 1440:
        raise ValueError("时长需在 1 分钟到 7 天之间")
    return minutes


def describe_mute(mute: dict | None) -> str:
    if not mute or not mute.get("muted"):
        return "麦克风开启"
    until = mute.get("until")
    when = time.strftime("%m-%d %H:%M", time.localtime(until)) if until else None
    if mute.get("reason") == "schedule":
        return f"定时静音中，{when} 自动恢复（has unmute 可临时打开）"
    return f"隐私静音中，{when} 自动恢复（或 has unmute）" if when else "隐私静音中，直到 has unmute"


def cmd_mute(rt: Runtime, args: argparse.Namespace) -> int:
    muted = args.cmd == "mute"
    body: dict = {"muted": muted}
    if muted and args.duration:
        try:
            body["minutes"] = parse_duration(args.duration)
        except ValueError as exc:
            print(red(f"  {exc}"))
            return 2
    res = _gateway(rt, "POST", "/api/mute", body)
    mute = res.get("mute") or {}
    print(f"  {describe_mute(mute)}")
    schedule = rt.env().get("MUTE_SCHEDULE")
    if not muted and schedule:
        print(dim(f"  定时静音 {schedule} 下一个时段照常生效"))
    return 0


def cmd_reset(rt: Runtime, args: argparse.Namespace) -> int:
    _gateway(rt, "POST", "/api/conversation/reset")
    print("  上下文已清空")
    return 0


def cmd_history(rt: Runtime, args: argparse.Namespace) -> int:
    turns = _gateway(rt, "GET", f"/api/history?limit={args.limit}")["turns"]
    if args.json:
        print(json.dumps(turns, ensure_ascii=False, indent=2))
        return 0
    if not turns:
        print(dim("  还没有对话"))
    for t in turns:
        when = time.strftime("%H:%M:%S", time.localtime(t["ts"]))
        src = {"voice": "语音", "api": "文字", "selftest": "自检"}.get(t.get("source"), "?")
        total = (t.get("seconds") or {}).get("total")
        print(f"{dim(when)} [{src}] {t.get('transcript')}" + (dim(f"  {total:.1f}s") if total else ""))
        tools = " ".join(x["tool"] + ("" if x.get("ok") else "✗") for x in t.get("tools") or [])
        print(f"         → {t.get('speech')}" + (dim(f"  [{tools}]") if tools else ""))
    return 0


def cmd_selftest(rt: Runtime, args: argparse.Namespace) -> int:
    print(dim("  自检：语音合成→识别→唤醒词→大模型→HA 只读（不出声、不写设备）…"))
    res = _gateway(rt, "POST", "/api/selftest", timeout=300)
    for t in res.get("tests", []):
        detail = t.get("detail")
        detail = json.dumps(detail, ensure_ascii=False) if isinstance(detail, (dict, list)) else (detail or "")
        line("ok" if t["ok"] else "fail", t["name"], detail[:160])
    print(f"\n  {res.get('passed')} 通过，{res.get('failed')} 失败")
    return 0 if res.get("ok") else 1


def cmd_ui(rt: Runtime, args: argparse.Namespace) -> int:
    token = rt.env().get("GATEWAY_ADMIN_TOKEN")
    if not token:
        return die("未设置 GATEWAY_ADMIN_TOKEN：运行 has setup")
    port = rt.env().get("GATEWAY_PORT", "18080")
    url = f"http://127.0.0.1:{port}/#token={token}"
    print(f"  本机打开：{bold(url)}")
    host = socket.gethostname()
    user = os.environ.get("USER", "user")
    print(f"  远程查看：ssh -L {port}:127.0.0.1:{port} {user}@{host}  然后在自己电脑上打开上面的链接")
    print(dim("  链接含管理令牌，别贴到聊天或工单里。"))
    if args.open and (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) and shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return 0


# ---- config ------------------------------------------------------------------


def cmd_config(rt: Runtime, args: argparse.Namespace) -> int:
    env = rt.env()
    if args.action in (None, "show"):
        values = env.items()
        rows = [[k, redact(k, v)] for k, v in values.items()]
        table(rows, ["KEY", "VALUE"])
        return 0
    if args.action == "get":
        if not args.items:
            return die("用法：has config get KEY")
        key = args.items[0]
        if key in SECRET_KEYS and not args.reveal:
            print(redact(key, env.get(key)))
        else:
            print(env.get(key))
        return 0
    if args.action == "set":
        if not args.items:
            return die("用法：has config set KEY=VALUE [KEY=VALUE ...]")
        for item in args.items:
            if "=" not in item:
                return die(f"缺少 '='：{item}")
            key, value = item.split("=", 1)
            env.set(key.strip(), value.strip())
            print(f"  {key.strip()} = {redact(key.strip(), value.strip())}")
        env.save()
        return _restart_hint(rt, args.apply)
    if args.action == "edit":
        editor = os.environ.get("EDITOR") or shutil.which("nano") or shutil.which("vi") or "vi"
        return subprocess.call([editor, str(rt.env_path)])
    if args.action == "path":
        print(rt.env_path)
        return 0
    return die(f"未知操作 {args.action}")


# ---- Home Assistant entities -------------------------------------------------


def _ha(rt: Runtime) -> tuple[str, str]:
    env = rt.env()
    url, token = env.get("HA_URL"), env.get("HA_TOKEN")
    if not token:
        raise SystemExit(die("未配置 HA_TOKEN：has setup --only ha"))
    return url, token


def cmd_entities(rt: Runtime, args: argparse.Namespace) -> int:
    url, token = _ha(rt)
    env = rt.env()
    try:
        states = ha_request(url, token, "/api/states")
    except (HttpError, OSError) as exc:
        return die(f"读取 HA 实体失败：{exc}")
    allowed = parse_entity_map(env.get("HA_ALLOWED_ENTITIES"))
    write_domains = set(parse_csv(env.get("HA_WRITE_DOMAINS", "light,climate,fan")))
    read_domains = set(parse_csv(env.get("HA_READ_DOMAINS", "sensor,climate,light,fan")))
    denied = set(parse_csv(env.get("HA_DENIED_ENTITIES")))
    query = (args.query or "").lower()
    rows = []
    for s in sorted(states, key=lambda s: s["entity_id"]):
        eid = s["entity_id"]
        name = (s.get("attributes") or {}).get("friendly_name") or ""
        domain = eid.split(".", 1)[0]
        if args.domain and domain != args.domain:
            continue
        if query and query not in eid.lower() and query not in name.lower():
            continue
        if eid in allowed:
            access = green("可写")
        elif entity_problem(eid, write_domains, denied) is None:
            access = "可加入"
        elif domain in read_domains and not eid.startswith(DENIED_PREFIXES) and eid not in denied:
            access = dim("只读")
        else:
            access = dim("—")
        if args.writable and "可" not in access:
            continue
        rows.append([access, name, dim(eid), str(s.get("state", ""))])
    table(rows, ["权限", "名称", "entity_id", "状态"])
    print(dim(f"\n  共 {len(rows)} 个。加入白名单：has allow <entity_id> [口语名]"))
    return 0


def cmd_allow(rt: Runtime, args: argparse.Namespace) -> int:
    env = rt.env()
    allowed = parse_entity_map(env.get("HA_ALLOWED_ENTITIES"))
    write_domains = set(parse_csv(env.get("HA_WRITE_DOMAINS", "light,climate,fan")))
    denied = set(parse_csv(env.get("HA_DENIED_ENTITIES")))
    eid = args.entity_id.strip()
    problem = entity_problem(eid, write_domains, denied)
    if problem:
        domain = eid.split(".", 1)[0]
        hint = ""
        if problem.endswith("不在 HA_WRITE_DOMAINS 中"):
            risk = "（高风险域，先确认物理后果）" if domain in HIGH_RISK_DOMAINS else ""
            hint = f"\n  如确需控制：has config set HA_WRITE_DOMAINS={','.join(sorted(write_domains | {domain}))}{risk}"
        return die(f"{eid} 不能加入：{problem}{hint}")
    label = (args.label or "").strip()
    if not label and env.get("HA_TOKEN"):
        try:
            state = ha_request(env.get("HA_URL"), env.get("HA_TOKEN"), f"/api/states/{eid}")
            label = (state.get("attributes") or {}).get("friendly_name") or ""
        except HttpError as exc:
            if exc.status == 404:
                return die(f"HA 里没有 {eid}")
        except OSError:
            pass
    allowed[eid] = (label or eid).replace(",", "，").replace(":", "：")
    env.set("HA_ALLOWED_ENTITIES", render_entity_map(allowed))
    env.save()
    print(f"  {green('✓')} {allowed[eid]} ({eid}) 已加入可写白名单")
    read_domains = set(parse_csv(env.get("HA_READ_DOMAINS", "sensor,climate,light,fan")))
    domain = eid.split(".", 1)[0]
    if domain not in read_domains:
        print(yellow(f"  ! {domain} 不在 HA_READ_DOMAINS：能控制但问不了状态。需要的话："))
        print(f"    has config set HA_READ_DOMAINS={','.join(sorted(read_domains | {domain}))}")
    return _restart_hint(rt, args.apply)


def cmd_disallow(rt: Runtime, args: argparse.Namespace) -> int:
    env = rt.env()
    allowed = parse_entity_map(env.get("HA_ALLOWED_ENTITIES"))
    if args.entity_id not in allowed:
        return die(f"{args.entity_id} 不在白名单里")
    label = allowed.pop(args.entity_id)
    env.set("HA_ALLOWED_ENTITIES", render_entity_map(allowed))
    env.save()
    print(f"  {label} ({args.entity_id}) 已移出白名单")
    return _restart_hint(rt, args.apply)


# ---- audio -------------------------------------------------------------------


def cmd_audio(rt: Runtime, args: argparse.Namespace) -> int:
    if not audio.available():
        return die("找不到 pactl")
    env = rt.env()
    if args.action in (None, "devices"):
        configured = env.get("PULSE_SOURCE")
        heading("输入（麦克风）")
        for d in audio.sources(include_monitors=args.all):
            tags = [t for t, on in (("默认", d.is_default), ("已配置", d.name == configured)) if on]
            print(f"  {'●' if d.name == configured else ' '} {d.description}  {dim(d.name)}" + (f"  {green(' '.join(tags))}" if tags else ""))
        heading("输出（扬声器）")
        for d in audio.sinks():
            print(f"  {'●' if d.is_default else ' '} {d.description}  {dim(d.name)}" + (f"  {green('默认')}" if d.is_default else ""))
        return 0
    if args.action == "test":
        source = env.get("PULSE_SOURCE")
        print(f"  录音 {args.seconds:g}s（{source or '系统默认输入'}），请说话…")
        wav = audio.record(args.seconds + 0.2, source)
        try:
            lv = audio.levels(wav)
            print(f"  噪声底 {lv['floor']:.0f}  峰值 {lv['peak']:.0f}  整体 {lv['rms']:.0f}  削波 {lv['clipped']}%")
            if lv["peak"] < 800:
                line("warn", "太小声", "调大增益或靠近麦克风")
            elif lv["clipped"] > 0.5:
                line("warn", "削波", "has config set PULSE_SOURCE_VOLUME=50%")
            else:
                line("ok", "电平正常")
            print("  回放…")
            audio.play(wav)
        finally:
            wav.unlink(missing_ok=True)
        return 0
    if args.action == "aec":
        script = rt.home / "enable-aec.sh"
        code = subprocess.call([str(script)])
        if code == 0 and "aec_mic" in {d.name for d in audio.sources()}:
            env.set("PULSE_SOURCE", "aec_mic")
            env.save()
            print(f"  {green('✓')} PULSE_SOURCE=aec_mic")
            return _restart_hint(rt, args.apply)
        return code
    return die(f"未知操作 {args.action}")


# ---- parser ------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="has",
        description="ha-agent-speaker 控制台：配置、诊断、监控本机语音助手。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "常用流程：\n"
            "  has setup        交互式配置（麦克风、大模型、HA、白名单）\n"
            "  has up           构建并启动\n"
            "  has doctor       逐层诊断\n"
            "  has monitor      实时面板（TUI）\n"
            "  has ui           网页控制台链接\n"
            "  has ask 现在几点  文字提问（本机播报）\n"
        ),
    )
    p.add_argument("--home", help="运行目录（默认 $HAS_HOME 或 /srv/ha-agent-speaker）")
    p.add_argument("-V", "--version", action="version", version=f"has {__version__}")
    sub = p.add_subparsers(dest="cmd", metavar="<命令>")

    def add(name: str, func, help_text: str, aliases: tuple[str, ...] = ()) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_text, aliases=list(aliases), description=help_text)
        sp.set_defaults(func=func)
        return sp

    sp = add("setup", cmd_setup, "交互式配置向导")
    sp.add_argument("--only", nargs="+", choices=["audio", "agent", "ha", "entities"], help="只运行某几步")
    sp = add("doctor", cmd_doctor, "逐层诊断并给出修复建议")
    sp.add_argument("--offline", action="store_true", help="不请求大模型和 HA")
    sp = add("status", cmd_status, "一屏状态", ("st",))
    sp.add_argument("--json", action="store_true")
    add("monitor", cmd_monitor, "实时面板（TUI）", ("top",))
    sp = add("ui", cmd_ui, "打印网页控制台链接")
    sp.add_argument("--open", action="store_true", help="在本机浏览器打开")

    sp = add("up", cmd_up, "构建并启动（docker compose up -d --build）")
    sp.add_argument("services", nargs="*")
    add("down", cmd_down, "停止并移除容器")
    sp = add("restart", cmd_restart, "重建服务以加载新配置（默认 gateway）")
    sp.add_argument("services", nargs="*")
    sp = add("logs", cmd_logs, "查看日志（默认 gateway）")
    sp.add_argument("services", nargs="*")
    sp.add_argument("-f", "--follow", action="store_true")
    sp.add_argument("-n", "--tail", type=int, default=100)
    add("ps", cmd_ps, "容器列表")

    sp = add("ask", cmd_ask, "文字提问（不需要唤醒词）；不带参数进入对话模式")
    sp.add_argument("text", nargs="*")
    sp.add_argument("--no-play", action="store_true", help="不在本机播报")
    sp.add_argument("--json", action="store_true")
    sp = add("say", cmd_say, "用本机扬声器朗读文字（不经过大模型）")
    sp.add_argument("text", nargs="+")
    add("wake", cmd_wake, "模拟唤醒：提示音后直接说指令")
    sp = add("mute", cmd_mute, "隐私静音：关闭麦克风（重启后保持）")
    sp.add_argument("duration", nargs="?", help="可选时长，如 30m、2h、1d；到时自动恢复")
    add("unmute", cmd_mute, "取消隐私静音")
    add("reset", cmd_reset, "清空多轮对话上下文")
    sp = add("history", cmd_history, "最近对话")
    sp.add_argument("-n", "--limit", type=int, default=10)
    sp.add_argument("--json", action="store_true")
    add("selftest", cmd_selftest, "不出声的闭环自检")

    sp = add("config", cmd_config, "查看/修改 .env（密钥自动打码）")
    sp.add_argument("action", nargs="?", choices=["show", "get", "set", "edit", "path"])
    sp.add_argument("items", nargs="*")
    sp.add_argument("--reveal", action="store_true", help="get 时显示密钥原文")
    sp.add_argument("--apply", action="store_true", help="set 后立即重建 gateway")

    sp = add("entities", cmd_entities, "列出 HA 实体及语音权限", ("ent",))
    sp.add_argument("query", nargs="?")
    sp.add_argument("-d", "--domain")
    sp.add_argument("-w", "--writable", action="store_true", help="只看可写/可加入的")
    sp = add("allow", cmd_allow, "把实体加入可写白名单")
    sp.add_argument("entity_id")
    sp.add_argument("label", nargs="?", help="口语名，默认用 HA 的 friendly_name")
    sp.add_argument("--apply", action="store_true")
    sp = add("disallow", cmd_disallow, "把实体移出可写白名单")
    sp.add_argument("entity_id")
    sp.add_argument("--apply", action="store_true")

    sp = add("audio", cmd_audio, "音频设备：devices | test | aec")
    sp.add_argument("action", nargs="?", choices=["devices", "test", "aec"])
    sp.add_argument("--all", action="store_true", help="devices 时包含 monitor 源")
    sp.add_argument("-s", "--seconds", type=float, default=3.0)
    sp.add_argument("--apply", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    rt = Runtime(find_home(args.home))
    if args.cmd not in {"ui"} and not (rt.home / "docker-compose.yml").is_file():
        return die(f"{rt.home} 不是运行目录。先运行仓库里的 ./compose/install-host.sh，或用 --home 指定。")
    try:
        return int(args.func(rt, args) or 0)
    except KeyboardInterrupt:
        print()
        return 130
    except RuntimeError as exc:
        return die(str(exc))
