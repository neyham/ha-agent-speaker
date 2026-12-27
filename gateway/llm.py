from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from typing import Any, Callable

from openai import BadRequestError, OpenAI

from .config import Settings
from .ha_tools import HomeAssistant, tools_for
from .privacy import redact

log = logging.getLogger("ha_agent_speaker.llm")

TOOLS_FAILED_SPEECH = "抱歉，这次没办成，可以换个说法再试一次。"

ToolCallback = Callable[[dict[str, Any]], None]

THINKING_OFF = {"disabled", "off", "none", "0", "false"}
# Providers that reject the DeepSeek-style `thinking` field get nothing extra.
THINKING_OMIT = {"omit", "auto", ""}


def sanitize_speech(text: str) -> str:
    text = (text or "").strip()
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"`+", "", text)
    text = re.sub(r"^#+\s*", "", text, flags=re.M)
    # Newlines become a breath pause, without doubling existing punctuation.
    text = re.sub(r"([。！？，、；：…])\s*\n+\s*", r"\1", text)
    text = re.sub(r"\s*\n+\s*", "，", text)
    if len(text) > 120:
        text = text[:117] + "…"
    return text


TOOL_MEMORY_CHARS = 600


def _compact_turn(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bound tool results kept in memory; keep the call structure intact."""

    out = []
    for msg in messages:
        if msg.get("role") == "tool" and len(msg.get("content") or "") > TOOL_MEMORY_CHARS:
            msg = {**msg, "content": msg["content"][:TOOL_MEMORY_CHARS] + "…"}
        out.append(msg)
    return out


class Conversation:
    """Short spoken-context memory.

    Each turn keeps its real message sequence, including assistant tool_calls
    and tool results. Keeping only the final text ("关掉了") taught the model
    that saying an action was enough, and it stopped calling ha_call.
    """

    def __init__(self, ttl: float, max_turns: int) -> None:
        self.ttl = ttl
        self.max_turns = max(0, max_turns)
        self._turns: deque[tuple[float, list[dict[str, Any]]]] = deque(maxlen=max(1, self.max_turns))
        self._lock = threading.Lock()

    def messages(self, now: float | None = None) -> list[dict[str, Any]]:
        if self.max_turns == 0 or self.ttl <= 0:
            return []
        now = time.monotonic() if now is None else now
        with self._lock:
            # Context expires as a whole: a stale first turn would make a fresh
            # follow-up ambiguous, so a gap longer than the TTL resets memory.
            if self._turns and now - self._turns[-1][0] > self.ttl:
                self._turns.clear()
            return [msg for _, turn in self._turns for msg in turn]

    def remember_turn(self, messages: list[dict[str, Any]], now: float | None = None) -> None:
        if self.max_turns == 0 or not messages:
            return
        with self._lock:
            self._turns.append((time.monotonic() if now is None else now, _compact_turn(messages)))

    def remember(self, user: str, assistant: str, now: float | None = None) -> None:
        if not user or not assistant:
            return
        self.remember_turn(
            [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}], now
        )

    def reset(self) -> None:
        with self._lock:
            self._turns.clear()

    def __len__(self) -> int:
        return len(self._turns)


class Agent:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.ha = HomeAssistant(settings) if settings.ha_tools_enabled else None
        # Start degraded instead of crash-looping: the UI/CLI can then show
        # "agent not configured" while audio and KWS remain testable.
        self.configured = bool(settings.agent_base_url and settings.agent_api_key)
        self.client = (
            OpenAI(
                base_url=settings.agent_base_url,
                api_key=settings.agent_api_key,
                timeout=settings.agent_timeout,
            )
            if self.configured
            else None
        )
        self.conversation = Conversation(
            settings.conversation_ttl, settings.conversation_turns
        )
        # Flipped off once if the provider rejects the `thinking` field.
        self._send_thinking = settings.agent_thinking not in THINKING_OMIT

    def _request_kwargs(self, messages: list[dict[str, Any]], tools: list[dict] | None) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "model": self.settings.agent_model,
            "messages": messages,
            "max_tokens": self.settings.agent_max_tokens,
        }
        thinking_off = self.settings.agent_thinking in THINKING_OFF | THINKING_OMIT
        if self._send_thinking:
            if thinking_off:
                kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
            else:
                kwargs["reasoning_effort"] = self.settings.agent_thinking
                kwargs["extra_body"] = {"thinking": {"type": "enabled"}}
        if thinking_off:
            kwargs["temperature"] = 0.2
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        return kwargs

    def _create(self, messages: list[dict[str, Any]], tools: list[dict] | None):
        if self.client is None:
            raise RuntimeError("AGENT_BASE_URL and AGENT_API_KEY are not configured")
        try:
            return self.client.chat.completions.create(**self._request_kwargs(messages, tools))
        except BadRequestError as exc:
            if not self._send_thinking or "thinking" not in str(exc).lower():
                raise
            log.warning("provider rejected the thinking field; retrying without it")
            self._send_thinking = False
            return self.client.chat.completions.create(**self._request_kwargs(messages, tools))

    def complete(
        self,
        user_text: str,
        on_tool: ToolCallback | None = None,
        isolated: bool = False,
    ) -> dict[str, Any]:
        """One agent turn. `isolated`: no conversation context and no writes."""

        history = [] if isolated else self.conversation.messages()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.settings.system_prompt()},
            *history,
            {"role": "user", "content": user_text},
        ]
        turn_start = 1 + len(history)
        tools = tools_for(self.settings) if self.ha else None
        if tools and isolated:
            tools = [t for t in tools if t["function"]["name"] != "ha_call"]
        trace: list[dict[str, Any]] = []
        speech = ""
        rounds = 0
        llm_seconds = 0.0
        for _ in range(5):
            rounds += 1
            t0 = time.perf_counter()
            resp = self._create(messages, tools)
            llm_seconds += time.perf_counter() - t0
            msg = resp.choices[0].message
            reasoning = getattr(msg, "reasoning_content", None) or ""
            if reasoning:
                log.warning(
                    "thinking leaked (%s chars) — AGENT_THINKING=%s",
                    len(reasoning),
                    self.settings.agent_thinking,
                )
            tool_calls = list(msg.tool_calls or [])
            if tool_calls and self.ha:
                tool_calls = tool_calls[:3]
                messages.append(
                    {
                        "role": "assistant",
                        "content": msg.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.function.name,
                                    "arguments": tc.function.arguments or "{}",
                                },
                            }
                            for tc in tool_calls
                        ],
                    }
                )
                for tc in tool_calls:
                    try:
                        args = json.loads(tc.function.arguments or "{}")
                    except json.JSONDecodeError:
                        args = {}
                    t1 = time.perf_counter()
                    # A second toggle after a slow acknowledgment could undo the first.
                    uncertain = tc.function.name == "ha_call" and any(
                        step["tool"] == "ha_call" and step["result"].get("unconfirmed")
                        and step["args"].get("entity_id") == args.get("entity_id")
                        for step in trace
                    )
                    if uncertain:
                        result = {"ok": False, "error": "previous write still unconfirmed"}
                    else:
                        result = self.ha.dispatch(tc.function.name, args, allow_write=not isolated)
                    step = {
                        "tool": tc.function.name,
                        "args": args,
                        "result": result,
                        "seconds": round(time.perf_counter() - t1, 3),
                    }
                    trace.append(step)
                    if on_tool:
                        on_tool(step)
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": json.dumps(result, ensure_ascii=False),
                        }
                    )
                continue
            speech = sanitize_speech(msg.content or "")
            break
        writes = [step["result"] for step in trace if step["tool"] == "ha_call"]
        if any(write.get("unconfirmed") for write in writes):
            speech = "还没确认设备状态，请检查一下。"
        elif not speech and trace:
            # Out of rounds without a final answer. Only claim success if a
            # write actually went through; never "好的" after only refusals.
            wrote = bool(writes) and all(write.get("ok") for write in writes)
            speech = "好的。" if wrote else TOOLS_FAILED_SPEECH
        if not isolated:
            # Remember this turn as it really happened, tool calls included.
            self.conversation.remember_turn(
                messages[turn_start:] + [{"role": "assistant", "content": speech}]
            )
        log.info(
            "llm speech=%s tools=%s rounds=%s",
            redact(speech, self.settings.log_transcripts), len(trace), rounds,
        )
        return {
            "speech": speech,
            "tools": trace,
            "model": self.settings.agent_model,
            "rounds": rounds,
            "llm_seconds": round(llm_seconds, 3),
        }
