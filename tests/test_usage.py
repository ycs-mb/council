"""Usage log: one JSON line per agent call, summarised per day."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("usage", ROOT / "skills/council/scripts/usage.py")
usage = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(usage)


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        p = patch.dict(os.environ, {"COUNCIL_HOME": self.temp.name})
        p.start()
        self.addCleanup(p.stop)

    def test_quota_words_are_detected(self):
        for text in ("429 Too Many Requests", "Rate limit reached", "You have exhausted your quota",
                     "usage limit for today", "insufficient credits", "out of credits"):
            self.assertTrue(usage.quota_hit(text), text)
        for text in ("", None, "syntax error", "file not found"):
            self.assertFalse(usage.quota_hit(text), text)

    def test_record_and_summarise_today(self):
        usage.record({"agent": "codex-fast", "seat": "codex", "ok": True, "seconds": 12.5,
                      "usage": {"input_tokens": 100, "output_tokens": 20}})
        usage.record({"agent": "codex-fast", "seat": "codex", "ok": False, "error": "429 rate limit"})
        usage.record({"agent": None, "seat": "gemini", "ok": True, "usage": {"cost_usd": 0.01}})
        got = usage.summary()
        self.assertEqual(got["codex-fast"]["calls"], 2)
        self.assertEqual(got["codex-fast"]["failed"], 1)
        self.assertTrue(got["codex-fast"]["quota_hit"])
        self.assertEqual(got["codex-fast"]["tokens"], 120)
        self.assertIn("gemini", got)                 # seat name when no agent was named
        self.assertFalse(got["gemini"]["quota_hit"])

    def test_other_days_and_garbage_lines_are_ignored(self):
        log = Path(self.temp.name) / "usage.jsonl"
        log.write_text('not json\n{"when": "2001-01-01T00:00:00", "agent": "old", "ok": true}\n',
                       encoding="utf-8")
        self.assertEqual(usage.summary(), {})

    def test_record_never_raises(self):
        with patch.object(usage, "council_home", side_effect=OSError("disk full")):
            usage.record({"agent": "x", "ok": True})   # a logging failure must not fail a round

    def test_only_known_fields_are_logged_and_secrets_are_masked(self):
        usage.record({"agent": "a", "seat": "codex", "ok": False, "prompt": "TASK TEXT", "brief": "TASK TEXT",
                      "usage": {"input_tokens": 5, "note": "TASK TEXT"},
                      "error": "401 bad key sk-abcdef1234567890 and Bearer abc.def.ghi, api_key=hunter2hunter2"})
        raw = (Path(self.temp.name) / "usage.jsonl").read_text(encoding="utf-8")
        for leaked in ("TASK TEXT", "sk-abcdef1234567890", "abc.def.ghi", "hunter2hunter2"):
            self.assertNotIn(leaked, raw)
        self.assertEqual(json.loads(raw)["usage"], {"input_tokens": 5})

    def test_unwritable_log_is_swallowed(self):
        (Path(self.temp.name) / "usage.jsonl").mkdir()     # a directory where the file should be
        usage.record({"agent": "x", "ok": True})
        self.assertEqual(usage.summary(), {})


if __name__ == "__main__":
    unittest.main()
