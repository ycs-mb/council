"""route.py: Jev routing backend. No real network calls: a local fake server on 127.0.0.1 only."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("route", ROOT / "skills/council/scripts/route.py")
route = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(route)

AGENTS = {
    "haiku": {"seat": "claude", "roles": ["build"], "cost": "low", "good_for": ["docs", "typos"], "available": True},
    "codex-fast": {"seat": "codex", "roles": ["consult", "build"], "cost": "free",
                   "good_for": ["tests-required"], "available": False},
    "oc-kimi": {"seat": "opencode", "roles": ["consult"], "cost": "low", "good_for": [], "available": True},
    "copilot-x": {"seat": "copilot", "roles": ["consult"], "cost": "scarce",
                  "good_for": ["second opinion"], "available": True},
}


class RequestTests(unittest.TestCase):
    def test_candidates_filter_by_role_and_availability(self):
        self.assertEqual(route.candidates(AGENTS, "build"), ["haiku"])
        self.assertEqual(route.candidates(AGENTS, "consult"), ["oc-kimi"])

    def test_scarce_agents_are_candidates_only_when_the_task_names_them(self):
        self.assertEqual(route.candidates(AGENTS, "consult", "ask copilot-x about this"), ["copilot-x", "oc-kimi"])
        self.assertEqual(route.candidates(AGENTS, "consult", "a copilot-xyz thing"), ["oc-kimi"])

    def test_request_uses_the_confirmed_shape(self):
        body = route.build_request("Rename cfg to config", AGENTS, "build", model="jev-1.14.0")
        self.assertEqual(body["model"], "jev-1.14.0")
        self.assertIn("Rename cfg to config", body["state"])
        q = body["questions"]["route"]
        self.assertEqual(q["type"], "choice")
        self.assertEqual(list(q["criteria"]), ["host", "haiku"])
        self.assertEqual(q["criteria"]["haiku"], "docs, typos")
        self.assertIn("ambiguous", q["criteria"]["host"])
        self.assertTrue(q["instructions"])
        self.assertEqual(set(body), {"model", "state", "questions"})

    def test_request_sends_only_names_and_good_for_text(self):
        wire = json.dumps(route.build_request("x", AGENTS, "consult", model="m"))
        for leaked in ("opencode", "claude", "codex", '"cost"', '"seat"', "available"):
            self.assertNotIn(leaked, wire)

    def test_agent_without_good_for_gets_a_general_description(self):
        q = route.build_request("x", AGENTS, "consult", model="m")["questions"]["route"]
        self.assertEqual(q["criteria"]["oc-kimi"], "general work")

    def test_task_is_truncated_and_home_paths_and_secrets_are_removed(self):
        home = str(Path.home())
        task = f"Fix {home}/secret/proj/app.py with api_key=sk-abcdefghijklmnop " + "x" * 20000
        state = route.build_request(task, AGENTS, "build", model="m")["state"]
        self.assertNotIn(home, state)
        self.assertNotIn("sk-abcdefghijklmnop", state)
        self.assertIn("~/secret/proj/app.py", state)
        self.assertLessEqual(len(state), route.MAX_TASK_CHARS + 600)

    def test_an_agent_called_host_is_never_offered(self):
        agents = {**AGENTS, "host": {"seat": "claude", "roles": ["build"], "good_for": [], "available": True}}
        self.assertEqual(route.candidates(agents, "build"), ["haiku"])


if __name__ == "__main__":
    unittest.main()
