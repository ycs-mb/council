"""One JSON line per agent call in ~/.council/usage.jsonl, and a per-day summary.

Lets the host skip an agent whose quota ran out today, and shows what each agent cost.
The log holds who ran, how long, token counts and a short error, never the brief or the answer.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import re

QUOTA = re.compile(r"\b429\b|rate.?limit|quota|usage limit|insufficient credits|out of credits|"
                   r"too many requests|credit balance", re.I)
# Fields that may be logged; anything else a caller passes is dropped.
FIELDS = ("agent", "seat", "family", "model", "mode", "ok", "seconds", "error", "run_dir")
# A CLI's stderr can echo a key or a token; mask the usual shapes before the error is written.
SECRET = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}|\bBearer\s+\S+|"
                    r"(?i:(?:api[_-]?key|token|secret|password)\s*[=:]\s*)\S+")


def council_home() -> Path:
    return Path(os.environ.get("COUNCIL_HOME") or os.environ.get("JURY_HOME") or Path.home() / ".council")


def quota_hit(text) -> bool:
    return bool(text) and bool(QUOTA.search(str(text)))


def _tokens(u) -> int:
    if not isinstance(u, dict):
        return 0
    keys = ("input_tokens", "output_tokens", "input", "output", "inputTokens", "outputTokens")
    return sum(int(u[k]) for k in keys if isinstance(u.get(k), (int, float)))


def record(entry: dict) -> None:
    """Append one call. Never raises: a logging failure must not fail the round it describes."""
    try:
        line = {"when": datetime.now().isoformat(timespec="seconds"),
                **{k: entry[k] for k in FIELDS if k in entry}}
        if isinstance(entry.get("usage"), dict):     # numbers only: usage never carries text
            line["usage"] = {k: v for k, v in entry["usage"].items()
                             if isinstance(v, (int, float)) and not isinstance(v, bool)}
        line["quota_hit"] = quota_hit(line.get("error"))
        if line.get("error"):
            line["error"] = SECRET.sub("[masked]", str(line["error"]))[:300]
        home = council_home()
        home.mkdir(parents=True, exist_ok=True)
        # ponytail: plain append, no lock; lines are small, parallel rounds rarely interleave. Add a
        # lock file if a garbled line ever shows up (summary already skips unreadable lines).
        with (home / "usage.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(line, ensure_ascii=True) + "\n")
    except Exception:
        pass


def summary(day: str | None = None) -> dict:
    """Per agent (or seat when no agent was named): calls, failed, quota_hit, tokens, cost_usd, seconds."""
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
        except ValueError:
            continue
        if not isinstance(e, dict) or not str(e.get("when", "")).startswith(day):
            continue
        key = e.get("agent") or e.get("seat") or "unknown"
        s = out.setdefault(key, {"calls": 0, "failed": 0, "quota_hit": False, "tokens": 0,
                                 "cost_usd": 0.0, "seconds": 0.0})
        s["calls"] += 1
        s["failed"] += 0 if e.get("ok") else 1
        s["quota_hit"] = s["quota_hit"] or bool(e.get("quota_hit"))
        s["tokens"] += _tokens(e.get("usage"))
        cost = (e.get("usage") or {}).get("cost_usd") if isinstance(e.get("usage"), dict) else None
        s["cost_usd"] += float(cost) if isinstance(cost, (int, float)) else 0.0
        s["seconds"] += float(e["seconds"]) if isinstance(e.get("seconds"), (int, float)) else 0.0
    return out
