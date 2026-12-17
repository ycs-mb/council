# Mesh Part 1 — Profiles and the Global Roster — Implementation Plan

> **For agentic workers:** REQUIRED: Use superpowers:subagent-driven-development (if subagents available) or superpowers:executing-plans to implement this plan. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let any place that takes a seat name (`ask.py <seat>`, `runner.py --reviewer/--builder/--inspector/--provider`) also take a named agent from a global roster, and compare model *families* instead of seat names.

**Architecture:** A new focused module `skills/council/scripts/roster.py` owns seats, families and the roster (pure functions over the config dict). `runner.py` and `ask.py` resolve names through it; seat-specific launch code is unchanged. For the three existing seats a seat's family is its own name, so every existing behaviour and test is preserved.

**Tech Stack:** Python 3.10+ stdlib only, `unittest`, fake-CLI subprocess tests (existing pattern).

**Spec:** `docs/superpowers/specs/2026-12-17-council-mesh-design.md`

**Branch:** `feat/mesh-1-profiles` from `feat/council-mesh`, worktree `~/.config/superpowers/worktrees/council/mesh-1-profiles`.

**Test commands** (run from the worktree root):
- one file: `uv run python -m unittest discover -s tests -p 'test_roster.py' -v`
- all: `uv run --with 'PyYAML>=6.0,<7' python scripts/validate.py && uv run python -m unittest discover -s tests`
- Baseline before starting: 157 tests, OK (1 skipped).

---

## File structure

| File | Change | Responsibility |
|---|---|---|
| `skills/council/scripts/roster.py` | Create | `SEATS`, `VENDOR_FAMILY`, `family_of`, `agents`, `resolve`, `validate_agent`, `add_agent`, `remove_agent`, `names` |
| `skills/council/scripts/runner.py` | Modify | import roster; `PROVIDERS`/`EXECUTABLE` derived from `roster.SEATS`; family comparisons in `resolve_roles` and `run`; agent names accepted by `--reviewer/--builder/--inspector/--provider`; `setup --add-agent/--remove-agent`; new `agents` mode |
| `skills/council/scripts/ask.py` | Modify | `EXE`/`NAMES` from `roster.SEATS`; positional `seat` accepts an agent name; model/effort defaults from the agent; `meta` records `agent` and `family`; `same_family` compares families; build role enforced |
| `skills/council/scripts/challenge.py` | Modify | `NAMES` from `roster.SEATS` |
| `tests/test_roster.py` | Create | unit tests for roster |
| `tests/test_ask.py`, `tests/test_runner.py` | Modify | add agent-name cases |
| `skills/council/SKILL.md`, `skills/council/references/runtime.md`, `README.md` | Modify | document agents |

---

### Task 1: `roster.py` — seats and families

**Files:**
- Create: `skills/council/scripts/roster.py`
- Test: `tests/test_roster.py`

- [ ] **Step 1: Write the failing test**

```python
"""Unit tests for the agent roster: no subprocesses, no model calls."""
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("roster", ROOT / "skills/council/scripts/roster.py")
roster = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(roster)


class FamilyTests(unittest.TestCase):
    def test_single_family_seats_are_their_own_family(self):
        for seat in ("claude", "codex", "gemini"):
            self.assertEqual(roster.family_of(seat), seat)
            self.assertEqual(roster.family_of(seat, "anything/else"), seat)

    def test_multi_family_seat_takes_family_from_model_prefix(self):
        cases = {
            "openrouter/deepseek/deepseek-v4-pro": "deepseek",
            "openrouter/moonshotai/kimi-k3.1-pro": "kimi",
            "openrouter/z-ai/glm-5.4": "glm",
            "openrouter/qwen/qwen4-max": "qwen",
            "openrouter/minimax/minimax-m4": "minimax",
            "openrouter/~deepseek/deepseek-pro-latest": "deepseek",
            "openrouter/anthropic/claude-sonnet-5-5": "claude",
            "openrouter/openai/gpt-6": "codex",
            "openrouter/google/gemini-3.1-pro-preview": "gemini",
            "opencode/deepseek-v4.1-flash-free": "deepseek",
            "anthropic/claude-haiku": "claude",
            "gpt-6-luna": "codex",
            "claude-sonnet-5-5": "claude",
            "mystery/thing-1": "mystery",
        }
        for model, family in cases.items():
            with self.subTest(model=model):
                self.assertEqual(roster.family_of("multi", model), family)

    def test_multi_family_seat_without_model_is_unknown(self):
        self.assertEqual(roster.family_of("multi", None), "unknown")


if __name__ == "__main__":
    unittest.main()
```

Note: `"multi"` is a test-only stand-in for a seat whose `family` is `None`. Part 2 adds the real ones (`opencode`, `copilot`). To make it resolvable, the test patches it in; add this at the top of `FamilyTests`:

```python
    def setUp(self):
        patcher = patch.dict(roster.SEATS, {"multi": {"exe": "multi", "name": "Multi", "family": None}})
        patcher.start()
        self.addCleanup(patcher.stop)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run python -m unittest discover -s tests -p 'test_roster.py' -v`
Expected: FAIL / ERROR — `roster.py` does not exist.

- [ ] **Step 3: Write minimal implementation**

`skills/council/scripts/roster.py`:

```python
"""Seats, model families and the user's roster of named agents.

A seat is one CLI Council can drive. An agent is a name in the roster that expands to a seat plus
a model, effort and what the agent is for. A family is who trained the model: every "must be
another family" rule compares families, never seat names. Pure functions over the config dict.
"""
import re

# family None: the seat runs models from many families; the family comes from the model id.
SEATS = {
    "claude": {"exe": "claude", "name": "Claude Code", "family": "claude"},
    "codex": {"exe": "codex", "name": "Codex", "family": "codex"},
    "gemini": {"exe": "agy", "name": "Antigravity (Gemini)", "family": "gemini"},
}

# First path part of a model id (after an "openrouter/" or "opencode/" router prefix) -> family.
VENDOR_FAMILY = {
    "anthropic": "claude", "claude": "claude",
    "openai": "codex", "gpt": "codex",
    "google": "gemini", "gemini": "gemini",
    "deepseek": "deepseek", "moonshotai": "kimi", "kimi": "kimi",
    "z-ai": "glm", "glm": "glm", "qwen": "qwen", "minimax": "minimax",
}
ROUTERS = ("openrouter", "opencode")


def family_of(seat: str, model: str | None = None) -> str:
    fixed = SEATS[seat]["family"]
    if fixed:
        return fixed
    parts = [p for p in (x.lstrip("~") for x in (model or "").strip().lower().split("/")) if p]
    if parts and parts[0] in ROUTERS:
        parts = parts[1:]
    if not parts:
        return "unknown"
    # "vendor/model" names the vendor; a bare "model-name" starts with it ("gpt-6", "claude-…").
    vendor = parts[0] if len(parts) > 1 else re.split(r"[-_.]", parts[0])[0]
    return VENDOR_FAMILY.get(vendor, vendor) if vendor else "unknown"
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run python -m unittest discover -s tests -p 'test_roster.py' -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add skills/council/scripts/roster.py tests/test_roster.py
git commit -m "feat(roster): seats and model families"
```

---

### Task 2: `roster.py` — reading, resolving and validating agents

**Files:**
- Modify: `skills/council/scripts/roster.py`
- Test: `tests/test_roster.py`

- [ ] **Step 1: Write the failing tests** (append to `tests/test_roster.py`)

```python
CONFIG = {"agents": {
    "opus": {"seat": "claude", "model": "opus", "effort": "high", "roles": ["consult", "build"],
             "cost": "premium", "good_for": ["architecture"]},
    "haiku": {"seat": "claude", "model": "haiku", "roles": ["build"], "cost": "low"},
    "broken": {"seat": "nope"},
    "also-broken": "not a dict",
}}


class ResolveTests(unittest.TestCase):
    def test_agent_name_expands_to_seat_model_effort_and_family(self):
        got = roster.resolve("opus", CONFIG)
        self.assertEqual(got, {"agent": "opus", "seat": "claude", "model": "opus", "effort": "high",
                               "family": "claude", "roles": ["consult", "build"], "cost": "premium",
                               "good_for": ["architecture"], "max_credits": None})

    def test_seat_name_still_resolves(self):
        got = roster.resolve("codex", CONFIG)
        self.assertEqual((got["agent"], got["seat"], got["model"], got["family"]),
                         (None, "codex", None, "codex"))
        self.assertEqual(got["roles"], ["consult", "build"])

    def test_names_are_case_insensitive(self):
        self.assertEqual(roster.resolve("OPUS", CONFIG)["agent"], "opus")

    def test_invalid_entries_are_ignored(self):
        self.assertEqual(sorted(roster.agents(CONFIG)), ["haiku", "opus"])
        with self.assertRaises(KeyError):
            roster.resolve("broken", CONFIG)

    def test_unknown_name_raises_keyerror(self):
        with self.assertRaises(KeyError):
            roster.resolve("nobody", CONFIG)

    def test_missing_or_bad_roster_is_empty(self):
        for config in ({}, {"agents": []}, {"agents": None}):
            self.assertEqual(roster.agents(config), {})

    def test_names_lists_seats_then_agents(self):
        self.assertEqual(roster.names(CONFIG), ["claude", "codex", "gemini", "haiku", "opus"])


class ValidateTests(unittest.TestCase):
    def test_add_and_remove_agent(self):
        config = {}
        roster.add_agent(config, "oc-x", {"seat": "codex", "model": "gpt-6-luna", "roles": ["build"]})
        self.assertEqual(config["agents"]["oc-x"]["seat"], "codex")
        roster.remove_agent(config, "oc-x")
        self.assertEqual(config["agents"], {})

    def test_bad_agents_are_refused(self):
        bad = [
            ("Bad Name", {"seat": "codex"}),          # spaces / capitals
            ("codex", {"seat": "codex"}),             # shadows a seat
            ("x", {"seat": "nope"}),                  # unknown seat
            ("x", {"seat": "codex", "roles": ["fly"]}),
            ("x", {"seat": "codex", "cost": "cheap"}),
            ("x", {"seat": "codex", "effort": "ultra"}),
            ("x", {"seat": "codex", "max_credits": 0}),
            ("x", {"seat": "codex", "good_for": "tests"}),
        ]
        for name, entry in bad:
            with self.subTest(name=name, entry=entry), self.assertRaises(ValueError):
                roster.validate_agent(name, entry)

    def test_remove_unknown_agent_is_an_error(self):
        with self.assertRaises(ValueError):
            roster.remove_agent({}, "ghost")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run python -m unittest discover -s tests -p 'test_roster.py' -v`
Expected: ERROR — `module 'roster' has no attribute 'resolve'`.

- [ ] **Step 3: Implement** (append to `roster.py`)

```python
ROLES = ("consult", "build")
COSTS = ("free", "low", "premium", "scarce")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def validate_agent(name: str, entry) -> dict:
    """Return a clean copy of a roster entry, or raise ValueError saying what is wrong."""
    if not NAME.match(name or ""):
        raise ValueError(f"agent name '{name}': use lowercase letters, digits and dashes")
    if name in SEATS:
        raise ValueError(f"agent name '{name}' is a seat name; pick another")
    if not isinstance(entry, dict) or entry.get("seat") not in SEATS:
        raise ValueError(f"agent '{name}': seat must be one of {', '.join(SEATS)}")
    clean = {"seat": entry["seat"]}
    if entry.get("model") is not None:
        model = entry["model"]
        if not isinstance(model, str) or not model.strip():
            raise ValueError(f"agent '{name}': model must be a non-empty string")
        if model != model.strip() or model.startswith("-") or re.search(r"\s", model):
            raise ValueError(f"agent '{name}': model must be one id with no spaces and no leading dash")
        clean["model"] = model
    if entry.get("family") is not None:
        # Only a seat that runs many families may name one; a fixed-family seat cannot claim another.
        if SEATS[entry["seat"]]["family"] is not None:
            raise ValueError(f"agent '{name}': family can only be set on a seat that runs many families; "
                             f"{entry['seat']} is always {SEATS[entry['seat']]['family']}")
        if not isinstance(entry["family"], str) or not entry["family"].strip():
            raise ValueError(f"agent '{name}': family must be a non-empty string")
        clean["family"] = entry["family"].strip().lower()
    if entry.get("effort") is not None:
        if entry["effort"] not in EFFORTS:
            raise ValueError(f"agent '{name}': effort must be one of {', '.join(EFFORTS)}")
        clean["effort"] = entry["effort"]
    roles = entry.get("roles", list(ROLES))
    if not isinstance(roles, list) or not roles or any(r not in ROLES for r in roles):
        raise ValueError(f"agent '{name}': roles must be a list of {', '.join(ROLES)}")
    clean["roles"] = list(dict.fromkeys(roles))
    if entry.get("cost") is not None:
        if entry["cost"] not in COSTS:
            raise ValueError(f"agent '{name}': cost must be one of {', '.join(COSTS)}")
        clean["cost"] = entry["cost"]
    good_for = entry.get("good_for", [])
    if not isinstance(good_for, list) or any(not isinstance(g, str) or not g for g in good_for):
        raise ValueError(f"agent '{name}': good_for must be a list of words")
    clean["good_for"] = list(good_for)
    if entry.get("max_credits") is not None:
        if (not isinstance(entry["max_credits"], int) or isinstance(entry["max_credits"], bool)
                or entry["max_credits"] < 1):
            raise ValueError(f"agent '{name}': max_credits must be a whole number of at least 1")
        clean["max_credits"] = entry["max_credits"]
    return clean


def agents(config: dict) -> dict:
    """The valid roster entries. A broken entry is skipped, never guessed at."""
    raw = config.get("agents") if isinstance(config, dict) else None
    if not isinstance(raw, dict):
        return {}
    found = {}
    for name, entry in raw.items():
        try:
            found[name] = validate_agent(name, entry)
        except ValueError:
            continue
    return found


def resolve(name: str, config: dict) -> dict:
    """An agent or seat name -> what to launch and which family it is. KeyError if unknown."""
    key = (name or "").lower()
    roster = agents(config)
    if key in roster:
        e = roster[key]
        return {"agent": key, "seat": e["seat"], "model": e.get("model"), "effort": e.get("effort"),
                "family": SEATS[e["seat"]]["family"] or e.get("family") or family_of(e["seat"], e.get("model")),
                "roles": e["roles"], "cost": e.get("cost"), "good_for": e["good_for"],
                "max_credits": e.get("max_credits")}
    if key in SEATS:
        return {"agent": None, "seat": key, "model": None, "effort": None, "family": family_of(key),
                "roles": list(ROLES), "cost": None, "good_for": [], "max_credits": None}
    raise KeyError(name)


def names(config: dict) -> list[str]:
    return list(SEATS) + sorted(agents(config))


def add_agent(config: dict, name: str, entry: dict) -> None:
    config.setdefault("agents", {})
    if not isinstance(config["agents"], dict):
        raise ValueError("config 'agents' is not an object; fix config.json by hand first")
    config["agents"][name] = validate_agent(name, entry)


def remove_agent(config: dict, name: str) -> None:
    if not isinstance(config.get("agents"), dict) or name not in config["agents"]:
        raise ValueError(f"no agent named '{name}'")
    del config["agents"][name]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run python -m unittest discover -s tests -p 'test_roster.py' -v`
Expected: PASS (13 tests).

- [ ] **Step 5: Commit**

```bash
git add skills/council/scripts/roster.py tests/test_roster.py
git commit -m "feat(roster): resolve, validate, add and remove agents"
```

---

### Task 3: One seat list — derive `PROVIDERS`, `EXECUTABLE`, `EXE`, `NAMES` from `roster.SEATS`

**Files:**
- Modify: `skills/council/scripts/runner.py:25-28`, `skills/council/scripts/ask.py:51,924`, `skills/council/scripts/challenge.py:13`

- [ ] **Step 1: Make the change**

`runner.py` — after the existing imports add `sys.path.insert(0, str(Path(__file__).resolve().parent))` only if not already present, then `import roster`. Replace lines 25 and 28:

```python
PROVIDERS = tuple(roster.SEATS)
GUEST_PREFERENCE = ("gemini", "codex", "claude")
EXECUTABLE = {seat: info["exe"] for seat, info in roster.SEATS.items()}
```

`ask.py:51` → `EXE = {seat: info["exe"] for seat, info in plan_runner.roster.SEATS.items()}` (move this line below `import runner as plan_runner`, line 63).
`ask.py:924` → `NAMES = {seat: info["name"] for seat, info in plan_runner.roster.SEATS.items()}`.
`challenge.py:13` — keep its short display names (`Claude`, `Codex`, `Gemini`); add a fallback so new seats work: in `challenge.py`, wherever `NAMES[seat]` is read, use `NAMES.get(seat, seat.capitalize())`. (`grep -n "NAMES\[" skills/council/scripts/challenge.py` to find them.)

- [ ] **Step 2: Run the full suite**

Run: `uv run --with 'PyYAML>=6.0,<7' python scripts/validate.py && uv run python -m unittest discover -s tests`
Expected: `ok`, then 170 tests OK (157 + 13), 1 skipped. Behaviour is unchanged.

- [ ] **Step 3: Commit**

```bash
git add skills/council/scripts/runner.py skills/council/scripts/ask.py skills/council/scripts/challenge.py
git commit -m "refactor: one seat list in roster.SEATS"
```

---

### Task 4: `resolve_roles` compares families and accepts agent names

**Files:**
- Modify: `skills/council/scripts/runner.py:185-221`
- Test: `tests/test_runner.py` (append a class)

- [ ] **Step 1: Write the failing tests**

Read the top of `tests/test_runner.py` to reuse its module loader name (it loads `runner.py` the same way `test_ask.py` loads `ask.py`; call the module `runner` below accordingly). Append:

```python
class AgentRoleTests(unittest.TestCase):
    CONFIG = {"seats": ["claude", "codex", "gemini"], "agents": {
        "opus": {"seat": "claude", "model": "opus"},
        "codex-fast": {"seat": "codex", "model": "gpt-6-luna"},
        "agy-pro": {"seat": "gemini", "model": "gemini-pro"},
    }}

    def test_agent_names_are_accepted_for_every_role(self):
        roles = runner.resolve_roles("claude", reviewer="agy-pro", builder="claude",
                                     inspector="codex-fast", config=self.CONFIG)
        self.assertEqual((roles["reviewer"], roles["builder"], roles["inspector"]),
                         ("agy-pro", "claude", "codex-fast"))
        self.assertNotIn("same_family", roles)

    def test_same_family_agent_as_reviewer_is_refused_without_same_family_setup(self):
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", reviewer="opus", config=self.CONFIG)

    def test_inspector_of_builders_family_is_refused(self):
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", reviewer="agy-pro", builder="codex-fast",
                                 inspector="codex", config=self.CONFIG)

    def test_unknown_name_is_a_runerror(self):
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", reviewer="ghost", config=self.CONFIG)
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run python -m unittest discover -s tests -p 'test_runner.py' -k AgentRole -v`
Expected: FAIL — agent names are compared as seat names (`opus != claude`, so it is wrongly accepted) / `ghost` not refused.

- [ ] **Step 3: Implement**

Replace `resolve_roles` (runner.py:185-221) with:

```python
def resolve_roles(host: str, reviewer: str | None = None, builder: str | None = None,
                  inspector: str | None = None, config: dict | None = None) -> dict:
    config = config or {}

    def family(name: str) -> str:
        try:
            return roster.resolve(name, config)["family"]
        except KeyError:
            raise RunError(f"Unknown seat or agent '{name}'. `runner.py agents` lists them.") from None

    def seat(name: str) -> str:
        return roster.resolve(name, config)["seat"]

    for named in (reviewer, builder, inspector):
        if named:
            family(named)
    seats = configured_seats(config, host)
    # One usable family can work in a separate session.
    same_family = saved_guest(config, host) == host
    if not reviewer:
        # Nothing saved for this host: the other one of Claude and Codex when it is a seat (always
        # true with no saved choices, exactly as before Gemini existed), else any other saved seat.
        others = [p for p in ("claude", "codex", "gemini") if p != host and p in seats]
        reviewer = saved_guest(config, host) or next(iter(others), None)
        if not reviewer:
            raise RunError("No other provider is set up to review. Run setup, or name one with --reviewer.")
    if family(reviewer) == family(host) and not same_family:
        raise RunError("The plan reviewer must be another model family. Change the host to swap roles, or run "
                       "setup with the host's own family as the default guest to use a fresh copy of it.")
    builder = builder or host
    if seat(builder) == "gemini" and host != "gemini":
        raise RunError("Gemini cannot be a delegated builder through this runner. Let the host or another "
                       "provider build, or use the hand-off level (ask.py).")
    if not inspector:
        # Whoever built it never grades it. Prefer a family that neither planned nor reviewed,
        # then one that is not the host, then any other seat.
        others = [p for p in seats if family(p) != family(builder)]
        cold = [p for p in others if family(p) not in (family(host), family(reviewer))]
        inspector = next(iter(cold or [p for p in others if family(p) != family(host)] or others), None)
        if not inspector and same_family:
            inspector = builder     # no other family at all: a fresh copy that saw none of the build
    if not inspector or (family(inspector) == family(builder) and not same_family):
        raise RunError("The inspector must be a different model family from the builder.")
    roles = {"host": host, "planner": host, "reviewer": reviewer,
             "builder": builder, "inspector": inspector}
    same = [role for role, hit in (("reviewer", family(reviewer) == family(host)),
                                   ("inspector", family(inspector) == family(builder))) if hit]
    if same:
        # Say it wherever the roles are shown: this is a second look, not an outside view.
        roles["same_family"] = same
    return roles
```

Note the one wording change in two error messages ("provider" → "model family"). If an existing test asserts the old wording, update that assertion to the new text in this task.

- [ ] **Step 4: Run tests**

Run: `uv run python -m unittest discover -s tests -p 'test_runner.py' -v`
Expected: all PASS (existing + 4 new).

- [ ] **Step 5: Commit**

```bash
git add skills/council/scripts/runner.py tests/test_runner.py
git commit -m "feat(runner): roles accept agents and compare families"
```

---

### Task 5: `runner.py run()` launches an agent's seat with its model and effort

**Files:**
- Modify: `skills/council/scripts/runner.py:590-630` and the parser (`:946-962`)
- Test: `tests/test_runner.py`

- [ ] **Step 1: Write the failing test**

Find the existing helper in `tests/test_runner.py` that runs `runner.main([...])` for a `review` with a fake CLI (search: `grep -n "def run_review\|\"review\"" tests/test_runner.py`). Add a test next to it that writes a config with
`{"agents": {"codex-deep": {"seat": "codex", "model": "gpt-6-astra", "effort": "high"}}}` into the test's `COUNCIL_HOME`, runs `review --host claude --reviewer codex-deep …`, and asserts on the saved `command.json` and `result.json`:

```python
        argv = json.loads((run_dir / "command.json").read_text(encoding="utf-8"))
        self.assertIn("gpt-6-astra", argv)                       # -m from the agent
        self.assertIn('model_reasoning_effort="high"', argv)     # effort from the agent
        record = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((record["provider"], record["agent"], record["family"]),
                         ("codex", "codex-deep", "codex"))
        self.assertEqual(record["requested_model"], "gpt-6-astra")
```

Also a test that `--reviewer opus` with host `claude` and an `opus` agent on seat `claude` exits 1 with "another model family" in stderr.

- [ ] **Step 2: Run to verify failure**

Run: `uv run python -m unittest discover -s tests -p 'test_runner.py' -v`
Expected: argparse error — `invalid choice: 'codex-deep'`.

- [ ] **Step 3: Implement**

Parser: remove `choices=PROVIDERS` from `--builder`, `--reviewer`, `--inspector`, `--provider` and add to each help text "a seat or an agent name". Keep `choices=PROVIDERS` on `--host` and `--default-guest`.

In `run()` replace lines 614-630 with:

```python
    agent = args.provider or (roles["builder"] if args.mode == "build" else
                              roles["inspector"] if args.mode == "inspect" else roles["reviewer"])
    try:
        profile = roster.resolve(agent, config)
    except KeyError:
        raise RunError(f"Unknown seat or agent '{agent}'. `runner.py agents` lists them.") from None
    provider = profile["seat"]
    args.model = args.model or profile["model"]
    args.effort = args.effort or profile["effort"]
    host_family = roster.family_of(args.host)
    builder_family = roster.resolve(roles["builder"], config)["family"]
    same_family = saved_guest(config, args.host) == args.host
    if args.mode == "review" and profile["family"] == host_family and not same_family:
        raise RunError("Plan review must use another model family than the planner/host.")
    if args.mode == "inspect" and profile["family"] == builder_family and not same_family:
        raise RunError("Inspection must use another model family than the builder.")
    if args.mode == "build" and agent != roles["builder"]:
        raise RunError("Build provider must match the builder. Use --builder to change both roles.")
    if args.mode == "build" and "build" not in profile["roles"]:
        raise RunError(f"Agent '{agent}' is not allowed to build (roles: {', '.join(profile['roles'])}).")
    if args.mode == "build" and provider == "gemini":
        raise RunError("Gemini cannot be a delegated builder through this runner. Let the host or "
                       "another provider build, or use the hand-off level (ask.py).")
    # Record the roles this call actually used, not only the defaults.
    if args.mode in ("review", "inspect"):
        roles["reviewer" if args.mode == "review" else "inspector"] = agent
    if args.timeout is None:
        args.timeout = 1500 if provider == "gemini" else 600
```

Validate `args.effort` against `roster.EFFORTS` right after (the parser's `choices` no longer covers efforts that come from an agent; the roster already validated those, so this is only for `--effort` given on the command line, which still has `choices`).

In the `record = {...}` dict (line ~663) add `"agent": profile["agent"], "family": profile["family"],`.

The approval-reading block at lines 604-611 compares `reviewer in PROVIDERS and reviewer != args.host`; change to:

```python
        try:
            ok = reviewer and roster.resolve(reviewer, config)["family"] != roster.family_of(args.host)
        except KeyError:
            ok = False
        reviewer = reviewer if ok else None
```

and read `approved.get("agent") or approved.get("provider")` instead of `approved.get("provider")`, so an inspector is chosen against the agent that actually reviewed.

- [ ] **Step 4: Run all tests**

Run: `uv run python -m unittest discover -s tests`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add skills/council/scripts/runner.py tests/test_runner.py
git commit -m "feat(runner): launch agents with their model, effort and family"
```

---

### Task 6: `ask.py` accepts agent names

**Files:**
- Modify: `skills/council/scripts/ask.py:694-760` (in `work`), `:908-911` (result), `:992` (help text)
- Test: `tests/test_ask.py`

- [ ] **Step 1: Write the failing tests** (add to `AskTests`)

```python
    def test_agent_name_runs_its_seat_with_its_model(self):
        self.configure(agents={"codex-deep": {"seat": "codex", "model": "gpt-6-astra", "effort": "high"}})
        with patch.object(ask, "CONFIG", json.loads((self.home / "config.json").read_text())):
            code, result = self.invoke("codex-deep")
        self.assert_answer(code, result)
        argv = self.invocation_record()["argv"]
        self.assertEqual(option_values(argv, "-m"), ["gpt-6-astra"])
        self.assertEqual((result["seat"], result["agent"], result["family"]), ("codex", "codex-deep", "codex"))
        self.assertEqual(self.meta(result)["agent"], "codex-deep")

    def test_same_family_is_by_family(self):
        self.configure(agents={"opus": {"seat": "claude", "model": "opus"}})
        with patch.object(ask, "CONFIG", json.loads((self.home / "config.json").read_text())):
            code, result = self.invoke("opus", extra=["--host", "claude"])
        self.assert_answer(code, result)
        self.assertIs(result["same_family"], True)

    def test_consult_only_agent_cannot_write(self):
        self.configure(agents={"rev": {"seat": "codex", "roles": ["consult"]}})
        with patch.object(ask, "CONFIG", json.loads((self.home / "config.json").read_text())):
            code, result = self.invoke("rev", extra=["--write", "auto"])
        self.assert_refused(code, result, "not allowed to build")
```

(`ask.main` reloads `CONFIG` from `load_config()`; the `patch.object` keeps the test explicit about the config it uses. If `main` overwrites `CONFIG`, writing the file via `self.configure` is what matters.)

- [ ] **Step 2: Run to verify failure**

Run: `uv run python -m unittest discover -s tests -p 'test_ask.py' -k agent -v`
Expected: FAIL — `unknown seat 'codex-deep'`.

- [ ] **Step 3: Implement**

In `work(a)` replace lines 695-701:

```python
    profile = None
    if a.seat:
        try:
            profile = plan_runner.roster.resolve(ALIASES.get(a.seat.lower(), a.seat), CONFIG)
        except KeyError:
            raise Fail(f"unknown seat or agent '{a.seat}'; name one of: "
                       + ", ".join(plan_runner.roster.names(CONFIG)))
    if a.own and a.locked:
        raise Fail("--own and --locked are opposites; pass one")
    # A named or verified guest wins. A direct first Ask can discover a guest
    # from local sign-in checks without calling every model or changing preferences.
    seat_asked = (profile or {}).get("seat") or plan_runner.saved_guest(CONFIG, a.host)
```

Agent names are tried before aliases would hide them: `ALIASES.get(name, name)` maps `opus`/`sonnet` to `claude` only when the roster has no agent of that name — so change the order to: try `resolve(a.seat)` first, and only on `KeyError` try `resolve(ALIASES[a.seat.lower()])`:

```python
        name = a.seat.lower()
        try:
            profile = plan_runner.roster.resolve(name, CONFIG)
        except KeyError:
            if name not in ALIASES:
                raise Fail(...)  # message as above
            profile = plan_runner.roster.resolve(ALIASES[name], CONFIG)
```

Run-folder name (line 723): use `profile["agent"] or seat_new` instead of `seat_new`.

Continuation check (line 738): replace `ALIASES.get(a.seat.lower()) != seat` with `profile["seat"] != seat or (meta.get("agent") and profile["agent"] not in (None, meta["agent"]))`, message unchanged.

New meta (line 757-759): add `"agent": (profile or {}).get("agent"), "family": ...` where family is `profile["family"]` if a profile was named, else `plan_runner.roster.family_of(seat)`. Model/effort: `a.model or (profile or {}).get("model") or d.get("model")`, same for effort.

After `unknown = [...]` (line 763) add:

```python
        roles = (profile or {}).get("roles") or ["consult", "build"]
        if a.write and "build" not in roles:
            raise Fail(f"agent '{meta.get('agent')}' is not allowed to build (roles: {', '.join(roles)}); "
                       "pick an agent with the build role")
```

Result (line 908-910): add `"agent": meta.get("agent"), "family": meta.get("family"),` and change `same_family` to

```python
            "same_family": bool(meta.get("host")) and
                           plan_runner.roster.family_of(meta["host"]) == meta.get("family", seat),
```

Help (line 992): `"codex | gemini | claude, an alias, or an agent name from the roster."`

- [ ] **Step 4: Run all tests**

Run: `uv run python -m unittest discover -s tests`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add skills/council/scripts/ask.py tests/test_ask.py
git commit -m "feat(ask): named agents with their model, family and roles"
```

---

### Task 7: `runner.py setup --add-agent/--remove-agent` and `runner.py agents`

**Files:**
- Modify: `skills/council/scripts/runner.py` (`save_setup`, `main`, parser)
- Test: `tests/test_runner.py`

- [ ] **Step 1: Write the failing tests**

```python
class AgentSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.dict(os.environ, {"COUNCIL_HOME": self.temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = runner.main(list(argv))
        return code, out.getvalue()

    def test_add_list_remove(self):
        code, _ = self.main("setup", "--host", "claude", "--add-agent", "oc-kimi", "--seat", "codex",
                            "--model", "gpt-6-luna", "--roles", "consult,build", "--cost", "free",
                            "--good-for", "tests,small-features")
        self.assertEqual(code, 0)
        code, out = self.main("agents")
        listed = json.loads(out)
        self.assertEqual(listed["agents"]["oc-kimi"]["model"], "gpt-6-luna")
        self.assertEqual(listed["agents"]["oc-kimi"]["family"], "codex")
        self.assertEqual(self.main("setup", "--host", "claude", "--remove-agent", "oc-kimi")[0], 0)
        self.assertNotIn("oc-kimi", json.loads(self.main("agents")[1])["agents"])

    def test_bad_agent_changes_nothing(self):
        code, _ = self.main("setup", "--host", "claude", "--add-agent", "Bad Name", "--seat", "codex")
        self.assertEqual(code, 1)
        self.assertFalse((Path(self.temp.name) / "config.json").exists())
```

(Import `contextlib`, `io`, `tempfile` at the top of `tests/test_runner.py` if not already there.)

- [ ] **Step 2: Run to verify failure**

Run: `uv run python -m unittest discover -s tests -p 'test_runner.py' -k AgentSetup -v`
Expected: argparse error — unrecognized arguments / invalid choice `agents`.

- [ ] **Step 3: Implement**

Parser: add `"agents"` to the `mode` choices and:

```python
    parser.add_argument("--add-agent", help="setup: add or replace a named agent in the roster.")
    parser.add_argument("--remove-agent", help="setup: remove a named agent from the roster.")
    parser.add_argument("--seat", help="setup --add-agent: which CLI the agent runs on.")
    parser.add_argument("--roles", help="setup --add-agent: comma-separated consult,build.")
    parser.add_argument("--cost", choices=roster.COSTS, help="setup --add-agent: cost tier.")
    parser.add_argument("--good-for", help="setup --add-agent: comma-separated task words.")
    parser.add_argument("--family", help="setup --add-agent: override the family inferred from the model (multi-family seats only).")
    parser.add_argument("--max-credits", type=int, help="setup --add-agent: per-call credit cap (copilot).")
```

`--seats` already exists (comma-separated providers) — `--seat` (singular) is distinct; keep both.

New function, called from `main` before `save_setup` when `--add-agent` or `--remove-agent` is given:

```python
def save_agent(args) -> dict:
    config = load_config(for_update=True)
    try:
        if args.remove_agent:
            roster.remove_agent(config, args.remove_agent)
        else:
            entry = {"seat": args.seat, "model": args.model, "effort": args.effort, "family": args.family,
                     "cost": args.cost, "max_credits": args.max_credits}
            if args.roles:
                entry["roles"] = [r.strip() for r in args.roles.split(",") if r.strip()]
            if args.good_for:
                entry["good_for"] = [g.strip() for g in args.good_for.split(",") if g.strip()]
            roster.add_agent(config, args.add_agent, {k: v for k, v in entry.items() if v is not None})
    except ValueError as exc:
        raise RunError(str(exc)) from None
    config.setdefault("version", 1)
    save_config(config)
    return {"agents": {n: roster.resolve(n, config) for n in roster.agents(config)}}


def agents_report() -> dict:
    config = load_config()
    return {"config_path": str(council_home() / "config.json"),
            "seats": {s: {"name": i["name"], "family": i["family"]} for s, i in roster.SEATS.items()},
            "agents": {n: roster.resolve(n, config) for n in roster.agents(config)}}
```

In `main`: handle `agents` next to `seats` (no `--host` needed):

```python
        if args.mode == "agents":
            print(json.dumps(agents_report(), indent=2))
            return 0
```

and in the `setup` branch:

```python
        if args.mode == "setup" and (args.add_agent or args.remove_agent):
            print(json.dumps(save_agent(args), indent=2))
            return 0
```

- [ ] **Step 4: Run all tests**

Run: `uv run python -m unittest discover -s tests`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add skills/council/scripts/runner.py tests/test_runner.py
git commit -m "feat(runner): manage the roster with setup and list it with agents"
```

---

### Task 8: Docs

**Files:**
- Modify: `skills/council/SKILL.md`, `skills/council/references/runtime.md`, `README.md`

- [ ] **Step 1: `SKILL.md`** — after the setup section (around line 43) add a section **"Named agents"**: what an agent is (seat + model + effort + roles + cost + good_for); that any seat name in commands also takes an agent name; `runner.py agents` to list them; `runner.py setup --host <host> --add-agent <name> --seat <seat> --model <id> [--effort] [--roles consult,build] [--cost free|low|premium|scarce] [--good-for …]`; that same-family is judged by model family (Opus reviewing for a Sonnet host is a second look, not an outside view); a `consult`-only agent cannot be given `--write`.
- [ ] **Step 2: `runtime.md`** — in "Roles and commands" add the `agents` command and `--reviewer <agent>` example; in "Structured review"/records mention `agent` and `family` fields in `result.json`.
- [ ] **Step 3: `README.md`** — one short subsection under "Install → First use": "Named agents" with the example roster table from the spec (Claude/Codex/Gemini rows only; Part 2 adds the rest).
- [ ] **Step 4: Validate and test**

Run: `uv run --with 'PyYAML>=6.0,<7' python scripts/validate.py && uv run python -m unittest discover -s tests`
Expected: `ok` and all PASS.

- [ ] **Step 5: Commit**

```bash
git add skills/council/SKILL.md skills/council/references/runtime.md README.md
git commit -m "docs: named agents and the global roster"
```

---

### Task 9: Live smoke check and PR

- [ ] **Step 1:** Copy the skill locally: `cp -R skills/. ~/.claude/skills/` (manual install; confirm with the user first since it overwrites their installed copy).
- [ ] **Step 2:** `python skills/council/scripts/runner.py setup --host claude --add-agent haiku --seat claude --model haiku --roles build --cost low` then `python skills/council/scripts/ask.py haiku --brief <tiny brief> --cwd <scratch dir> --standalone` → `ok: true`, `agent: "haiku"`, `same_family: false` (no host given). Record the result in `VALIDATION.md` (date, CLI version, model reported).
- [ ] **Step 3:** Push the branch `feat/mesh-1-profiles` and open a PR **into `feat/council-mesh`** (never `main`) — only after the user says to push.
