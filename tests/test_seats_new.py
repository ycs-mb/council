"""Pure helpers for the opencode and copilot seats, tested without subprocesses."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("seats_new", ROOT / "skills/council/scripts/seats_new.py")
seats_new = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(seats_new)
FIXTURES = ROOT / "tests" / "fixtures"


def triples(rules):
    return [(r["action"], r["resource"], r["effect"]) for r in rules]


class OpenCodeConfigTests(unittest.TestCase):
    def test_read_agent_denies_every_change_and_allows_only_named_folders(self):
        cfg = seats_new.opencode_config(read_dirs=["/p", "/r"], write_dir=None)
        rules = cfg["agents"]["council-review"]["permissions"]
        denied = {r["action"] for r in rules if r["effect"] == "deny" and r["resource"] == "*"}
        self.assertTrue({"*", "edit", "shell", "subagent", "webfetch", "websearch", "skill",
                         "external_directory", "execute", "generate_image", "question"} <= denied)
        allowed = [(r["action"], r["resource"]) for r in rules if r["effect"] == "allow"]
        self.assertIn(("external_directory", "/r/**"), allowed)
        self.assertIn(("read", "*"), allowed)
        self.assertNotIn("edit", {a for a, _ in allowed})
        self.assertNotIn("execute", {a for a, _ in allowed})
        # deny-all comes first; folder exceptions after it (last match wins)
        first_allow = next(i for i, r in enumerate(rules) if r["effect"] == "allow")
        self.assertTrue(all(r["effect"] == "deny" for r in rules[:first_allow]))
        self.assertEqual(rules[0], {"action": "*", "resource": "*", "effect": "deny"})
        self.assertEqual({p["action"] for p in cfg["policies"]}, {"mcp.use", "skill.use", "plugin.use"})
        self.assertTrue(all(p["effect"] == "deny" for p in cfg["policies"]))
        self.assertNotIn("council-build", cfg["agents"])

    def test_secret_files_stay_unreadable_after_the_broad_read_allow(self):
        rules = seats_new.opencode_config(["/p"], None)["agents"]["council-review"]["permissions"]
        order = triples(rules)
        read_all = order.index(("read", "*", "allow"))
        for pattern in ("*.env", "*.env.*"):
            self.assertGreater(order.index(("read", pattern, "deny")), read_all)

    def test_both_spellings_of_a_folder_are_allowed(self):
        with patch.object(seats_new.os.path, "realpath", side_effect=lambda p: p.replace("/tmp", "/private/tmp")):
            rules = seats_new.opencode_config(["/tmp/r"], None)["agents"]["council-review"]["permissions"]
        allowed = {r["resource"] for r in rules if r["action"] == "external_directory" and r["effect"] == "allow"}
        self.assertEqual(allowed, {"/tmp/r/**", "/private/tmp/r/**"})

    def test_build_agent_may_edit_only_inside_the_write_folder(self):
        cfg = seats_new.opencode_config(read_dirs=["/p"], write_dir="/w")
        rules = cfg["agents"]["council-build"]["permissions"]
        edits = [(r["resource"], r["effect"]) for r in rules if r["action"] == "edit"]
        self.assertEqual(edits, [("*", "deny"), ("/w/**", "allow")])
        self.assertIn(("shell", "*", "deny"), triples(rules))
        self.assertIn(("execute", "*", "deny"), triples(rules))

    def test_build_agent_started_in_its_write_folder_gets_the_relative_form_and_read_folders_denied(self):
        # Verified live: inside the working folder a path is matched relative ("out/a.txt"), so
        # `edit **` is needed; the folders it may only read are then denied for edits, after it.
        cfg = seats_new.opencode_config(read_dirs=["/p", "/r"], write_dir="/w", workdir="/w")
        order = triples(cfg["agents"]["council-build"]["permissions"])
        allow_rel = order.index(("edit", "**", "allow"))
        for d in ("/p", "/r"):
            self.assertGreater(order.index(("edit", d + "/**", "deny")), allow_rel)
        self.assertNotIn(("edit", "/w/**", "deny"), order)
        # a read-only agent never gets an edit allow, with or without a workdir
        review = seats_new.opencode_config(["/p"], None, workdir="/p")["agents"]["council-review"]["permissions"]
        self.assertNotIn("edit", {r["action"] for r in review if r["effect"] == "allow"})

    def test_workdir_that_is_not_the_write_folder_gets_no_relative_allow(self):
        order = triples(seats_new.opencode_config(["/p"], "/w", workdir="/p")["agents"]["council-build"]["permissions"])
        self.assertNotIn(("edit", "**", "allow"), order)

    def test_args(self):
        argv = seats_new.opencode_args(model="openrouter/qwen/qwen4-max", agent="council-review",
                                       brief="/run/r1-brief.md", session=None)
        self.assertEqual(argv[:4], ["run", "--standalone", "--format", "json"])
        self.assertIn("--archived", argv)
        self.assertEqual(argv[argv.index("--agent") + 1], "council-review")
        self.assertEqual(argv[argv.index("-m") + 1], "openrouter/qwen/qwen4-max")
        self.assertEqual(argv[argv.index("--file") + 1], "/run/r1-brief.md")
        self.assertNotIn("--auto", argv)
        self.assertNotIn("--session", argv)
        self.assertEqual(argv[-1], seats_new.OPENCODE_POINTER)
        resumed = seats_new.opencode_args(model=None, agent="council-review", brief="/b", session="ses_abc")
        self.assertEqual(resumed[resumed.index("--session") + 1], "ses_abc")
        self.assertNotIn("-m", resumed)

    def test_env_points_at_the_per_run_config_and_switches_off_other_config_sources(self):
        env = seats_new.opencode_env("/run/r1-opencode.json")
        self.assertEqual(env["OPENCODE_CONFIG"], "/run/r1-opencode.json")
        self.assertEqual(env["OPENCODE_DISABLE_PROJECT_CONFIG"], "1")
        self.assertEqual(env["OPENCODE_DISABLE_CLAUDE_CODE"], "1")


REVIEW = {"verdict": "APPROVED", "summary": "ok", "findings": [], "coverage": ["a.py"], "limitations": []}


class ExtractReviewTests(unittest.TestCase):
    def test_last_json_object_wins(self):
        text = "thinking {\"not\": \"it\"}\n```json\n" + json.dumps(REVIEW) + "\n```\n"
        self.assertEqual(seats_new.extract_review(text), REVIEW)

    def test_braces_inside_strings_do_not_confuse_it(self):
        review = dict(REVIEW, summary="uses {curly} braces")
        self.assertEqual(seats_new.extract_review("x " + json.dumps(review)), review)

    def test_no_json_raises(self):
        with self.assertRaises(ValueError):
            seats_new.extract_review("no review here")

    def test_an_object_without_a_verdict_is_not_a_review(self):
        with self.assertRaises(ValueError):
            seats_new.extract_review('{"summary": "x"}')

    def test_a_nested_object_is_not_taken_for_the_review(self):
        review = dict(REVIEW, findings=[{"id": "F1", "severity": "low", "path": "a", "evidence": "e", "fix": "f"}])
        self.assertEqual(seats_new.extract_review(json.dumps(review)), review)
