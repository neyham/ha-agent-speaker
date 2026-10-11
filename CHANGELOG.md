# Changelog

## 0.4.0 — 2026-10-11

### Changed

- **Default speech recognition is now SenseVoice** (sherpa-onnx, int8, in the
  gateway process). On Piper-voiced household commands on a laptop CPU it had
  19–24% character error rate (clean / noisy / far-field) against 50–67% for
  Whisper small, at 0.6 s instead of 4.5 s per utterance, and the stack's
  memory dropped from ~2 GB to ~0.6 GB. Whisper stays available with
  `STT_ENGINE=whisper` and `COMPOSE_PROFILES=whisper`. `STT_TIMEOUT` replaces
  `WHISPER_TIMEOUT` (still read as a fallback). The installer downloads the
  model with `fetch-stt.sh`.
- A transcript that sounds like exactly one controllable device is acted on
  instead of confirmed; clarifying questions offer full phrases, since
  one-syllable answers ("关") were misheard. A bare device name with no action
  is asked about, not executed.
- The `ha_call` tool description states that `domain` is the entity_id
  prefix; the model kept trying `light.turn_on` on a lamp exposed as
  `switch.*` and only succeeded on retry.

### Fixed

- The listener injected 0.5 s of synthetic silence into the wake-word stream
  at every energy dip, which split "小爱同学" when the speaker paused or room
  noise was high (8/10 vs 10/10 detections on the same real recording).
- `kws-keywords.txt` used `/2.5/0.03`, which sherpa-onnx treats as part of the
  label, not as boost/threshold. Replaced with the plain keyword; behaviour is
  unchanged.

## 0.3.0 — 2026-10-11

### Added

- `has` CLI (stdlib only): `setup` wizard (mic, agent, HA, allow-list picker),
  `doctor` with fix hints, `up/down/restart/logs/ps`, `status`, `ask` (one-shot
  and chat), `say`, `wake`, `mute/unmute`, `history`, `selftest`,
  `config show/get/set/edit` with secret redaction, `entities/allow/disallow`,
  `audio devices/test/aec`, `ui`.
- `has monitor`: curses dashboard with live state, mic meter with noise floor
  and speech threshold, recent turns with tool calls and timings, event log.
- Web console served by the gateway at `/`: live meter, push-to-talk, text
  chat, history, events, read-only config.
- Token-protected admin API (`/api/*`, SSE `/api/events`) with Host-header
  allow-list. Installer generates `GATEWAY_ADMIN_TOKEN`.
- Short multi-turn memory (`CONVERSATION_TTL`, `CONVERSATION_TURNS`) and
  follow-up listening after question replies (`FOLLOW_UP`). Memory keeps each
  turn's real tool calls and results: a text-only history made the model
  answer "关掉了" without calling `ha_call`.
- The system prompt lists the spoken names of controllable devices and asks
  the model to match ASR output to them by pinyin (on hardware, "次卧壁灯" was
  transcribed as "吃我筆燈"). "Didn't catch that" is phrased as a question so
  listening continues without a second wake word.
- Per-turn timings (STT, LLM, TTS, playback) and an in-memory event bus.
- Installer `--no-sudo` user mode; re-running upgrades cleanly.
- `has doctor` flags a CPU stuck below its hardware minimum frequency
  (BD PROCHOT / firmware power limit; seen on a Surface Pro 7 at 200 MHz,
  which made one Whisper transcription take 33 s).
- `has doctor` flags a microphone whose gain is so high that ambient noise
  reaches the speech threshold (common on laptops with boost maxed).
- Privacy: transcripts and replies are no longer written to logs (only their
  length) unless `LOG_TRANSCRIPTS=1`; `HISTORY_TURNS=0` keeps no text in
  memory. Privacy mute persists across restarts (`state/mute.json`), takes a
  timer (`has mute 2h`), and `MUTE_SCHEDULE=23:00-07:00` closes the microphone
  nightly.
- Gateway Docker healthcheck; `PIPER_IMAGE` / `WHISPER_IMAGE` overrides.
- CI workflow running `scripts/check.sh`.

### Changed

- Agent, HA, and playback calls no longer block the event loop; the listener,
  `/health`, and UI stay responsive during a turn.
- Gateway starts in degraded mode without an API key and says so, instead of
  crash-looping.
- Providers that reject the DeepSeek `thinking` field are retried without it;
  `AGENT_THINKING=omit` skips it entirely.
- Agent failures are spoken ("暂时连不上") instead of silent.
- Turns are serialized by `Pipeline.exclusive()` instead of a module global.

### Fixed

- Review fixes: `HA_WRITE_DOMAINS=` / `HA_READ_DOMAINS=` set but empty now
  mean "none" instead of silently restoring the defaults; write-allow-listed
  entities no longer bypass `HA_READ_DOMAINS`; `has selftest` runs its agent
  turn without context and with HA writes refused by the executor; running
  out of tool rounds after only refusals says it failed instead of "好的";
  `HISTORY_TURNS=0` strips text and tool arguments from stored events;
  `ha_search` queries follow `LOG_TRANSCRIPTS`. `check.sh` requires FastAPI so
  API tests cannot be skipped silently.

- Idle CPU: the wake-word model ran with 2 onnxruntime threads whose workers
  spin-wait, burning ~2 cores permanently. Now 1 thread (`KWS_THREADS`) and
  numpy RMS; measured on a Surface Pro 7: ~240% → ~5% idle.
- Capture latency: `parecord` without `--latency-msec` gets PipeWire-pulse's
  2-second default fragment, so wake and end-of-speech were detected up to 2 s
  late. Now requests 30 ms.
- A listener that fell behind real-time could starve the event loop (`/health`
  timed out under desktop load); it now yields on every read, and the
  wake-word model loads in a thread so startup no longer blocks HTTP.
- `scripts/check.sh` validated Compose against raw `env.example` placeholders,
  which newer Compose rejects; it now renders them like the installer, and
  explains how to get test dependencies instead of failing on imports.
- `PULSE_SOURCE_VOLUME` and source unmute were applied to the default source
  instead of the configured `PULSE_SOURCE`.
- Whisper subtitle-credit hallucinations on silence ("字幕by…") were sent to
  the agent; they are now treated as unusable ASR.
- A "没听清" retry reopened listening without limit; with a Bluetooth sink the
  mic heard its own delayed reply and looped. Now one retry per wake (and at
  most 3 follow-up questions), plus 0.6 s extra deafness after playback on
  `bluez_*` sinks (`PLAYBACK_TAIL_MS` overrides; pactl reports 0 latency).
- A stalled Whisper held the turn silently for 90 s (and dropped everything
  said meanwhile). STT now gives up after `WHISPER_TIMEOUT` (15 s) and says
  "我这边有点卡，请稍后再试".
- Self-test left a real command window open after its synthetic wake, and its
  turns polluted conversation memory.
