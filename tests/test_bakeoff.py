"""Tests for the builder bake-off helpers. No model calls."""
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("bakeoff", ROOT / "skills/council/scripts/bakeoff.py")
bakeoff = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(bakeoff)


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


def row(agent, passed=True, lines=10, seconds=10, tokens=None, ok=True):
    return {"agent": agent, "ok": ok, "tests_passed": passed, "diff_lines": lines, "seconds": seconds,
            "tokens": tokens}


class RankTests(unittest.TestCase):
    def test_passing_beats_failing_then_smaller_diff_then_faster(self):
        rows = [row("a", False, 10, 5, 100), row("b", True, 80, 50, 900), row("c", True, 40, 90, 400)]
        self.assertEqual([r["agent"] for r in bakeoff.rank(rows)], ["c", "b", "a"])

    def test_equal_diffs_fall_back_to_time_then_tokens_and_unknown_tokens_do_not_crash(self):
        rows = [row("slow", seconds=90), row("fast", seconds=10), row("fast-lean", seconds=10, tokens=0)]
        self.assertEqual([r["agent"] for r in bakeoff.rank(rows)][-1], "slow")

    def test_an_agent_that_changed_nothing_or_failed_to_run_never_wins(self):
        rows = [row("idle", True, 0, 1), row("crashed", True, 5, 1, ok=False), row("real", True, 500, 900)]
        ranked = bakeoff.rank(rows)
        self.assertEqual(ranked[0]["agent"], "real")
        self.assertEqual(bakeoff.winner(ranked), "real")
        self.assertIsNone(bakeoff.winner(bakeoff.rank(rows[:2])))
        self.assertIsNone(bakeoff.winner([]))


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / "a.py").write_text("one\ntwo\n", encoding="utf-8")
        (self.repo / "dirty.txt").write_text("committed\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")
        (self.repo / "dirty.txt").write_text("not committed\n", encoding="utf-8")
        (self.repo / "untracked.txt").write_text("never copied\n", encoding="utf-8")

    def test_the_copy_holds_the_committed_files_only_and_leaves_the_project_alone(self):
        work = self.base / "work"
        files = bakeoff.staging_copy(self.repo, work)
        self.assertEqual((work / "dirty.txt").read_text(encoding="utf-8"), "committed\n")
        self.assertFalse((work / "untracked.txt").exists())
        self.assertEqual((self.repo / "dirty.txt").read_text(encoding="utf-8"), "not committed\n")
        self.assertEqual(bakeoff.diff_lines(work, files), 0)

    def test_diff_lines_counts_edits_deletions_and_new_files_without_running_git(self):
        work = self.base / "work"
        files = bakeoff.staging_copy(self.repo, work)
        (work / "a.py").write_text("one\nTWO\nthree\n", encoding="utf-8")   # +2 -1
        (work / "new.py").write_text("x\ny\n", encoding="utf-8")            # +2
        (work / "dirty.txt").unlink()                                        # -1
        with patch.object(bakeoff.subprocess, "run", side_effect=AssertionError("no process")):
            self.assertEqual(bakeoff.diff_lines(work, files), 6)

    def test_a_planted_git_config_is_never_run_and_git_data_does_not_count(self):
        work = self.base / "work"
        files = bakeoff.staging_copy(self.repo, work)
        marker = self.base / "ran"
        with (work / ".git" / "config").open("a", encoding="utf-8") as handle:
            handle.write(f"[core]\n\tfsmonitor = touch {marker}\n\thooksPath = {work}/evil\n")
        (work / "evil").mkdir()
        self.assertEqual(bakeoff.diff_lines(work, files), 0)
        self.assertFalse(marker.exists())

    def test_the_commit_that_seeds_the_copy_ignores_hooks_and_global_config(self):
        hooks = self.base / "hooks"
        hooks.mkdir()
        marker = self.base / "hook-ran"
        (hooks / "pre-commit").write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
        (hooks / "pre-commit").chmod(0o755)
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath",
                                     "GIT_CONFIG_VALUE_0": str(hooks)}):
            bakeoff.staging_copy(self.repo, self.base / "work")
        self.assertFalse(marker.exists())

    def test_a_repository_whose_copy_holds_a_link_out_of_it_is_refused(self):
        os.symlink(self.base, self.repo / "up")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "link")
        with self.assertRaisesRegex(ValueError, "symlink"):
            bakeoff.staging_copy(self.repo, self.base / "work")

    def test_a_symlink_the_guest_made_is_not_followed_when_counting(self):
        work = self.base / "work"
        files = bakeoff.staging_copy(self.repo, work)
        big = self.base / "big.txt"
        big.write_text("x\n" * 1000, encoding="utf-8")
        os.symlink(big, work / "alias.txt")
        self.assertEqual(bakeoff.diff_lines(work, files), 1)
        self.assertEqual(bakeoff.seats_new.escaping_symlinks(work), [str(work / "alias.txt")])

    def test_tests_run_with_a_trimmed_environment_and_a_throwaway_home(self):
        probe = ("import json, os, sys; print(json.dumps({k: v for k, v in os.environ.items()}))")
        with patch.dict(os.environ, {"OPENAI_API_KEY": "secret", "GITHUB_TOKEN": "secret", "HOME": "/real/home"}):
            env = bakeoff.test_env(self.base / "scratch-home")
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertEqual(env["HOME"], str(self.base / "scratch-home"))
        self.assertIn("PATH", env)
        self.assertTrue(bakeoff.tests_pass(f"{sys.executable} -c 'import os, sys; sys.exit(1 if \"OPENAI_API_KEY\" in os.environ else 0)'",
                                           self.base, home=self.base / "h"))

    def test_tests_pass_follows_the_exit_code_and_a_missing_command_is_a_failure(self):
        for command, expected in (("python3 -c 'import sys; sys.exit(0)'", True),
                                  ("python3 -c 'import sys; sys.exit(1)'", False), ("no-such-command-here", False)):
            self.assertEqual(bakeoff.tests_pass(command, self.base, home=self.base / "h"), expected)


class RunTests(unittest.TestCase):
    def test_agent_names_are_checked_before_they_become_folder_names_and_repeats_run_once(self):
        self.assertEqual(bakeoff.agent_list("oc-a, oc-b,oc-a"), ["oc-a", "oc-b"])
        for bad in ("../x", "a/b", "A b", ".hidden", "x" * 41, "-lead"):
            with self.subTest(name=bad), self.assertRaises(ValueError):
                bakeoff.agent_list(f"ok,{bad}")

    def test_one_agents_crash_leaves_a_partial_table_and_the_task_must_start_failing(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            (repo / "t.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "base")
            brief = Path(tmp) / "brief.md"
            brief.write_text("make t.py pass\n", encoding="utf-8")
            calls = []

            def fake_one(agent, *args):
                calls.append(agent)
                if agent == "boom":
                    raise RuntimeError("it fell over")
                return row(agent, True, 3, 4)

            out = Path(tmp) / "out"
            with patch.object(bakeoff, "one", side_effect=fake_one), \
                 patch.object(bakeoff.Path, "home", return_value=Path(tmp) / "home"):
                table = bakeoff.run(repo, str(brief), f"{sys.executable} t.py", ["boom", "fine"], 60, out)
            self.assertEqual(calls, ["boom", "fine"])
            self.assertEqual(table["winner"], "fine")
            self.assertEqual({r["agent"] for r in table["ranked"]}, {"boom", "fine"})
            boom = next(r for r in table["ranked"] if r["agent"] == "boom")
            self.assertFalse(boom["ok"])
            self.assertIn("fell over", boom["error"])

    def test_tokens_are_summed_from_whatever_names_the_seat_uses_for_them(self):
        shapes = ({"input": 10, "output": 5, "reasoning": 99}, {"input_tokens": 10, "output_tokens": 5, "cached": 7},
                  {"cost_usd": 0.5, "turns": 3, "input_tokens": 10, "output_tokens": 5}, {"inputTokens": 10, "outputTokens": 5})
        for used in shapes:
            with self.subTest(usage=used), tempfile.TemporaryDirectory() as tmp:
                reply = subprocess.CompletedProcess([], 0, stdout=json.dumps({"ok": True, "usage": used}) + "\n", stderr="")
                with patch.object(bakeoff, "staging_copy", return_value={}), patch.object(bakeoff, "diff_lines", return_value=1), \
                     patch.object(bakeoff, "tests_pass", return_value=True), \
                     patch.object(bakeoff.subprocess, "run", return_value=reply):
                    result = bakeoff.one("agent", Path(tmp), "brief.md", "true", Path(tmp), 60)
                self.assertEqual(result["tokens"], 15)

    def test_the_output_folder_follows_council_home_and_agent_names_use_the_rosters_rule(self):
        self.assertIs(bakeoff.NAME, bakeoff.roster.NAME)
        with tempfile.TemporaryDirectory() as tmp:
            seen = []
            with patch.dict(os.environ, {"COUNCIL_HOME": str(Path(tmp) / "mine")}), \
                 patch.object(bakeoff, "run", side_effect=lambda *args: seen.append(args[-1]) or {}), \
                 contextlib.redirect_stdout(io.StringIO()):
                bakeoff.main(["--repo", tmp, "--brief", "b.md", "--test", "true", "--agents", "oc-a"])
            self.assertTrue(seen[0].is_relative_to(Path(tmp) / "mine" / "bakeoff"), seen)

    def test_a_task_whose_test_already_passes_is_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            git(repo, "init", "-q")
            (repo / "t.py").write_text("print('already fine')\n", encoding="utf-8")
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "base")
            with patch.object(bakeoff, "one", side_effect=AssertionError("must not run")):
                table = bakeoff.run(repo, str(Path(tmp) / "brief.md"), f"{sys.executable} t.py", ["x"], 60,
                                    Path(tmp) / "out")
            self.assertIn("already passes", table["error"])
            self.assertEqual(table["ranked"], [])


if __name__ == "__main__":
    unittest.main()
