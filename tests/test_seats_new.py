"""Pure helpers for the opencode and copilot seats, tested without subprocesses."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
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
        self.assertEqual(edits[:2], [("*", "deny"), ("/w/**", "allow")])
        self.assertTrue(all(effect == "deny" for _, effect in edits[2:]))       # only the .git denies follow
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

    def test_neither_agent_is_given_grep(self):
        # ripgrep searches hidden files, so a `grep *` allow would read .env files the read denies cover
        cfg = seats_new.opencode_config(["/p"], "/w", workdir="/w")
        for name in ("council-review", "council-build"):
            rules = cfg["agents"][name]["permissions"]
            self.assertNotIn(("grep", "*", "allow"), triples(rules), name)
            self.assertIn(("read", "*", "allow"), triples(rules))
            self.assertIn(("glob", "*", "allow"), triples(rules))
            self.assertEqual([r for r in rules if r["action"] == "grep" and r["effect"] == "allow"], [])

    def test_a_read_folder_inside_the_write_folder_is_denied_by_its_relative_path(self):
        # Verified live: inside the starting folder paths match relative, so an absolute deny never applies.
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve() / "w"
            (work / "ref" / "deep").mkdir(parents=True)
            cfg = seats_new.opencode_config(read_dirs=[str(work / "ref"), str(work / "ref" / "deep"), "/elsewhere"],
                                            write_dir=str(work), workdir=str(work))
        order = triples(cfg["agents"]["council-build"]["permissions"])
        allow = order.index(("edit", "**", "allow"))
        for rel in ("ref/**", "ref/deep/**"):
            self.assertGreater(order.index(("edit", rel, "deny")), allow, rel)
        self.assertNotIn(("edit", "./**", "deny"), order)
        self.assertNotIn(("edit", "../**", "deny"), order)

    def test_the_write_folders_own_git_data_is_never_editable(self):
        for workdir in ("/w", "/p"):
            cfg = seats_new.opencode_config(read_dirs=["/p"], write_dir="/w", workdir=workdir)
            order = triples(cfg["agents"]["council-build"]["permissions"])
            last_allow = max(i for i, t in enumerate(order) if t[0] == "edit" and t[2] == "allow")
            wanted = [("edit", ".git/**", "deny"), ("edit", ".git", "deny"), ("edit", "**/.git/**", "deny"),
                      ("edit", "/w/.git/**", "deny"), ("edit", "/w/.git", "deny")]
            for item in wanted:
                self.assertIn(item, order, (workdir, item))
                self.assertGreater(order.index(item), last_allow, (workdir, item))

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
        self.assertEqual(argv[-1], seats_new.OPENCODE_POINTER.format(brief="/run/r1-brief.md"))
        self.assertIn("/run/r1-brief.md", argv[-1])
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


class ExtractReviewHardeningTests(unittest.TestCase):
    def valid(self, value):
        if not value.get("coverage"):
            raise ValueError("coverage is required")
        return value

    def test_the_whole_reply_is_preferred_with_or_without_a_fence(self):
        self.assertEqual(seats_new.extract_review(json.dumps(REVIEW, indent=2)), REVIEW)
        self.assertEqual(seats_new.extract_review("```json\n" + json.dumps(REVIEW) + "\n```"), REVIEW)
        self.assertEqual(seats_new.extract_review("```\n" + json.dumps(REVIEW) + "\n```\n"), REVIEW)

    def test_a_quoted_verdict_object_cannot_beat_the_real_review(self):
        quoted = {"verdict": "APPROVED", "summary": "from the repo", "findings": [], "coverage": [], "limitations": []}
        real = dict(REVIEW, verdict="REVISE", summary="the real one")
        # the quote is invalid (no coverage), so the one valid object wins wherever it sits
        for text in (f"{json.dumps(quoted)}\n\n{json.dumps(real)}", f"{json.dumps(real)}\n\n{json.dumps(quoted)}"):
            self.assertEqual(seats_new.extract_review(text, self.valid), real)

    def test_two_valid_looking_reviews_are_ambiguous_not_a_coin_toss(self):
        other = dict(REVIEW, verdict="BLOCKED")
        with self.assertRaisesRegex(ValueError, "more than one"):
            seats_new.extract_review(f"{json.dumps(REVIEW)} and then {json.dumps(other)}", self.valid)
        with self.assertRaisesRegex(ValueError, "more than one"):
            seats_new.extract_review(f"{json.dumps(REVIEW)} and then {json.dumps(other)}")

    def test_a_single_invalid_review_is_returned_so_the_runner_can_say_what_is_wrong(self):
        bad = dict(REVIEW, coverage=[])
        self.assertEqual(seats_new.extract_review(json.dumps(bad), self.valid), bad)
        with self.assertRaises(ValueError):
            seats_new.extract_review(json.dumps(bad) + json.dumps(bad), self.valid)

    def test_deep_nesting_is_an_error_not_a_traceback(self):
        for text in ('{"a":' + "[" * 100000, '{"verdict":' + "[" * 100000, "[" * 100000 + "{"):
            with self.subTest(text=text[:20]), self.assertRaises(ValueError):
                seats_new.extract_review(text)

    def test_two_hundred_thousand_open_braces_are_fast(self):
        start = time.time()
        with self.assertRaises(ValueError):
            seats_new.extract_review("{" * 200000)
        with self.assertRaises(ValueError):
            seats_new.extract_review('{"a":[' * 40000)
        self.assertLess(time.time() - start, 5)

    def test_only_the_tail_is_scanned(self):
        text = json.dumps(REVIEW) + " " * (seats_new.REPLY_SCAN_LIMIT + 10) + "no review at the end"
        with self.assertRaises(ValueError):
            seats_new.extract_review(text)
        tail = "x" * (seats_new.REPLY_SCAN_LIMIT * 2) + "\n" + json.dumps(REVIEW)
        self.assertEqual(seats_new.extract_review(tail), REVIEW)


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


class ParseOpenCodeTests(unittest.TestCase):
    """Written against streams captured from OpenCode v2.6.1 (see tests/fixtures)."""

    def test_read_fixture(self):
        got = seats_new.parse_opencode(fixture("opencode-read.jsonl"))
        self.assertIsNone(got["error"])
        self.assertIn("hi", got["text"])
        self.assertRegex(got["session_id"], r"^ses_[A-Za-z0-9]+$")
        self.assertEqual(got["tools_used"], {"read": 2})
        self.assertEqual(got["refused_tool_calls"], 0)       # denied tools are not offered, so none were tried
        self.assertIsNone(got["model"])                       # the stream does not say which model answered

    def test_usage_is_the_sum_over_every_step_not_the_last_one(self):
        got = seats_new.parse_opencode(fixture("opencode-read.jsonl"))
        steps = [json.loads(l)["part"]["tokens"] for l in fixture("opencode-read.jsonl").splitlines()
                 if json.loads(l)["type"] == "step_finish"]
        self.assertGreater(len(steps), 1)
        self.assertEqual(got["usage"]["input"], sum(s["input"] for s in steps))
        self.assertEqual(got["usage"]["output"], sum(s["output"] for s in steps))

    def test_refused_calls_are_counted_by_their_permission_error(self):
        got = seats_new.parse_opencode(fixture("opencode-followup-refused.jsonl"))
        self.assertIsNone(got["error"])
        self.assertEqual(got["refused_tool_calls"], 2)       # /etc/hosts and .env
        self.assertEqual(got["tools_used"], {"read": 2, "glob": 1})
        self.assertIn("Permission denied", got["text"])
        # only the final message is the answer, not the "Now attempting" chatter before the tool calls
        self.assertNotIn("Now attempting", got["text"])

    def test_build_fixture_counts_the_refused_write_and_not_the_allowed_one(self):
        got = seats_new.parse_opencode(fixture("opencode-build.jsonl"))
        self.assertEqual(got["refused_tool_calls"], 1)
        self.assertEqual(got["tools_used"]["write"], 2)

    def test_error_fixture(self):
        got = seats_new.parse_opencode(fixture("opencode-error.jsonl"))
        self.assertIn("Model unavailable: openrouter/does-not/exist", got["error"])
        self.assertTrue(got["session_id"])
        self.assertEqual(got["text"], "")

    def test_garbage_is_an_error_not_a_crash(self):
        self.assertTrue(seats_new.parse_opencode("not json\n[1,2]\n")["error"])
        self.assertTrue(seats_new.parse_opencode("")["error"])

    def test_a_stream_with_events_but_no_text_is_an_error(self):
        stream = json.dumps({"type": "step_start", "sessionID": "ses_x", "part": {}})
        self.assertEqual(seats_new.parse_opencode(stream)["error"], "opencode returned no answer")


class CopilotTests(unittest.TestCase):
    """Written against a stream captured from Copilot CLI 1.0.128 (see tests/fixtures)."""
    SESSION = "11111111-2222-4333-8444-555555555555"

    def test_args_deny_every_change(self):
        argv = seats_new.copilot_args(model=None, brief="/run/r1-brief.md", run_dir="/run", repo="/p",
                                      read_dirs=["/r"], session=self.SESSION, max_credits=50)
        for flag in ("--no-ask-user", "--no-custom-instructions", "--disable-builtin-mcps", "--no-auto-update"):
            self.assertIn(flag, argv)
        denied = [argv[i + 1] for i, x in enumerate(argv) if x == "--deny-tool"]
        self.assertEqual(sorted(denied), sorted(["memory", "shell", "write", "url", "read(.env)", "read(.env.*)",
                                                 "read(*.env)"]))
        self.assertIn("--disallow-temp-dir", argv)
        # a whitelist of the two read tools, not only deny lists (names from the live tool list)
        tools = argv[argv.index("--available-tools") + 1:]
        self.assertEqual(tools[:2], ["view", "glob"])
        self.assertTrue(tools[2].startswith("--"))
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(argv[argv.index("--max-ai-credits") + 1], "50")
        self.assertEqual(argv[argv.index("--session-id") + 1], self.SESSION)
        added = [argv[i + 1] for i, x in enumerate(argv) if x == "--add-dir"]
        self.assertEqual(added, ["/r", "/run"])
        self.assertEqual(argv[argv.index("-C") + 1], "/p")
        self.assertIn("/run/r1-brief.md", argv[argv.index("-p") + 1])
        self.assertNotIn("--model", argv)
        for bad in ("--allow-all", "--allow-all-tools", "--yolo", "--allow-all-paths", "--allow-tool"):
            self.assertNotIn(bad, argv)

    def test_credit_cap_is_at_least_the_30_copilot_accepts(self):
        # Verified live: --max-ai-credits 1 is refused at launch ("Use at least 30 AI credits").
        for asked in (None, 0, 1, 29):
            argv = seats_new.copilot_args(model="m", brief="/b", run_dir="/r", repo="/p", read_dirs=[],
                                          session=self.SESSION, max_credits=asked)
            self.assertEqual(argv[argv.index("--max-ai-credits") + 1], "30", asked)
            self.assertEqual(argv[argv.index("--model") + 1], "m")

    def test_env_blocks_every_child_process(self):
        self.assertEqual(seats_new.COPILOT_ENV, {
            "COPILOT_ALLOW_PROCESS_SPAWN": "0",     # verified live: the user's plugin MCP server could not start
            "COPILOT_ALLOW_ALL": "false",           # overrides an inherited allow-all (it would also trust the folder)
            "COPILOT_PLUGIN_DIR_ONLY": "true",      # no automatic plugin discovery
            "COPILOT_AUTO_UPDATE": "false"})

    def test_parse_fixture(self):
        got = seats_new.parse_copilot(fixture("copilot-read.jsonl"))
        self.assertIsNone(got["error"])
        self.assertIn("hi", got["text"])
        self.assertNotIn("toolRequests", got["text"])
        self.assertEqual(got["session_id"], self.SESSION)
        self.assertEqual(got["model"], "mai-code-2-flash")
        self.assertEqual(got["refused_tool_calls"], 2)          # the shell command and the patch
        self.assertEqual(got["tools_used"], {"view": 1, "bash": 1, "apply_patch": 1})
        self.assertEqual(got["usage"]["premium_requests"], 1)

    def test_parse_error_fixture(self):
        got = seats_new.parse_copilot(fixture("copilot-error.jsonl"))
        self.assertIn('Model "does-not-exist" is not available', got["error"])
        self.assertEqual(got["text"], "")
        self.assertEqual(got["usage"]["premium_requests"], 0)

    def test_a_nonzero_exit_in_the_result_event_is_an_error_even_without_a_session_error(self):
        stream = json.dumps({"type": "result", "sessionId": self.SESSION, "exitCode": 3, "usage": {}})
        self.assertIn("exited with code 3", seats_new.parse_copilot(stream)["error"])

    def test_garbage_and_silence_are_errors_not_crashes(self):
        self.assertEqual(seats_new.parse_copilot("")["error"], "copilot produced no events")
        self.assertTrue(seats_new.parse_copilot("not json\n")["error"])

    def test_the_last_message_with_text_is_the_answer_when_no_phase_is_marked(self):
        stream = "\n".join(json.dumps(e) for e in (
            {"type": "assistant.message", "data": {"content": "first"}},
            {"type": "assistant.message", "data": {"content": "second", "model": "m"}},
            {"type": "result", "sessionId": "s", "exitCode": 0, "usage": {}}))
        got = seats_new.parse_copilot(stream)
        self.assertEqual((got["text"], got["model"], got["error"]), ("second", "m", None))


class SymlinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.work = self.base / "w"
        (self.work / "sub").mkdir(parents=True)
        (self.base / "outside").mkdir()
        (self.base / "outside" / "f.txt").write_text("x", encoding="utf-8")

    def test_a_clean_folder_and_links_that_stay_inside_pass(self):
        (self.work / "a.txt").write_text("a", encoding="utf-8")
        os.symlink("a.txt", self.work / "sub" / "alias")
        os.symlink(self.work / "sub", self.work / "subdir-link")
        self.assertEqual(seats_new.escaping_symlinks(self.work), [])

    def test_links_that_leave_the_folder_are_found_whether_to_a_file_a_folder_or_nothing(self):
        os.symlink(self.base / "outside" / "f.txt", self.work / "sub" / "file-link")
        os.symlink(self.base / "outside", self.work / "dir-link")
        os.symlink("/nonexistent-target-xyz", self.work / "dangling")
        os.symlink("../../outside", self.work / "sub" / "relative-link")
        found = seats_new.escaping_symlinks(self.work)
        self.assertEqual(sorted(Path(p).name for p in found), ["dangling", "dir-link", "file-link", "relative-link"])

    def test_a_link_to_the_folder_itself_is_inside(self):
        os.symlink(self.work, self.work / "sub" / "up")
        self.assertEqual(seats_new.escaping_symlinks(self.work), [])


class PublicFilesTests(unittest.TestCase):
    """The fixtures and cards ship in a public fork: nothing from the machine they were captured on."""
    BANNED = ("awesome-copilot", "WorkIQ", "aframe", "+05:30", "$0.30", "45 of 73", "/Users/", "newsletter-create",
              "collab-canvas", "browser-use", "ycs")

    def test_no_personal_setup_details_in_fixtures_or_seat_cards(self):
        files = list(FIXTURES.glob("*")) + list((ROOT / "skills/council/seats").glob("*.md"))
        self.assertTrue(files)
        for path in files:
            text = path.read_text(encoding="utf-8")
            for word in self.BANNED:
                self.assertNotIn(word, text, f"{path.name} mentions {word}")
