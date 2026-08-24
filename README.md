# HA Agent Speaker

> 非 Home Assistant 官方项目；这是一个由社区维护、通过 HA REST 工具控家的
> Linux 本地语音 Agent。

把一台带麦克风和扬声器的 Linux 设备变成“小爱同学式”的本地语音入口：
本机唤醒、本机听写、Agent 理解、可选 Home Assistant 控家，最后仍由本机
扬声器回答。

> 这不是给小爱音箱刷固件，也不是 Home Assistant Assist 卫星。
> 它是把 Surface、笔记本、迷你主机或 Linux 屏幕终端变成一个可控、可替换
> Agent 的智能音箱。

## 工作方式

```text
Linux 麦克风
  → sherpa-onnx 关键词唤醒（小爱同学）
  → Whisper 中文转写
  → OpenAI-compatible 快速模型
      └→ Home Assistant REST 工具（可选）
  → Piper 中文 TTS
  → Linux 默认 PipeWire/PulseAudio 扬声器
```

Home Assistant 只负责设备与传感器，不负责听写、路由或播放。回答不会发到
其他房间的网络音箱。

## 你需要准备什么

- Linux amd64 或 arm64
- 可用的麦克风与扬声器
- PipeWire/PulseAudio 用户会话
- Docker Engine 和 Compose v2
- 一个 OpenAI-compatible Chat Completions API
- 建议至少 8 GB 内存（Whisper `small` 约占 2–3 GB）

### 如果还没有 Home Assistant

聊天链路不依赖 HA，但**控制灯、空调和读取家中传感器必须先有 HA**。
请先按官方文档安装并接入设备：

<https://www.home-assistant.io/installation/>

确认 HA UI 可访问、目标设备已出现在 Developer Tools → States 后，再继续
本文的 HA 配置。这个项目不会替你安装、升级或迁移现有 HA。

## 1. 主机音频预检

先在将要运行服务的 Linux 图形用户中执行：

```bash
wpctl status
parecord --file-format=wav --rate=16000 --channels=1 /tmp/voice-test.wav &
rec_pid=$!
sleep 3
kill "$rec_pid"
paplay /tmp/voice-test.wav
rm -f /tmp/voice-test.wav
```

必须能清楚听到刚才的真人录音。SSH/root 看不到图形用户的 Pulse socket 是常见
问题；socket 通常位于 `/run/user/<uid>/pulse/native`。

## 2. 安装运行目录

在仓库根目录运行：

```bash
./compose/install-host.sh /srv/ha-agent-speaker
```

脚本会：

- 创建 `/srv/ha-agent-speaker/`
- 检测当前用户 uid/gid、audio group 和 XDG runtime 路径
- 复制 Compose、gateway 和 prompt
- 下载 sherpa-onnx 中文 KWS 模型
- 生成但不填写 `.env`
- 安装并 enable（但不立即 start）systemd unit

已有 `.env` 不会被覆盖。

## 3. 配置快速 Agent

编辑主机上的私密文件：

```bash
sudoedit /srv/ha-agent-speaker/.env
```

推荐快速/flash 模型，并关闭思考：

```dotenv
AGENT_BASE_URL=https://api.deepseek.com
AGENT_API_KEY=your-key-here
AGENT_MODEL=deepseek-v4-flash
AGENT_THINKING=disabled
```

也可以使用其他 OpenAI-compatible 提供方或本地兼容服务。语音开灯不需要长链
推理；Pro/reasoning/high-thinking 模型通常只会增加等待时间。提供方不支持
`thinking.type=disabled` 时，应选择本身低延迟、不会输出 reasoning 的模型。

API key 只能放在 `/srv/ha-agent-speaker/.env`，不要放入仓库、截图、Issue 或日志。

## 4. 首次启动：先不控家

如果暂时没有 HA，保持 `HA_TOKEN=` 和 `HA_ALLOWED_ENTITIES=` 为空即可。

```bash
cd /srv/ha-agent-speaker
docker compose config
docker compose up -d --build
docker compose ps
docker compose logs --tail=120 gateway
curl -fsS http://127.0.0.1:18080/health
```

`/v1/turn`、`/v1/listen`、`/v1/full_chain` 等 POST 调试接口会绕过实体
唤醒词，因此默认关闭。只有短时诊断时才设置
`GATEWAY_ENABLE_DEBUG_API=1`，结束后立即恢复为 `0`。

验收 P0：

1. 对着这台 Linux 设备说“小爱同学”。
2. 听到短提示音后再问一个简单问题。
3. 日志必须依次出现 `kws hit`、`command audio`、`listener stt`、LLM reply。
4. 回答必须从这台机器的默认扬声器播放。

不要用 Piper 合成音代替真人麦克风验收。

## 5. 接入 Home Assistant

### 5.1 创建连接

为语音网关创建一个专用、非管理员 HA 用户，再从该用户 Profile 创建
long-lived access token。然后只在运行目录 `.env` 中设置：

```dotenv
HA_URL=http://127.0.0.1:8123
HA_TOKEN=your-dedicated-long-lived-token
HA_READ_DOMAINS=sensor,climate,light,fan
HA_ALLOWED_ENTITIES=
HA_WRITE_DOMAINS=light,climate,fan
HA_DENIED_ENTITIES=
```

HA 与本项目同机时通常可用 `127.0.0.1:8123`；不同主机时填写 Linux 设备能够
访问的 HA LAN/VPN URL。不要公开暴露未经保护的 HA API。

重建 gateway 使环境变量生效：

```bash
cd /srv/ha-agent-speaker
docker compose up -d --build gateway
```

先问只读问题，例如某个房间温度或空调是否开启。搜索与读取默认仅开放
`sensor`、`climate`、`light`、`fan`；锁、安防、摄像头、人员追踪、自动化、
脚本和媒体播放器会在执行器中隐藏。若确有需要，再审慎扩展
`HA_READ_DOMAINS`。

### 5.2 显式开放一个安全写实体

写控制默认全部拒绝。在 HA Developer Tools → States 中复制经过核实的
`entity_id`，只开放无害设备，例如一盏灯：

```dotenv
HA_ALLOWED_ENTITIES=light.study_ceiling:书房灯
```

多个实体用逗号分隔：

```dotenv
HA_ALLOWED_ENTITIES=light.study_ceiling:书房灯,climate.bedroom:卧室空调
```

一次写操作必须同时命中实体 allow-list 和 `HA_WRITE_DOMAINS`。默认只允许
`light`、`climate`、`fan`。`switch`、`button`、`cover` 可能切断供电、
触发不可逆动作或开门帘，不会因为加入实体 allow-list 就自动获得写权限。

对当前家庭中永远不能语音控制的实体，再加入部署级永久拒绝列表：

```dotenv
HA_DENIED_ENTITIES=switch.network_rack,button.dangerous_action
```

该列表优先于所有 allow-list。

重启 gateway 后，先读取实体当前状态，再说一条明确命令，并在日志中确认
`before` / `after`。不要把锁、警报、门禁、电脑电源插座等高风险实体加入列表。

## 6. 常驻运行

完成真人 P0/P1 后再启动 systemd：

```bash
sudo systemctl start ha-agent-speaker.service
sudo systemctl status ha-agent-speaker.service --no-pager
```

安装脚本已启用 user lingering，使重启后 PipeWire 用户会话更容易保持。仍应实际
重启一次并检查 `/health` 中 `listener.running=true` 和 `kws.loaded=true`。

## 音频调校

- 默认不修改系统麦克风音量。
- 如果削波，在 `.env` 设置 `PULSE_SOURCE_VOLUME=50%` 后重建 gateway。
- 如果有多个麦克风，在 `wpctl status` / `pactl list short sources` 中找到名称，
  设置 `PULSE_SOURCE=`。
- Surface、笔记本等麦克风和扬声器在同一机身的设备，在宣称 P0 完成前应按
  `references/aec.md` 测试 AEC；外接耳麦或没有回灌的主机可保持关闭。
- 8 GB 主机使用 Whisper `small`；不要直接上 `medium`/`large`。
- 不要配置包含家庭命令的 Whisper initial prompt，它会把 prompt 幻听成用户输入。

## 安全设计

- gateway API 默认只监听 `127.0.0.1:18080`。
- Whisper 和 Piper 也只监听 `127.0.0.1`；调试 POST API 默认关闭。
- `/health` 不返回最近的语音文本或实体 ID。
- `.env`、录音、模型文件、缓存和私钥均应被 `.gitignore` 排除。
- HA 搜索/读取与写控制分离；读取受 `HA_READ_DOMAINS` 限制，写操作必须同时
  命中 `HA_ALLOWED_ENTITIES` 和 `HA_WRITE_DOMAINS`。
- 锁、警报、摄像头、人员追踪、自动化、脚本和媒体播放器等敏感域始终禁止。
- `HA_DENIED_ENTITIES` 可为具体部署增加永不语音控制的实体。
- 支持的写服务也有固定集合，任意 HA service 不能由模型自由调用。
- 每次写入都读取并返回实体 before/after 状态。
- prompt 用于语义理解；安全不能只靠 prompt，必须由工具执行层强制。

## 发布前检查

```bash
./scripts/check.sh
```

该脚本检查 Python、单元测试、shell 语法、Compose 模板、缓存/`.env` 和常见凭证
模式。仍需人工检查 `git diff`，尤其是新文档、日志和示例。

如果项目来自私人仓库或 monorepo，请用当前干净工作树创建新仓库的首次提交，
不要把原 Git 历史直接推到公开仓库；已经删除的主机名、IP 或实体 ID 仍可能留在
旧提交中。

## 常见问题

### 喊了没反应

看日志在哪层停止：

```bash
cd /srv/ha-agent-speaker
docker compose logs -f gateway
```

- 没有 `kws hit`：检查麦克风、KWS 模型、音量。
- 有 wake、没有 `command speech start`：检查底噪和输入源。
- 有 transcript、没有 Agent HTTP：确认 API key/model/base URL。
- Agent 有回答、没有声音：检查默认 Pulse sink 和用户 runtime socket。

### 能聊天但不能控家

确认 HA 已安装、`HA_URL`/`HA_TOKEN` 可用，并且目标实体明确加入
`HA_ALLOWED_ENTITIES`。空 allow-list 是安全默认，不是故障。

### 为什么不用 HA Assist

本项目的目标是“这一台 Linux 设备的 Agent 语音入口”。HA 是 Agent 的设备工具，
不是语音总线。这样不会把回答错误地路由到其他房间音箱，也能替换模型和扩展工具。

更多设计细节见 `references/architecture.md`。
