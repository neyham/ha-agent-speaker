from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from gateway import ha_tools
from hasctl.cli import build_parser, parse_duration
from hasctl.envfile import EnvFile, parse_entity_map, redact, render_entity_map
from hasctl.policy import DENIED_PREFIXES, WRITABLE_DOMAINS, entity_problem


class EnvFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / ".env"
        self.path.write_text(
            "# comment stays\nAGENT_MODEL=old\nHA_URL=http://x\nAGENT_MODEL=dup\n# tail\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_set_replaces_in_place_and_drops_duplicates(self) -> None:
        env = EnvFile(self.path)
        self.assertEqual(env.get("AGENT_MODEL"), "dup")
        env.set("AGENT_MODEL", "fast")
        env.set("NEW_KEY", "v")
        env.save()
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(text.count("AGENT_MODEL="), 1)
        self.assertTrue(text.startswith("# comment stays\nAGENT_MODEL=fast\n"))
        self.assertIn("# tail\nNEW_KEY=v\n", text)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_values_with_dollar_or_spaces_round_trip(self) -> None:
        env = EnvFile(self.path)
        env.set("AGENT_API_KEY", "ab$cd ef")
        env.save()
        self.assertIn("AGENT_API_KEY='ab$cd ef'", self.path.read_text(encoding="utf-8"))
        self.assertEqual(EnvFile(self.path).get("AGENT_API_KEY"), "ab$cd ef")

    def test_secrets_are_redacted(self) -> None:
        self.assertNotIn("secret", redact("HA_TOKEN", "secret-value"))
        self.assertEqual(redact("AGENT_MODEL", "m"), "m")

    def test_entity_map_round_trip(self) -> None:
        raw = "light.study:书房灯,climate.bedroom"
        self.assertEqual(render_entity_map(parse_entity_map(raw)), raw)


class PolicyMirrorTests(unittest.TestCase):
    def test_cli_policy_matches_gateway_executor(self) -> None:
        self.assertEqual(set(DENIED_PREFIXES), set(ha_tools.DENIED_PREFIXES))
        self.assertEqual(WRITABLE_DOMAINS, {d for d, _ in ha_tools.WRITE_SERVICES})

    def test_cli_refuses_sensitive_and_unlisted_domains(self) -> None:
        domains = {"light", "climate", "fan"}
        self.assertIsNone(entity_problem("light.study", domains, set()))
        self.assertIsNotNone(entity_problem("lock.front_door", domains | {"lock"}, set()))
        self.assertIsNotNone(entity_problem("switch.plug", domains, set()))
        self.assertIsNotNone(entity_problem("light.study", domains, {"light.study"}))
        self.assertIsNotNone(entity_problem("sensor.temp", domains | {"sensor"}, set()))
        self.assertIsNotNone(entity_problem("light.x/../y", domains, set()))


class ParserTests(unittest.TestCase):
    def test_every_command_parses(self) -> None:
        parser = build_parser()
        for argv in (
            ["setup", "--only", "audio", "agent"],
            ["doctor", "--offline"],
            ["status", "--json"],
            ["monitor"],
            ["ask", "现在", "几点", "--no-play"],
            ["say", "你好"],
            ["config", "set", "A=1", "--apply"],
            ["allow", "light.study", "书房灯"],
            ["entities", "-w"],
            ["audio", "test", "-s", "2"],
            ["logs", "-f", "whisper"],
        ):
            with self.subTest(argv=argv):
                self.assertTrue(callable(parser.parse_args(argv).func))


class DurationTests(unittest.TestCase):
    def test_units(self) -> None:
        self.assertEqual(parse_duration("30m"), 30)
        self.assertEqual(parse_duration("2h"), 120)
        self.assertEqual(parse_duration("1d"), 1440)
        self.assertEqual(parse_duration("45"), 45)

    def test_rejects_nonsense_and_out_of_range(self) -> None:
        for bad in ("abc", "0", "-5m", "8d"):
            with self.assertRaises(ValueError):
                parse_duration(bad)


if __name__ == "__main__":
    unittest.main()
