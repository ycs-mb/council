"""Git worktrees for delegated builds: one per build, outside the project, never committed by a guest."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess


class WorktreeError(Exception):
    pass


def council_home() -> Path:
    return Path(os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME") or Path.home() / ".council")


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
    path = (council_home().resolve() / "worktrees" /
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
    # A fresh worktree is clean and merged too, so one a round is still writing in is skipped.
    targets = [w for w in listing(repo) if w["merged"] and not w["dirty"] and not busy_writers(w["path"])]
    if not yes:
        return {"would_remove": [w["path"] for w in targets], "removed": []}
    removed = []
    for w in targets:
        _git(repo, "worktree", "remove", w["path"])       # git refuses a dirty tree; never --force
        if w["branch"]:
            _git(repo, "branch", "-d", w["branch"])       # git refuses an unmerged branch; never -D
        removed.append(w["path"])
    return {"would_remove": [], "removed": removed}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def busy_writers(folder, exclude=None) -> list[str]:
    """Council runs from today or yesterday that are writing into this folder right now.

    exclude is a run folder to leave out, so a follow-up round is not its own rival."""
    target = Path(folder).resolve()
    skip = Path(exclude).resolve() if exclude else None
    days = [(datetime.now() - timedelta(days=d)).strftime("%Y%m%d") for d in (0, 1)]
    busy = []
    for day in days:
        for meta_path in sorted((council_home() / "runs" / day).glob("*/meta.json")):
            run = meta_path.parent
            if skip and run.resolve() == skip:
                continue
            # ask.py writes host.pid for the life of a round (round.lock only holds "starting").
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                pid = int((run / "host.pid").read_text().strip())
                dirs = [Path(d).resolve() for d in meta.get("write_dirs", [])]
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            if any(d == target or target in d.parents or d in target.parents for d in dirs) and _alive(pid):
                busy.append(str(run))
    return busy
