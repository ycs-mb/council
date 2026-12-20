"""Git worktrees for delegated builds: one per build, outside the project, never committed by a guest."""
from datetime import datetime, timedelta
import functools
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from usage import council_home  # noqa: E402  (the one place that knows where Council keeps its files)


class WorktreeError(Exception):
    pass


def _git(repo, *args) -> str:
    r = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise WorktreeError(r.stderr.strip() or f"git {' '.join(args)} failed")
    return r.stdout


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:30] or "work"


def refuse_council_worktree(repo) -> Path:
    """The resolved path, or a WorktreeError when it is inside a council worktree: a guest can rewrite
    that folder's .git, and running git there would run whatever the guest pointed it at."""
    repo = Path(repo).resolve()
    if repo.is_relative_to(_council_worktrees()):
        raise WorktreeError(f"{repo} is a council worktree; run this from the project, not from inside one")
    return repo


def root_of(repo: Path) -> Path:
    repo = refuse_council_worktree(repo)
    top = Path(_git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    if top != repo:
        raise WorktreeError(f"{repo} is inside the repository {top}; pass the repository root")
    return top


def plan(repo, *, agent: str, label: str) -> dict:
    """Where and on what branch a worktree would be made. Touches nothing, so a caller can run its
    refusals on the real path first."""
    repo = root_of(Path(repo))
    tag = secrets.token_hex(2)
    path = (council_home().resolve() / "worktrees" /
            f"{repo.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{_slug(agent)}-{tag}")
    return {"path": str(path), "branch": f"council/{_slug(agent)}/{_slug(label)}-{tag}",
            "base": _git(repo, "rev-parse", "HEAD").strip(), "repo": str(repo)}


def tampered(wt: dict) -> str | None:
    """Why git must not be run inside this council worktree (a dict from create), or None."""
    path = Path(wt["path"])
    return _problem(path, _admin_for(_common_dir(Path(wt["repo"])), path))


def discard(wt: dict) -> str | None:
    """Remove a worktree this process made a moment ago, before any guest used it. Plain
    `git worktree remove` and `git branch -d`, so git refuses (and this says why) if it holds
    anything, such as files copied in by --with-uncommitted. None means it is gone."""
    try:
        _git(Path(wt["repo"]), "-c", "status.showUntrackedFiles=all", "worktree", "remove", wt["path"])
        _git(Path(wt["repo"]), "branch", "-d", wt["branch"])
    except WorktreeError as e:
        return str(e)
    return None


def create(repo, *, agent: str, label: str, with_uncommitted: bool = False, planned: dict | None = None,
           family: str | None = None) -> dict:
    planned = planned or plan(repo, agent=agent, label=label)
    repo, path, branch, base = Path(planned["repo"]), Path(planned["path"]), planned["branch"], planned["base"]
    path.parent.mkdir(parents=True, exist_ok=True)
    _git(repo, "worktree", "add", "-q", "-b", branch, str(path), base)
    admin = _admin_for(_common_dir(repo), path)
    if admin is None:
        raise WorktreeError(f"git made {path} but its administrative folder cannot be found")
    # Who builds here is recorded where a guest cannot reach, so the check that whoever writes never
    # grades does not depend on anything the guest or a later caller says.
    (admin / MARKER).write_text(json.dumps({"path": str(path), "branch": branch, "base": base,
                                            "agent": agent, "family": family}), encoding="utf-8")
    copied, deleted, skipped = [], [], []
    if with_uncommitted:
        # What differs from HEAD (staged or not, renames as a delete plus an add) and what is untracked,
        # replayed as it is on disk now. Ignored files are left behind.
        names = set(_git(repo, "diff", "--name-only", "--no-renames", "-z", "HEAD").split("\0"))
        names |= set(_git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"))
        for name in sorted(n for n in names if n):
            src, dest = repo / name, path / name
            if src.is_symlink():
                target = os.readlink(src)
                # Only links that stay inside the worktree and away from .git: an absolute link would
                # lead the guest straight back into the project and its git folder.
                if os.path.isabs(target):
                    skipped.append({"path": name, "reason": "absolute symlink"})
                    continue
                inside = Path(os.path.normpath(dest.parent / target))
                if not inside.is_relative_to(path):
                    skipped.append({"path": name, "reason": "symlink escapes the worktree"})
                    continue
                if inside.relative_to(path).parts[:1] == (".git",):
                    skipped.append({"path": name, "reason": "symlink points at .git"})
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.unlink(missing_ok=True)
                os.symlink(target, dest)
            elif src.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                if dest.is_symlink():
                    dest.unlink()
                shutil.copy2(src, dest)
            elif not os.path.lexists(src):
                if dest.is_symlink() or dest.is_file():
                    dest.unlink()
                    deleted.append(name)
                continue
            else:
                skipped.append({"path": name, "reason": "not a regular file or symlink"})
                continue
            copied.append(name)
    return {"path": str(path), "branch": branch, "base": base, "repo": str(repo),
            "agent": agent, "family": family, "copied": copied, "deleted": deleted, "skipped": skipped}


MARKER = "council-worktree"     # written inside the admin folder, which a guest cannot reach


def _common_dir(repo: Path) -> Path:
    common = Path(_git(repo, "rev-parse", "--git-common-dir").strip())
    return (common if common.is_absolute() else Path(repo) / common).resolve()


def _council_worktrees() -> Path:
    return (council_home() / "worktrees").resolve()


def project_root(repo) -> Path:
    """The main worktree of the repository `repo` belongs to. A council worktree is refused: a guest
    can rewrite its .git, and running git inside it would run whatever that points to."""
    repo = refuse_council_worktree(repo)
    first = _git(repo, "worktree", "list", "--porcelain").splitlines()[0]
    return Path(first.removeprefix("worktree ")).resolve()


def builders_at(repo, base: str) -> list[dict]:
    """The council worktrees of this project that were made at commit `base`, newest first, as
    {agent, family, branch, path} from the markers kept in git's own folder. Runs git only in the project."""
    common = _common_dir(Path(repo))
    found = []
    for marker in (common / "worktrees").glob(f"*/{MARKER}"):
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            stamp = marker.stat().st_mtime_ns
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("base") == base and isinstance(data.get("agent"), str):
            found.append((stamp, {k: data.get(k) for k in ("agent", "family", "branch", "path")}))
    return [entry for _, entry in sorted(found, key=lambda x: x[0], reverse=True)]


def _admin_for(common: Path, path: Path) -> Path | None:
    """The folder under <repo>/.git/worktrees that belongs to this worktree, found from its own
    gitdir file (which points back at <worktree>/.git)."""
    want = Path(os.path.realpath(path))
    for gitdir_file in sorted((common / "worktrees").glob("*/gitdir")):
        try:
            target = Path(gitdir_file.read_text(encoding="utf-8").strip())
        except OSError:
            continue
        if target.name == ".git" and Path(os.path.realpath(target.parent)) == want:
            return gitdir_file.parent
    return None


def _problem(path: Path, admin: Path | None) -> str | None:
    """None when <path>/.git is exactly the file git wrote: `gitdir: <admin>`. Anything else is a
    guest rewriting where git looks, so no git command may run inside this worktree."""
    if admin is None:
        return "tampered: git has no administrative folder for it"
    dotgit = path / ".git"
    if dotgit.is_symlink() or not dotgit.is_file():
        return "tampered: .git is not a plain file"
    try:
        lines = dotgit.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return "tampered: .git is unreadable"
    if len(lines) != 1 or not lines[0].startswith("gitdir: ") or Path(lines[0][8:]).resolve() != admin.resolve():
        return f"tampered: .git does not say 'gitdir: {admin}'"
    return None


@functools.lru_cache(maxsize=1)
def _git_version() -> tuple:
    m = re.search(r"(\d+)\.(\d+)", subprocess.run(["git", "--version"], capture_output=True, text=True).stdout)
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def _dirty(repo: Path, path: Path, admin: Path, head: str | None = None) -> bool:
    """Anything at all that is not the committed tree: modified, untracked (whatever the user's
    status.showUntrackedFiles says) and ignored files. Run against the real admin folder, with the
    settings a guest could otherwise influence switched off."""
    # From git 2.40 the attributes are read from the committed tree, so a .gitattributes the guest
    # wrote cannot select one of the user's configured filters (lfs, say) for its own files.
    attrs = [f"--attr-source={head}"] if head and _git_version() >= (2, 40) else []
    out = _git(repo, f"--git-dir={admin}", f"--work-tree={path}", *attrs,
               "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
               "-c", f"core.attributesFile={os.devnull}",
               "status", "--porcelain", "--untracked-files=all", "--ignored=matching", "--ignore-submodules=all")
    return bool(out.strip())


def _is_council(admin: Path | None, path: Path, branch: str) -> bool:
    if admin is None or not branch.startswith("council/"):
        return False
    try:
        marker = json.loads((admin / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(marker, dict) and marker.get("path") == str(path) and marker.get("branch") == branch


def listing(repo) -> list[dict]:
    repo = project_root(repo)
    common = _common_dir(repo)
    current = _git(repo, "rev-parse", "HEAD").strip()
    ours = _council_worktrees()
    found, entry = [], {}
    for line in _git(repo, "worktree", "list", "--porcelain").splitlines() + [""]:
        if line:
            key, _, value = line.partition(" ")
            entry[key] = value
            continue
        if entry.get("worktree") and Path(entry["worktree"]).resolve().is_relative_to(ours):
            path = Path(entry["worktree"])
            branch = entry.get("branch", "").removeprefix("refs/heads/")
            admin = _admin_for(common, path)
            problem = _problem(path, admin)
            merged = subprocess.run(["git", "merge-base", "--is-ancestor", entry.get("HEAD", ""), current],
                                    cwd=repo, capture_output=True).returncode == 0
            dirty = None if problem or not path.is_dir() else _dirty(repo, path, admin, entry.get("HEAD"))
            found.append({"path": str(path), "branch": branch, "head": entry.get("HEAD"),
                          "admin": str(admin) if admin else None, "council": _is_council(admin, path, branch),
                          "merged": merged, "dirty": dirty, "tampered": bool(problem), "problem": problem,
                          "locked": "locked" in entry, "prunable": "prunable" in entry})
        entry = {}
    return found


def _why_kept(w: dict, here: Path) -> str | None:
    """Why prune must leave this worktree alone, or None when it may go. Cheap checks first."""
    if not w["council"]:
        return "not made by council"
    if w["locked"]:
        return "locked"
    if w["prunable"]:
        return "prunable: its folder is missing"
    if w["problem"]:
        return w["problem"]
    if not w["merged"]:
        return "unmerged commits"
    if w["dirty"]:
        return "uncommitted, untracked or ignored files"
    if here.is_relative_to(Path(w["path"]).resolve()):
        return "current: you are inside it"
    if busy_writers(w["path"]):
        return "a council round is writing in it"
    return None


def prune(repo, *, yes: bool) -> dict:
    """Remove council worktrees whose commits are all in the current HEAD, with nothing in them at
    all (not even ignored files), that nobody is writing in. Without yes=True this only reports.
    Everything left alone is listed under `skipped` with the reason."""
    repo = project_root(repo)
    here = Path(os.getcwd()).resolve()
    targets, skipped = [], []
    for w in listing(repo):
        reason = _why_kept(w, here)
        (skipped.append({"path": w["path"], "reason": reason}) if reason else targets.append(w))
    if not yes:
        return {"would_remove": [w["path"] for w in targets], "removed": [], "failed": [], "skipped": skipped}
    removed, failed = [], []
    for w in targets:
        path, admin = Path(w["path"]), Path(w["admin"])
        try:
            # Checked again just before removing: the verdict above is a moment old.
            if _problem(path, admin) or _dirty(repo, path, admin, w["head"]):
                skipped.append({"path": w["path"], "reason": "changed while pruning"})
                continue
            # git refuses a dirty tree (never --force); its own clean check must see untracked files too
            _git(repo, "-c", "status.showUntrackedFiles=all", "worktree", "remove", w["path"])
        except WorktreeError as e:
            failed.append({"path": w["path"], "error": str(e)})
            continue
        removed.append(w["path"])
        if w["branch"]:
            try:
                _git(repo, "branch", "-d", w["branch"])       # git refuses an unmerged branch; never -D
            except WorktreeError as e:
                failed.append({"path": w["path"], "error": f"worktree removed, branch kept: {e}"})
    return {"would_remove": [], "removed": removed, "failed": failed, "skipped": skipped}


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
        for run in sorted((council_home() / "runs" / day).glob("*")):
            # ask.py writes host.pid for the life of a round (round.lock only holds "starting"), and
            # writing.json with the folder it is about to write as soon as it has chosen it.
            if skip and run.resolve() == skip:
                continue
            try:
                pid = int((run / "host.pid").read_text().strip())
            except (OSError, ValueError):
                continue
            dirs = []
            for name, key in (("meta.json", "write_dirs"), ("writing.json", "write")):
                try:
                    found = json.loads((run / name).read_text(encoding="utf-8")).get(key, [])
                    dirs += [Path(d).resolve() for d in ([found] if isinstance(found, str) else found)]
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
            if any(d == target or target in d.parents or d in target.parents for d in dirs) and _alive(pid):
                busy.append(str(run))
    return busy
