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
