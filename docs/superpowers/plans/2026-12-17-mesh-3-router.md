# Mesh Part 3 — Router: Routing Guidance, Usage Log, Agents View — Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the host (Sonnet) what it needs to route each piece of work to the right agent by judgement: written routing rules, a log of every agent call with quota hits, and one command that shows the roster with today's usage.

**Architecture:** Routing is the host's judgement, so most of it is guidance (`references/routing.md`). Code is small: a `usage.py` module that appends one JSON line per call to `~/.council/usage.jsonl` and summarises today; `ask.py` and `runner.py` call it after each round; `runner.py agents` merges the summary into the roster view. A sample task set (`references/routing-samples.md`) checks the rules and later feeds the Jev comparison (Part 3b).

**Tech Stack:** Python 3.10+ stdlib, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-17-council-mesh-design.md` · **Depends on:** Part 1 (Part 2 for the full roster, not required to start).

**Branch:** `feat/mesh-3-router` from `feat/council-mesh`, worktree `~/.config/superpowers/worktrees/council/mesh-3-router`.

---

## File structure

| File | Change | Responsibility |
|---|---|---|
| `skills/council/scripts/usage.py` | Create | `record(entry)`, `summary(day=None)`, `quota_hit(text)` |
| `skills/council/scripts/ask.py` | Modify | call `usage.record` after every round (in `work`, after `meta["rounds"].append`) |
| `skills/council/scripts/runner.py` | Modify | call `usage.record` after `result.json` is saved; `agents_report` adds `today` |
| `skills/council/references/routing.md` | Create | the routing rules the host follows |
| `skills/council/references/routing-samples.md` | Create | 12 sample tasks with the expected agent class |
| `skills/council/SKILL.md` | Modify | `/council agents`, `/council route`, `/council build` flows; link to routing.md |
| `skills/claudex-route/SKILL.md` | Modify | read the roster instead of the hardcoded model list |
| `tests/test_usage.py` | Create | unit tests |

---

### Task 1: `usage.py`

**Files:** Create `skills/council/scripts/usage.py`, `tests/test_usage.py`

- [ ] **Step 1: Failing tests**

```python
"""Usage log: one JSON line per agent call, summarised per day."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("usage", ROOT / "skills/council/scripts/usage.py")
usage = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(usage)


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        p = patch.dict(os.environ, {"COUNCIL_HOME": self.temp.name})
        p.start()
        self.addCleanup(p.stop)

    def test_quota_words_are_detected(self):
        for text in ("429 Too Many Requests", "Rate limit reached", "You have exhausted your quota",
                     "usage limit for today", "insufficient credits", "out of credits"):
            self.assertTrue(usage.quota_hit(text), text)
        for text in ("", None, "syntax error", "file not found"):
            self.assertFalse(usage.quota_hit(text), text)

    def test_record_and_summarise_today(self):
        usage.record({"agent": "codex-fast", "seat": "codex", "ok": True, "seconds": 12.5,
                      "usage": {"input_tokens": 100, "output_tokens": 20}})
        usage.record({"agent": "codex-fast", "seat": "codex", "ok": False, "error": "429 rate limit"})
        usage.record({"agent": None, "seat": "gemini", "ok": True, "usage": {"cost_usd": 0.01}})
        got = usage.summary()
        self.assertEqual(got["codex-fast"]["calls"], 2)
        self.assertEqual(got["codex-fast"]["failed"], 1)
        self.assertTrue(got["codex-fast"]["quota_hit"])
        self.assertEqual(got["codex-fast"]["tokens"], 120)
        self.assertIn("gemini", got)                 # seat name when no agent was named
        self.assertFalse(got["gemini"]["quota_hit"])

    def test_other_days_and_garbage_lines_are_ignored(self):
        log = Path(self.temp.name) / "usage.jsonl"
        log.write_text('not json\n{"when": "2001-01-01T00:00:00", "agent": "old", "ok": true}\n',
                       encoding="utf-8")
        self.assertEqual(usage.summary(), {})

    def test_record_never_raises(self):
        with patch.object(usage, "council_home", side_effect=OSError("disk full")):
            usage.record({"agent": "x", "ok": True})   # a logging failure must not fail a round
```

- [ ] **Step 2: Run** `uv run python -m unittest discover -s tests -p 'test_usage.py' -v` → ERROR (no module).
- [ ] **Step 3: Implement**

```python
"""One JSON line per agent call in ~/.council/usage.jsonl, and a per-day summary.

Lets the host skip an agent whose quota ran out today, and shows what each agent cost.
"""
from datetime import datetime
import json
import os
from pathlib import Path
import re

QUOTA = re.compile(r"\b429\b|rate.?limit|quota|usage limit|insufficient credits|out of credits|"
                   r"too many requests|credit balance", re.I)


def council_home() -> Path:
    return Path(os.environ.get("COUNCIL_HOME") or Path.home() / ".council")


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
        line = {"when": datetime.now().isoformat(timespec="seconds"), **entry,
                "quota_hit": quota_hit(entry.get("error"))}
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
        s["seconds"] += float(e.get("seconds") or 0)
    return out
```

- [ ] **Step 4: Run** → PASS (4 tests). **Step 5: Commit** `git add skills/council/scripts/usage.py tests/test_usage.py && git commit -m "feat: usage log with quota detection"`

---

### Task 2: Record every round

**Files:** Modify `ask.py` (`work`, after `meta["rounds"].append(entry)`), `runner.py` (`run`, after the final `save(run_dir / "result.json", record)`), tests in `test_ask.py` and `test_runner.py`

- [ ] **Step 1: Failing tests** — in `AskTests`, after a successful `invoke("codex")`, read `self.home / "usage.jsonl"`: one line with `seat == "codex"`, `ok is True`, `mode == "read"`. After `invoke("codex", case="turn_failed")`: a line with `ok is False` and `quota_hit is True` (the fake reports "quota exhausted"). In `test_runner.py`, after a completed fake review: a line with `mode == "review"` and the agent/family fields.
- [ ] **Step 2: Implement**

`ask.py` (import `usage` next to `seats_new`/`plan_runner`), right after `meta["rounds"].append(entry)`:

```python
        usage.record({"agent": meta.get("agent"), "seat": seat, "family": meta.get("family"),
                      "model": entry["model"], "mode": entry["mode"], "ok": ok,
                      "seconds": entry["seconds"], "usage": entry["usage"],
                      "error": (error or "")[:300] or None, "run_dir": str(run_dir)})
```

`runner.py` (import `usage`), after the last `save(run_dir / "result.json", record)` in `run()`:

```python
    usage.record({"agent": record.get("agent"), "seat": record["provider"], "family": record.get("family"),
                  "model": record.get("requested_model"), "mode": record["mode"],
                  "ok": record["status"] == "completed", "seconds": record["elapsed_seconds"],
                  "usage": record.get("usage"), "error": (record.get("error") or "")[:300] or None,
                  "run_dir": str(run_dir)})
```

- [ ] **Step 3: Run all tests** → PASS. **Step 4: Commit** `git commit -am "feat: log every agent call"`

---

### Task 3: `runner.py agents` shows today

**Files:** Modify `runner.py` (`agents_report`), `tests/test_runner.py`

- [ ] **Step 1: Failing test** — write two usage lines for agent `codex-fast` (one with `quota_hit: true`) into the temp `COUNCIL_HOME`, add agent `codex-fast` to config, run `runner.main(["agents"])`: `agents["codex-fast"]["today"]["quota_hit"]` is true and `agents["codex-fast"]["available"]` is false; an agent with no usage has `today` `{}` and `available` true.
- [ ] **Step 2: Implement** in `agents_report`:

```python
    today = usage.summary()
    listed = {}
    for name in roster.agents(config):
        info = roster.resolve(name, config)
        info["today"] = today.get(name, {})
        info["available"] = not info["today"].get("quota_hit")
        listed[name] = info
    seats_today = {s: today.get(s, {}) for s in roster.SEATS}
    return {..., "agents": listed, "seats_today": seats_today}
```

- [ ] **Step 3: Run** → PASS. **Step 4: Commit** `git commit -am "feat(agents): today's usage and availability"`

---

### Task 4: Routing guidance

**Files:** Create `skills/council/references/routing.md`; Modify `skills/council/SKILL.md`

- [ ] **Step 1: Write `routing.md`** with these sections, in this order:
  1. **Who decides.** The host decides every route and says it in one line per piece: `→ <agent>: <reason in ≤12 words>`. A suggestion from a routing backend (Part 3b) is advice.
  2. **Split first.** Break the request into pieces with a clear owner and a pass/fail check each. A piece with no check is not delegable.
  3. **The rules** (first match wins):
     - Ambiguous, architectural, or costly if wrong (auth, payments, migrations, concurrency, data loss, public API) → host builds; `opus` when the host is stuck or the risk is high.
     - Needs to compile or run tests while building → a `codex` agent with the `build` role.
     - Bounded with a check (helpers, fixtures, tests for existing code, docs, renames, small refactors) → cheapest `build` agent whose `good_for` matches: `free` → `low` → `premium`.
     - Trivial text edits → `haiku`.
     - Reads many files / large context → a `gemini` agent.
     - Bulk or repetitive work, or free quotas used up → an `opencode` build agent (`oc-coder`).
  4. **Reviews.** Routine change: one consultant. A plan or diff that matters: a panel of 2–3 agents from **different families** (e.g. `agy-pro` + `oc-deepseek` + `oc-kimi`). The reviewer's family differs from the builder's, and from the host's where possible. Copilot and Opus only when named or when the stakes are high.
  5. **Availability.** Run `runner.py agents` once per task. Skip agents with `available: false`. Never switch to another agent silently after a failure: report it and propose the next one.
  6. **Cost.** Prefer `free`, then `low`. `premium` and `scarce` need a reason in the routing line.
  7. **Parallel work.** Pieces that touch different files can run at once, each in its own worktree (Part 4). Two writers never share a file.
  8. **The two approval points.** Show the routing plan (all lines) and get one yes before any agent writes; ask again before each merge. Consult-only rounds need no approval.
- [ ] **Step 2: `SKILL.md`** — add a short "Routing a build" section that links `references/routing.md` and defines the user phrases: `/council agents` (run `runner.py agents`, show a table), `/council route <task>` (dry run: routing plan only, no calls), `/council build <task>` (consult → route → approve → build in parallel → cross-review → approve merge).
- [ ] **Step 3:** `validate.py` (it checks reference links) + tests → PASS. **Step 4: Commit** `git commit -am "docs: routing rules for the host"`

---

### Task 5: Sample tasks to check the rules

**Files:** Create `skills/council/references/routing-samples.md`

- [ ] **Step 1:** A table of 12 tasks with the expected **class** of agent (not a specific name), covering every rule: e.g. "Add retry with backoff to fetch_user(), with a unit test" → codex build; "Design the sync protocol between phone and server" → host/opus; "Rename `cfg` to `config` across 30 files" → haiku or oc-coder; "Review this 600-line migration plan" → panel of 2–3 families; "Summarise how auth works across 80 files" → gemini consult; "Write fixtures for 40 parser cases" → oc-coder; "Fix flaky test after two failed attempts" → opus consult then host; and so on. Include the reason column.
- [ ] **Step 2: Manual check.** In a Claude Code session with the skill installed, give Sonnet the 12 tasks with "`/council route` each of these, one line each". Compare to the table; where Sonnet disagrees with a good reason, update the table; where it is wrong, tighten `routing.md`. Record agreement (e.g. 11/12) at the bottom of the file with the date.
- [ ] **Step 3: Commit** `git commit -am "docs: routing sample tasks"`

---

### Task 6: `claudex-route` reads the roster

**Files:** Modify `skills/claudex-route/SKILL.md:29-41`

- [ ] **Step 1:** Replace the dated model list ("Select a practical candidate") with: "If the sibling `council` skill is installed, run `python <council>/scripts/runner.py agents` and pick from that roster using `council/references/routing.md`. Otherwise use models available in the user's environment …" and keep the existing source-checking paragraph. Keep the skill self-contained when Council is absent.
- [ ] **Step 2:** `validate.py` → `ok`. **Step 3: Commit** `git commit -am "docs(claudex-route): use the council roster when present"`

---

### Task 7: PR

- [ ] Full suite green. Push `feat/mesh-3-router` and open a PR into `feat/council-mesh` — only after the user says to push.
