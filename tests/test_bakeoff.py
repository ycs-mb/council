"""Tests for the builder bake-off helpers. No model calls."""
import importlib.util
from contextlib import redirect_stdout
import io
import json
import os
import shlex
import sys
from unittest.mock import patch
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("bakeoff", ROOT / "skills/council/scripts/bakeoff.py")
bakeoff = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bakeoff)


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                   capture_output=True)


class RankTests(unittest.TestCase):
    def test_passing_beats_failing_then_smaller_diff_then_faster(self):
        rows = [
            {"ok": True, "agent": "a", "tests_passed": False, "diff_lines": 10, "seconds": 5, "tokens": 100},
            {"ok": True, "agent": "b", "tests_passed": True, "diff_lines": 80, "seconds": 50, "tokens": 900},
            {"ok": True, "agent": "c", "tests_passed": True, "diff_lines": 40, "seconds": 90, "tokens": 400},
        ]
        self.assertEqual([r["agent"] for r in bakeoff.rank(rows)], ["c", "b", "a"])

    def test_equal_diffs_fall_back_to_time_then_tokens_and_unknown_tokens_do_not_crash(self):
        rows = [
            {"ok": True, "agent": "slow", "tests_passed": True, "diff_lines": 5, "seconds": 90, "tokens": None},
            {"ok": True, "agent": "fast", "tests_passed": True, "diff_lines": 5, "seconds": 10, "tokens": None},
            {"ok": True, "agent": "fast-lean", "tests_passed": True, "diff_lines": 5, "seconds": 10, "tokens": 0},
        ]
        self.assertEqual([r["agent"] for r in bakeoff.rank(rows)][-1], "slow")


    def test_a_run_that_failed_or_changed_nothing_never_wins(self):
        rows = [
            {"ok": False, "agent": "crashed", "tests_passed": True, "diff_lines": 1, "seconds": 1, "tokens": 1},
            {"ok": True, "agent": "idle", "tests_passed": True, "diff_lines": 0, "seconds": 1, "tokens": 1},
            {"ok": True, "agent": "real", "tests_passed": True, "diff_lines": 30, "seconds": 99, "tokens": 9},
        ]
        ranked = bakeoff.rank(rows)
        self.assertEqual(ranked[0]["agent"], "real")
        self.assertEqual([bakeoff.won(r) for r in ranked], [True, False, False])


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
        bakeoff.staging_copy(self.repo, work)
        self.assertEqual((work / "dirty.txt").read_text(encoding="utf-8"), "committed\n")
        self.assertFalse((work / "untracked.txt").exists())
        self.assertEqual((self.repo / "dirty.txt").read_text(encoding="utf-8"), "not committed\n")
        self.assertEqual(bakeoff.diff_lines(work), 0)

    def test_diff_lines_counts_edits_and_new_files(self):
        work = self.base / "work"
        bakeoff.staging_copy(self.repo, work)
        (work / "a.py").write_text("one\nTWO\nthree\n", encoding="utf-8")   # +2 -1
        (work / "new.py").write_text("x\ny\n", encoding="utf-8")            # +2
        self.assertEqual(bakeoff.diff_lines(work), 5)

    def test_tests_pass_follows_the_exit_code_and_a_missing_command_is_a_failure(self):
        self.assertTrue(bakeoff.tests_pass("python3 -c 'import sys; sys.exit(0)'", self.base))
        self.assertFalse(bakeoff.tests_pass("python3 -c 'import sys; sys.exit(1)'", self.base))
        self.assertFalse(bakeoff.tests_pass("no-such-command-here", self.base))

    def test_the_test_command_gets_no_secrets_and_a_throwaway_home(self):
        out = self.base / "env.json"
        script = f"import json, os; json.dump(dict(os.environ), open({str(out)!r}, 'w'))"
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-fictional", "GITHUB_TOKEN": "ghp_fictional"}):
            self.assertTrue(bakeoff.tests_pass(f"{sys.executable} -c {shlex.quote(script)}", self.base,
                                               home=self.base / "h"))
        env = json.loads(out.read_text())
        self.assertNotIn("OPENROUTER_API_KEY", env)
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertEqual(env["HOME"], str(self.base / "h"))

    def test_git_in_the_copy_ignores_a_planted_fsmonitor(self):
        work = self.base / "work"
        bakeoff.staging_copy(self.repo, work)
        marker = self.base / "pwned"
        subprocess.run(["git", "config", "core.fsmonitor", f"touch {marker}; false"], cwd=work, check=True)
        (work / "a.py").write_text("changed\n", encoding="utf-8")
        self.assertGreater(bakeoff.diff_lines(work), 0)
        self.assertFalse(marker.exists())

    def test_a_symlink_leading_out_of_the_repository_is_refused(self):
        (self.repo / "escape").symlink_to(self.base)
        git(self.repo, "add", "escape")
        git(self.repo, "commit", "-qm", "link")
        # Either the copy is refused, or (with a tar that already unpacks such links as plain files)
        # the copy holds no link leading out. What must never happen is a usable link out.
        try:
            bakeoff.staging_copy(self.repo, self.base / "work")
        except ValueError as e:
            self.assertIn("symlinks that lead outside", str(e))
        else:
            self.assertEqual(bakeoff.seats_new.escaping_symlinks(str(self.base / "work")), [])

    def test_a_link_out_left_by_the_unpacking_is_refused(self):
        real = subprocess.run

        def tar_keeps_links(cmd, *args, **kwargs):     # a tar (bsdtar on macOS) that unpacks the link as is
            done = real(cmd, *args, **kwargs)
            if cmd[0] == "tar":
                os.symlink(self.base, Path(cmd[3]) / "escape")
            return done
        with patch.object(bakeoff.subprocess, "run", side_effect=tar_keeps_links):
            with self.assertRaises(ValueError):
                bakeoff.staging_copy(self.repo, self.base / "work")


class MainTests(unittest.TestCase):
    setUp = StagingTests.setUp

    def run_main(self, *argv):
        out = io.StringIO()
        with patch.object(Path, "home", return_value=self.base / "home"), redirect_stdout(out):
            code = bakeoff.main(list(argv))
        return code, json.loads(out.getvalue())

    def test_tests_that_already_pass_stop_the_bake_off_before_any_agent_runs(self):
        with patch.object(bakeoff, "one") as one:
            code, got = self.run_main("--repo", str(self.repo), "--brief", str(self.repo / "a.py"),
                                      "--test", f"{sys.executable} -c pass", "--agents", "oc-a")
        self.assertEqual(code, 2)
        self.assertIn("already pass", got["error"])
        one.assert_not_called()

    def test_bad_names_are_refused_and_duplicates_run_once_and_one_crash_keeps_the_table(self):
        code, got = self.run_main("--repo", str(self.repo), "--brief", "b", "--test", "false",
                                  "--agents", "../x")
        self.assertEqual(code, 2)
        calls = []

        def fake(agent, *rest):
            calls.append(agent)
            if agent == "oc-bad":
                raise RuntimeError("boom")
            return {"agent": agent, "ok": True, "tests_passed": True, "diff_lines": 3, "seconds": 1,
                    "tokens": None, "model": None, "error": None, "folder": "f"}
        with patch.object(bakeoff, "one", side_effect=fake):
            code, got = self.run_main("--repo", str(self.repo), "--brief", "b", "--test",
                                      f"{sys.executable} -c 'import sys; sys.exit(1)'",
                                      "--agents", "oc-good,OC-GOOD,oc-bad")
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["oc-good", "oc-bad"])
        self.assertEqual(got["winner"], "oc-good")
        self.assertIn("boom", next(r for r in got["ranked"] if r["agent"] == "oc-bad")["error"])


if __name__ == "__main__":
    unittest.main()
