from __future__ import annotations

import unittest
from unittest.mock import patch

import httpx

from gateway.config import Settings
from gateway.ha_tools import HomeAssistant, _read_blocked, _write_blocked, tools_for


class SafetyTests(unittest.TestCase):
    def test_public_default_has_no_write_entities(self) -> None:
        settings = Settings(ha_entity_map={})
        self.assertEqual(settings.ha_allowed_entities, [])

    def test_write_requires_explicit_allow_list(self) -> None:
        self.assertIsNotNone(_write_blocked("light.study", set()))
        self.assertIsNone(_write_blocked("light.study", {"light.study"}))

    def test_sensitive_entities_stay_blocked_even_if_allow_listed(self) -> None:
        for entity_id in (
            "lock.front_door",
            "alarm_control_panel.home",
            "person.someone",
            "device_tracker.phone",
            "camera.living_room",
            "automation.arrive_home",
            "script.open_everything",
            "media_player.bedroom",
        ):
            with self.subTest(entity_id=entity_id):
                self.assertIsNotNone(_read_blocked(entity_id))
                self.assertIsNotNone(_write_blocked(entity_id, {entity_id}))

    def test_allow_list_does_not_enable_arbitrary_services(self) -> None:
        settings = Settings(
            ha_entity_map={"switch.safe": "Safe switch"},
            ha_write_domains={"switch"},
        )
        ha = HomeAssistant(settings)
        result = ha.call("switch", "delete_everything", "switch.safe")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "service not allowed for voice")

    def test_entity_domain_must_match_service_domain(self) -> None:
        settings = Settings(
            ha_entity_map={"switch.safe": "Safe switch"},
            ha_write_domains={"light"},
        )
        ha = HomeAssistant(settings)
        result = ha.call("light", "turn_on", "switch.safe")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "entity domain mismatch")

    def test_high_risk_write_domains_require_second_opt_in(self) -> None:
        settings = Settings(
            ha_entity_map={"switch.safe": "Safe switch"},
            ha_write_domains={"light", "climate", "fan"},
        )
        result = HomeAssistant(settings).call("switch", "turn_on", "switch.safe")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "domain is not enabled for voice writes")

    def test_offline_device_write_is_reported_as_failure(self) -> None:
        settings = Settings(
            ha_entity_map={"switch.lamp": "Lamp"},
            ha_write_domains={"switch"},
        )
        ha = HomeAssistant(settings)
        ha._fetch_state = lambda eid: {"ok": True, "entity_id": eid, "state": "unavailable"}
        # No HA_URL reachable: the call must short-circuit before any POST.
        result = ha.call("switch", "turn_on", "switch.lamp")
        self.assertFalse(result["ok"])
        self.assertIn("offline", result["error"])

    def test_missing_entity_404_write_is_reported_as_failure(self) -> None:
        settings = Settings(
            ha_entity_map={"switch.lamp": "Lamp"},
            ha_write_domains={"switch"},
        )
        ha = HomeAssistant(settings)
        ha._fetch_state = lambda _eid: {"ok": False, "error": "HA HTTP 404"}
        result = ha.call("switch", "turn_on", "switch.lamp")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "HA HTTP 404")

    def test_network_error_returns_failure_instead_of_raising(self) -> None:
        settings = Settings(
            ha_url="http://127.0.0.1:1",
            ha_entity_map={"switch.lamp": "Lamp"},
            ha_read_domains={"switch"},
            ha_write_domains={"switch"},
        )
        ha = HomeAssistant(settings)
        with patch("gateway.ha_tools.httpx.Client.get", side_effect=httpx.ConnectError("down")):
            read_res = ha.get_state("switch.lamp")
            search_res = ha.search("lamp")
            call_res = ha.call("switch", "turn_on", "switch.lamp")
        self.assertFalse(read_res["ok"])
        self.assertIn("ConnectError", read_res["error"])
        self.assertFalse(search_res["ok"])
        self.assertIn("ConnectError", search_res["error"])
        self.assertFalse(call_res["ok"])
        self.assertIn("ConnectError", call_res["error"])

    def test_read_domain_policy_blocks_unlisted_domain_without_network(self) -> None:
        settings = Settings(
            ha_entity_map={},
            ha_read_domains={"sensor", "climate", "light", "fan"},
        )
        result = HomeAssistant(settings).get_state("switch.private_plug")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "entity domain is not readable by voice")

    def test_deployment_deny_list_overrides_write_allow_list(self) -> None:
        entity_id = "switch.never_voice_control"
        settings = Settings(
            ha_entity_map={entity_id: "Protected plug"},
            ha_write_domains={"switch"},
            ha_denied_entities={entity_id},
        )
        result = HomeAssistant(settings).call("switch", "turn_off", entity_id)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "entity is blocked by deployment safety policy")

    def test_entity_id_cannot_escape_ha_state_path(self) -> None:
        self.assertEqual(
            _read_blocked("sensor.room/../../services"),
            "invalid entity_id",
        )

    def test_denied_entities_are_not_leaked_in_tool_descriptions(self) -> None:
        settings = Settings(
            ha_entity_map={
                "light.safe": "Safe light",
                "camera.private": "Private camera",
                "switch.protected": "Protected switch",
            },
            ha_denied_entities={"switch.protected"},
        )
        descriptions = repr(tools_for(settings))
        self.assertIn("light.safe", descriptions)
        self.assertNotIn("camera.private", descriptions)
        self.assertNotIn("switch.protected", descriptions)


    def test_prompt_lists_only_policy_permitted_device_names(self) -> None:
        settings = Settings(
            ha_token="t",
            ha_url="http://ha",
            ha_entity_map={
                "light.safe": "书房灯",
                "camera.private": "门口摄像头",
                "switch.protected": "总闸",
                "switch.not_enabled": "电视插座",
            },
            ha_write_domains={"light", "switch"},
            ha_denied_entities={"switch.protected"},
        )
        settings.ha_write_domains.discard("switch")
        names = settings.controllable_names()
        self.assertEqual(names, ["书房灯"])
        prompt = settings.entity_prompt()
        self.assertIn("书房灯", prompt)
        for hidden in ("门口摄像头", "总闸", "电视插座"):
            self.assertNotIn(hidden, prompt)


if __name__ == "__main__":
    unittest.main()
