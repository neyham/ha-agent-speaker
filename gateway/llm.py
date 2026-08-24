from __future__ import annotations

import json
import logging
import re
from typing import Any

from openai import OpenAI

from .config import Settings
from .ha_tools import HomeAssistant, tools_for

log = logging.getLogger("ha_agent_speaker.llm")

def sanitize_speech(text: str) -> str:
    text = (text or "").strip()
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"`+", "", text)
    text = re.sub(r"\n+", "，", text)
    if len(text) > 120:
        text = text[:117] + "…"
    return text


class Agent:
    def __init__(self, settings: Settings) -> None:
        if not settings.agent_base_url or not settings.agent_api_key:
            raise RuntimeError("AGENT_BASE_URL and AGENT_API_KEY are required")
        self.settings = settings
        self.ha = HomeAssistant(settings) if settings.ha_tools_enabled else None
        self.client = OpenAI(
            base_url=settings.agent_base_url,
            api_key=settings.agent_api_key,
            timeout=30.0,
        )

    def complete(self, user_text: str) -> dict[str, Any]:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self.settings.system_prompt()},
            {"role": "user", "content": user_text},
        ]
        tools = tools_for(self.settings) if self.ha else None
        trace: list[dict[str, Any]] = []
        speech = ""
        for _ in range(5):
            kwargs: dict[str, Any] = {
                "model": self.settings.agent_model,
                "messages": messages,
                "max_tokens": 220,
            }
            thinking_off = self.settings.agent_thinking in {"disabled", "off", "none", "0"}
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
            resp = self.client.chat.completions.create(**kwargs)
            choice = resp.choices[0]
            msg = choice.message
            reasoning = getattr(msg, "reasoning_content", None) or ""
            if reasoning:
                log.info("thinking leaked (%s chars) — AGENT_THINKING=%s", len(reasoning), self.settings.agent_thinking)
            else:
                log.info("no reasoning_content (thinking off or stripped)")
            tool_calls = list(msg.tool_calls or [])
            if tool_calls and self.ha:
                if len(tool_calls) > 3:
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
                    result = self.ha.dispatch(tc.function.name, args)
                    trace.append(
                        {
                            "tool": tc.function.name,
                            "args": args,
                            "result": result,
                        }
                    )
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
        if not speech and trace:
            speech = "好的。"
        log.info("llm speech=%s tools=%s", speech, len(trace))
        return {"speech": speech, "tools": trace, "model": self.settings.agent_model}
