<div align="center">

# HA Agent Speaker

**把任意 Linux 设备变成大模型驱动的智能音箱。Home Assistant 是受管控的工具，而不是语音的入口。**

[![check](https://github.com/neyham/ha-agent-speaker/actions/workflows/check.yml/badge.svg)](https://github.com/neyham/ha-agent-speaker/actions/workflows/check.yml)
[![release](https://img.shields.io/github/v/release/neyham/ha-agent-speaker?sort=semver)](https://github.com/neyham/ha-agent-speaker/releases)
[![license](https://img.shields.io/github/license/neyham/ha-agent-speaker)](LICENSE)
![python](https://img.shields.io/badge/python-3.12-3776AB)
![platform](https://img.shields.io/badge/platform-linux%20amd64%20%7C%20arm64-555)

[English](README.md) · 简体中文

<img src="docs/images/web-console.png" alt="网页控制台：实时麦克风电平、组件状态、带工具调用和分段耗时的对话记录" width="840">

</div>

---

闲置的笔记本、Surface、迷你主机本来就有麦克风和扬声器。HA Agent Speaker 为它们加上：

- 离线唤醒词
- 本地语音识别与合成
- 任意 OpenAI 兼容的大模型，负责理解和回答

Home Assistant 是可选的工具集，大模型可以调用它，但前面有网关自己执行的白名单，不依赖提示词约束。

## 特性

- **本机就是音箱**：在 Linux 主机自己的 PipeWire/PulseAudio 上录音和播放。不经过 HA Assist、ESPHome 卫星，也不转发到网络音箱。
- **本地语音链路**：唤醒词用 [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)，识别用 [SenseVoice](https://github.com/FunAudioLLM/SenseVoice)，两者都在网关进程里运行；合成用 [Piper](https://github.com/rhasspy/wyoming-piper)，也在本机。发给大模型的只有识别出的文字。Whisper 保留为可选识别引擎。
- **任意 OpenAI 兼容模型**：按 flash 级模型并关闭思考来设计，在笔记本 CPU 上一轮对话约 2–4 秒。
- **默认安全**：在你把实体加入白名单之前，HA 写操作一律禁止。每次写操作都要同时通过实体白名单和域白名单。门锁、安防、摄像头、脚本、自动化在代码层面硬封禁。
- **自然对话**：保留短期多轮记忆，"再调高一点"这类追问能接上。回复是问句时，不用再说唤醒词就会继续听。
- **隐私可控**：日志默认不记录说话原文。隐私静音会直接关闭麦克风，重启后仍然保持，也可以定时或每晚按时段自动静音。
- **三种操作方式**：`has` 命令行、实时终端面板（`has monitor`）、需要令牌才能访问的网页控制台。

## 工作原理

```mermaid
flowchart LR
    mic(["🎙 麦克风"]) --> kws["唤醒词<br/>sherpa-onnx"]
    kws -->|唤醒后| stt["SenseVoice<br/>本地识别"]
    stt -->|文字| agent["大模型 Agent<br/>OpenAI 兼容"]
    agent <-->|"工具调用 · 白名单"| ha[("Home Assistant<br/>REST，可选")]
    agent -->|简短回复| tts["Piper<br/>本地合成"]
    tts --> spk(["🔊 扬声器"])
```

默认两个容器：`piper` 和 `gateway`（选用 Whisper 时再加一个 `whisper`），都使用 host 网络，并且只监听 `127.0.0.1`。网关负责：

- 麦克风监听循环
- 对话状态机
- HA 工具执行器
- 管理 API

详见 [references/architecture.md](references/architecture.md)。

## 环境要求

| | |
|---|---|
| 系统 | Linux（amd64 / arm64），需要 PipeWire 或 PulseAudio 用户会话 |
| 运行时 | Docker Engine + Compose v2，安装用户需在 `docker` 组 |
| 内存 | 4 GB 即可：默认整套约占 0.6 GB（网关含唤醒词和 SenseVoice，加上 Piper）；改用 Whisper `small` 需要 8 GB |
| 模型 | 任意支持工具调用的 OpenAI 兼容 Chat Completions 接口 |
| 可选 | 正在运行的 Home Assistant，以及一个非管理员用户的长期令牌 |

> 默认语音链路是中文：唤醒词 **小爱同学**、SenseVoice 识别语言 `zh`、Piper 音色 `zh_CN-huayan-medium`。
> SenseVoice 还能识别英语、日语、韩语、粤语（`STT_LANGUAGE`），Piper 也有多种语言的音色；内置的唤醒词模型只支持中文。

## 快速开始

```bash
git clone https://github.com/neyham/ha-agent-speaker.git && cd ha-agent-speaker
./compose/install-host.sh      # 运行目录 /srv/ha-agent-speaker，同时安装 has 命令
has setup                      # 向导：麦克风 → 大模型 → Home Assistant → 可控设备
has up                         # 构建并启动
has doctor                     # 逐层诊断，每个失败项都附带修复方法
```

对设备说 **"小爱同学"**，听到提示音后说出指令。

<details>
<summary>没有免密 sudo？如何升级？</summary>

- 请管理员先建好可写的 `/srv/ha-agent-speaker`，然后运行 `./compose/install-host.sh --no-sudo`。`has` 会装到 `~/.local/bin`。开机自启需要 systemd 和 linger，相关命令会打印出来，留给你之后执行。
- 升级：`git pull && ./compose/install-host.sh && has up`。`.env` 和静音状态都会保留。

</details>

## 日常使用

| 命令 | 作用 |
|---|---|
| `has status` | 一屏状态：容器、监听、麦克风电平、最近一轮 |
| `has monitor` | 实时终端面板；`w` 唤醒、`a` 提问、`m` 静音 |
| `has ui` | 打印网页控制台链接（含令牌）和 SSH 隧道命令 |
| `has ask 书房几度` | 文字提问，本机播报；不带参数进入连续对话 |
| `has say 文字` | 只朗读，不经过大模型 |
| `has wake` | 模拟唤醒：提示音后直接说指令 |
| `has mute [2h]` / `has unmute` | 隐私静音，可以定时，重启后保持 |
| `has history` | 最近对话，含工具调用和各阶段耗时 |
| `has selftest` | 不出声的闭环自检，HA 写操作一律拒绝 |
| `has config set KEY=VALUE --apply` | 修改 `.env` 并重建网关，显示时密钥自动打码 |
| `has entities` · `has allow` · `has disallow` | 浏览 HA 实体，管理写白名单 |
| `has audio test` | 录 3 秒，显示噪声底、峰值、削波并回放 |
| `has logs -f` | 网关日志 |

在其他电脑上打开控制台：先在设备上运行 `has ui`，再在自己电脑上运行 `ssh -L 18080:127.0.0.1:18080 user@device`，然后打开打印出的链接。

## 接入 Home Assistant

1. 在 HA 里为语音建一个**非管理员**用户，并为它生成长期访问令牌。
2. 运行 `has setup --only ha entities`，填入地址和令牌，再勾选允许语音控制的设备。

```bash
has entities 书房 -w                          # 查找可以加入白名单的实体
has allow light.study_ceiling 书房灯 --apply   # 实体 ID + 口语名
has disallow light.study_ceiling --apply
```

规则由网关的工具执行器强制执行，提示词放宽不了：

| 操作 | 放行条件 |
|---|---|
| 读取 / 搜索 | 实体的域在 `HA_READ_DOMAINS` 中（默认 `sensor,climate,light,fan`） |
| 写入 | 实体在 `HA_ALLOWED_ENTITIES` 中，**并且**域在 `HA_WRITE_DOMAINS` 中（默认 `light,climate,fan`），**并且**服务在内置允许列表里 |
| 永远禁止 | `lock`、`alarm_control_panel`、`camera`、`automation`、`script`、`media_player`、`person`、`device_tracker`、`remote`、`siren`，以及 `HA_DENIED_ENTITIES` 中的实体 |

每次写操作都会记录执行前后的状态。域列表写成空值表示一个域都不开放，不会回落到默认值。

## 隐私

| 阶段 | 你的声音去了哪里 |
|---|---|
| 唤醒前 | 只在内存里供本地唤醒词模型判断，不录音、不上传、不写盘 |
| 唤醒后 | 这一句写成临时 WAV 交给本机识别，识别完立即删除；只有**文字**发给 `AGENT_BASE_URL` |
| 日志 | 只记字数（`stt=<6字>`）；排查问题时设 `LOG_TRANSCRIPTS=1` 才记原文 |
| 历史 | 最近 `HISTORY_TURNS` 轮只在内存里，重启即清空；设 `0` 则一条不留 |
| 静音 | `has mute` 会停掉录音进程，而不是"听了不处理"；`MUTE_SCHEDULE=23:00-07:00` 每晚自动静音，`has unmute` 只越过当前时段 |

误唤醒时，旁人说的一句话会以文字形式发给大模型。介意的话可以开启定时静音。

## 配置

全部配置都在 `/srv/ha-agent-speaker/.env`（权限 600），每一项的说明见 [`compose/env.example`](compose/env.example)。常用项：

| 配置项 | 默认值 | 作用 |
|---|---|---|
| `AGENT_BASE_URL` / `AGENT_API_KEY` / `AGENT_MODEL` | — / — / `deepseek-v4-flash` | OpenAI 兼容接口 |
| `AGENT_THINKING` | `disabled` | 语音场景关闭思考；接口不认这个字段时设为 `omit` |
| `CONVERSATION_TTL` / `CONVERSATION_TURNS` | `120` / `4` | 多轮记忆窗口 |
| `FOLLOW_UP` | `1` | 回复是问句时继续听 |
| `STT_ENGINE` / `STT_LANGUAGE` / `STT_TIMEOUT` | `sensevoice` / `zh` / `15` | 语音识别；识别卡住超过这个秒数就放弃。改用 `whisper` 时还要设 `COMPOSE_PROFILES=whisper` |
| `PULSE_SOURCE` / `PULSE_SOURCE_VOLUME` | 系统默认 | 固定麦克风设备和增益 |
| `HA_ALLOWED_ENTITIES` | 空 | 写白名单，格式 `entity_id:口语名,…` |
| `HA_READ_DOMAINS` / `HA_WRITE_DOMAINS` | 见上文 | 域白名单 |
| `LOG_TRANSCRIPTS` / `HISTORY_TURNS` / `MUTE_SCHEDULE` | `0` / `50` / 空 | 隐私相关 |
| `GATEWAY_ADMIN_TOKEN` | 安装时生成 | 命令行、终端面板、网页控制台共用的访问令牌 |

模型怎么选见 [references/models.md](references/models.md)。麦克风和扬声器在同一机身时的回声消除见 [references/aec.md](references/aec.md)。

## 常见问题

遇到问题先运行 `has doctor`。它按以下顺序检查，并为每个失败项给出修复方法：运行目录、音频、模型文件、容器、网关、大模型接口、Home Assistant。

| 现象 | 常见原因 |
|---|---|
| 唤醒没反应 | 电平到不了阈值，或者选错了输入设备。用 `has monitor` 查看，用 `has setup --only audio` 重新选择 |
| 能唤醒但乱识别 | 增益过高（笔记本常见），`has doctor` 会报削波。识别幻听出的"字幕by…"之类文本会被自动丢弃 |
| 识别突然很慢 | CPU 被降频或者内存在换页，`has doctor` 能查出 CPU 低于硬件最低频率。超过 `STT_TIMEOUT` 的识别会被放弃，并语音提示 |
| 能聊天但控制不了设备 | `has doctor` 会逐个检查白名单实体在 HA 里是否存在、是否被策略拦截 |

## 开发

```bash
python3 -m venv .venv && .venv/bin/pip install -r tests/requirements.txt
./scripts/check.sh    # 编译、单元测试、Compose 校验、密钥/隐私扫描
```

```text
gateway/     FastAPI 网关：监听、对话流程、Agent 循环、HA 执行器、管理 API、网页控制台
hasctl/      has 命令行和 curses 终端面板（只用标准库）
compose/     Docker Compose、安装脚本、配置模板、唤醒词与回声消除工具
references/  架构、模型、回声消除、Compose 说明
tests/       单元测试（不需要音频硬件或密钥）
```

- 版本变更见 [CHANGELOG.md](CHANGELOG.md)。
- 安全问题请按 [SECURITY.md](SECURITY.md) 报告。
- 用 AI 编码代理安装时，请让它遵循 [AGENTS.md](AGENTS.md) 和 [SKILL.md](SKILL.md)。

## 致谢

[sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) · [SenseVoice](https://github.com/FunAudioLLM/SenseVoice) · [wyoming-faster-whisper](https://github.com/rhasspy/wyoming-faster-whisper) · [wyoming-piper](https://github.com/rhasspy/wyoming-piper) · [Home Assistant](https://www.home-assistant.io/)

## 许可证

自本次许可变更起，neyham 拥有权利的项目代码和文档采用 [MIT + NO CLAUDE (MITNC-1.0)](LICENSE)。此前授予的 MIT 许可和第三方条款继续有效。
