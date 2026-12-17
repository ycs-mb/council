"""Unit tests for the agent roster: no subprocesses, no model calls."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("roster", ROOT / "skills/council/scripts/roster.py")
roster = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(roster)


class FamilyTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(roster.SEATS, {"multi": {"exe": "multi", "name": "Multi", "family": None}})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_single_family_seats_are_their_own_family(self):
        for seat in ("claude", "codex", "gemini"):
            self.assertEqual(roster.family_of(seat), seat)
            self.assertEqual(roster.family_of(seat, "anything/else"), seat)

    def test_multi_family_seat_takes_family_from_model_prefix(self):
        cases = {
            "openrouter/deepseek/deepseek-v4-pro": "deepseek",
            "openrouter/moonshotai/kimi-k3.1-pro": "kimi",
            "openrouter/z-ai/glm-5.4": "glm",
            "openrouter/qwen/qwen4-max": "qwen",
            "openrouter/minimax/minimax-m4": "minimax",
            "openrouter/~deepseek/deepseek-pro-latest": "deepseek",
            "openrouter/anthropic/claude-sonnet-5-5": "claude",
            "openrouter/openai/gpt-6": "codex",
            "openrouter/google/gemini-3.1-pro-preview": "gemini",
            "opencode/deepseek-v4.1-flash-free": "deepseek",
            "anthropic/claude-haiku": "claude",
            "gpt-6-luna": "codex",
            "claude-sonnet-5-5": "claude",
            "mystery/thing-1": "mystery",
        }
        for model, family in cases.items():
            with self.subTest(model=model):
                self.assertEqual(roster.family_of("multi", model), family)

    def test_multi_family_seat_without_model_is_unknown(self):
        self.assertEqual(roster.family_of("multi", None), "unknown")


CONFIG = {"agents": {
    "opus": {"seat": "claude", "model": "opus", "effort": "high", "roles": ["consult", "build"],
             "cost": "premium", "good_for": ["architecture"]},
    "haiku": {"seat": "claude", "model": "haiku", "roles": ["build"], "cost": "low"},
    "broken": {"seat": "nope"},
    "also-broken": "not a dict",
}}


class ResolveTests(unittest.TestCase):
    def test_agent_name_expands_to_seat_model_effort_and_family(self):
        got = roster.resolve("opus", CONFIG)
        self.assertEqual(got, {"agent": "opus", "seat": "claude", "model": "opus", "effort": "high",
                               "family": "claude", "roles": ["consult", "build"], "cost": "premium",
                               "good_for": ["architecture"], "max_credits": None})

    def test_seat_name_still_resolves(self):
        got = roster.resolve("codex", CONFIG)
        self.assertEqual((got["agent"], got["seat"], got["model"], got["family"]),
                         (None, "codex", None, "codex"))
        self.assertEqual(got["roles"], ["consult", "build"])

    def test_names_are_case_insensitive(self):
        self.assertEqual(roster.resolve("OPUS", CONFIG)["agent"], "opus")

    def test_invalid_entries_are_ignored(self):
        self.assertEqual(sorted(roster.agents(CONFIG)), ["haiku", "opus"])
        with self.assertRaises(KeyError):
            roster.resolve("broken", CONFIG)

    def test_unknown_name_raises_keyerror(self):
        with self.assertRaises(KeyError):
            roster.resolve("nobody", CONFIG)

    def test_missing_or_bad_roster_is_empty(self):
        for config in ({}, {"agents": []}, {"agents": None}):
            self.assertEqual(roster.agents(config), {})

    def test_names_lists_seats_then_agents(self):
        self.assertEqual(roster.names(CONFIG), ["claude", "codex", "gemini", "haiku", "opus"])


class ValidateTests(unittest.TestCase):
    def test_add_and_remove_agent(self):
        config = {}
        roster.add_agent(config, "oc-x", {"seat": "codex", "model": "gpt-6-luna", "roles": ["build"]})
        self.assertEqual(config["agents"]["oc-x"]["seat"], "codex")
        roster.remove_agent(config, "oc-x")
        self.assertEqual(config["agents"], {})

    def test_bad_agents_are_refused(self):
        bad = [
            ("Bad Name", {"seat": "codex"}),          # spaces / capitals
            ("codex", {"seat": "codex"}),             # shadows a seat
            ("x", {"seat": "nope"}),                  # unknown seat
            ("x", {"seat": "codex", "roles": ["fly"]}),
            ("x", {"seat": "codex", "cost": "cheap"}),
            ("x", {"seat": "codex", "effort": "ultra"}),
            ("x", {"seat": "codex", "max_credits": 0}),
            ("x", {"seat": "codex", "good_for": "tests"}),
        ]
        for name, entry in bad:
            with self.subTest(name=name, entry=entry), self.assertRaises(ValueError):
                roster.validate_agent(name, entry)

    def test_remove_unknown_agent_is_an_error(self):
        with self.assertRaises(ValueError):
            roster.remove_agent({}, "ghost")


if __name__ == "__main__":
    unittest.main()
