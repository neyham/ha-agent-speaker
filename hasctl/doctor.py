"""`has doctor`: check every layer in installation order and say how to fix it."""

from __future__ import annotations

import re
import shutil
import stat
import subprocess
from pathlib import Path

from . import audio
from .envfile import parse_csv, parse_entity_map
from .policy import entity_problem
from .runtime import HttpError, Runtime, agent_ping, ha_request, tcp_ok
from .term import heading, line

KWS_FILES = (
    "tokens.txt",
    "encoder-epoch-12-avg-2-chunk-16-left-64.onnx",
    "decoder-epoch-12-avg-2-chunk-16-left-64.onnx",
    "joiner-epoch-12-avg-2-chunk-16-left-64.onnx",
)


class Report:
    def __init__(self) -> None:
        self.fails = 0
        self.warns = 0

    def ok(self, text: str) -> None:
        line("ok", text)

    def warn(self, text: str, hint: str = "") -> None:
        self.warns += 1
        line("warn", text, hint)

    def fail(self, text: str, hint: str = "") -> None:
        self.fails += 1
        line("fail", text, hint)

    def skip(self, text: str) -> None:
        line("skip", text)


def _cpu_throttle() -> tuple[int, int, int] | None:
    """(current, min, max) MHz when every core sits below the hardware minimum."""

    base = Path("/sys/devices/system/cpu")
    try:
        lo = int((base / "cpu0/cpufreq/cpuinfo_min_freq").read_text()) // 1000
        hi = int((base / "cpu0/cpufreq/cpuinfo_max_freq").read_text()) // 1000
        cur = [
            int(p.read_text()) // 1000
            for p in base.glob("cpu[0-9]*/cpufreq/scaling_cur_freq")
        ]
    except (OSError, ValueError):
        return None
    if not cur or max(cur) >= lo * 0.9:
        return None
    return max(cur), lo, hi


def stt_engine(values) -> str:
    return (values.get("STT_ENGINE", "sensevoice") or "sensevoice").strip().lower()


def container_names(values) -> tuple[str, ...]:
    if stt_engine(values) == "whisper":
        return ("whisper", "piper", "gateway")
    return ("piper", "gateway")


def _mem_gb() -> float:
    try:
        for row in Path("/proc/meminfo").read_text().splitlines():
            if row.startswith("MemTotal:"):
                return int(row.split()[1]) / 1024 / 1024
    except OSError:
        pass
    return 0.0


def run(rt: Runtime, offline: bool = False) -> int:
    r = Report()
    env = rt.env()
    values = env.items()

    heading("运行目录")
    if not (rt.home / "docker-compose.yml").is_file():
        r.fail(f"{rt.home} 不是运行目录", "先在仓库里运行 ./compose/install-host.sh，或用 --home 指定")
        return 1
    r.ok(f"{rt.home}")
    if not rt.env_path.is_file():
        r.fail(".env 不存在", "运行 has setup")
        return 1
    mode = stat.S_IMODE(rt.env_path.stat().st_mode)
    if mode & 0o077:
        r.fail(f".env 权限是 {oct(mode)}，含密钥", f"chmod 600 {rt.env_path}")
    else:
        r.ok(".env 权限 600")
    placeholders = [k for k, v in values.items() if "__" in v and v.strip("_").isupper()]
    if placeholders:
        r.fail(f".env 仍有未替换的占位符：{', '.join(placeholders)}", "重新运行 install-host.sh")

    heading("宿主机音频")
    if not audio.available():
        r.fail("找不到 pactl", "安装 pulseaudio-utils / libpulse（PipeWire 用 pipewire-pulse）")
    else:
        try:
            info = audio.info()
            r.ok(f"音频服务：{info.get('Server Name', '?')}")
            source = values.get("PULSE_SOURCE", "")
            names = {d.name: d for d in audio.sources(include_monitors=True)}
            if source:
                if source in names:
                    r.ok(f"麦克风（PULSE_SOURCE）：{names[source].description}")
                else:
                    r.fail(f"PULSE_SOURCE={source} 不存在", "has setup --only audio 重新选择；AEC 源重启后需重新加载")
            else:
                default = info.get("Default Source", "")
                desc = names[default].description if default in names else default
                r.warn(
                    f"未固定麦克风，使用系统默认：{desc}",
                    "默认输入可能被摄像头/采集卡抢走；建议 has setup --only audio 固定",
                )
                source = default
            if source.endswith(".monitor"):
                r.fail("麦克风是 monitor（录的是扬声器输出）", "选择真实输入设备")
            muted = audio.source_muted(source)
            if muted:
                r.warn("麦克风当前静音（gateway 启动时会自动取消静音）")
            r.ok(f"扬声器（默认输出）：{info.get('Default Sink', '?')}")
        except Exception as exc:  # noqa: BLE001 - doctor reports, never crashes
            r.fail(f"pactl 失败：{exc}", "确认在登录了图形/音频会话的用户下运行，且 XDG_RUNTIME_DIR 正确")
    xdg = values.get("LVA_XDG_RUNTIME_DIR", "")
    if xdg and not Path(xdg, "pulse", "native").exists():
        r.fail(f"{xdg}/pulse/native 不存在", "容器连不上宿主机音频；确认用户会话和 linger 已启用")

    heading("模型与资源")
    throttle = _cpu_throttle()
    if throttle:
        cur, lo, hi = throttle
        r.fail(
            f"CPU 被硬件降频：当前约 {cur} MHz（最低 {lo}，最高 {hi}）",
            "低于硬件最低频率，通常是 BD PROCHOT / 电源管理锁频；语音识别会慢很多。\n"
            "先试：重新插拔电源、重启。Surface 上常见于充电器或休眠唤醒后。",
        )
    kws_dir = Path(values.get("KWS_HOST_DIR", str(rt.home / "kws")))
    missing = [f for f in KWS_FILES if not (kws_dir / "model" / f).is_file()]
    if missing:
        r.fail(f"唤醒词模型缺失：{', '.join(missing)}", f"{rt.home}/fetch-kws.sh {kws_dir}")
    elif not (kws_dir / "keywords.txt").is_file():
        r.fail("缺少 keywords.txt", f"{rt.home}/fetch-kws.sh {kws_dir}")
    else:
        r.ok("唤醒词模型就绪")
    engine = stt_engine(values)
    if engine == "whisper":
        whisper = values.get("WHISPER_MODEL", "small")
        mem = _mem_gb()
        if mem and mem <= 9 and any(x in whisper for x in ("medium", "large")):
            r.fail(f"{mem:.1f} GB 内存不适合 Whisper {whisper}", "改用 WHISPER_MODEL=small")
        else:
            r.ok(f"语音识别：Whisper {whisper}" + (f"（内存 {mem:.1f} GB）" if mem else ""))
        if "whisper" not in values.get("COMPOSE_PROFILES", ""):
            r.fail("STT_ENGINE=whisper 但 Whisper 容器没启用", "has config set COMPOSE_PROFILES=whisper 后 has up")
    else:
        stt_dir = Path(values.get("STT_HOST_DIR", str(rt.home / "stt")))
        if (stt_dir / "model" / "model.int8.onnx").is_file() and (stt_dir / "model" / "tokens.txt").is_file():
            r.ok(f"语音识别：SenseVoice（{values.get('STT_LANGUAGE', 'zh')}）")
        else:
            r.fail("SenseVoice 识别模型缺失", f"{rt.home}/fetch-stt.sh {stt_dir}")

    heading("容器")
    if not shutil.which("docker"):
        r.fail("找不到 docker")
    else:
        probe = subprocess.run(["docker", "info"], capture_output=True, text=True)
        if probe.returncode != 0:
            r.fail("当前用户不能访问 Docker", "sudo usermod -aG docker $USER 后重新登录")
        else:
            services = rt.services()
            for name in container_names(values):
                state = services.get(name)
                if state is None:
                    r.fail(f"{name} 未创建", "has up")
                elif state.startswith("running"):
                    r.ok(f"{name}: {state}")
                else:
                    r.fail(f"{name}: {state}", f"has logs {name}")
    ports = [("Piper", "PIPER_URI", "tcp://127.0.0.1:10200")]
    if engine == "whisper":
        ports.insert(0, ("Whisper", "WHISPER_URI", "tcp://127.0.0.1:10300"))
    for label, key, default in ports:
        uri = values.get(key, default)
        if tcp_ok(uri):
            r.ok(f"{label} 端口可连 {uri}")
        else:
            r.fail(f"{label} 端口不通 {uri}", "首次启动会下载模型，可能需要几分钟：has logs " + label.lower())

    stale = rt.stale_env_keys("gateway")
    if stale:
        r.warn(
            f"网关还在用旧配置（{len(stale)} 项与 .env 不同：{', '.join(stale[:5])}）",
            "has up  （.env 只在重建容器时读取）",
        )

    heading("网关")
    health = rt.health()
    if not health:
        r.fail(f"{rt.gateway_url}/health 无响应", "has logs gateway")
    else:
        r.ok(f"网关 v{health.get('version', '?')} 状态：{health.get('state', '?')}")
        kws = health.get("kws") or {}
        if kws.get("loaded"):
            r.ok("网关已加载唤醒词")
        else:
            r.fail(f"网关未加载唤醒词：{kws.get('error')}")
        listener = health.get("listener") or {}
        if listener.get("mic_open") or listener.get("running"):
            floor = float(listener.get("noise_floor") or 0)
            thr = float(listener.get("speech_threshold") or 0)
            summary = f"监听中 电平 {listener.get('rms')} 噪声底 {floor:.0f} 阈值 {thr:.0f}"
            if floor and floor >= thr * 0.9:
                # The start threshold is capped; a floor near it means ambient
                # noise alone looks like speech (typical of maxed laptop mics).
                r.fail(
                    summary + "：麦克风增益过高，环境噪声已接近说话阈值",
                    "has config set PULSE_SOURCE_VOLUME=30% --apply，然后 has audio test 复查",
                )
            elif floor > 4000:
                r.warn(summary + "：环境噪声偏高", "试试降低 PULSE_SOURCE_VOLUME 或启用 AEC")
            else:
                r.ok(summary)
        else:
            r.fail("监听器未运行", "has logs gateway")
        if health.get("agent_configured") is False:
            if values.get("AGENT_API_KEY"):
                r.fail("网关里大模型未配置，但 .env 已有 Key", "has up  （重建网关以加载新配置）")
            else:
                r.fail("网关里大模型未配置", "has setup --only agent")
    if not values.get("GATEWAY_ADMIN_TOKEN"):
        r.warn("未设置 GATEWAY_ADMIN_TOKEN，CLI/TUI/网页管理功能不可用", "has setup 会自动生成")
    elif health:
        try:
            rt.gateway("GET", "/api/status", timeout=5)
            r.ok("管理 API 令牌有效")
        except HttpError as exc:
            hint = "改了 .env 后需要 has up 重建 gateway" if exc.status in (401, 503) else ""
            r.fail(f"管理 API：{exc}", hint)
        except OSError as exc:
            r.fail(f"管理 API：{exc}")

    heading("大模型")
    base, key, model = (
        values.get("AGENT_BASE_URL", ""),
        values.get("AGENT_API_KEY", ""),
        values.get("AGENT_MODEL", ""),
    )
    thinking = values.get("AGENT_THINKING", "disabled")
    if not (base and key and model):
        r.fail("AGENT_BASE_URL / AGENT_API_KEY / AGENT_MODEL 未填全", "has setup --only agent")
    elif offline:
        r.skip("跳过联网测试（--offline）")
    else:
        if re.search(r"reasoner|-pro\b|thinking|\br1\b", model.lower()):
            r.warn(f"{model} 看起来是推理/大模型，语音控制会很慢", "换成 flash / 低延迟模型")
        try:
            res = agent_ping(base, key, model, thinking)
            msg = f"{model} 响应 {res['seconds']}s：{res['reply'][:40]}"
            if res["seconds"] > 3:
                r.warn(msg, "语音场景建议首包 < 2s；换更快的模型或就近的接口")
            else:
                r.ok(msg)
            if res["reasoning_chars"]:
                r.warn(f"返回了 {res['reasoning_chars']} 字的推理内容", "确认 AGENT_THINKING=disabled 或换非推理模型")
            if res["thinking_rejected"]:
                r.warn("接口不认 thinking 参数（网关会自动去掉）", "可设 AGENT_THINKING=omit 省一次重试")
        except HttpError as exc:
            hint = "API Key 不对" if exc.status == 401 else ("模型名不对？" if exc.status in (400, 404) else "")
            r.fail(f"大模型请求失败：{exc}", hint)
        except OSError as exc:
            r.fail(f"连不上 {base}：{exc}", "检查网络/代理")

    heading("Home Assistant")
    ha_url, ha_token = values.get("HA_URL", ""), values.get("HA_TOKEN", "")
    if not ha_token:
        r.skip("未配置 HA_TOKEN（只做语音聊天）")
    elif offline:
        r.skip("跳过联网测试（--offline）")
    else:
        try:
            ha_request(ha_url, ha_token, "/api/")
            r.ok(f"HA API 可用 {ha_url}")
            states = {s["entity_id"]: s for s in ha_request(ha_url, ha_token, "/api/states")}
            write_domains = set(parse_csv(values.get("HA_WRITE_DOMAINS", "light,climate,fan")))
            read_domains = set(parse_csv(values.get("HA_READ_DOMAINS", "sensor,climate,light,fan")))
            denied = set(parse_csv(values.get("HA_DENIED_ENTITIES", "")))
            allowed = parse_entity_map(values.get("HA_ALLOWED_ENTITIES", ""))
            if not allowed:
                r.warn("可写白名单为空：只能查询，不能控制", "has allow 或 has setup --only entities")
            for eid, label in allowed.items():
                problem = entity_problem(eid, write_domains, denied)
                if problem:
                    r.fail(f"{label} ({eid})：{problem}")
                elif eid not in states:
                    r.fail(f"{label} ({eid})：HA 里找不到这个实体")
                elif eid.split(".", 1)[0] not in read_domains:
                    domain = eid.split(".", 1)[0]
                    r.warn(
                        f"{label} ({eid})：能控制，但 {domain} 不在 HA_READ_DOMAINS，问不了状态",
                        f"has config set HA_READ_DOMAINS={','.join(sorted(read_domains | {domain}))} --apply",
                    )
                else:
                    r.ok(f"{label} ({eid}) 当前 {states[eid].get('state')}")
        except HttpError as exc:
            r.fail(
                f"HA 请求失败：{exc}",
                "令牌被 HA 拒绝（已删除、过期或来自另一套 HA）。\n"
                "在 HA：左下角头像 → 安全 → 长期访问令牌 → 创建，然后 has setup --only ha entities"
                if exc.status == 401 else "",
            )
        except OSError as exc:
            r.fail(f"连不上 HA {ha_url}：{exc}")

    print()
    if r.fails:
        print(f"  {r.fails} 项失败，{r.warns} 项警告")
        return 1
    print(f"  全部通过" + (f"（{r.warns} 项警告）" if r.warns else ""))
    return 0
