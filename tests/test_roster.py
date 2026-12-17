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
            "mystery/thing-1": "unknown",     # an unknown vendor is not a family of its own
            "somevendor/x": "unknown",
            "opencode/big-pickle": "unknown",
            "github-copilot/claude-sonnet-4.5": "claude",
            "github-copilot/gpt-5": "codex",
            "amazon-bedrock/anthropic.claude-sonnet-4-5": "claude",
            "azure/gpt-5": "codex",
            "vertex/gemini-3-pro": "gemini",
            "google-vertex/gemini-3-pro": "gemini",
            "o3": "codex",
            "o4-mini": "codex",
            "openai/o3": "codex",
            "azure/o3-mini": "codex",
            "openrouter/openai/o4-mini": "codex",
            "openrouter/~z-ai/glm-5.4": "glm",
        }
        for model, family in cases.items():
            with self.subTest(model=model):
                self.assertEqual(roster.family_of("multi", model), family)

    def test_multi_family_seat_without_model_is_unknown(self):
        self.assertEqual(roster.family_of("multi", None), "unknown")

    def test_degenerate_model_ids_are_unknown_not_a_crash_or_empty(self):
        for model in ("/", "~", "openrouter/", "opencode/~", "-", "", " "):
            with self.subTest(model=model):
                self.assertEqual(roster.family_of("multi", model), "unknown")

    def test_family_override_is_only_for_multi_family_seats(self):
        config = {"agents": {"m": {"seat": "multi", "model": "x/y", "family": " Kimi "}}}
        self.assertEqual(roster.resolve("m", config)["family"], "kimi")
        for seat in ("claude", "codex", "gemini"):
            with self.subTest(seat=seat), self.assertRaises(ValueError):
                roster.validate_agent("liar", {"seat": seat, "model": "opus", "family": "gemini"})
        # A bad entry that reached the config by hand is skipped, never trusted.
        self.assertNotIn("liar", roster.agents({"agents": {"liar": {"seat": "claude", "family": "Gemini"}}}))
        self.assertEqual(roster.resolve("claude", {})["family"], "claude")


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

    def test_check_agents_reports_what_it_skipped_and_why(self):
        valid, errors = roster.check_agents(CONFIG)
        self.assertEqual(sorted(valid), ["haiku", "opus"])
        self.assertIn("seat must be one of", errors["broken"])
        self.assertIn("seat must be one of", errors["also-broken"])
        self.assertEqual(roster.check_agents({"agents": [1]})[1].keys(), {"agents"})
        self.assertEqual(roster.check_agents({}), ({}, {}))

    def test_names_lists_seats_then_agents(self):
        self.assertEqual(roster.names(CONFIG), ["claude", "codex", "gemini", "opencode", "copilot", "haiku", "opus"])


class AgentFamilyTests(unittest.TestCase):
    def test_the_model_decides_when_it_names_a_known_vendor_and_the_override_covers_the_rest(self):
        f = roster.agent_family
        self.assertEqual(f("opencode", "openrouter/anthropic/claude-x", "glm"), "claude")   # the lie loses
        self.assertEqual(f("opencode", "openrouter/z-ai/glm-5.4", None), "glm")
        self.assertEqual(f("opencode", "somevendor/x", "kimi"), "kimi")                     # unmapped: user's word
        self.assertEqual(f("opencode", "somevendor/x", None), "unknown")
        self.assertEqual(f("copilot", None, "gemini"), "gemini")
        self.assertEqual(f("claude", "openrouter/z-ai/glm-5.4", "glm"), "claude")           # fixed seats never move

    def test_resolve_takes_a_model_override_into_account(self):
        config = {"agents": {"oc-glm": {"seat": "opencode", "model": "openrouter/z-ai/glm-5.4"}}}
        self.assertEqual(roster.resolve("oc-glm", config)["family"], "glm")
        got = roster.resolve("oc-glm", config, model="openrouter/anthropic/claude-x")
        self.assertEqual(got["family"], "claude")
        self.assertEqual(got["model"], "openrouter/z-ai/glm-5.4")      # the roster entry itself is unchanged


class NewSeatTests(unittest.TestCase):
    def test_new_seats_take_family_from_model(self):
        self.assertEqual(roster.family_of("opencode", "openrouter/moonshotai/kimi-k3.1-pro"), "kimi")
        self.assertEqual(roster.family_of("copilot", None), "unknown")

    def test_family_override_works_on_the_new_multi_family_seats_only(self):
        for seat in ("opencode", "copilot"):
            got = roster.validate_agent("x", {"seat": seat, "family": "Kimi"})
            self.assertEqual(got["family"], "kimi")
        with self.assertRaises(ValueError):
            roster.validate_agent("x", {"seat": "gemini", "family": "kimi"})

    def test_an_agent_cannot_be_named_after_the_new_seats(self):
        for name in ("opencode", "copilot"):
            with self.assertRaises(ValueError):
                roster.validate_agent(name, {"seat": "opencode"})

    def test_an_opencode_agent_on_an_openai_model_is_the_codex_family(self):
        config = {"agents": {"oc-gpt": {"seat": "opencode", "model": "openrouter/openai/gpt-6"}}}
        self.assertEqual(roster.resolve("oc-gpt", config)["family"], "codex")
        # resolved without a family override: the model decides
        self.assertEqual(roster.resolve("opencode", config)["family"], "unknown")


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

    def test_more_bad_agents_are_refused(self):
        bad = [
            ("x", {"seat": "codex", "model": "--dangerous"}),
            ("x", {"seat": "codex", "model": "two words"}),
            ("x", {"seat": "codex", "model": "tab\tid"}),
            ("x", {"seat": "codex", "max_credits": True}),
        ]
        for name, entry in bad:
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                roster.validate_agent(name, entry)

    def test_roles_are_deduped_and_lists_are_copied(self):
        entry = {"seat": "codex", "roles": ["build", "consult", "build"], "good_for": ["a"]}
        clean = roster.validate_agent("x", entry)
        self.assertEqual(clean["roles"], ["build", "consult"])
        clean["roles"].append("zzz")
        clean["good_for"].append("zzz")
        self.assertEqual(entry["roles"], ["build", "consult", "build"])
        self.assertEqual(entry["good_for"], ["a"])

    def test_remove_unknown_agent_is_an_error(self):
        with self.assertRaises(ValueError):
            roster.remove_agent({}, "ghost")


if __name__ == "__main__":
    unittest.main()
