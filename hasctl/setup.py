"""`has setup`: interactive configuration of audio, agent, HA, and allow-list."""

from __future__ import annotations

import secrets
from typing import Callable

from . import audio
from .envfile import EnvFile, parse_csv, parse_entity_map, render_entity_map
from .policy import DENIED_PREFIXES, HIGH_RISK_DOMAINS, entity_problem
from .runtime import HttpError, Runtime, agent_ping, ha_request
from .term import ask, ask_secret, bold, choose, choose_many, confirm, dim, green, heading, line, red, table, yellow

SECTIONS = ("audio", "agent", "ha", "entities", "token")

AGENT_PRESETS = (
    # label, base url, model hint, thinking
    ("DeepSeek（默认）", "https://api.deepseek.com", "deepseek-v4-flash", "disabled"),
    ("本地 Ollama", "http://127.0.0.1:11434/v1", "", "omit"),
    ("其他 OpenAI 兼容接口", "", "", "omit"),
)


def ensure_token(env: EnvFile) -> bool:
    if env.get("GATEWAY_ADMIN_TOKEN"):
        return False
    env.set("GATEWAY_ADMIN_TOKEN", secrets.token_urlsafe(24))
    return True


def setup_audio(rt: Runtime, env: EnvFile) -> None:
    heading("① 麦克风与扬声器")
    if not audio.available():
        line("fail", "找不到 pactl，先安装 PipeWire/PulseAudio 客户端工具")
        return
    devices = audio.sources()
    if not devices:
        line("fail", "没有找到任何输入设备")
        return
    current = env.get("PULSE_SOURCE")
    labels = []
    default_index = 0
    for i, dev in enumerate(devices):
        tags = []
        if dev.is_default:
            tags.append("系统默认")
        if dev.name == current:
            tags.append("当前配置")
            default_index = i
        elif not current and dev.is_default:
            default_index = i
        if "aec" in dev.name.lower() or "echo" in dev.name.lower():
            tags.append("回声消除")
        labels.append(dev.description + (dim(f"  [{', '.join(tags)}]") if tags else ""))
    idx = choose("选择麦克风", labels, default_index)
    picked = devices[idx]
    # Pin the device by name: the session default can move to a webcam or
    # capture card when one is plugged in.
    env.set("PULSE_SOURCE", picked.name)
    line("ok", f"PULSE_SOURCE={picked.name}")

    if confirm("录 3 秒测试一下吗？（说几句话）", True):
        print(dim("  录音中…"))
        wav = audio.record(3.2, picked.name)
        try:
            lv = audio.levels(wav)
            print(f"  噪声底 {lv['floor']:.0f}  峰值 {lv['peak']:.0f}  削波 {lv['clipped']}%")
            if lv["peak"] < 800:
                line("warn", "声音太小，唤醒会很难触发", "调大输入增益，或设置 PULSE_SOURCE_VOLUME=80%")
            elif lv["clipped"] > 0.5:
                line("warn", "录音削波，识别会变差", "设置 PULSE_SOURCE_VOLUME=50% 之类降低增益")
            else:
                line("ok", "电平正常")
            if confirm("回放刚才的录音？", True):
                audio.play(wav)
        finally:
            wav.unlink(missing_ok=True)
        vol = ask("麦克风增益 PULSE_SOURCE_VOLUME（留空不改，例：60%）", env.get("PULSE_SOURCE_VOLUME"))
        env.set("PULSE_SOURCE_VOLUME", vol)

    sinks = audio.sinks()
    default_sink = next((s for s in sinks if s.is_default), None)
    print()
    print(f"  回复从系统默认输出播放：{bold(default_sink.description if default_sink else '?')}")
    if sinks and confirm("播放提示音确认扬声器？", True):
        wav = audio.chime()
        try:
            audio.play(wav)
        finally:
            wav.unlink(missing_ok=True)
        if not confirm("听到了吗？", True) and len(sinks) > 1:
            idx = choose("选择系统默认输出（会修改当前用户的默认扬声器）", [s.description for s in sinks])
            audio.pactl("set-default-sink", sinks[idx].name)
            line("ok", f"默认输出已改为 {sinks[idx].description}")


def setup_agent(rt: Runtime, env: EnvFile) -> None:
    heading("② 大模型（OpenAI 兼容接口）")
    print(dim("  语音控制要快：选 flash / 低延迟模型，并关闭思考模式。"))
    current_base = env.get("AGENT_BASE_URL")
    default_index = next(
        (i for i, p in enumerate(AGENT_PRESETS) if p[1] and p[1] == current_base),
        len(AGENT_PRESETS) - 1 if current_base else 0,
    )
    idx = choose("选择服务", [p[0] for p in AGENT_PRESETS], default_index)
    _, base, model_hint, thinking = AGENT_PRESETS[idx]
    base = ask("接口地址 AGENT_BASE_URL", current_base if current_base and idx == default_index else base)
    model = ask("模型 AGENT_MODEL", env.get("AGENT_MODEL") if idx == default_index else model_hint)
    key = ask_secret("API Key AGENT_API_KEY", bool(env.get("AGENT_API_KEY")))
    if "127.0.0.1" in base or "localhost" in base:
        key = key or env.get("AGENT_API_KEY") or "ollama"
    env.set("AGENT_BASE_URL", base.rstrip("/"))
    env.set("AGENT_MODEL", model)
    if key:
        env.set("AGENT_API_KEY", key)
    env.set("AGENT_THINKING", env.get("AGENT_THINKING") if idx == default_index and env.get("AGENT_THINKING") else thinking)
    if not (env.get("AGENT_API_KEY") and model and base):
        line("warn", "信息不全，稍后可再运行 has setup --only agent")
        return
    print(dim("  测试中…"))
    try:
        res = agent_ping(base, env.get("AGENT_API_KEY"), model, env.get("AGENT_THINKING"))
    except HttpError as exc:
        line("fail", f"请求失败：{exc}")
        return
    except OSError as exc:
        line("fail", f"连不上：{exc}")
        return
    line("ok" if res["seconds"] <= 3 else "warn", f"{res['seconds']}s：{res['reply'][:60]}")
    if res["thinking_rejected"]:
        env.set("AGENT_THINKING", "omit")
        line("info", "该接口不支持 thinking 参数，已设为 AGENT_THINKING=omit")
    if res["reasoning_chars"]:
        line("warn", "模型返回了推理内容，延迟会偏高；建议换非推理模型")


def setup_ha(rt: Runtime, env: EnvFile) -> bool:
    heading("③ Home Assistant（可选）")
    if not confirm("接入 Home Assistant 吗？", True):
        return False
    url = ask("HA 地址 HA_URL", env.get("HA_URL", "http://127.0.0.1:8123")).rstrip("/")
    print(dim("  在 HA 里：头像 → 安全 → 长期访问令牌 → 创建（建议用专门的非管理员用户）"))
    token = ask_secret("长期访问令牌 HA_TOKEN", bool(env.get("HA_TOKEN")))
    env.set("HA_URL", url)
    if token:
        env.set("HA_TOKEN", token)
    if not env.get("HA_TOKEN"):
        line("warn", "没有令牌，跳过")
        return False
    try:
        ha_request(url, env.get("HA_TOKEN"), "/api/")
    except HttpError as exc:
        if exc.status == 401:
            line(
                "fail",
                "HA 拒绝了这个令牌（已删除、过期或来自另一套 HA）",
                "在 HA：左下角头像 → 安全 → 长期访问令牌 → 创建新令牌后重试：\n"
                "has setup --only ha entities",
            )
        else:
            line("fail", f"HA 拒绝：{exc}")
        return False
    except OSError as exc:
        line("fail", f"连不上 {url}：{exc}")
        return False
    line("ok", "HA API 可用")
    return True


def pick_entities(rt: Runtime, env: EnvFile) -> None:
    heading("④ 可语音控制的设备（写白名单）")
    url, token = env.get("HA_URL"), env.get("HA_TOKEN")
    if not token:
        line("skip", "未配置 HA")
        return
    write_domains = set(parse_csv(env.get("HA_WRITE_DOMAINS", "light,climate,fan")))
    denied = set(parse_csv(env.get("HA_DENIED_ENTITIES")))
    current = parse_entity_map(env.get("HA_ALLOWED_ENTITIES"))
    print(dim(f"  只列出 HA_WRITE_DOMAINS 内的实体：{', '.join(sorted(write_domains))}"))
    if write_domains & HIGH_RISK_DOMAINS:
        print(yellow(f"  注意：已启用高风险域 {', '.join(sorted(write_domains & HIGH_RISK_DOMAINS))}"))
    try:
        states = ha_request(url, token, "/api/states")
    except (HttpError, OSError) as exc:
        line("fail", f"读取实体失败：{exc}")
        return
    candidates = [
        s
        for s in states
        if entity_problem(s["entity_id"], write_domains, denied) is None
    ]
    candidates.sort(key=lambda s: s["entity_id"])
    if not candidates:
        line("warn", "没有可选实体")
        return
    rows = []
    for i, s in enumerate(candidates, 1):
        name = (s.get("attributes") or {}).get("friendly_name") or ""
        mark = green("●") if s["entity_id"] in current else " "
        rows.append([f"{i:>3}", mark, name, dim(s["entity_id"]), s.get("state", "")])
    table(rows, ["#", "", "名称", "entity_id", "状态"])
    print(dim("  ● 表示已在白名单。输入编号（如 1,3,5-7）作为新的白名单；回车保持不变。"))
    picked = choose_many("编号", len(candidates))
    if not picked:
        line("info", "白名单未改动")
        return
    new: dict[str, str] = {}
    for i in picked:
        s = candidates[i]
        eid = s["entity_id"]
        default = current.get(eid) or (s.get("attributes") or {}).get("friendly_name") or eid
        label = ask(f"  {eid} 的口语名", default).replace(",", "，").replace(":", "：")
        new[eid] = label
    env.set("HA_ALLOWED_ENTITIES", render_entity_map(new))
    line("ok", f"白名单 {len(new)} 个实体")


def run(rt: Runtime, only: list[str] | None = None) -> int:
    if not rt.env_path.exists():
        print(red(f"{rt.env_path} 不存在。先运行仓库里的 ./compose/install-host.sh"))
        return 1
    env = rt.env()
    steps: dict[str, Callable[[], object]] = {
        "audio": lambda: setup_audio(rt, env),
        "agent": lambda: setup_agent(rt, env),
        "ha": lambda: setup_ha(rt, env),
        "entities": lambda: pick_entities(rt, env),
    }
    wanted = only or list(steps)
    print(bold(f"ha-agent-speaker 配置向导") + dim(f"  ({rt.env_path})"))
    print(dim("  随时 Ctrl-C 退出，已完成的步骤不会丢失。"))
    try:
        for name in wanted:
            if name == "token":
                continue
            steps[name]()
            env.save()
    except KeyboardInterrupt:
        print()
        env.save()
        print(yellow("已中断，之前的步骤已保存。"))
        return 130
    if ensure_token(env):
        line("ok", "已生成网页/CLI 管理令牌 GATEWAY_ADMIN_TOKEN")
    env.save()
    heading("完成")
    print(f"  配置已写入 {rt.env_path}（权限 600）")
    if confirm("现在启动/重建服务吗？(docker compose up -d --build)", True):
        return rt.compose("up", "-d", "--build").returncode
    print(f"  稍后运行：{bold('has up')}，然后 {bold('has doctor')}")
    return 0


__all__ = ["run", "pick_entities", "ensure_token", "SECTIONS", "DENIED_PREFIXES"]
