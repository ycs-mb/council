# Routing: who gets which piece of work

The host decides every route. This file is what the host reads before it does. The roster (`runner.py agents`) says which agents exist, what each is for and whether it is usable today.

## 1. Who decides

The host decides, and says each route in one line per piece:

```
→ <agent>: <reason in 12 words or fewer>
```

For example: `→ codex-fast: bounded, has tests, free quota left`. A suggestion from a routing backend (Part 3b, not built yet) is advice, never an order.

## 2. Split first

Break the request into pieces. Each piece needs a clear owner and a pass/fail check (a test, a command, a diff that can be read). A piece with no check is not delegable: the host does it.

## 3. The rules

First match wins, top to bottom.

1. **Ambiguous, architectural, or costly if wrong** (auth, payments, migrations, concurrency, data loss, a public API) → the host builds it. Use the `opus` agent when the host is stuck or the risk is high.
2. **Needs to compile or run tests while building** → a `codex` agent with the `build` role. Codex is the only seat whose shell is sandboxed to its folder.
3. **Bounded, with a check** (helpers, fixtures, tests for existing code, docs, renames, small refactors) → the cheapest `build` agent whose `good_for` matches the piece. Cost order: `free`, then `low`, then `premium`.
4. **Trivial text edits** → `haiku`.
5. **Reads many files or a large context** → a `gemini` agent (consult).
6. **Bulk or repetitive work, or the free quotas are used up** → an `opencode` build agent such as `oc-coder`, when the roster has one.

If no agent fits a piece, the host does it and says so in the routing line.

## 4. Reviews

- **Routine change:** one consultant.
- **A plan or diff that matters:** a panel of 2 to 3 agents from different families (for example `agy-pro`, `oc-deepseek`, `oc-kimi`).
- **Families:** the reviewer's family differs from the builder's, and from the host's where possible. Compare families (`family` in `runner.py agents`), never seat names: Opus reviewing for a Sonnet host is a second look.
- **Copilot and Opus** only when the user names them or the stakes are high.

## 5. Availability

Run `runner.py agents` once per task. Skip any agent with `available: false`: its quota ran out today. `today` shows what each agent has done so far. Never switch to another agent silently after a failure. Report it and propose the next candidate, and let the user say yes.

## 6. Cost

Prefer `free`, then `low`. `premium` and `scarce` agents need a reason in the routing line.

## 7. Parallel work

Pieces that touch different files can run at once, each in its own worktree (Part 4; until that exists, one writer at a time). Two writers never share a file.

## 8. The two approval points

1. Show the routing plan (every line) and get one yes before any agent writes.
2. Ask again before each merge into the project.

Consult-only rounds need no approval.
