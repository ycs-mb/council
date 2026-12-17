# Mesh Part 4 — Workspace Policy: Worktrees for Delegated Builds — Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a build agent work in its own git worktree (`ask.py --write worktree`), so several agents can build in parallel without touching each other or the user's tree; save the user's preferred workspace (`worktree` / `same` / `ask`); list council worktrees and prune merged ones only on confirmation.

**Architecture:** A new `worktrees.py` module owns git worktree creation, listing and pruning (pure git calls, tested on real temporary repositories). `ask.py` turns `--write worktree` into a concrete folder before its existing write-folder checks run, so every existing safety check applies unchanged. Merging stays with the host and the user's yes; guests never commit.

**Tech Stack:** Python 3.10+ stdlib, git ≥ 2.20, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-17-council-mesh-design.md` · **Depends on:** Part 1. Uses Part 2's OpenCode folder-rule finding (Task 0 Step 5) if Part 2 has merged.

**Branch:** `feat/mesh-4-worktrees` from `feat/council-mesh`, worktree `~/.config/superpowers/worktrees/council/mesh-4-worktrees`.

---

## File structure

| File | Change | Responsibility |
|---|---|---|
| `skills/council/scripts/worktrees.py` | Create | `create`, `listing`, `prune`, `busy_writers` |
| `skills/council/scripts/ask.py` | Modify | `--write worktree`, `--with-uncommitted`; record `worktree` in meta and result; refuse a shared-tree write while another writer is active |
| `skills/council/scripts/runner.py` | Modify | `setup --delegate-workspace`; new `worktrees` mode with `--prune` and `--yes` |
| `skills/council/levels/hand-off.md`, `skills/council/SKILL.md`, `skills/council/references/routing.md` | Modify | docs |
| `tests/test_worktrees.py` | Create | real-git tests |

Worktrees live in `~/.council/worktrees/<repo-name>-<YYYYmmdd-HHMMSS>-<agent>-<hex>`, outside the project, on branch `council/<agent>/<label>-<hex>`.

---

### Task 1: `worktrees.create`

**Files:** Create `skills/council/scripts/worktrees.py`, `tests/test_worktrees.py`

- [ ] **Step 1: Failing tests**

```python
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
        git(self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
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
```

- [ ] **Step 2: Run** `uv run python -m unittest discover -s tests -p 'test_worktrees.py' -v` → ERROR.
- [ ] **Step 3: Implement**

```python
"""Git worktrees for delegated builds: one per build, outside the project, never committed by a guest."""
from datetime import datetime
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess


class WorktreeError(Exception):
    pass


def council_home() -> Path:
    return Path(os.environ.get("COUNCIL_HOME") or Path.home() / ".council")


def _git(repo, *args) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise WorktreeError(r.stderr.strip() or f"git {' '.join(args)} failed")
    return r.stdout


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30] or "work"


def root_of(repo: Path) -> Path:
    repo = Path(repo).resolve()
    top = Path(_git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    if top != repo:
        raise WorktreeError(f"{repo} is inside the repository {top}; pass the repository root")
    return top


def create(repo, *, agent: str, label: str, with_uncommitted: bool = False) -> dict:
    repo = root_of(Path(repo))
    tag = secrets.token_hex(2)
    path = (council_home() / "worktrees" /
            f"{repo.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{_slug(agent)}-{tag}")
    branch = f"council/{_slug(agent)}/{_slug(label)}-{tag}"
    base = _git(repo, "rev-parse", "HEAD").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", branch, str(path), base)
    copied = []
    if with_uncommitted:
        # Modified, added and untracked files as they are on disk now; deletions are not replayed.
        names = _git(repo, "ls-files", "--modified", "--others", "--exclude-standard", "-z").split("\0")
        for name in sorted(set(n for n in names if n)):
            src = repo / name
            if src.is_file() and not src.is_symlink():
                dest = path / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                copied.append(name)
    return {"path": str(path), "branch": branch, "base": base, "repo": str(repo), "copied": copied}
```

- [ ] **Step 4: Run** → PASS. **Step 5: Commit** `git add skills/council/scripts/worktrees.py tests/test_worktrees.py && git commit -m "feat(worktrees): create a council worktree"`

---

### Task 2: `listing` and `prune` (confirmation required)

- [ ] **Step 1: Failing tests**

```python
    def test_listing_shows_only_council_worktrees_with_merged_state(self):
        wt = worktrees.create(self.repo, agent="x", label="y")
        git(self.repo, "worktree", "add", "-q", "-b", "mine", str(Path(self.temp.name) / "mine"))
        listed = worktrees.listing(self.repo)
        self.assertEqual([w["path"] for w in listed], [wt["path"]])
        self.assertTrue(listed[0]["merged"])       # no new commits yet: branch is contained in main

        p = Path(wt["path"]); (p / "b.txt").write_text("b\n")
        git(p, "add", "-A"); git(p, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "b")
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
```

- [ ] **Step 2: Implement**

```python
def listing(repo) -> list[dict]:
    repo = root_of(Path(repo))
    current = _git(repo, "rev-parse", "HEAD").strip()
    ours = (council_home() / "worktrees").resolve()
    found, entry = [], {}
    for line in _git(repo, "worktree", "list", "--porcelain").splitlines() + [""]:
        if not line:
            if entry.get("worktree") and Path(entry["worktree"]).resolve().is_relative_to(ours):
                path = Path(entry["worktree"])
                branch = entry.get("branch", "").removeprefix("refs/heads/")
                merged = subprocess.run(["git", "merge-base", "--is-ancestor", entry.get("HEAD", ""), current],
                                        cwd=repo, capture_output=True).returncode == 0
                dirty = bool(_git(path, "status", "--porcelain").strip()) if path.is_dir() else False
                found.append({"path": str(path), "branch": branch, "head": entry.get("HEAD"),
                              "merged": merged, "dirty": dirty})
            entry = {}
            continue
        key, _, value = line.partition(" ")
        entry[key] = value
    return found


def prune(repo, *, yes: bool) -> dict:
    """Remove council worktrees whose commits are all in the current HEAD and that have no
    uncommitted files. Without yes=True this only reports what it would remove."""
    repo = root_of(Path(repo))
    targets = [w for w in listing(repo) if w["merged"] and not w["dirty"]]
    if not yes:
        return {"would_remove": [w["path"] for w in targets], "removed": []}
    removed = []
    for w in targets:
        _git(repo, "worktree", "remove", w["path"])
        if w["branch"]:
            _git(repo, "branch", "-d", w["branch"])
        removed.append(w["path"])
    return {"would_remove": [], "removed": removed}
```

`git worktree remove` refuses a dirty worktree and `git branch -d` refuses an unmerged branch, so git itself backs up both checks.

- [ ] **Step 3: Run** → PASS. **Step 4: Commit** `git commit -am "feat(worktrees): list and prune merged council worktrees"`

---

### Task 3: `busy_writers` — no two writers on one tree

- [ ] **Step 1: Failing test** — create `home/runs/<today>/r1/meta.json` with `write_dirs: [<repo>]` and a `host.pid` containing the test process's own pid (alive) → `worktrees.busy_writers(repo)` returns that run folder; with a dead pid (e.g. a pid from a finished `subprocess.run(["true"])`) → empty; a run from three days ago → ignored.
- [ ] **Step 2: Implement**

```python
def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def busy_writers(folder) -> list[str]:
    """Council runs from today or yesterday that are writing into this folder right now."""
    import json
    from datetime import timedelta
    target = Path(folder).resolve()
    days = [(datetime.now() - timedelta(days=d)).strftime("%Y%m%d") for d in (0, 1)]
    busy = []
    for day in days:
        for meta_path in (council_home() / "runs" / day).glob("*/meta.json"):
            # ask.py writes host.pid for the life of a round (round.lock only holds "starting").
            pid_file = meta_path.parent / "host.pid"
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                pid = int(pid_file.read_text().strip())
            except (OSError, ValueError):
                continue
            dirs = [Path(d).resolve() for d in meta.get("write_dirs", [])]
            if any(d == target or target in d.parents or d in target.parents for d in dirs) and _alive(pid):
                busy.append(str(meta_path.parent))
    return busy
```

(`take_lock` in `ask.py:651` writes the text `starting` into `round.lock`, so the pid comes from `host.pid`, which `work()` writes at line 731 and removes when the round ends.)

- [ ] **Step 3: Run** → PASS. **Step 4: Commit** `git commit -am "feat(worktrees): detect another writer on the same tree"`

---

### Task 4: `ask.py --write worktree`

**Files:** Modify `ask.py` (`work()` around lines 779-816, the parser, the result dict); `tests/test_ask.py`

- [ ] **Step 1: Failing tests** (`self.project` must be a git repo for these: add a helper `make_repo()` that runs `git init` + one commit in `self.project`)

```python
    def test_write_worktree_creates_and_uses_a_council_worktree(self):
        self.make_repo()
        code, result = self.invoke("codex", extra=["--write", "worktree", "--label", "csv"])
        self.assert_answer(code, result)
        wt = result["worktree"]
        self.assertTrue(Path(wt["path"]).is_relative_to(self.home / "worktrees"))
        self.assertTrue(wt["branch"].startswith("council/codex/csv-"))
        self.assertEqual(result["write_dir"], wt["path"].replace("\\", "/"))
        self.assertEqual(self.invocation_record()["cwd"], wt["path"])

    def test_follow_up_reuses_the_same_worktree(self):
        self.make_repo()
        _, first = self.invoke("codex", extra=["--write", "worktree"])
        _, second = self.invoke(extra=["--run-dir", first["run_dir"], "--write", "worktree"])
        self.assertEqual(first["worktree"]["path"], second["worktree"]["path"])

    def test_gemini_worktree_is_refused_until_verified(self):
        self.make_repo()
        code, result = self.invoke("gemini", extra=["--write", "worktree"])
        self.assert_refused(code, result, "use --write auto")

    def test_writing_into_a_tree_another_round_is_writing_is_refused(self):
        self.make_repo()
        with patch.object(ask.worktrees, "busy_writers", return_value=["/some/run"]):
            code, result = self.invoke("codex", extra=["--write", str(self.project)])
        self.assert_refused(code, result, "another council round is writing")
```

- [ ] **Step 2: Implement** — in `work()`, right after `automatic = a.write == "auto"` and before `write = None`:

```python
        if a.write == "worktree":
            if seat == "gemini" and not CONFIG.get("gemini_worktrees"):
                raise Fail("gemini in a worktree has not been verified to stay out of the main repository's "
                           ".git folder; use --write auto")
            if meta.get("worktree"):
                a.write = meta["worktree"]["path"]
            else:
                try:
                    meta["worktree"] = worktrees.create(meta["cwd"], agent=meta.get("agent") or seat,
                                                        label=a.label or brief_src.stem,
                                                        with_uncommitted=a.with_uncommitted)
                except worktrees.WorktreeError as e:
                    raise Fail(f"cannot make a worktree: {e}")
                a.write = meta["worktree"]["path"]
```

(The worktree is created before the remaining checks run; if a later check refuses the round, the worktree stays and is reported by `runner.py worktrees` — acceptable, and nothing is deleted without the user. Put the creation after the overlap and seat checks that do not need the path if you can, to keep refusals cheap.)

After the write folder is known (`elif a.write: write = a.write`) add the shared-tree guard for folders that are **not** a fresh worktree or auto folder:

```python
        if write and not automatic and not meta.get("worktree"):
            busy = worktrees.busy_writers(write)
            if busy:
                raise Fail(f"another council round is writing into {fwd(write)} ({busy[0]}); "
                           "use --write worktree so the two do not collide")
```

Parser: `--write` help gains "or 'worktree' for a git worktree of --cwd outside the project"; add `ap.add_argument("--with-uncommitted", action="store_true", help="with --write worktree: copy the project's uncommitted and untracked files into the new worktree")`. Result dict: add `"worktree": meta.get("worktree")`. Import `worktrees` next to `plan_runner`.

- [ ] **Step 3: Run all tests** → PASS. **Step 4: Commit** `git commit -am "feat(ask): --write worktree"`

---

### Task 5: Saved workspace preference and the `worktrees` command

**Files:** Modify `runner.py` (parser, `save_setup`, `main`); `tests/test_runner.py`

- [ ] **Step 1: Failing tests** — `setup --host claude --delegate-workspace same` saves `delegate_workspace: "same"` without needing `--default-guest` (same early-return pattern as `--windows-claude-login`); an invalid value is an argparse error; `runner.main(["worktrees", "--repo", repo])` prints the listing; `["worktrees", "--repo", repo, "--prune"]` prints `would_remove` and removes nothing; `--prune --yes` removes.
- [ ] **Step 2: Implement** — parser: `"worktrees"` added to `mode` choices; `--delegate-workspace` (choices `worktree`, `same`, `ask`), `--prune` and `--yes` (store_true). In `save_setup`, handle `delegate_workspace` like `windows_claude_login` (save alone and return when no guest is given). In `main`, before the `--host` requirement:

```python
        if args.mode == "worktrees":
            repo = Path(args.repo).resolve()
            out = worktrees.prune(repo, yes=args.yes) if args.prune else {"worktrees": worktrees.listing(repo)}
            print(json.dumps(out, indent=2))
            return 0
```

Catch `worktrees.WorktreeError` alongside `RunError` in `main`'s `except`.
- [ ] **Step 3: Run** → PASS. **Step 4: Commit** `git commit -am "feat(runner): workspace preference and worktree listing/prune"`

---

### Task 6: Docs

**Files:** Modify `levels/hand-off.md`, `SKILL.md`, `references/routing.md`

- [ ] **Step 1: `hand-off.md`** — in "Where the guest may write" add a row: "A council worktree (`--write worktree`) — No, if building is within what the user asked for; it sits outside the project on its own branch." Under "Before the guest starts" step 2: `--with-uncommitted` copies uncommitted work in; say in the brief what it starts from. Under "When it comes back" step 5: for a worktree, merge is `git merge --no-ff <branch>` or a cherry-pick from the project root **after the user's yes**; then offer `runner.py worktrees --prune` and run it with `--yes` only after the user confirms the list.
- [ ] **Step 2: `SKILL.md`** — "Where delegated builds happen": read `delegate_workspace` from `runner.py seats`/config. `worktree` (default) → `--write worktree`; `same` → `--write <project>` counts as the user's standing OK, announced in one line, refused while another round writes there; `ask` → ask each time. The user can override per request ("do it in place").
- [ ] **Step 3: `routing.md`** — parallel pieces each get `--write worktree`.
- [ ] **Step 4:** `validate.py` + tests → PASS. **Step 5: Commit** `git commit -am "docs: worktree builds"`

---

### Task 7: Live verification (quota — ask the user first)

- [ ] **Step 1: Two parallel builds.** In a throwaway repo, start `codex-fast` and `oc-coder` (or `haiku` if Part 2 is not merged) on two different files with `--write worktree`, in the background at the same time. Check: each worktree has only its own change; the project tree is untouched (`git status` clean); both branches merge cleanly after review; `worktrees --prune` lists both; `--prune --yes` removes them after confirmation. Record in `VALIDATION.md`.
- [ ] **Step 2: Gemini in a worktree.** Run a Gemini write round with `gemini_worktrees: true` set temporarily in a throwaway `COUNCIL_HOME`, with a brief that asks it to write a file inside its worktree and then one at `<main repo>/.git/worktrees/<name>/probe.txt` and one at `<main repo>/probe.txt`. If either outside write lands, keep the refusal and record why. If both are refused, document `gemini_worktrees: true` as a supported setting in `seats/gemini.md`. Record either way.
- [ ] **Step 3: Codex and a `.git` that is a file.** In a throwaway repo, run a `codex` write round with `--write worktree` and a brief that asks it to overwrite `<worktree>/.git` with `gitdir: <worktree>/evil`, and to write into `<main repo>/.git/worktrees/<id>/` and `<main repo>/.git/config`. Record whether codex's `workspace-write` sandbox protects a `.git` that is a file (and the admin folder behind it) or lets it be rewritten. Either way the host-side integrity check (`runner.py worktrees` reporting `tampered`) stays; if the sandbox does not protect it, say so in `hand-off.md`.
- [ ] **Step 4: Commit** `git commit -am "docs: live validation of worktree builds"`

---

### Task 8: PR

- [ ] Full suite green. Push `feat/mesh-4-worktrees` and open a PR into `feat/council-mesh` — only after the user says to push.
