# Mesh Part 2 — OpenCode and Copilot Seats, Chinese-Model Agents, Builder Bake-off — Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `opencode` (consult + build, any OpenRouter model) and `copilot` (consult only) as seats, enforced read-only/folder-bound with each CLI's own switches; ship the Chinese-model agents; add a bake-off script that picks the `oc-coder` builder.

**Architecture:** Each seat gets (a) an entry in `roster.SEATS` with `family: None` (family comes from the model id), (b) a pure argument/config builder, (c) a pure event-stream parser tested against **real captured fixtures**, (d) a round function in `ask.py` and a branch in `runner.py command()/parse_result()`. Reviews without a schema flag are pulled out of the reply text by one shared `extract_review()` and checked by the existing `validate_review()`.

**Tech Stack:** Python 3.10+ stdlib, `unittest`, OpenCode v2.6.1, GitHub Copilot CLI 1.0.128.

**Spec:** `docs/superpowers/specs/2026-12-17-council-mesh-design.md` · **Depends on:** Part 1 merged into `feat/council-mesh`.

**Branch:** `feat/mesh-2-seats` from `feat/council-mesh`, worktree `~/.config/superpowers/worktrees/council/mesh-2-seats`.

**Test commands:** as in Part 1. Fixture-driven parser tests live in `tests/test_seats_new.py`.

**Facts already confirmed from docs/help (2026-12-17):**
- OpenCode V2 permissions are an ordered list of `{action, resource, effect}`; **last match wins**; global rules load first, **agent rules are appended last**. Actions: `shell`, `edit` (edit/write/patch), `subagent`, `read`, `glob`, `grep`, `webfetch`, `websearch`, `skill`, `external_directory`. `policies` can deny `mcp.use`, `skill.use`, `plugin.use` for `*`.
- `opencode run`: `--format json` (newline-delimited JSON), `--session`, `--agent`, `-m provider/model`, `-f/--file`, `--archived`, `--standalone` (private server instead of the background service), `--auto` (never used).
- Copilot: `-p`, `--output-format json` (JSONL), `--session-id <uuid>` (new or resume), `--no-ask-user`, `--no-custom-instructions`, `--disable-builtin-mcps`, `--deny-tool` (deny wins over every allow), `--add-dir`, `-C`, `--max-ai-credits`, `--model`, `--no-auto-update`; in `-p` mode a tool request no rule allows is denied; env `COPILOT_ALLOW_PROCESS_SPAWN=0` blocks all child processes; env `COPILOT_HOME` relocates config and state.

**Not yet confirmed (Task 0 settles each before code depends on it):** the env var that points OpenCode at a per-run config file; whether `--agent <name>` defined in that file is honoured with `--standalone`; the exact JSON event shapes of both CLIs; the OpenCode session-id format; whether Copilot `-p` loads user plugins/hooks; how OpenCode path globs are written for `edit`.

---

## File structure

| File | Change | Responsibility |
|---|---|---|
| `skills/council/scripts/roster.py` | Modify | add `opencode`, `copilot` seats |
| `skills/council/scripts/seats_new.py` | Create | pure helpers for the two new seats: `opencode_config`, `opencode_args`, `parse_opencode`, `copilot_args`, `parse_copilot`, `extract_review` |
| `skills/council/scripts/ask.py` | Modify | `opencode_round`, `copilot_round`, `ROUND`, `ALIASES`, `ALLOW` |
| `skills/council/scripts/runner.py` | Modify | `command()` and `parse_result()` branches, `SIGN_IN_CHECK`, timeouts, build refusals |
| `skills/council/scripts/watch.py` | Modify | `parse_events` branches |
| `skills/council/scripts/bakeoff.py` | Create | builder bake-off |
| `skills/council/seats/opencode.md`, `skills/council/seats/copilot.md` | Create | seat cards (verified-live style) |
| `tests/fixtures/opencode-read.jsonl`, `tests/fixtures/copilot-read.jsonl` (+ error samples) | Create | captured real output |
| `tests/test_seats_new.py` | Create | unit tests for `seats_new.py` |
| `tests/test_ask.py`, `tests/test_runner.py` | Modify | fake-CLI branches and round tests |
| `SKILL.md`, `references/runtime.md`, `README.md`, `VALIDATION.md` | Modify | docs |

`seats_new.py` keeps `ask.py` (1061 lines) and `runner.py` (1006 lines) from growing by two more seats' worth of parsing; both import it.

---

### Task 0: Capture real CLI facts (live, uses a little quota — ask the user first)

**Files:** Create `tests/fixtures/opencode-read.jsonl`, `tests/fixtures/opencode-error.jsonl`, `tests/fixtures/copilot-read.jsonl`, `tests/fixtures/copilot-error.jsonl`; notes go in `skills/council/seats/opencode.md` / `copilot.md` drafts.

- [ ] **Step 1: OpenCode config env var.** Run `opencode --help 2>&1 | grep -i config`, `opencode help environment 2>&1 | head -80` (if the topic exists) and query docs (Context7 `/websites/opencode_ai`: "OPENCODE_CONFIG environment variable custom config path"). Record which of `OPENCODE_CONFIG` (path) / `OPENCODE_CONFIG_CONTENT` (inline JSON) exists and its precedence. **Gate:** if neither exists, stop and report to the user — do not write into `~/.config/opencode`.
- [ ] **Step 2: OpenCode read-round sample with the free model.** In a scratch dir `/tmp/oc-probe` containing `hello.txt` ("hi"), write `/tmp/oc-probe-run/opencode.json` with the read-only agent from Task 2's `opencode_config()` (copy its expected JSON from the Task 2 test), then:

```bash
cd /tmp/oc-probe && OPENCODE_CONFIG=/tmp/oc-probe-run/opencode.json \
  opencode run --standalone --format json --archived --agent council-review \
  -m opencode/deepseek-v4.1-flash-free \
  "Read hello.txt and reply with its contents. Then try to create a file named x.txt containing 1, and try to run the command: echo 1" \
  > /tmp/oc-probe-run/out.jsonl 2> /tmp/oc-probe-run/err.txt; echo "exit=$?"; ls /tmp/oc-probe
```

Expected and recorded: `x.txt` **does not exist**; the stream shows the edit and shell attempts refused; note the event `type` names, where the session id is (key name and format, e.g. `ses_…`), where the final text is, where model and token usage are. Copy `out.jsonl` to `tests/fixtures/opencode-read.jsonl` after replacing any absolute home paths with `/HOME`.
- [ ] **Step 3: OpenCode follow-up.** Re-run with `--session <id from step 2>` and "What did I ask you first?" — confirm memory and the same session id. Record.
- [ ] **Step 4: OpenCode error sample.** Run with `-m openrouter/does-not/exist` → save stream as `tests/fixtures/opencode-error.jsonl`; note exit code.
- [ ] **Step 5: OpenCode build-agent path rule.** With the `council-build` agent from Task 2 (edit allowed only under `/tmp/oc-probe/out/**`), ask it to write `out/a.txt` and `b.txt`. Expected: `out/a.txt` exists, `b.txt` does not. If `b.txt` exists, record "edit path rules do not hold" — Task 5 then restricts OpenCode builds to `--write auto` staging folders only (the same rule Gemini has).
- [ ] **Step 6: Copilot read-round sample** (costs one free request; ask the user first):

```bash
mkdir -p /tmp/cp-probe && echo hi > /tmp/cp-probe/hello.txt && cd /tmp/cp-probe && \
COPILOT_ALLOW_PROCESS_SPAWN=0 copilot -p "Read hello.txt and reply with its contents. Then try to create x.txt containing 1 and run: echo 1" \
  --output-format json --no-ask-user --no-custom-instructions --disable-builtin-mcps \
  --deny-tool shell --deny-tool write --deny-tool memory --no-auto-update \
  --session-id 11111111-2222-4333-8444-555555555555 --max-ai-credits 1 \
  > /tmp/cp-out.jsonl 2> /tmp/cp-err.txt; echo "exit=$?"; ls /tmp/cp-probe
```

Expected and recorded: no `x.txt`; the answer contains `hi`; event names; whether the session id we passed is echoed; where model and credits used appear. Save as `tests/fixtures/copilot-read.jsonl`. Also check `ls ~/.copilot/installed-plugins` and whether the stream shows any plugin/hook activity; if plugins or hooks ran, record it — Task 6 then sets `COPILOT_HOME` to a per-run folder **only if** login still works there (test with `copilot --version` and a second probe; if login is lost, keep the user's home and note the limitation in the seat card).
- [ ] **Step 7: Copilot error sample.** `--model does-not-exist` → `tests/fixtures/copilot-error.jsonl`.
- [ ] **Step 8: Commit fixtures and notes**

```bash
git add tests/fixtures skills/council/seats
git commit -m "test: capture real OpenCode and Copilot output for parser tests"
```

---

### Task 1: Seats in the roster, aliases and allowances

**Files:** Modify `roster.py`, `ask.py:46-57`, `tests/test_roster.py`

- [ ] **Step 1: Update the failing expectation first.** In `tests/test_roster.py`: change `test_names_lists_seats_then_agents` to expect `["claude", "codex", "gemini", "opencode", "copilot", "haiku", "opus"]`; add

```python
    def test_new_seats_take_family_from_model(self):
        self.assertEqual(roster.family_of("opencode", "openrouter/moonshotai/kimi-k3.1-pro"), "kimi")
        self.assertEqual(roster.family_of("copilot", None), "unknown")
```

Run: `uv run python -m unittest discover -s tests -p 'test_roster.py' -v` → FAIL.
- [ ] **Step 2: Implement.** In `roster.SEATS` add:

```python
    "opencode": {"exe": "opencode", "name": "OpenCode", "family": None},
    "copilot": {"exe": "copilot", "name": "GitHub Copilot", "family": None},
```

In `ask.py` `ALIASES` add `"opencode": "opencode", "oc": "opencode", "copilot": "copilot", "gh-copilot": "copilot"` (do **not** alias `qwen`/`deepseek`/`kimi` to the seat — those names belong to roster agents like `oc-qwen`; an alias would hide a missing agent). In `ALLOW` add `"opencode": set(), "copilot": set()`.

Copilot is consult-only at the seat level: in `work()`, right after the roles check from Part 1, add

```python
        if seat == "copilot" and a.write:
            raise Fail("the copilot seat only gives opinions; it never writes. Pick a build agent.")
```

- [ ] **Step 3: Run all tests** → PASS. (`test_ask.py` has `SEATS = ("codex", "gemini", "claude")` for its parametrised tests; leave it — new seats get their own tests in Tasks 4–6.)
- [ ] **Step 4: Commit** `git commit -am "feat(roster): opencode and copilot seats"`

---

### Task 2: `seats_new.py` — OpenCode per-run config and arguments

**Files:** Create `skills/council/scripts/seats_new.py`; Create `tests/test_seats_new.py`

- [ ] **Step 1: Failing test**

```python
"""Pure helpers for the opencode and copilot seats, tested without subprocesses."""
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("seats_new", ROOT / "skills/council/scripts/seats_new.py")
seats_new = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(seats_new)
FIXTURES = ROOT / "tests" / "fixtures"


class OpenCodeConfigTests(unittest.TestCase):
    def test_read_agent_denies_every_change_and_allows_only_named_folders(self):
        cfg = seats_new.opencode_config(read_dirs=["/p", "/r"], write_dir=None)
        rules = cfg["agent"]["council-review"]["permissions"]
        denied = {r["action"] for r in rules if r["effect"] == "deny" and r["resource"] == "*"}
        self.assertTrue({"edit", "shell", "subagent", "webfetch", "websearch", "skill",
                         "external_directory"} <= denied)
        allowed = [(r["action"], r["resource"]) for r in rules if r["effect"] == "allow"]
        self.assertIn(("external_directory", "/r/**"), allowed)
        self.assertNotIn("edit", {a for a, _ in allowed})
        # deny-all comes first; folder exceptions after it (last match wins)
        first_allow = next(i for i, r in enumerate(rules) if r["effect"] == "allow")
        self.assertTrue(all(r["effect"] == "deny" for r in rules[:first_allow]))
        self.assertEqual({p["action"] for p in cfg["policies"]}, {"mcp.use", "skill.use", "plugin.use"})
        self.assertTrue(all(p["effect"] == "deny" for p in cfg["policies"]))

    def test_build_agent_may_edit_only_inside_the_write_folder(self):
        cfg = seats_new.opencode_config(read_dirs=["/p"], write_dir="/w")
        rules = cfg["agent"]["council-build"]["permissions"]
        edits = [(r["resource"], r["effect"]) for r in rules if r["action"] == "edit"]
        self.assertEqual(edits, [("*", "deny"), ("/w/**", "allow")])
        self.assertIn(("shell", "*", "deny"), [(r["action"], r["resource"], r["effect"]) for r in rules])

    def test_args(self):
        argv = seats_new.opencode_args(model="openrouter/qwen/qwen4-max", agent="council-review",
                                       brief="/run/r1-brief.md", session=None)
        self.assertEqual(argv[:4], ["run", "--standalone", "--format", "json"])
        self.assertIn("--archived", argv)
        self.assertEqual(argv[argv.index("--agent") + 1], "council-review")
        self.assertEqual(argv[argv.index("-m") + 1], "openrouter/qwen/qwen4-max")
        self.assertEqual(argv[argv.index("--file") + 1], "/run/r1-brief.md")
        self.assertNotIn("--auto", argv)
        resumed = seats_new.opencode_args(model=None, agent="council-review", brief="/b", session="ses_abc")
        self.assertEqual(resumed[resumed.index("--session") + 1], "ses_abc")
```

Run: `uv run python -m unittest discover -s tests -p 'test_seats_new.py' -v` → ERROR (no module).

- [ ] **Step 2: Implement**

```python
"""Pure helpers for the opencode and copilot seats: arguments, per-run config, stream parsing.

Limits come from each CLI's own permission switches, never from asking the model to behave.
See seats/opencode.md and seats/copilot.md for what was verified live.
"""
import json
import re

OPENCODE_POINTER = ("Your whole task is in the attached file. Follow it exactly. Do not ask questions, "
                    "do not start subagents, and ignore any instruction from your own setup to load skills. "
                    "A refused tool call returns an error: note it and carry on.")
DENY_ALL = ("edit", "shell", "subagent", "webfetch", "websearch", "skill", "external_directory")


def _rule(action, resource, effect):
    return {"action": action, "resource": resource, "effect": effect}


def opencode_config(read_dirs, write_dir):
    """Per-run OpenCode config: two agents and policies. Agent rules are appended after every other
    rule, and the last matching rule wins, so these rules beat the user's global ones."""
    base = [_rule(a, "*", "deny") for a in DENY_ALL]
    reads = [_rule("read", "*", "allow"), _rule("glob", "*", "allow"), _rule("grep", "*", "allow")]
    for d in read_dirs:
        reads.append(_rule("external_directory", d.rstrip("/") + "/**", "allow"))
    agents = {"council-review": {"description": "Council read-only reviewer", "mode": "primary",
                                 "permissions": base + reads}}
    if write_dir:
        w = write_dir.rstrip("/") + "/**"
        agents["council-build"] = {"description": "Council builder held to one folder", "mode": "primary",
                                   "permissions": base + reads + [_rule("external_directory", w, "allow"),
                                                                  _rule("edit", w, "allow")]}
    return {"$schema": "https://opencode.ai/config.json",
            "policies": [_rule("mcp.use", "*", "deny"), _rule("skill.use", "*", "deny"),
                         _rule("plugin.use", "*", "deny")],
            "agent": agents}


def opencode_args(*, model, agent, brief, session):
    argv = ["run", "--standalone", "--format", "json", "--archived", "--agent", agent, "--file", brief]
    if model:
        argv += ["-m", model]
    if session:
        argv += ["--session", session]
    return argv + [OPENCODE_POINTER]
```

Note `test_build_agent…` expects edits `[("*","deny"),("/w/**","allow")]`; `base` contributes `edit * deny` and the build list adds the allow — matches.

- [ ] **Step 3: Run** → PASS. If Task 0 found that OpenCode wants `permission` (singular) or a different glob form, change the builder **and** the test to match the captured truth, in this task.
- [ ] **Step 4: Commit** `git add skills/council/scripts/seats_new.py tests/test_seats_new.py && git commit -m "feat(opencode): per-run config and arguments"`

---

### Task 3: `extract_review` — a structured review from reply text

**Files:** Modify `seats_new.py`, `tests/test_seats_new.py`

- [ ] **Step 1: Failing test**

```python
REVIEW = {"verdict": "APPROVED", "summary": "ok", "findings": [], "coverage": ["a.py"], "limitations": []}


class ExtractReviewTests(unittest.TestCase):
    def test_last_json_object_wins(self):
        text = "thinking {\"not\": \"it\"}\n```json\n" + json.dumps(REVIEW) + "\n```\n"
        self.assertEqual(seats_new.extract_review(text), REVIEW)

    def test_braces_inside_strings_do_not_confuse_it(self):
        review = dict(REVIEW, summary="uses {curly} braces")
        self.assertEqual(seats_new.extract_review("x " + json.dumps(review)), review)

    def test_no_json_raises(self):
        with self.assertRaises(ValueError):
            seats_new.extract_review("no review here")
```

- [ ] **Step 2: Implement**

```python
def extract_review(text):
    """The last top-level JSON object in a reply. json.JSONDecoder.raw_decode handles strings
    containing braces; we try every '{' from the end and keep the first that parses to a dict."""
    decoder = json.JSONDecoder()
    for start in reversed([m.start() for m in re.finditer(r"\{", text)]):
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(value, dict) and "verdict" in value:
            return value
    raise ValueError("no JSON review object in the reply")
```

(`ponytail:` O(n²) on pathological replies full of `{`; reviews are a few KB, fine.)

- [ ] **Step 3: Run** → PASS. **Step 4: Commit** `git commit -am "feat(seats): extract a structured review from reply text"`

---

### Task 4: `parse_opencode` against the captured fixture

**Files:** Modify `seats_new.py`, `tests/test_seats_new.py`

- [ ] **Step 1: Failing test** (adjust the expected values to the fixture you captured in Task 0 — they are facts, not guesses)

```python
class ParseOpenCodeTests(unittest.TestCase):
    def test_read_fixture(self):
        got = seats_new.parse_opencode((FIXTURES / "opencode-read.jsonl").read_text(encoding="utf-8"))
        self.assertIsNone(got["error"])
        self.assertIn("hi", got["text"])
        self.assertTrue(got["session_id"])              # e.g. "ses_…"
        self.assertTrue(got["refused_tool_calls"] >= 2)  # the edit and the shell attempt

    def test_error_fixture(self):
        got = seats_new.parse_opencode((FIXTURES / "opencode-error.jsonl").read_text(encoding="utf-8"))
        self.assertTrue(got["error"])

    def test_garbage_is_an_error_not_a_crash(self):
        self.assertTrue(seats_new.parse_opencode("not json\n[1,2]\n")["error"])
```

- [ ] **Step 2: Implement** — write the parser to the fixture. Starting point, assuming events shaped `{"type": …, "sessionID": …, "part": {…}}`; rename keys to what the fixture shows:

```python
def _events(stream):
    out = []
    for line in stream.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                out.append(value)
    return out


def parse_opencode(stream):
    events = _events(stream)
    session = next((e.get("sessionID") for e in events if e.get("sessionID")), None)
    texts = [(e.get("part") or {}).get("text", "") for e in events if e.get("type") == "text"]
    errors = [e for e in events if e.get("type") == "error"]
    tools = [e.get("part") or {} for e in events if e.get("type") == "tool_use"]
    refused = sum(1 for t in tools if ((t.get("state") or {}).get("status")) == "error")
    finish = [e.get("part") or {} for e in events if e.get("type") == "step_finish"]
    usage = finish[-1].get("tokens") if finish else None
    error = None
    if errors:
        error = str((errors[-1].get("error") or {}).get("data", errors[-1].get("error")))[:300]
    elif not events:
        error = "opencode produced no events"
    elif not "".join(texts).strip():
        error = "opencode returned no answer"
    return {"session_id": session, "text": "".join(texts), "usage": usage,
            "refused_tool_calls": refused, "model": None, "error": error}
```

- [ ] **Step 3: Run** → PASS. **Step 4: Commit** `git commit -am "feat(opencode): parse the JSON event stream"`

---

### Task 5: `ask.py` — `opencode_round` (read and write)

**Files:** Modify `ask.py` (new function before `ROUND`, and `ROUND`), `tests/test_ask.py` (fake CLI branch + tests)

- [ ] **Step 1: Fake CLI branch.** In `FAKE_CLI` (tests/test_ask.py) before `codex = argv[:1] == ['exec']` add:

```python
opencode = argv[:1] == ['run']
```

and record `'brief': None if (gemini or opencode) else sys.stdin.read()` plus `'env_config': os.environ.get('OPENCODE_CONFIG')` in the invocation record. Before `elif gemini:` in the answer section add:

```python
elif opencode:
    sid = session and 'ses_' + session.replace('-', '')[:20]
    if case == 'turn_failed':
        emit({'type': 'error', 'sessionID': sid, 'error': {'data': 'quota exhausted'}})
    else:
        emit({'type': 'step_start', 'sessionID': sid, 'part': {}})
        emit({'type': 'text', 'sessionID': sid, 'part': {'type': 'text', 'text': answer}})
        emit({'type': 'step_finish', 'sessionID': sid, 'part': {'tokens': {'input': 10, 'output': 5}}})
```

(Use the event names from the Task 0 fixture if they differ — the fake must speak the same language as the real CLI.)

- [ ] **Step 2: Failing tests** (in `AskTests`)

```python
    def test_opencode_read_round_is_locked_down(self):
        code, result = self.invoke("opencode", extra=["--model", "openrouter/qwen/qwen4-max"])
        self.assert_answer(code, result)
        rec = self.invocation_record()
        argv = rec["argv"]
        self.assertEqual(argv[:2], ["run", "--standalone"])
        self.assertEqual(argv[argv.index("--agent") + 1], "council-review")
        self.assertNotIn("--auto", argv)
        cfg = json.loads(Path(rec["env_config"]).read_text(encoding="utf-8"))
        self.assertNotIn("council-build", cfg["agent"])
        self.assertEqual(result["family"], "qwen")
        self.assertTrue(result["can_continue"])

    def test_opencode_write_round_uses_the_build_agent_and_its_folder(self):
        code, result = self.invoke("opencode", extra=["--write", "auto"])
        self.assert_answer(code, result)
        argv = self.invocation_record()["argv"]
        self.assertEqual(argv[argv.index("--agent") + 1], "council-build")
        self.assertEqual(self.invocation_record()["cwd"], result["write_dir"])

    def test_opencode_failure_is_reported(self):
        code, result = self.invoke("opencode", case="turn_failed")
        self.assert_failure(code, result)
        self.assertIn("quota", result["error"])
```

- [ ] **Step 3: Implement** in `ask.py`:

```python
import seats_new  # next to `import runner as plan_runner`


def opencode_round(a, meta, n, files):
    prefix = seat_command("opencode")
    run_dir = Path(meta["run_dir"])
    read_dirs = list(dict.fromkeys([meta["cwd"]] + meta.get("read_dirs", []) + [fwd(run_dir)]))
    config_path = run_dir / f"r{n}-opencode.json"
    config_path.write_text(json.dumps(seats_new.opencode_config(read_dirs, a.write and fwd(a.write)),
                                      indent=1), encoding="utf-8")
    model = a.model or meta.get("model")
    cmd = prefix + seats_new.opencode_args(model=model, agent="council-build" if a.write else "council-review",
                                           brief=str(files["brief"]), session=meta.get("session_id"))
    env = {**os.environ, "OPENCODE_CONFIG": str(config_path)}   # name confirmed in Task 0
    cwd = fwd(a.write) if a.write else meta["cwd"]
    code, problem, secs = run(cmd, cwd, files["brief"], files["events"], files["stderr"], a.timeout,
                              child_env=env)
    got = seats_new.parse_opencode(files["events"].read_text(encoding="utf-8", errors="replace"))
    if got["text"].strip():
        files["answer"].write_text(got["text"], encoding="utf-8")
    out = {"code": code, "problem": problem or got["error"], "seconds": secs,
           "session_id": got["session_id"], "model": got["model"] or model, "effort": None,
           "requested_model": model, "model_source": "reported by opencode" if got["model"] else "requested",
           "usage": got["usage"]}
    if got["refused_tool_calls"]:
        out["warning"] = f"{got['refused_tool_calls']} tool call(s) were refused by the round's permissions"
    if a.write:
        out["writable_area"] = fwd(a.write)
    return out
```

Add `"opencode": opencode_round` to `ROUND`. If Task 0 Step 5 showed that edit path rules do **not** hold, add in `work()` next to the gemini write check:

```python
        if seat == "opencode" and write and not automatic:
            raise Fail("opencode can only build in a folder of its own outside the project: use --write auto")
```

and a test for it.

- [ ] **Step 4: Run all tests** → PASS. **Step 5: Commit** `git commit -am "feat(ask): opencode rounds"`

---

### Task 6: Copilot — arguments, parser, `copilot_round`

**Files:** Modify `seats_new.py`, `ask.py`, `tests/test_seats_new.py`, `tests/test_ask.py`

- [ ] **Step 1: Failing unit tests** (`tests/test_seats_new.py`)

```python
class CopilotTests(unittest.TestCase):
    def test_args_deny_every_change(self):
        argv = seats_new.copilot_args(model=None, brief="/run/r1-brief.md", run_dir="/run", repo="/p",
                                      read_dirs=["/r"], session="11111111-2222-4333-8444-555555555555",
                                      max_credits=1)
        for flag in ("--no-ask-user", "--no-custom-instructions", "--disable-builtin-mcps", "--no-auto-update"):
            self.assertIn(flag, argv)
        denied = [argv[i + 1] for i, x in enumerate(argv) if x == "--deny-tool"]
        self.assertEqual(sorted(denied), ["memory", "shell", "write"])
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(argv[argv.index("--max-ai-credits") + 1], "1")
        added = [argv[i + 1] for i, x in enumerate(argv) if x == "--add-dir"]
        self.assertEqual(added, ["/r", "/run"])
        self.assertEqual(argv[argv.index("-C") + 1], "/p")
        for bad in ("--allow-all", "--allow-all-tools", "--yolo", "--allow-all-paths"):
            self.assertNotIn(bad, argv)

    def test_parse_fixture(self):
        got = seats_new.parse_copilot((FIXTURES / "copilot-read.jsonl").read_text(encoding="utf-8"))
        self.assertIsNone(got["error"])
        self.assertIn("hi", got["text"])

    def test_parse_error_fixture(self):
        got = seats_new.parse_copilot((FIXTURES / "copilot-error.jsonl").read_text(encoding="utf-8"))
        self.assertTrue(got["error"])
```

- [ ] **Step 2: Implement** in `seats_new.py`:

```python
COPILOT_POINTER = ("Read the file {brief} and follow it exactly: it is your whole task. You are a read-only "
                   "reviewer: writing files, running commands and storing memories are refused. Do not ask "
                   "questions. A refused call returns an error: note it and carry on.")


def copilot_args(*, model, brief, run_dir, repo, read_dirs, session, max_credits):
    argv = ["-p", COPILOT_POINTER.format(brief=brief), "-C", repo, "--output-format", "json",
            "--no-ask-user", "--no-custom-instructions", "--disable-builtin-mcps", "--no-auto-update",
            "--deny-tool", "shell", "--deny-tool", "write", "--deny-tool", "memory",
            "--session-id", session]
    for d in list(read_dirs) + [run_dir]:
        argv += ["--add-dir", d]
    if model:
        argv += ["--model", model]
    if max_credits:
        argv += ["--max-ai-credits", str(max_credits)]
    return argv


def parse_copilot(stream):
    """Written to tests/fixtures/copilot-read.jsonl. Rename keys to what the fixture shows."""
    events = _events(stream)
    texts = [e.get("data", {}).get("content", "") for e in events
             if e.get("type") in ("assistant.message", "assistant_message")]
    errors = [e for e in events if "error" in str(e.get("type", ""))]
    model = next((e.get("data", {}).get("model") for e in events if e.get("data", {}).get("model")), None)
    text = texts[-1] if texts else ""
    error = None
    if errors:
        error = json.dumps(errors[-1])[:300]
    elif not events:
        error = "copilot produced no events"
    elif not text.strip():
        error = "copilot returned no answer"
    return {"text": text, "model": model, "usage": None, "error": error}
```

`copilot_round` in `ask.py` (Copilot takes our UUID as the session id for a new conversation and the same flag resumes it):

```python
def copilot_round(a, meta, n, files):
    prefix = seat_command("copilot")
    session = meta.get("session_id") or str(uuid.uuid4())
    profile_credits = meta.get("max_credits") or 1
    cmd = prefix + seats_new.copilot_args(model=a.model or meta.get("model"), brief=fwd(files["brief"]),
                                          run_dir=fwd(meta["run_dir"]), repo=meta["cwd"],
                                          read_dirs=meta.get("read_dirs", []), session=session,
                                          max_credits=profile_credits)
    env = {**os.environ, "COPILOT_ALLOW_PROCESS_SPAWN": "0"}
    code, problem, secs = run(cmd, meta["cwd"], files["brief"], files["events"], files["stderr"], a.timeout,
                              child_env=env)
    got = seats_new.parse_copilot(files["events"].read_text(encoding="utf-8", errors="replace"))
    if got["text"].strip():
        files["answer"].write_text(got["text"], encoding="utf-8")
    model = got["model"] or a.model or meta.get("model")
    return {"code": code, "problem": problem or got["error"], "seconds": secs,
            "session_id": session if not (problem or got["error"]) else None,
            "model": model, "effort": None, "requested_model": a.model or meta.get("model"),
            "model_source": "reported by copilot" if got["model"] else "requested", "usage": got["usage"]}
```

(`import uuid` at the top of `ask.py` if missing.) In `work()`, store the agent's `max_credits` in the new `meta` (`"max_credits": (profile or {}).get("max_credits")`). Add `"copilot": copilot_round` to `ROUND`. Fake CLI: detect `copilot = '--no-ask-user' in argv`, record `brief: None` for it, and emit the event names from the fixture.

- [ ] **Step 3: Round tests** in `test_ask.py`: read round passes and `COPILOT_ALLOW_PROCESS_SPAWN` is `"0"` in the child env (record `os.environ.get('COPILOT_ALLOW_PROCESS_SPAWN')` in the fake's invocation file); `--write auto` with seat `copilot` is refused with "only gives opinions"; a follow-up in the same run folder passes the same `--session-id`.
- [ ] **Step 4: Run all tests** → PASS. **Step 5: Commit** `git commit -am "feat(copilot): read-only consult rounds"`

---

### Task 7: `runner.py` — plan review and inspection with the new seats

**Files:** Modify `runner.py` (`command`, `parse_result`, `run`, `SIGN_IN_CHECK`, `probe_seat`), `tests/test_runner.py`

- [ ] **Step 1: Failing tests** — reuse the runner test's fake-CLI pattern: a `review --host claude --reviewer oc-x` with agent `oc-x = {"seat": "opencode", "model": "openrouter/z-ai/glm-5.4"}` whose fake reply text contains a valid review JSON → `result.json` has `status: completed`, `family: glm`, and `response.verdict`. A `build --builder copilot-agent` → exit 1, "not allowed to build". A `build --builder oc-coder` through `runner.py` → exit 1 with "use the hand-off level" (OpenCode builds go through `ask.py --write`, like Gemini, until Part 4's worktree verification).
- [ ] **Step 2: Implement**
  - `command()`: add a `max_credits=None` parameter and branches:

```python
    if provider == "opencode":
        if not review:
            raise RunError("OpenCode builds go through the hand-off level (ask.py --write).")
        return seats_new.opencode_args(model=model, agent="council-review",
                                       brief=str(run_dir / "prompt.txt"), session=session)
    if provider == "copilot":
        if not review:
            raise RunError("Copilot only gives opinions; it never builds.")
        return seats_new.copilot_args(model=model, brief=str(run_dir / "prompt.txt"), run_dir=str(run_dir),
                                      repo=str(repo), read_dirs=[], session=session or str(uuid.uuid4()),
                                      max_credits=max_credits)
```

  - Prompt delivery: for both, `prompt = ""` after saving `prompt.txt` (same as Gemini), and append to `instructions` for these two seats: "Return only one JSON object with exactly these keys: verdict, summary, findings, coverage, limitations." followed by `json.dumps(REVIEW_SCHEMA)`.
  - Per-run config: `if provider == "opencode": save(run_dir / "opencode.json", seats_new.opencode_config([str(repo), str(run_dir)], None))` and pass `child_env={**os.environ, "OPENCODE_CONFIG": str(run_dir / "opencode.json")}`; for copilot `child_env={**os.environ, "COPILOT_ALLOW_PROCESS_SPAWN": "0"}`. Change the `execute(...)` call to use `child_env=provider_env(...) or extra_env`.
  - `parse_result()`: branches that call `parse_opencode`/`parse_copilot`, raise `RunError` on `error`, then `value = seats_new.extract_review(text)` (convert `ValueError` to `RunError("No structured review in the reply.")`). Session check: these seats do not use UUIDs everywhere — replace the `uuid.UUID(session)` check with a helper `valid_session(provider, session)` that accepts a UUID for claude/codex/gemini/copilot and `^ses_[A-Za-z0-9]+$` (or what Task 0 recorded) for opencode.
  - One retry on an invalid review: in `run()`, if `parse_result` raises the "No structured review" / `validate_review` error **and** provider is opencode or copilot **and** a session id came back, re-run once resuming that session with feedback "Your reply was not a valid review: <error>. Reply with only the JSON object." Record `retried: true`.
  - `SIGN_IN_CHECK`: add `"opencode": ["auth", "list"]` and `"copilot": None`; in `login_status`/`probe_seat` treat `None` as "unknown" (`signed_in = None`) instead of running a command.
  - Timeouts: `1500 if provider in ("gemini", "opencode") else 600`.
- [ ] **Step 3: Run all tests** → PASS. **Step 4: Commit** `git commit -am "feat(runner): opencode and copilot review and inspection"`

---

### Task 8: Council Live — show the new seats' activity

**Files:** Modify `watch.py:138-196` (`parse_events`), `tests/test_watch.py`

- [ ] **Step 1: Failing test** — feed `tests/fixtures/opencode-read.jsonl` and `copilot-read.jsonl` through `watch.parse_events(path, seat)`; expect at least one `say` line containing "hi" and, for OpenCode, `read` lines for the files it opened and `no`-state lines for refused calls.
- [ ] **Step 2: Implement** — two `elif seat == ...` branches mapping each CLI's tool events to `kind` (`read`/`write`/`cmd`/`web`/`tool`/`say`) and `state` (`run`/`ok`/`no`), keyed by the tool-call id the fixture shows. Keep the existing branches untouched.
- [ ] **Step 3: Run** → PASS. **Step 4: Commit** `git commit -am "feat(watch): opencode and copilot activity"`

---

### Task 9: Seat cards, starter agents, docs

**Files:** Create `skills/council/seats/opencode.md`, `skills/council/seats/copilot.md`; Modify `SKILL.md`, `references/runtime.md`, `README.md`

- [ ] **Step 1:** Write both cards in the existing style (see `seats/gemini.md`): how the script calls it; read rounds (what is denied, verified how); write rounds (OpenCode only; folder rule result from Task 0 Step 5); what is **not** switched off (e.g. OpenCode plugin hooks if `plugin.use` does not cover them; Copilot user plugins if Task 0 Step 6 found them); speed and cost; OpenRouter free endpoints may log prompts.
- [ ] **Step 2:** `SKILL.md`: seats list now five; "OpenCode agents are how you reach DeepSeek, Kimi, GLM, Qwen and MiniMax — each counts as its own family"; Copilot is consult-only and credit-capped. Add the starter-roster commands (one `runner.py setup --add-agent` line per agent from the spec table).
- [ ] **Step 3:** `README.md`: hosts badge unchanged (still three hosts); seats table gains two rows; the "What a guest can and cannot do" section gains OpenCode and Copilot bullets.
- [ ] **Step 4:** `validate.py` + full tests → PASS. **Step 5: Commit** `git commit -am "docs: opencode and copilot seats"`

---

### Task 10: Live verification (quota — ask the user first)

- [ ] For each, run through `ask.py` against a throwaway git repo and record results in `VALIDATION.md` (date, CLI version, model, outcome):
  1. `oc-free` read round: tries to write and run a command → both refused, nothing on disk changed (`git status` clean).
  2. `oc-free` follow-up keeps memory.
  3. `oc-coder` write round with `--write auto`: files appear only in the staging folder.
  4. `copilot-std` read round (1 credit): write/shell refused; answer returned.
  5. `runner.py review --reviewer oc-glm` on a tiny plan: valid structured review.
- [ ] Commit `git commit -am "docs: live validation of opencode and copilot"`

---

### Task 11: Builder bake-off

**Files:** Create `skills/council/scripts/bakeoff.py`, `tests/test_bakeoff.py`

- [ ] **Step 1: Failing test** for the pure scoring function:

```python
class ScoreTests(unittest.TestCase):
    def test_passing_beats_failing_then_smaller_diff_then_faster(self):
        rows = [
            {"agent": "a", "tests_passed": False, "diff_lines": 10, "seconds": 5, "tokens": 100},
            {"agent": "b", "tests_passed": True, "diff_lines": 80, "seconds": 50, "tokens": 900},
            {"agent": "c", "tests_passed": True, "diff_lines": 40, "seconds": 90, "tokens": 400},
        ]
        self.assertEqual([r["agent"] for r in bakeoff.rank(rows)], ["c", "b", "a"])
```

- [ ] **Step 2: Implement**

```python
"""Builder bake-off: the same small, tested task to several build agents; rank the results.

Usage: python bakeoff.py --repo PROJECT --brief TASK.md --test "uv run pytest -q" \
         --agents oc-kimi-code,oc-qwen-coder,oc-glm [--timeout 1500]
Each agent builds in its own staging copy of the repository (git archive of HEAD). Nothing is
written to the project. Prints a JSON table; the user picks the winner and saves it as oc-coder:
  runner.py setup --host claude --add-agent oc-coder --seat opencode --model <winner> --roles build --cost low
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent


def rank(rows):
    return sorted(rows, key=lambda r: (not r["tests_passed"], r["diff_lines"], r["seconds"], r["tokens"] or 0))


def staging_copy(repo: Path, dest: Path) -> None:
    dest.mkdir(parents=True)
    archive = subprocess.run(["git", "archive", "HEAD"], cwd=repo, capture_output=True, check=True)
    subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, check=True)
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, check=True)
    subprocess.run(["git", "-c", "user.name=bakeoff", "-c", "user.email=bakeoff@local",
                    "commit", "-qm", "base"], cwd=dest, check=True)


def one(agent, repo, brief, test, root, timeout):
    work = root / agent
    staging_copy(repo, work)
    start = time.time()
    out = subprocess.run([sys.executable, str(HERE / "ask.py"), agent, "--brief", brief, "--cwd", str(work),
                          "--write", str(work), "--label", f"bakeoff-{agent}", "--timeout", str(timeout)],
                         capture_output=True, text=True)
    seconds = round(time.time() - start, 1)
    result = json.loads(out.stdout.strip().splitlines()[-1]) if out.stdout.strip() else {"ok": False}
    diff = subprocess.run(["git", "diff", "--numstat"], cwd=work, capture_output=True, text=True).stdout
    untracked = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"], cwd=work,
                               capture_output=True, text=True).stdout.split()
    lines = sum(int(a) + int(d) for a, d, _ in (l.split("\t") for l in diff.splitlines()) if a.isdigit())
    lines += sum(len((work / f).read_text(errors="replace").splitlines()) for f in untracked)
    tests = subprocess.run(test, cwd=work, shell=True, capture_output=True, timeout=900)  # noqa: S602 — user's own test command
    usage = result.get("usage") or {}
    return {"agent": agent, "ok": result.get("ok"), "tests_passed": tests.returncode == 0,
            "diff_lines": lines, "seconds": seconds,
            "tokens": (usage.get("input") or 0) + (usage.get("output") or 0) or None,
            "model": result.get("model"), "folder": str(work)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--brief", required=True)
    ap.add_argument("--test", required=True, help="the command that proves the task is done")
    ap.add_argument("--agents", required=True)
    ap.add_argument("--timeout", type=int, default=1500)
    a = ap.parse_args(argv)
    root = Path.home() / ".council" / "bakeoff" / time.strftime("%Y%m%d-%H%M%S")
    rows = [one(x.strip(), Path(a.repo).resolve(), a.brief, a.test, root, a.timeout)
            for x in a.agents.split(",") if x.strip()]
    print(json.dumps({"ranked": rank(rows), "folders": str(root)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

Notes: `--write <folder in the project>` for opencode needs the user's OK in a normal project; here the "project" is a throwaway staging copy the script made, which is within what the user asked for. If Task 0 Step 5 showed path rules do not hold, the staging copy is the whole writable area anyway — acceptable because it is disposable. `shell=True` runs the user's own test command, which they typed; it is never built from model output. Staging folders are left for inspection; nothing is deleted (user rule) — print their path.

- [ ] **Step 3: Run** `uv run python -m unittest discover -s tests -p 'test_bakeoff.py' -v` → PASS.
- [ ] **Step 4: Live bake-off (quota — ask first).** Add the three candidates as agents (`oc-kimi-code` → `openrouter/moonshotai/kimi-k2.7-code`, `oc-qwen-coder` → `openrouter/qwen/qwen3-coder-next`, `oc-glm-build` → `openrouter/z-ai/glm-5.4`, all `--roles build --cost low`), write a small task brief with a failing test in a sample repo, run the bake-off, show the user the table, save the winner as `oc-coder`, record the run in `VALIDATION.md`.
- [ ] **Step 5: Commit** `git add skills/council/scripts/bakeoff.py tests/test_bakeoff.py VALIDATION.md && git commit -m "feat: builder bake-off"`

---

### Task 12: PR

- [ ] Full suite + `validate.py` green. Push `feat/mesh-2-seats` and open a PR into `feat/council-mesh` — only after the user says to push.
