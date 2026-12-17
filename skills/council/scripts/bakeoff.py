"""Builder bake-off: give one small, tested task to several build agents and rank the results.

Usage: python bakeoff.py --repo PROJECT --brief TASK.md --test "uv run pytest -q" \
         --agents oc-kimi-code,oc-qwen-coder,oc-glm-build [--timeout 1500]
Each agent builds in its own staging copy of the repository (git archive of HEAD). Nothing is
written to the project, and nothing is deleted afterwards: the folders are printed so you can
look at them. The table ranks passing tests first, then the smaller diff, then the faster run.
You pick the winner and save it as the builder:
  runner.py setup --host claude --add-agent oc-coder --seat opencode --model <winner> --roles build --cost low
"""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent


def rank(rows):
    """Passing tests first, then the smaller diff, then the faster run, then fewer tokens."""
    return sorted(rows, key=lambda r: (not r["tests_passed"], r["diff_lines"], r["seconds"], r["tokens"] or 0))


def staging_copy(repo: Path, dest: Path) -> None:
    """A throwaway copy of the repository's committed files with its own one-commit history."""
    dest.mkdir(parents=True)
    archive = subprocess.run(["git", "archive", "HEAD"], cwd=repo, capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True)
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, check=True)
    subprocess.run(["git", "-c", "user.name=bakeoff", "-c", "user.email=bakeoff@local",
                    "commit", "-qm", "base"], cwd=dest, check=True)


def diff_lines(work: Path) -> int:
    """Lines added and removed in tracked files, plus every line of the files the agent created."""
    numstat = subprocess.run(["git", "diff", "--numstat", "HEAD"], cwd=work, capture_output=True, text=True).stdout
    total = sum(int(a) + int(d) for a, d, _ in (line.split("\t", 2) for line in numstat.splitlines())
                if a.isdigit() and d.isdigit())
    new = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "-z"], cwd=work,
                         capture_output=True, text=True).stdout.split("\0")
    return total + sum(len((work / name).read_text(errors="replace").splitlines()) for name in new if name)


def tests_pass(command, work: Path, timeout=900) -> bool:
    """Run the user's own test command (typed by them, never built from model output) in the folder."""
    try:
        return subprocess.run(shlex.split(command), cwd=work, capture_output=True, timeout=timeout).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def one(agent, repo, brief, test, root, timeout):
    work = root / agent
    staging_copy(repo, work)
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
    root = Path.home() / ".council" / "bakeoff" / time.strftime("%Y%m%d-%H%M%S")
    rows = [one(x.strip(), Path(a.repo).resolve(), str(Path(a.brief).resolve()), a.test, root, a.timeout)
            for x in a.agents.split(",") if x.strip()]
    print(json.dumps({"ranked": rank(rows), "folders": str(root)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
