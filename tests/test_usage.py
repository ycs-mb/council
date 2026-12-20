"""Usage log: one JSON line per agent call, summarised per day."""
from datetime import datetime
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
                     "You've hit your usage limit", "insufficient credits", "out of credits",
                     "RESOURCE_EXHAUSTED: Quota exceeded for metric", "HTTP 402 Payment Required",
                     "status: 402", "You exceeded your current plan, please check billing",
                     "error 429: slow down", "Rate limited, retry later", "usage limit for today",
                     '{"type": "rate_limit_error"}', "You have reached your monthly premium request limit",
                     "premium requests allowance used"):
            self.assertTrue(usage.quota_hit(text), text)
        for text in ("", None, "syntax error", "file not found"):
            self.assertFalse(usage.quota_hit(text), text)

    def test_ordinary_text_that_mentions_the_words_is_not_a_quota_hit(self):
        for text in ("error at line 429 of foo.py", "No module named 'quota'", "rate_limiter.py failed",
                     "disk quota exceeded", "Disk quota exceeded on /tmp", "Here is the rate limit design you asked",
                     "line 402 of parser.py"):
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

    def log(self, *lines):
        (Path(self.temp.name) / "usage.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def today(self):
        return datetime.now().strftime("%Y-%m-%d") + "T00:00:00"

    def read_lines(self):
        return [json.loads(x) for x in (Path(self.temp.name) / "usage.jsonl").read_text(encoding="utf-8").splitlines()]

    def test_quota_after_the_300th_character_still_counts_and_the_logged_error_is_cut(self):
        usage.record({"agent": "a", "seat": "codex", "ok": False, "error": "x" * 400 + " 429 too many requests"})
        (line,) = self.read_lines()
        self.assertTrue(line["quota_hit"])
        self.assertLessEqual(len(line["error"]), 300)

    def test_quota_text_decides_the_hit_but_is_never_logged(self):
        usage.record({"agent": "a", "seat": "codex", "ok": False, "error": "codex exited with code 7"},
                     quota_text="prompt: PRIVATE TASK / 429 too many requests")
        (line,) = self.read_lines()
        self.assertTrue(line["quota_hit"])
        self.assertNotIn("PRIVATE", json.dumps(line))

    def test_a_later_good_call_clears_the_quota_hit(self):
        usage.record({"agent": "a", "seat": "codex", "ok": False, "error": "429 too many requests"})
        self.assertTrue(usage.summary()["a"]["quota_hit"])
        usage.record({"agent": "a", "seat": "codex", "ok": True})
        self.assertFalse(usage.summary()["a"]["quota_hit"])
        self.assertEqual(usage.summary()["a"]["seat"], "codex")

    def test_a_failure_without_quota_text_does_not_clear_a_quota_hit(self):
        usage.record({"agent": "a", "seat": "codex", "ok": False, "error": "429 too many requests"})
        usage.record({"agent": "a", "seat": "codex", "ok": False, "error": "syntax error"})
        self.assertTrue(usage.summary()["a"]["quota_hit"])
        usage.record({"agent": "a", "seat": "codex", "ok": True})
        self.assertFalse(usage.summary()["a"]["quota_hit"])

    def test_damaged_lines_never_break_the_summary(self):
        good = json.dumps({"when": self.today(), "agent": "good", "seat": "codex", "ok": True})
        for bad in ('{"when": "%s", "agent": ["x"], "ok": true}',                     # unhashable key
                    '{"when": "%s", "agent": "n", "usage": {"input_tokens": NaN}}',
                    '{"when": "%s", "agent": "i", "usage": {"input_tokens": Infinity}}',
                    '{"when": "%s", "agent": "s", "seconds": Infinity}',
                    '{"when": "%s", "agent": "c", "usage": {"cost_usd": NaN}}',
                    '{"when": "%s", "agent": "u", "usage": 5}'):
            with self.subTest(bad=bad):
                self.log(bad % self.today(), good)
                got = usage.summary()
                self.assertEqual(got["good"]["calls"], 1)
                json.dumps(got, allow_nan=False)             # nothing non-finite reaches the report

    def test_non_finite_numbers_are_not_written(self):
        usage.record({"agent": "a", "ok": True, "seconds": float("inf"),
                      "usage": {"input_tokens": float("nan"), "output_tokens": 4}})
        (line,) = self.read_lines()
        self.assertNotIn("seconds", line)
        self.assertEqual(line["usage"], {"output_tokens": 4})

    def test_a_path_value_does_not_lose_the_line(self):
        usage.record({"agent": "a", "ok": True, "run_dir": Path("/tmp/run")})
        self.assertEqual(self.read_lines()[0]["run_dir"], str(Path("/tmp/run")))

    def test_the_time_carries_its_offset(self):
        usage.record({"agent": "a", "ok": True})
        self.assertIsNotNone(datetime.fromisoformat(self.read_lines()[0]["when"]).tzinfo)
        self.assertEqual(usage.summary()["a"]["calls"], 1)

    def test_more_secret_shapes_are_masked(self):
        errors = ['bad {"api_key": "abc123xyz"} sent', "authorization: bearer abc.def.ghi", "ghp_" + "a" * 30,
                  "github_pat_" + "b" * 30, "AIza" + "c" * 30, 'token="quoted secret here" end',
                  "password: 'two words'", "sk-abcdef1234567890"]
        for error in errors:
            with self.subTest(error=error):
                usage.record({"agent": "a", "ok": False, "error": error})
                logged = self.read_lines()[-1]["error"]
                for leaked in ("abc123xyz", "abc.def.ghi", "a" * 30, "b" * 30, "c" * 30, "quoted secret here",
                               "two words", "sk-abcdef1234567890"):
                    self.assertNotIn(leaked, logged)
                self.assertIn("[masked]", logged)

    def test_unwritable_log_is_swallowed(self):
        (Path(self.temp.name) / "usage.jsonl").mkdir()     # a directory where the file should be
        usage.record({"agent": "x", "ok": True})
        self.assertEqual(usage.summary(), {})


if __name__ == "__main__":
    unittest.main()
