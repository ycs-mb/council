"""One JSON line per agent call in ~/.council/usage.jsonl, and a per-day summary.

Lets the host skip an agent whose quota ran out today, and shows what each agent cost.
The log holds who ran, how long, token counts and a short error, never the brief or the answer.
"""
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re

QUOTA = re.compile(
    r"\b(?:HTTP|status|code|error)\W{0,3}(?:429|402)\b|\b429\W{1,3}(?:rate|quota|limit)|too many requests|payment required|"
    r"rate[ -]?limit(?:ed| exceeded| reached)|"
    r"(?<!disk )(?:quota|usage limit)\b.{0,20}\b(?:exceeded|exhausted|reached|hit)|"
    r"(?:exceeded|exhausted|hit|reached)\b.{0,30}\b(?:quota|usage limit)|"
    r"\busage limit\b|rate_limit_error|premium requests? (?:limit|allowance)|"
    r"resource_exhausted|insufficient credits|out of credits|credit balance|exceeded your current plan", re.I)
# Fields that may be logged; anything else a caller passes is dropped.
FIELDS = ("agent", "seat", "family", "model", "mode", "ok", "seconds", "error", "run_dir")
# A CLI's stderr can echo a key or a token; mask the usual shapes before the error is written.
SECRET = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AIza[\w-]{20,}|"
    r"AKIA[0-9A-Z]{16}|glpat-[\w-]{20,}|xox[abprs]-[\w-]+|eyJ[\w-]+\.[\w-]+\.[\w-]+)|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END[^-]*-----|$)|"   # a block cut off at the end is masked too
    r"(?<=://)[^/\s:@]+:[^@\s]+@|"                                          # user:password@ in a URL; the host stays
    r"(?i:bearer\s+\S+)|\b[Bb][Aa][Ss][Ii][Cc]\s+(?=[A-Za-z0-9+/]*[A-Z0-9+/=])[A-Za-z0-9+/=]{8,}|"   # Basic <base64>; prose like "basic retry" is kept
    r"(?i:(?:api[_-]?key|token|secret|password)[\"']?\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|\S+)")


def council_home() -> Path:
    return Path(os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME") or Path.home() / ".council")


def quota_hit(text) -> bool:
    return bool(text) and bool(QUOTA.search(str(text)))


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _tokens(u) -> int:
    if not isinstance(u, dict):
        return 0
    keys = ("input_tokens", "output_tokens", "input", "output", "inputTokens", "outputTokens")
    return sum(int(u[k]) for k in keys if _number(u.get(k)))


def record(entry: dict, quota_text=None) -> None:
    """Append one call. Never raises: a logging failure must not fail the round it describes.

    `quota_text` is read to decide quota_hit and is never written; use it for text that may echo the
    task (a CLI's stderr). `error` is written, masked and cut to 300 characters.
    """
    try:
        line = {"when": datetime.now().astimezone().isoformat(timespec="seconds"),
                **{k: entry[k] for k in FIELDS if k in entry}}
        if "seconds" in line and not _number(line["seconds"]):
            del line["seconds"]
        if isinstance(entry.get("usage"), dict):     # numbers only: usage never carries text
            line["usage"] = {k: v for k, v in entry["usage"].items() if _number(v)}
        line["quota_hit"] = quota_hit(quota_text or line.get("error"))
        if line.get("error"):
            line["error"] = SECRET.sub("[masked]", str(line["error"]))[:300]
        home = council_home()
        home.mkdir(parents=True, exist_ok=True)
        # ponytail: plain append, no lock; lines are small, parallel rounds rarely interleave. Add a
        # lock file if a garbled line ever shows up (summary already skips unreadable lines).
        with (home / "usage.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=True, default=str) + "\n")
    except Exception:
        pass


def summary(day: str | None = None) -> dict:
    """Per agent (or seat when no agent was named): seat, calls, failed, quota_hit, tokens, cost_usd, seconds.

    quota_hit is true once a call of that agent or seat today hit a quota; a later good call clears it.
    """
    day = day or datetime.now().strftime("%Y-%m-%d")
    out: dict = {}
    try:
        lines = (council_home() / "usage.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    # ponytail: reads the whole file; rotate or tail it if it passes a few MB.
    for raw in lines:
        try:
            e = json.loads(raw)
            if not isinstance(e, dict) or not str(e.get("when", "")).startswith(day):
                continue
            key = str(e.get("agent") or e.get("seat") or "unknown")
            u = e.get("usage")
            cost = u.get("cost_usd") if isinstance(u, dict) else None
            add = {"tokens": _tokens(u), "cost_usd": float(cost) if _number(cost) else 0.0,
                   "seconds": float(e["seconds"]) if _number(e.get("seconds")) else 0.0}
            s = out.setdefault(key, {"seat": None, "calls": 0, "failed": 0, "quota_hit": False, "tokens": 0,
                                     "cost_usd": 0.0, "seconds": 0.0})
            s["seat"] = str(e["seat"]) if e.get("seat") else s["seat"]
            s["calls"] += 1
            s["failed"] += 0 if e.get("ok") else 1
            if e.get("quota_hit"):          # only a later good call clears it, not another kind of failure
                s["quota_hit"] = True
            elif e.get("ok"):
                s["quota_hit"] = False
            for k, v in add.items():
                s[k] += v
        except (ValueError, TypeError, OverflowError):
            continue
    return out
