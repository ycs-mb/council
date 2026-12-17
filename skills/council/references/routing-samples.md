# Routing samples

Twelve tasks with the class of agent the rules in [routing.md](routing.md) should pick. They check that the rules say what we mean, and later they are the test set for comparing a routing backend (Part 3b) with the host's own judgement. The expected value is a class of agent, not a name: any roster agent of that class is a correct answer.

"Rule" is the number in section 3 of routing.md, or the section for reviews and availability.

| # | Task | Expected class | Rule | Reason |
|---|---|---|---|---|
| 1 | Add retry with backoff to `fetch_user()`, with a unit test | `codex` build agent | 2 | New logic plus a test to get green: the builder must run the tests and iterate in its sandboxed shell. |
| 2 | Design the sync protocol between phone and server | host (`opus` as a consult if stuck) | 1 | Architectural and costly to undo; there is no pass/fail check to hand over. |
| 3 | Fix a typo in the README and bump the year in three file headers | `haiku` | 3 | Trivial text edit in a few files; the diff is the check. |
| 4 | Rename `cfg` to `config` across 30 files | `opencode` build agent (`oc-coder`) | 5 | Mechanical and repetitive; too wide for a few-file edit. The host runs the tests and greps for the old name afterwards. |
| 5 | Review this 600-line migration plan | panel of 2 to 3 agents from different families | Reviews | A plan that matters; the reviewers' families differ from the builder's and from the host's. |
| 6 | Summarise how auth works across 80 files | `gemini` consult agent | 4 | Large reading load, and the output is an explanation. The host checks its file and line claims. |
| 7 | Write fixtures for 40 parser cases | `opencode` build agent (`oc-coder`) | 5 | Repetitive data work; the host runs the parser tests over the fixtures afterwards. |
| 8 | Fix a flaky test after two failed attempts | `opus` consult, then the host builds | 1 | The host is stuck, so a stronger second look comes first; the fix still stays with the host. |
| 9 | Write the changelog entry and usage section for the new `--dry-run` flag | cheapest `build` agent with `docs` in `good_for` (`free` before `low`) | 6 | Bounded, and the link check and the diff are the check. Nothing else matched first. |
| 10 | Change the refund calculation in the payments service to handle partial refunds | host builds; the diff is then reviewed by a panel of 2 to 3 families, none the host's | 1 | Money, and costly if wrong, so the diff gets a panel (section 4), and no panel member shares the host's family. |
| 11 | Review a 20-line change to a helper before merge | one consultant from another family than the builder | Reviews | A routine change needs one outside view, not a panel. |
| 12 | Add tests for the existing `slugify()`, but `codex-fast` shows `available: false` today | the cheapest available `build` agent whose `good_for` matches (often `oc-coder`), proposed to the user and used only after a yes | 2, then Availability | Tests that must pass are rule 2 work for a `codex` agent, but its quota ran out. Skip it, and do not switch silently: report it, propose the next one, wait for a yes. |

## How the rows were checked against the rules

Each row was walked through the rules top to bottom to confirm that the first match is the one in the table.

- Rows 2, 8 and 10 match rule 1 first (architecture, a stuck host, payments), so no cheaper agent is considered.
- Row 1 is not rule 1 (a bounded change), and it matches rule 2 because the test has to be run while building. Row 4 does not match rule 2: a rename needs no compiler loop, only a check afterwards.
- Row 3 matches rule 3. Row 4 would too if it were only a few files; at 30 files it is bulk work (rule 5).
- Row 6 matches rule 4 only because the output is an answer to read, not code to write.
- Row 9 reaches rule 6 only after rules 1 to 5 fail to match.
- Rows 5 and 11 are reviews and are routed by section 4, not by section 3. Row 12 matches rule 2, then section 5 removes the agent it names.

## Agreement with Sonnet

Not measured yet. To measure: in a Claude Code session with the skill installed, give Sonnet the 12 tasks with "`/council route` each of these, one line each", and compare. Where Sonnet disagrees with a good reason, update the table; where it is wrong, tighten routing.md. Record the result here with the date, for example `11/12 on 2026-12-20`.
