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

First match wins, top to bottom. The order matters: the narrow cases come before the general "bounded with a check" rule at the end, because that one would otherwise match every one of them.

1. **Ambiguous, architectural, or costly if wrong** (auth, payments, migrations, concurrency, data loss, a public API) → the host builds it. Use the `opus` agent for a consult when the host is stuck (for example after two failed attempts) or the risk is high.
2. **The builder has to iterate on compiler or test output** (new logic with tests to get green, build errors to chase) → a `codex` agent with the `build` role. Codex is the only seat whose shell is sandboxed to its folder. A check run after the build is not rule 2; a builder iterating against compile or test output is.
3. **Trivial text edits in a few files** (a typo, a comment, a string, a version number) → `haiku`.
4. **Reads many files or a large context, and the output is an answer rather than code** → a `gemini` agent (consult). The host checks the claims it makes.
5. **Bulk or repetitive work** (the same change across many files, many similar cases or fixtures) → an `opencode` build agent such as `oc-coder`, when the roster has one.
6. **Anything else that is bounded and has a check** (helpers, docs, small refactors, data and config files) → the cheapest available `build` agent whose `good_for` matches the piece. Cost order: `free`, then `low`, then `premium`.

If no agent fits a piece, the host does it and says so in the routing line.

## 4. Reviews

- **Routine change:** one consultant.
- **A plan or diff that matters:** a panel of 2 to 3 agents from different families (for example `agy-pro`, `oc-deepseek`, `oc-kimi`).
- **Families:** the reviewer's family differs from the builder's, and from the host's where possible. Compare families (`family` in `runner.py agents`), never seat names: Opus reviewing for a Sonnet host is a second look.
- **Copilot and Opus** only when the user names them or the stakes are high.

## 5. Availability

Run `runner.py agents` once per task. Skip any agent with `available: false`: its quota ran out today. `today` shows what each agent has done so far. `available` is a guess from today's log, and the host may override it (a quota that reset, or an agent the user asks for by name). Quota is per account for `codex`, `gemini`, `opencode` and `copilot`: when any agent on one of those seats, or the bare seat, hit its quota today and no good call has followed, every agent on that seat shows `available: false`, and `seat_quota_hit` says which seats. For `claude` only the agent's own hit counts, since limits are per model. A later good call clears the hit.

If the agent a rule names is unavailable, propose the cheapest available build agent whose `good_for` matches (often `oc-coder`) and wait for a yes. Never switch to another agent silently after a failure. Report it and propose the next candidate, and let the user say yes.

## 6. Cost

Prefer `free`, then `low`. `premium` and `scarce` agents need a reason in the routing line, and `scarce` agents (Copilot) are used only when the user names them.

## 7. Parallel work

Pieces that touch different files can run at once, each in its own worktree (Part 4; until that exists, one writer at a time). Two writers never share a file.

## 8. The two approval points

1. Show the routing plan (every line) and get one yes before any agent writes.
2. Ask again before each merge into the project.

Consult-only rounds need no approval.
