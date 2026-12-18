"""Council worktrees on real temporary git repositories."""
import importlib.util
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import sys
import shutil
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
        # Nothing from the developer's own git setup reaches these repositories.
        p = patch.dict(os.environ, {"COUNCIL_HOME": str(self.home), "GIT_CONFIG_GLOBAL": os.devnull,
                                    "GIT_CONFIG_NOSYSTEM": "1"})
        p.start()
        self.addCleanup(p.stop)
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("1\n")
        git(self.repo, "add", "-A")
        git(self.repo, *IDENT, "commit", "-qm", "base")

    def test_the_council_home_is_the_one_from_usage(self):
        self.assertEqual(worktrees.council_home.__module__, "usage")
        self.assertEqual(worktrees.council_home(), self.home)

    def test_the_review_commands_in_hand_off_md_are_hardened_and_work(self):
        doc = (ROOT / "skills/council/levels/hand-off.md").read_text(encoding="utf-8")
        commands = [line.strip() for line in doc.splitlines() if line.strip().startswith("git -C <project>")]
        self.assertTrue(any(" status " in c for c in commands) and any(" diff " in c for c in commands), commands)
        self.assertIn("--attr-source=<base> -c core.fsmonitor=false -c core.hooksPath=/dev/null "
                      "-c core.attributesFile=/dev/null add -A", doc)
        wt = worktrees.create(self.repo, agent="x", label="y")
        path = Path(wt["path"])
        (path / "a.txt").write_text("2\n")
        (path / "new.txt").write_text("n\n")
        admin = worktrees.listing(self.repo)[0]["admin"]
        for command in commands:
            with self.subTest(command=command):
                for flag in ("core.fsmonitor=false", "core.hooksPath=/dev/null", "core.attributesFile=/dev/null",
                             "--attr-source=<base>"):
                    self.assertIn(flag, command)
                if " diff " in command:
                    self.assertIn("--no-ext-diff --no-textconv", command)
                real = (command.replace("<project>", str(self.repo)).replace("<admin>", admin)
                        .replace("<worktree>", str(path)).replace("<base>", wt["base"]).split())
                done = subprocess.run(real, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                if " status " in command:
                    self.assertIn("new.txt", done.stdout)
                if " diff " in command:
                    self.assertIn("+2", done.stdout)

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

    # --- hardening: a guest can rewrite anything inside its worktree, including .git ---

    def commit_in(self, path, name="c.txt"):
        (Path(path) / name).write_text("c\n")
        git(path, "add", "-A")
        git(path, *IDENT, "commit", "-qm", name)

    def tamper(self, wt, sentinel):
        """Point <wt>/.git at a repository of the guest's own whose config runs a command."""
        evil = Path(wt["path"]) / "evil"
        shutil.copytree(self.repo / ".git", evil, ignore=shutil.ignore_patterns("worktrees"))
        with open(evil / "config", "a", encoding="utf-8") as f:
            f.write(f"[core]\n\tfsmonitor = touch {sentinel}\n")
        (Path(wt["path"]) / ".git").write_text(f"gitdir: {evil}\n", encoding="utf-8")

    def test_a_rewritten_git_file_is_tampered_and_nothing_it_names_runs(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        sentinel = Path(self.temp.name) / "pwned"
        self.tamper(wt, sentinel)
        listed = worktrees.listing(self.repo)
        self.assertEqual([(w["path"], w["tampered"]) for w in listed], [(wt["path"], True)])
        plan = worktrees.prune(self.repo, yes=False)
        done = worktrees.prune(self.repo, yes=True)
        self.assertFalse(sentinel.exists(), "the guest's fsmonitor command ran")
        self.assertEqual((plan["would_remove"], done["removed"]), ([], []))
        self.assertTrue(Path(wt["path"]).is_dir())
        self.assertEqual([s["path"] for s in done["skipped"]], [wt["path"]])
        self.assertIn("tampered", done["skipped"][0]["reason"])

    def test_a_symlinked_or_replaced_git_file_is_tampered(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        dotgit = Path(wt["path"]) / ".git"
        real = dotgit.read_text(encoding="utf-8")
        dotgit.unlink()
        other = Path(self.temp.name) / "other-git-file"
        other.write_text(real, encoding="utf-8")
        dotgit.symlink_to(other)
        self.assertTrue(worktrees.listing(self.repo)[0]["tampered"])
        dotgit.unlink()
        dotgit.mkdir()                                    # a folder where the file should be
        self.assertTrue(worktrees.listing(self.repo)[0]["tampered"])
        dotgit.rmdir()
        dotgit.write_text(real, encoding="utf-8")          # put it back exactly
        self.assertFalse(worktrees.listing(self.repo)[0]["tampered"])

    def test_untracked_files_count_even_when_the_user_hides_them(self):
        git(self.repo, "config", "status.showUntrackedFiles", "no")
        wt = worktrees.create(self.repo, agent="x", label="y")
        (Path(wt["path"]) / "draft.txt").write_text("unsaved\n")
        self.assertTrue(worktrees.listing(self.repo)[0]["dirty"])
        self.assertEqual(worktrees.prune(self.repo, yes=True)["removed"], [])
        self.assertTrue((Path(wt["path"]) / "draft.txt").is_file())

    def test_a_worktree_holding_only_ignored_files_is_kept(self):
        (self.repo / ".gitignore").write_text("*.log\n")
        git(self.repo, "add", "-A")
        git(self.repo, *IDENT, "commit", "-qm", "ignore")
        wt = worktrees.create(self.repo, agent="x", label="y")
        (Path(wt["path"]) / "build.log").write_text("output\n")
        self.assertTrue(worktrees.listing(self.repo)[0]["dirty"])
        self.assertEqual(worktrees.prune(self.repo, yes=True)["removed"], [])
        self.assertTrue((Path(wt["path"]) / "build.log").is_file())

    def test_prune_only_touches_worktrees_council_made(self):
        hand = self.home / "worktrees" / "hand-made"
        git(self.repo, "worktree", "add", "-q", "-b", "user/mine", str(hand))
        look_alike = self.home / "worktrees" / "look-alike"
        git(self.repo, "worktree", "add", "-q", "-b", "council/x/fake-0000", str(look_alike))
        mine = worktrees.create(self.repo, agent="x", label="y")
        done = worktrees.prune(self.repo, yes=True)
        self.assertEqual(done["removed"], [mine["path"]])
        self.assertTrue(hand.is_dir() and look_alike.is_dir())
        branches = git(self.repo, "branch")
        self.assertIn("user/mine", branches)
        self.assertIn("council/x/fake-0000", branches)      # right name, but council did not make it
        self.assertNotIn(mine["branch"], branches)

    def test_run_from_a_users_own_worktree_still_prunes_the_main_one_and_keeps_itself(self):
        mine = Path(self.temp.name) / "feature"
        git(self.repo, "worktree", "add", "-q", "-b", "feature", str(mine))
        wt = worktrees.create(self.repo, agent="x", label="y")
        self.assertEqual([w["path"] for w in worktrees.listing(mine)], [wt["path"]])
        done = worktrees.prune(mine, yes=True)
        self.assertEqual(done["removed"], [wt["path"]])
        self.assertTrue(mine.is_dir())
        self.assertIn("feature", git(self.repo, "branch"))

    def test_a_council_worktree_cannot_be_the_repository_to_prune_from(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        for call in (worktrees.listing, lambda r: worktrees.prune(r, yes=True)):
            with self.assertRaises(worktrees.WorktreeError):
                call(wt["path"])
        self.assertTrue(Path(wt["path"]).is_dir())

    def test_prune_leaves_the_worktree_it_is_run_from(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        before = os.getcwd()
        os.chdir(wt["path"])
        self.addCleanup(os.chdir, before)
        done = worktrees.prune(self.repo, yes=True)
        self.assertEqual(done["removed"], [])
        self.assertIn("current", done["skipped"][0]["reason"])

    def test_locked_worktrees_are_reported_not_removed(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        git(self.repo, "worktree", "lock", "--reason", "in use", wt["path"])
        self.assertTrue(worktrees.listing(self.repo)[0]["locked"])
        done = worktrees.prune(self.repo, yes=True)
        self.assertEqual((done["removed"], done["failed"]), ([], []))
        self.assertIn("locked", done["skipped"][0]["reason"])
        self.assertTrue(Path(wt["path"]).is_dir())

    def test_one_failed_removal_does_not_lose_the_rest_of_the_report(self):
        first = worktrees.create(self.repo, agent="x", label="a")
        second = worktrees.create(self.repo, agent="x", label="b")
        real = worktrees._git

        def flaky(repo, *args):
            if "remove" in args and args[-1] == first["path"]:
                raise worktrees.WorktreeError("simulated failure")
            return real(repo, *args)

        with patch.object(worktrees, "_git", side_effect=flaky):
            done = worktrees.prune(self.repo, yes=True)
        self.assertEqual(done["removed"], [second["path"]])
        self.assertEqual([f["path"] for f in done["failed"]], [first["path"]])
        self.assertIn("simulated failure", done["failed"][0]["error"])
        self.assertTrue(Path(first["path"]).is_dir())

    def test_with_uncommitted_replays_staged_added_renamed_deleted_and_linked_files(self):
        for name in ("gone.txt", "gone2.txt", "old.txt", "stay.txt"):
            (self.repo / name).write_text(f"{name}\n")
        git(self.repo, "add", "-A")
        git(self.repo, *IDENT, "commit", "-qm", "more")
        (self.repo / "a.txt").write_text("staged edit\n")
        git(self.repo, "add", "a.txt")                                   # staged, not in the working diff
        (self.repo / "added.txt").write_text("new and staged\n")
        git(self.repo, "add", "added.txt")                               # in the index only until committed
        git(self.repo, "mv", "old.txt", "renamed.txt")
        git(self.repo, "rm", "-q", "gone.txt")                           # staged deletion
        (self.repo / "gone2.txt").unlink()                               # unstaged deletion
        (self.repo / "link").symlink_to("a.txt")                         # untracked symlink
        (self.repo / "outside").symlink_to("/etc/hosts")                 # points out of the project
        (self.repo / "sub").mkdir()
        (self.repo / "sub" / "deep.txt").write_text("deep\n")
        wt = worktrees.create(self.repo, agent="x", label="y", with_uncommitted=True)
        path = Path(wt["path"])
        self.assertEqual((path / "a.txt").read_text(), "staged edit\n")
        self.assertEqual((path / "added.txt").read_text(), "new and staged\n")
        self.assertEqual((path / "renamed.txt").read_text(), "old.txt\n")
        self.assertEqual((path / "sub" / "deep.txt").read_text(), "deep\n")
        self.assertFalse((path / "old.txt").exists())
        self.assertFalse((path / "gone.txt").exists())
        self.assertFalse((path / "gone2.txt").exists())
        self.assertTrue((path / "stay.txt").is_file())
        self.assertTrue((path / "link").is_symlink())
        self.assertEqual(os.readlink(path / "link"), "a.txt")
        self.assertFalse((path / "outside").exists() or (path / "outside").is_symlink())
        self.assertEqual(sorted(wt["deleted"]), ["gone.txt", "gone2.txt", "old.txt"])
        self.assertEqual([s["path"] for s in wt["skipped"]], ["outside"])
        self.assertIn("absolute", wt["skipped"][0]["reason"])
        self.assertEqual(sorted(wt["copied"]), ["a.txt", "added.txt", "link", "renamed.txt", "sub/deep.txt"])

    def test_plan_touches_nothing_and_create_uses_the_plan(self):
        planned = worktrees.plan(self.repo, agent="x", label="y")
        self.assertFalse(Path(planned["path"]).exists())
        self.assertEqual(len(git(self.repo, "worktree", "list").splitlines()), 1)
        wt = worktrees.create(self.repo, agent="x", label="y", planned=planned)
        self.assertEqual((wt["path"], wt["branch"]), (planned["path"], planned["branch"]))
        self.assertIsNone(worktrees.tampered(wt))

    def test_busy_writers_reads_a_claim_that_has_no_run_record_yet(self):
        run = self.home / "runs" / datetime.now().strftime("%Y%m%d") / "r9"
        run.mkdir(parents=True)
        (run / "host.pid").write_text(str(os.getpid()), encoding="utf-8")
        (run / "writing.json").write_text(json.dumps({"write": str(self.repo)}), encoding="utf-8")
        self.assertEqual(worktrees.busy_writers(self.repo), [str(run)])

    def test_with_uncommitted_never_links_back_into_the_project_or_its_git_folder(self):
        (self.repo / "sub").mkdir()
        (self.repo / "abslink").symlink_to(self.repo / "a.txt")            # absolute, into the project
        (self.repo / "gitlink").symlink_to(self.repo / ".git")             # absolute, at its git folder
        (self.repo / "up").symlink_to("../elsewhere")                      # relative, leaves the folder
        (self.repo / "sub" / "dotgit").symlink_to("../.git")               # relative, stays in but is .git
        (self.repo / "sub" / "fine").symlink_to("../a.txt")                # relative and inside: kept
        wt = worktrees.create(self.repo, agent="x", label="y", with_uncommitted=True)
        path = Path(wt["path"])
        for name in ("abslink", "gitlink", "up", "sub/dotgit"):
            self.assertFalse((path / name).is_symlink() or (path / name).exists(), name)
        self.assertEqual(os.readlink(path / "sub" / "fine"), "../a.txt")
        reasons = {s["path"]: s["reason"] for s in wt["skipped"]}
        self.assertEqual(sorted(reasons), ["abslink", "gitlink", "sub/dotgit", "up"])
        self.assertIn("absolute", reasons["abslink"])
        self.assertIn("absolute", reasons["gitlink"])
        self.assertIn("escapes", reasons["up"])
        self.assertIn(".git", reasons["sub/dotgit"])

    def test_prune_asks_git_to_look_at_untracked_files_whatever_the_user_configured(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        real, seen = worktrees._git, []

        def spy(repo, *args):
            if "remove" in args:
                seen.append(args)
            return real(repo, *args)

        with patch.object(worktrees, "_git", side_effect=spy):
            self.assertEqual(worktrees.prune(self.repo, yes=True)["removed"], [wt["path"]])
        self.assertEqual(seen[0][:4], ("-c", "status.showUntrackedFiles=all", "worktree", "remove"))

    def test_a_guests_gitattributes_cannot_pick_a_users_filter_during_the_dirty_check(self):
        if worktrees._git_version() < (2, 40):
            self.skipTest("--attr-source needs git 2.40")
        sentinel = Path(self.temp.name) / "filter-ran"
        git(self.repo, "config", "filter.evil.clean", f"touch {sentinel}; cat")
        wt = worktrees.create(self.repo, agent="x", label="y")
        path = Path(wt["path"])
        (path / ".gitattributes").write_text("a.txt filter=evil\n")    # the guest picks the user's filter
        (path / "a.txt").write_text("2\n")                          # same size: git has to hash it
        self.assertTrue(worktrees.listing(self.repo)[0]["dirty"])
        self.assertFalse(sentinel.exists(), "a filter chosen by the guest's .gitattributes ran")
