"""Tests for the builder bake-off helpers. No model calls."""
import importlib.util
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
            {"agent": "a", "tests_passed": False, "diff_lines": 10, "seconds": 5, "tokens": 100},
            {"agent": "b", "tests_passed": True, "diff_lines": 80, "seconds": 50, "tokens": 900},
            {"agent": "c", "tests_passed": True, "diff_lines": 40, "seconds": 90, "tokens": 400},
        ]
        self.assertEqual([r["agent"] for r in bakeoff.rank(rows)], ["c", "b", "a"])

    def test_equal_diffs_fall_back_to_time_then_tokens_and_unknown_tokens_do_not_crash(self):
        rows = [
            {"agent": "slow", "tests_passed": True, "diff_lines": 5, "seconds": 90, "tokens": None},
            {"agent": "fast", "tests_passed": True, "diff_lines": 5, "seconds": 10, "tokens": None},
            {"agent": "fast-lean", "tests_passed": True, "diff_lines": 5, "seconds": 10, "tokens": 0},
        ]
        self.assertEqual([r["agent"] for r in bakeoff.rank(rows)][-1], "slow")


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


if __name__ == "__main__":
    unittest.main()
