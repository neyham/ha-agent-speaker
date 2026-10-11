from __future__ import annotations

import sys
import types
import unittest

wyoming_stub = types.ModuleType("gateway.wyoming_io")
wyoming_stub.synthesize = None  # type: ignore[attr-defined]
wyoming_stub.transcribe_pcm = None  # type: ignore[attr-defined]
sys.modules.setdefault("gateway.wyoming_io", wyoming_stub)

try:
    from fastapi.testclient import TestClient
except ImportError:  # the gateway image has it; a bare checkout may not
    TestClient = None  # type: ignore[assignment]


@unittest.skipIf(TestClient is None, "fastapi not installed")
class AdminApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from gateway import main

        cls.main = main
        cls.settings = main.settings
        cls.saved = (cls.settings.admin_token, set(cls.settings.allowed_hosts))
        main.pipe.mute.state_path = None  # never write mute state from tests
        # No lifespan: the listener (parecord) must not start in unit tests.
        cls.client = TestClient(main.app)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.settings.admin_token, cls.settings.allowed_hosts = cls.saved

    def setUp(self) -> None:
        self.settings.admin_token = "test-token"
        self.settings.allowed_hosts = {"127.0.0.1", "localhost", "::1", "testserver"}

    def auth(self, token: str = "test-token") -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def test_health_is_public_and_has_no_transcripts(self) -> None:
        res = self.client.get("/health")
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("last_transcript", res.text)

    def test_admin_api_requires_token(self) -> None:
        self.assertEqual(self.client.get("/api/status").status_code, 401)
        self.assertEqual(self.client.get("/api/status", headers=self.auth("wrong")).status_code, 401)
        self.assertEqual(self.client.get("/api/status", headers=self.auth()).status_code, 200)

    def test_admin_api_is_disabled_without_configured_token(self) -> None:
        self.settings.admin_token = ""
        self.assertEqual(self.client.get("/api/status", headers=self.auth("")).status_code, 503)

    def test_unknown_host_header_is_rejected(self) -> None:
        res = self.client.get("/health", headers={"Host": "attacker.example:18080"})
        self.assertEqual(res.status_code, 421)

    def test_config_never_returns_secrets(self) -> None:
        self.settings.agent_api_key, saved = "sk-should-not-appear", self.settings.agent_api_key
        try:
            res = self.client.get("/api/config", headers=self.auth())
        finally:
            self.settings.agent_api_key = saved
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("sk-should-not-appear", res.text)
        self.assertNotIn("test-token", res.text)

    def test_mute_toggles_privacy_state(self) -> None:
        res = self.client.post("/api/mute", json={"muted": True}, headers=self.auth())
        self.assertTrue(res.json()["privacy_muted"])
        self.assertEqual(self.client.get("/api/status", headers=self.auth()).json()["state"], "muted")
        self.client.post("/api/mute", json={"muted": False}, headers=self.auth())

    def test_timed_mute_reports_deadline(self) -> None:
        res = self.client.post("/api/mute", json={"muted": True, "minutes": 30}, headers=self.auth())
        mute = res.json()["mute"]
        self.assertEqual(mute["reason"], "manual")
        self.assertGreater(mute["until"], 0)
        self.client.post("/api/mute", json={"muted": False}, headers=self.auth())
        self.assertFalse(self.client.get("/api/status", headers=self.auth()).json()["privacy_muted"])

    def test_web_ui_is_served_with_csp(self) -> None:
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("frame-ancestors 'none'", res.headers["content-security-policy"])


class SpeechSanitizeTests(unittest.TestCase):
    def test_newlines_do_not_double_punctuation(self) -> None:
        from gateway.llm import sanitize_speech

        self.assertEqual(sanitize_speech("查了。\n次卧关着"), "查了。次卧关着")
        self.assertEqual(sanitize_speech("第一行\n第二行"), "第一行，第二行")


class AgentRequestTests(unittest.TestCase):
    def test_thinking_omit_sends_no_provider_specific_field(self) -> None:
        from gateway.config import Settings
        from gateway.llm import Agent

        agent = Agent(Settings(agent_api_key="", agent_thinking="omit"))
        kwargs = agent._request_kwargs([], None)
        self.assertNotIn("extra_body", kwargs)
        agent = Agent(Settings(agent_api_key="", agent_thinking="disabled"))
        self.assertEqual(agent._request_kwargs([], None)["extra_body"], {"thinking": {"type": "disabled"}})

    def test_missing_key_starts_degraded_instead_of_crashing(self) -> None:
        from gateway.config import Settings
        from gateway.llm import Agent

        agent = Agent(Settings(agent_base_url="", agent_api_key=""))
        self.assertFalse(agent.configured)
        with self.assertRaises(RuntimeError):
            agent.complete("你好")


if __name__ == "__main__":
    unittest.main()
