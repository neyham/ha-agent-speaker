# HA Agent Speaker

将闲置的 Linux 设备（笔记本、Surface、迷你主机等）打造成支持大模型 Agent 的智能语音终端：本地离线唤醒词、Whisper 语音识别、大模型对齐与工具调用、Home Assistant 智能家居控制，最后通过本机扬声器（Piper TTS）直接播报。

## 架构流程

```text
Linux 麦克风
  → sherpa-onnx 本地唤醒（“小爱同学”）
  → Whisper 语音识别（STT）
  → LLM Agent（OpenAI 兼容接口）
      └→ Home Assistant REST 接口（可选控制设备）
  → Piper 语音合成（TTS）
  → Linux 本机扬声器播放
```

## 环境要求

- **操作系统**：Linux (amd64 / arm64)
- **音频系统**：PipeWire 或 PulseAudio（当前用户会话）
- **容器环境**：Docker Engine 与 Docker Compose v2
- **大模型 API**：任意兼容 OpenAI 规范的 API（推荐低延迟 Flash 模型，如 DeepSeek、Gemini 等）
- **硬件配置**：建议内存 ≥ 8 GB（Whisper `small` 模型约占用 2–3 GB）
- **智能家居（可选）**：已部署并正常运行的 Home Assistant

---

## 快速开始

### 1. 宿主机音频测试

在将要运行服务的 Linux 用户会话下确认麦克风和扬声器工作正常：

```bash
parecord --file-format=wav --rate=16000 --channels=1 /tmp/voice-test.wav &
rec_pid=$! && sleep 3 && kill "$rec_pid"
paplay /tmp/voice-test.wav
rm -f /tmp/voice-test.wav
```

### 2. 一键安装

在项目根目录运行安装脚本：

```bash
./compose/install-host.sh /srv/ha-agent-speaker
```

脚本会自动检测 PulseAudio 环境、下载唤醒词模型并初始化运行目录。

### 3. 配置大模型

编辑宿主机上的运行配置：

```bash
sudoedit /srv/ha-agent-speaker/.env
```

填入大模型 API 配置（建议关闭思考模式以降低语音交互延迟）：

```dotenv
AGENT_BASE_URL=https://api.deepseek.com
AGENT_API_KEY=your_api_key_here
AGENT_MODEL=deepseek-v4-flash
AGENT_THINKING=disabled
```

### 4. 启动与测试

```bash
cd /srv/ha-agent-speaker
docker compose up -d
docker compose logs -f gateway
```

对着设备说 **“小爱同学”**，听到提示音后问一个问题（如“今天天气怎么样”），即可从本机扬声器听到回答。

---

## 接入 Home Assistant（可选）

### 1. 获取 Token 并配置

在 Home Assistant 中创建一个专用用户并生成长期访问令牌（Long-Lived Access Token），然后在 `/srv/ha-agent-speaker/.env` 中添加：

```dotenv
HA_URL=http://127.0.0.1:8123
HA_TOKEN=your_ha_long_lived_token

# 允许只读查询的域
HA_READ_DOMAINS=sensor,climate,light,fan
```

### 2. 配置设备写控制白名单

为了安全，**写操作默认全部禁止**。你需要在 `.env` 中显式指定允许控制的实体白名单（格式为 `entity_id:中文别名`）：

```dotenv
# 允许控制的具体实体
HA_ALLOWED_ENTITIES=light.study_ceiling:书房灯,climate.bedroom:卧室空调

# 允许写操作的域
HA_WRITE_DOMAINS=light,climate,fan

# （可选）永久禁止控制的实体黑名单（优先级高于白名单）
HA_DENIED_ENTITIES=switch.main_power
```

重启 gateway 使配置生效：

```bash
cd /srv/ha-agent-speaker
docker compose up -d --build gateway
```

---

## 进阶与调优

### 开机自启 (systemd)

验证功能正常后，可启用 systemd 守护进程常驻运行：

```bash
sudo systemctl start ha-agent-speaker.service
sudo systemctl status ha-agent-speaker.service
```

### 指定麦克风与音量调节

- **指定输入设备**：通过 `pactl list short sources` 查到设备名后，在 `.env` 中设置 `PULSE_SOURCE=your_source_name`。
- **调整麦克风增益**：若录音削波或音量过大，可在 `.env` 中设置 `PULSE_SOURCE_VOLUME=50%`。
- **回声消除 (AEC)**：笔记本或 Surface 等扬声器与麦克风一体的设备，可参考 [references/aec.md](references/aec.md) 启用回声消除。

### 安全机制

- **双重白名单拦截**：写操作必须同时命中 `HA_ALLOWED_ENTITIES` 与 `HA_WRITE_DOMAINS`，防止大模型误操作未授权设备。
- **敏感设备硬封禁**：门锁 (lock)、安防 (alarm)、摄像头 (camera)、脚本与自动化 (script/automation) 等高危域始终禁止通过语音调用。
- **网络隔离**：Gateway 与 STT/TTS 仅在本地回环地址（`127.0.0.1`）监听。

---

## 常见问题

- **唤醒词无反应**：
  检查麦克风权限与音量，运行 `docker compose logs -f gateway` 查看是否有 `kws hit` 日志。
- **有唤醒提示音但无法识别/回复**：
  检查网络是否能访问 `AGENT_BASE_URL`，以及 API Key 和 Model 名称是否正确。
- **能对话但无法控制智能家居**：
  确认 HA 令牌有效，且目标实体已正确添加到 `HA_ALLOWED_ENTITIES` 白名单中。
- **扬声器没有声音**：
  检查当前宿主机用户的默认 PulseAudio/PipeWire 输出设备是否正常。

