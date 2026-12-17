"""Council worktrees on real temporary git repositories."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("worktrees", ROOT / "skills/council/scripts/worktrees.py")
worktrees = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(worktrees)

IDENT = ("-c", "user.name=t", "-c", "user.email=t@t")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class WorktreeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.repo, self.home = base / "proj", base / "home"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("1\n")
        git(self.repo, "add", "-A")
        git(self.repo, *IDENT, "commit", "-qm", "base")
        p = patch.dict(os.environ, {"COUNCIL_HOME": str(self.home)})
        p.start()
        self.addCleanup(p.stop)

    def test_create_outside_project_on_council_branch(self):
        wt = worktrees.create(self.repo, agent="codex-fast", label="csv writer")
        path = Path(wt["path"])
        self.assertTrue(path.is_relative_to(self.home / "worktrees"))
        self.assertTrue((path / "a.txt").is_file())
        self.assertTrue(wt["branch"].startswith("council/codex-fast/csv-writer-"))
        self.assertEqual(wt["base"], git(self.repo, "rev-parse", "HEAD").strip())
        self.assertIn(str(path), git(self.repo, "worktree", "list"))

    def test_uncommitted_work_is_copied_only_when_asked(self):
        (self.repo / "a.txt").write_text("2\n")
        (self.repo / "new.txt").write_text("n\n")
        plain = Path(worktrees.create(self.repo, agent="x", label="p")["path"])
        self.assertEqual((plain / "a.txt").read_text(), "1\n")
        self.assertFalse((plain / "new.txt").exists())
        copied = worktrees.create(self.repo, agent="x", label="c", with_uncommitted=True)
        self.assertEqual((Path(copied["path"]) / "a.txt").read_text(), "2\n")
        self.assertTrue((Path(copied["path"]) / "new.txt").is_file())
        self.assertEqual(sorted(copied["copied"]), ["a.txt", "new.txt"])

    def test_not_a_repo_root_is_refused(self):
        (self.repo / "sub").mkdir()
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.create(self.repo / "sub", agent="x", label="y")

    def test_a_folder_that_is_not_a_repository_is_refused(self):
        plain = Path(self.temp.name) / "plain"
        plain.mkdir()
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.create(plain, agent="x", label="y")
