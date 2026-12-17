"""Builder bake-off: give one small, tested task to several build agents and rank the results.

Usage: python bakeoff.py --repo PROJECT --brief TASK.md --test "uv run pytest -q" \
         --agents oc-kimi-code,oc-qwen-coder,oc-glm-build [--timeout 1500]

WARNING: this runs code written by the guest agents (your --test command executes what they built).
Each agent builds in its own staging copy of the repository (git archive of HEAD), so nothing is written
to the project and uncommitted work is not copied; the test command runs in that copy with a trimmed
environment (PATH and a throwaway HOME, none of your keys). That is not a sandbox: use a small project
you can afford, never a checkout holding anything secret, and read the folders before reusing the code.
Nothing is deleted afterwards; the folders are printed so you can look at them.

The task must start out failing: the test is run on a clean copy first, and a task that already passes is
not run. The table ranks agents that ran, changed something and pass the test first, then the smaller
diff, then the faster run; an agent that failed, changed nothing or does not pass never wins. You pick
the winner and save it as the builder:
  runner.py setup --host claude --add-agent oc-coder --seat opencode --model <winner> --roles build --cost low
"""
import argparse
import difflib
import io
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tarfile
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import seats_new  # noqa: E402

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")     # the roster's rule for an agent name
escaping_links = seats_new.escaping_symlinks


def _git_env():
    """Git sees nothing of the user's own configuration: hooks and filters set there must not run."""
    return {"PATH": os.environ.get("PATH", ""), "HOME": tempfile.gettempdir(), "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1", "LANG": "C"}


def _git(cwd, *args):
    return subprocess.run(["git", "-c", "core.fsmonitor=", "-c", "core.hooksPath=" + os.devnull,
                           "-c", "user.name=bakeoff", "-c", "user.email=bakeoff@local", "-c", "commit.gpgsign=false",
                           *args], cwd=cwd, capture_output=True, check=True, env=_git_env())


def rank(rows):
    """Agents that ran, changed something and pass the test first, then the smaller diff, then the faster
    run, then fewer tokens. Nothing a failed or idle agent does can put it ahead of one that works."""
    def works(r):
        return bool(r.get("ok", True) and r["tests_passed"] and r["diff_lines"] > 0)
    return sorted(rows, key=lambda r: (not works(r), r["diff_lines"], r["seconds"], r["tokens"] or 0))


def winner(ranked):
    """The agent to take, or None when nothing both changed the project and passed."""
    best = ranked[0] if ranked else None
    ok = best and best.get("ok", True) and best["tests_passed"] and best["diff_lines"] > 0
    return best["agent"] if ok else None


def agent_list(text):
    """Agent names from a comma list: each one becomes a folder name, so it must look like a roster name."""
    names = [x.strip() for x in text.split(",") if x.strip()]
    for name in names:
        if not NAME.match(name):
            raise ValueError(f"agent name '{name}': use lowercase letters, digits and dashes (it names a folder)")
    return list(dict.fromkeys(names))


def staging_copy(repo: Path, dest: Path) -> dict:
    """A throwaway copy of the repository's committed files with its own one-commit history.
    Returns {path: bytes} of what was copied, so a diff never needs git run in the guest's folder."""
    archive = _git(repo, "archive", "HEAD").stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        base = {m.name: tar.extractfile(m).read() for m in tar if m.isfile()}
    dest.mkdir(parents=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive, check=True)
    links = seats_new.escaping_symlinks(dest)
    if links:
        raise ValueError(f"the repository holds a symlink that points outside it ({links[0]}); "
                         "a guest could write through it. Use a project without one.")
    _git(dest, "init", "-q")
    _git(dest, "add", "-A")
    _git(dest, "commit", "-qm", "base", "--no-verify")
    return base


def _lines(data):
    return data.decode("utf-8", errors="replace").splitlines()


def diff_lines(work: Path, base: dict) -> int:
    """Lines added and removed against the copy's original files, counted here without git: the guest owns
    the folder's .git, and git would run whatever its config says. Links are counted, never followed."""
    total, seen = 0, set()
    for here, dirs, files in os.walk(work):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in files + [d for d in dirs if os.path.islink(os.path.join(here, d))]:
            path = Path(here) / name
            rel = path.relative_to(work).as_posix()
            seen.add(rel)
            if path.is_symlink():
                total += 1 if rel not in base else 0
                continue
            data = path.read_bytes()
            if rel not in base:
                total += len(_lines(data))
            elif data != base[rel]:
                total += sum(1 for line in difflib.unified_diff(_lines(base[rel]), _lines(data), lineterm="", n=0)
                             if line[:1] in "+-" and line[:3] not in ("+++", "---"))
    return total + sum(len(_lines(data)) for rel, data in base.items() if rel not in seen)


def test_env(home):
    """What the test command sees: PATH, locale and a throwaway HOME. None of the user's keys."""
    Path(home).mkdir(parents=True, exist_ok=True)
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL") if k in os.environ}
    return {**keep, "HOME": str(home), "TMPDIR": str(home)}


def tests_pass(command, work: Path, timeout=900, home=None) -> bool:
    """Run the user's own test command (typed by them, never built from model output) in the folder."""
    try:
        done = subprocess.run(shlex.split(command), cwd=work, capture_output=True, timeout=timeout,
                              env=test_env(home or Path(tempfile.mkdtemp(prefix="bakeoff-home-"))))
        return done.returncode == 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def one(agent, repo, brief, test, root, timeout):
    work = root / agent
    base = staging_copy(repo, work)
    start = time.time()
    out = subprocess.run([sys.executable, str(HERE / "ask.py"), agent, "--brief", brief, "--cwd", str(work),
                          "--write", str(work), "--run-dir", str(root / f"{agent}-run"),
                          "--timeout", str(timeout)], capture_output=True, text=True)
    seconds = round(time.time() - start, 1)
    try:
        result = json.loads(out.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        result = {"ok": False, "error": (out.stderr or out.stdout).strip()[-300:]}
    usage = result.get("usage") or {}
    tokens = sum(v for k, v in usage.items() if k in ("input", "output") and isinstance(v, (int, float)))
    links = escaping_links(work)
    # A guest-made link out of the folder: do not run its tests, which could follow it.
    passed = False if links else tests_pass(test, work, home=root / f"{agent}-home")
    return {"agent": agent, "ok": bool(result.get("ok")) and not links, "tests_passed": passed,
            "diff_lines": diff_lines(work, base), "seconds": seconds, "tokens": tokens or None,
            "model": result.get("model") or result.get("requested_model"),
            "error": result.get("error") or (f"symlink out of the folder: {links[0]}" if links else None),
            "folder": str(work)}


def run(repo, brief, test, agents, timeout, root):
    """The whole bake-off. One agent crashing leaves a row saying so, not a lost table."""
    root.mkdir(parents=True, exist_ok=True)
    clean = root / "_baseline"
    staging_copy(repo, clean)
    if tests_pass(test, clean, home=root / "_baseline-home"):
        return {"ranked": [], "winner": None, "folders": str(root),
                "error": "the test already passes on a clean copy of the project, so it cannot tell the agents "
                         "apart; use a task whose test fails before the work is done"}
    rows = []
    for agent in agents:
        try:
            rows.append(one(agent, repo, brief, test, root, timeout))
        except Exception as exc:        # one agent's failure must not lose the others' results
            rows.append({"agent": agent, "ok": False, "tests_passed": False, "diff_lines": 0, "seconds": 0,
                         "tokens": None, "model": None, "error": f"{type(exc).__name__}: {exc}"[:300],
                         "folder": str(root / agent)})
    ranked = rank(rows)
    return {"ranked": ranked, "winner": winner(ranked), "folders": str(root)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--brief", required=True)
    ap.add_argument("--test", required=True, help="the command that proves the task is done")
    ap.add_argument("--agents", required=True)
    ap.add_argument("--timeout", type=int, default=1500)
    a = ap.parse_args(argv)
    try:
        agents = agent_list(a.agents)
    except ValueError as exc:
        ap.error(str(exc))
    if not agents:
        ap.error("--agents names no agent")
    print("This runs code the guest agents wrote (your test command executes it). Use a small project that "
          "holds nothing secret.", file=sys.stderr)
    root = Path.home() / ".council" / "bakeoff" / time.strftime("%Y%m%d-%H%M%S")
    table = run(Path(a.repo).resolve(), str(Path(a.brief).resolve()), a.test, agents, a.timeout, root)
    print(json.dumps(table, indent=2))
    return 0 if not table.get("error") else 2


if __name__ == "__main__":
    sys.exit(main())
