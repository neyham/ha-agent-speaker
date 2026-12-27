from __future__ import annotations

import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from gateway.config import Settings, _domain_set
from gateway.events import EventBus
from gateway.ha_tools import HomeAssistant

try:
    from gateway.llm import TOOLS_FAILED_SPEECH, Agent
except ImportError:  # openai not installed on a bare checkout
    Agent = None  # type: ignore[assignment]


def _tool_call(name: str, args: dict) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"call-{name}",
        function=SimpleNamespace(name=name, arguments=json.dumps(args)),
    )


def _reply(content: str = "", tool_calls: list | None = None) -> SimpleNamespace:
    msg = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


class FakeClient:
    """Scripted chat.completions.create; records the tools it was offered."""

    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self.replies = list(replies)
        self.offered: list[list[str]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.offered.append([t["function"]["name"] for t in kwargs.get("tools") or []])
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


def _agent(replies: list[SimpleNamespace]) -> tuple[Agent, FakeClient, mock.Mock]:
    settings = Settings(
        agent_base_url="http://agent.invalid",
        agent_api_key="test",
        ha_url="http://ha.invalid",
        ha_token="test",
        ha_entity_map={"light.safe": "测试灯"},
        ha_write_domains={"light"},
        ha_read_domains={"light"},
    )
    agent = Agent(settings)
    client = FakeClient(replies)
    agent.client = client  # type: ignore[assignment]
    agent.ha = mock.Mock(wraps=agent.ha)
    agent.ha.dispatch.return_value = {"ok": False, "error": "denied"}
    return agent, client, agent.ha


@unittest.skipIf(Agent is None, "openai not installed")
class IsolatedTurnTests(unittest.TestCase):
    def test_selftest_turn_cannot_write_or_touch_context(self) -> None:
        agent, client, ha = _agent([
            _reply(tool_calls=[_tool_call("ha_call", {"domain": "light", "service": "turn_on", "entity_id": "light.safe"})]),
            _reply("等于二。"),
        ])
        agent.conversation.remember_turn([
            {"role": "user", "content": "真实的上一句"},
            {"role": "assistant", "content": "好的"},
        ])
        before = len(agent.conversation)
        result = agent.complete("一加一等于几？", isolated=True)
        self.assertNotIn("ha_call", client.offered[0])
        ha.dispatch.assert_called_once()
        self.assertFalse(ha.dispatch.call_args.kwargs["allow_write"])
        self.assertEqual(result["speech"], "等于二。")
        self.assertEqual(len(agent.conversation), before)

    def test_executor_refuses_writes_without_network(self) -> None:
        ha = HomeAssistant(Settings(ha_entity_map={"light.safe": "x"}, ha_write_domains={"light"}))
        result = ha.dispatch(
            "ha_call", {"domain": "light", "service": "turn_on", "entity_id": "light.safe"},
            allow_write=False,
        )
        self.assertEqual(result, {"ok": False, "error": "writes are disabled for this request"})


@unittest.skipIf(Agent is None, "openai not installed")
class ExhaustedRoundsTests(unittest.TestCase):
    def test_only_refusals_never_answer_ok(self) -> None:
        call = _tool_call("ha_call", {"domain": "light", "service": "turn_on", "entity_id": "light.safe"})
        agent, _, _ = _agent([_reply(tool_calls=[call])])
        result = agent.complete("开灯")
        self.assertEqual(result["rounds"], 5)
        self.assertEqual(result["speech"], TOOLS_FAILED_SPEECH)

    def test_uncertain_toggle_is_not_retried_or_announced_as_success(self):
        call = _tool_call("ha_call", {"domain": "light", "service": "toggle", "entity_id": "light.safe"})
        agent, _, ha = _agent([_reply(tool_calls=[call]), _reply(tool_calls=[call]), _reply("已打开。")])
        ha.dispatch.return_value = {"ok": False, "unconfirmed": True}
        self.assertIn("没确认", agent.complete("开灯")["speech"])
        ha.dispatch.assert_called_once()

    def test_successful_write_may_answer_ok(self) -> None:
        call = _tool_call("ha_call", {"domain": "light", "service": "turn_on", "entity_id": "light.safe"})
        agent, _, ha = _agent([_reply(tool_calls=[call])])
        ha.dispatch.return_value = {"ok": True}
        self.assertEqual(agent.complete("开灯")["speech"], "好的。")


class DomainConfigTests(unittest.TestCase):
    def test_unset_uses_defaults_but_empty_means_none(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HA_WRITE_DOMAINS", None)
            self.assertEqual(_domain_set("HA_WRITE_DOMAINS", ("light",)), {"light"})
        with mock.patch.dict(os.environ, {"HA_WRITE_DOMAINS": ""}):
            self.assertEqual(_domain_set("HA_WRITE_DOMAINS", ("light",)), set())

    def test_empty_write_domains_block_allow_listed_entity(self) -> None:
        settings = Settings(ha_entity_map={"light.safe": "x"}, ha_write_domains=set())
        result = HomeAssistant(settings).call("light", "turn_on", "light.safe")
        self.assertEqual(result["error"], "domain is not enabled for voice writes")


class ReadDomainTests(unittest.TestCase):
    def test_write_allow_list_does_not_bypass_read_domains(self) -> None:
        settings = Settings(
            ha_entity_map={"switch.lamp": "台灯"},
            ha_write_domains={"switch"},
            ha_read_domains={"sensor"},
        )
        result = HomeAssistant(settings).get_state("switch.lamp")
        self.assertEqual(result["error"], "entity domain is not readable by voice")


class HistoryOffEventTests(unittest.TestCase):
    def test_state_and_tool_events_lose_text_in_backlog(self) -> None:
        bus = EventBus(history=0)
        bus.set_state("thinking", text="一加一等于几？")
        bus.emit("tool", tool="ha_call", args={"entity_id": "light.x"}, ok=False, error="denied")
        stored = bus.since(0)
        self.assertNotIn("一加一", json.dumps(stored, ensure_ascii=False))
        self.assertNotIn("light.x", json.dumps(stored, ensure_ascii=False))
        self.assertEqual(stored[0]["state"], "thinking")
        self.assertEqual(stored[1]["error"], "denied")


if __name__ == "__main__":
    unittest.main()
