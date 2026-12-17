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


if __name__ == "__main__":
    unittest.main()
