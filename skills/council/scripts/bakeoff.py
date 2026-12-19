"""Builder bake-off: give one small, tested task to several build agents and rank the results.

Usage: python bakeoff.py --repo PROJECT --brief TASK.md --test "uv run pytest -q" \
         --agents oc-kimi-code,oc-qwen-coder,oc-glm-build [--timeout 1500]
Each agent builds in its own staging copy of the repository (git archive of HEAD). Nothing is
written to the project, and nothing is deleted afterwards: the folders are printed so you can
look at them. The table ranks passing tests first, then the smaller diff, then the faster run.
An agent that failed, changed nothing or did not make the tests pass never wins. If the tests
already pass on the untouched copy, the task proves nothing and the bake-off stops.

WARNING: the test command runs code the guests wrote, on this machine. It runs in the staging copy
with a trimmed environment (PATH only, a throwaway HOME, no tokens or keys), but it is not a sandbox.
Use it only with a task and a test command you would run on a stranger's pull request.
You pick the winner and save it as the builder:
  runner.py setup --host claude --add-agent oc-coder --seat opencode --model <winner> --roles build --cost low
"""
import argparse
import json
import os
import re
from pathlib import Path
import shlex
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import seats_new  # noqa: E402

# Git in a folder a guest has written to: never its hooks, fsmonitor or other config commands.
SAFE_GIT = ["git", "-c", "core.fsmonitor=", "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat",
            "-c", "diff.external=", "-c", "core.attributesFile=/dev/null"]
AGENT_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def won(row):
    """Only a run that finished, changed something and made the tests pass can win."""
    return bool(row.get("ok") and row.get("tests_passed") and (row.get("diff_lines") or 0) > 0)


def rank(rows):
    """Winners first; then the smaller diff, then the faster run, then fewer tokens."""
    return sorted(rows, key=lambda r: (not won(r), r.get("diff_lines") or 0, r.get("seconds") or 0,
                                       r.get("tokens") or 0))


def staging_copy(repo: Path, dest: Path) -> None:
    """A throwaway copy of the repository's committed files with its own one-commit history."""
    dest.mkdir(parents=True)
    archive = subprocess.run(SAFE_GIT + ["archive", "HEAD"], cwd=repo, capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True)
    escapes = seats_new.escaping_symlinks(str(dest))
    if escapes:
        raise ValueError(f"the repository has symlinks that lead outside it ({', '.join(escapes[:5])}); "
                         "a builder could write through them")
    subprocess.run(SAFE_GIT + ["init", "-q"], cwd=dest, check=True)
    subprocess.run(SAFE_GIT + ["add", "-A"], cwd=dest, check=True)
    subprocess.run(SAFE_GIT + ["-c", "user.name=bakeoff", "-c", "user.email=bakeoff@local",
                               "commit", "-qm", "base"], cwd=dest, check=True)


def diff_lines(work: Path) -> int:
    """Lines added and removed in tracked files, plus every line of the files the agent created."""
    numstat = subprocess.run(SAFE_GIT + ["diff", "--no-ext-diff", "--no-textconv", "--numstat", "HEAD"], cwd=work,
                             capture_output=True, text=True).stdout
    total = sum(int(a) + int(d) for a, d, _ in (line.split("\t", 2) for line in numstat.splitlines())
                if a.isdigit() and d.isdigit())
    new = subprocess.run(SAFE_GIT + ["ls-files", "--others", "--exclude-standard", "-z"], cwd=work,
                         capture_output=True, text=True).stdout.split("\0")
    return total + sum(len((work / name).read_text(errors="replace").splitlines()) for name in new
                       if name and (work / name).is_file() and not (work / name).is_symlink())


def test_env(home: Path) -> dict:
    """PATH and a throwaway HOME: no tokens, keys or the user's own config reach guest-written code."""
    home.mkdir(parents=True, exist_ok=True)
    env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(home), "LANG": "C.UTF-8",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    if os.name == "nt":
        env["SYSTEMROOT"] = os.environ.get("SYSTEMROOT", "")
    return env


def tests_pass(command, work: Path, timeout=900, home: Path | None = None) -> bool:
    """Run the user's own test command (typed by them, never built from model output) in the folder."""
    try:
        return subprocess.run(shlex.split(command), cwd=work, capture_output=True, timeout=timeout,
                              env=test_env(home or work.parent / f"{work.name}-home")).returncode == 0
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def one(agent, repo, brief, test, root, timeout):
    work = root / agent
    try:
        staging_copy(repo, work)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return {"agent": agent, "ok": False, "tests_passed": False, "diff_lines": 0, "seconds": 0,
                "tokens": None, "model": None, "error": f"staging copy failed: {e}"[:300], "folder": str(work)}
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
    return {"agent": agent, "ok": result.get("ok"), "tests_passed": tests_pass(test, work),
            "diff_lines": diff_lines(work), "seconds": seconds, "tokens": tokens or None,
            "model": result.get("model") or result.get("requested_model"), "error": result.get("error"),
            "folder": str(work)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--brief", required=True)
    ap.add_argument("--test", required=True, help="the command that proves the task is done")
    ap.add_argument("--agents", required=True)
    ap.add_argument("--timeout", type=int, default=1500)
    a = ap.parse_args(argv)
    agents = list(dict.fromkeys(x.strip().lower() for x in a.agents.split(",") if x.strip()))
    bad = [x for x in agents if not AGENT_NAME.fullmatch(x)]
    if bad or not agents:
        print(json.dumps({"ok": False, "error": f"agent names must be roster names; refused: {bad or a.agents}"}))
        return 2
    repo = Path(a.repo).resolve()
    root = Path.home() / ".council" / "bakeoff" / time.strftime("%Y%m%d-%H%M%S")
    try:
        staging_copy(repo, root / "untouched")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        print(json.dumps({"ok": False, "error": f"could not copy the repository: {e}"[:400]}))
        return 2
    if tests_pass(a.test, root / "untouched", home=root / "untouched-home"):
        print(json.dumps({"ok": False, "error": "the tests already pass before any change, so they cannot tell "
                          "the builders apart. Give a test that fails until the task is done.",
                          "folders": str(root)}))
        return 2
    rows = []
    for agent in agents:
        try:
            rows.append(one(agent, repo, str(Path(a.brief).resolve()), a.test, root, a.timeout))
        except Exception as e:     # one agent's failure must not lose the others' results
            rows.append({"agent": agent, "ok": False, "tests_passed": False, "diff_lines": 0, "seconds": 0,
                         "tokens": None, "model": None, "error": f"{type(e).__name__}: {e}"[:300],
                         "folder": str(root / agent)})
    ranked = rank(rows)
    print(json.dumps({"ranked": ranked, "winner": ranked[0]["agent"] if won(ranked[0]) else None,
                      "folders": str(root)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
