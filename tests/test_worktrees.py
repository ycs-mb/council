"""Council worktrees on real temporary git repositories."""
import importlib.util
import json
import os
from datetime import datetime, timedelta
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

IDENT = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")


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

    def test_listing_shows_only_council_worktrees_with_merged_state(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        git(self.repo, "worktree", "add", "-q", "-b", "mine", str(Path(self.temp.name) / "mine"))
        listed = worktrees.listing(self.repo)
        self.assertEqual([w["path"] for w in listed], [wt["path"]])
        self.assertTrue(listed[0]["merged"])       # no new commits yet: branch is contained in main

        p = Path(wt["path"])
        (p / "b.txt").write_text("b\n")
        git(p, "add", "-A")
        git(p, *IDENT, "commit", "-qm", "b")
        self.assertFalse(worktrees.listing(self.repo)[0]["merged"])

    def test_prune_is_a_dry_run_without_yes(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        plan = worktrees.prune(self.repo, yes=False)
        self.assertEqual(plan["would_remove"], [wt["path"]])
        self.assertTrue(Path(wt["path"]).is_dir())
        done = worktrees.prune(self.repo, yes=True)
        self.assertEqual(done["removed"], [wt["path"]])
        self.assertFalse(Path(wt["path"]).exists())
        self.assertNotIn(wt["branch"], git(self.repo, "branch"))

    def test_prune_never_touches_unmerged_or_dirty_worktrees(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        (Path(wt["path"]) / "draft.txt").write_text("unsaved\n")     # dirty, nothing committed
        self.assertEqual(worktrees.prune(self.repo, yes=True)["removed"], [])
        self.assertTrue(Path(wt["path"]).is_dir())
        # committed but not merged: also kept, with its branch
        clean = worktrees.create(self.repo, agent="x", label="z")
        p = Path(clean["path"])
        (p / "c.txt").write_text("c\n")
        git(p, "add", "-A")
        git(p, *IDENT, "commit", "-qm", "c")
        self.assertEqual(worktrees.prune(self.repo, yes=True)["removed"], [])
        self.assertTrue(p.is_dir())
        self.assertIn(clean["branch"], git(self.repo, "branch"))

    def make_run(self, name, write_dir, pid, days_ago=0):
        day = (datetime.now() - timedelta(days=days_ago)).strftime("%Y%m%d")
        run = self.home / "runs" / day / name
        run.mkdir(parents=True)
        (run / "meta.json").write_text(json.dumps({"write_dirs": [str(write_dir)]}), encoding="utf-8")
        (run / "host.pid").write_text(str(pid), encoding="utf-8")
        return run

    def test_busy_writers_sees_a_live_round_on_the_same_tree(self):
        run = self.make_run("r1", self.repo, os.getpid())
        self.assertEqual(worktrees.busy_writers(self.repo), [str(run)])
        self.assertEqual(worktrees.busy_writers(self.repo / "sub"), [str(run)])      # inside a writer's folder
        self.assertEqual(worktrees.busy_writers(self.repo, exclude=run), [])          # a follow-up is not its own rival
        self.assertEqual(worktrees.busy_writers(Path(self.temp.name) / "elsewhere"), [])

    def test_busy_writers_ignores_dead_and_old_rounds(self):
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait()
        self.make_run("dead", self.repo, proc.pid)
        self.make_run("old", self.repo, os.getpid(), days_ago=3)
        self.assertEqual(worktrees.busy_writers(self.repo), [])

    def test_prune_keeps_a_worktree_a_round_is_writing_in(self):
        wt = worktrees.create(self.repo, agent="x", label="y")      # clean and merged, but a guest is working in it
        self.make_run("r1", wt["path"], os.getpid())
        self.assertEqual(worktrees.prune(self.repo, yes=True)["removed"], [])
        self.assertTrue(Path(wt["path"]).is_dir())
