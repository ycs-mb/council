# Routing: who gets which piece of work

The host decides every route. This file is what the host reads before it does. The roster (`runner.py agents`) says which agents exist, what each is for and whether it is usable today.

## 1. Who decides

The host decides, and says each route in one line per piece:

```
→ <agent>: <reason in 12 words or fewer>
```

For example: `→ codex-fast: bounded, has tests, free quota left`. A suggestion from the optional routing backend (section 9) is advice, never an order.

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

## 9. Routing backend (optional)

Off by default. When `runner.py agents` shows `"router": {"backend": "jev", ...}`, a fast, cheap API (Jev) can propose a route for each piece, so the host spends fewer tokens on routine routing. It never decides. `"key_set": false` means the key is missing, so every call will simply fall back.

For each piece the host has already split off (section 2), pass the text to `route.py` through standard input with a quoted heredoc, or write it to a file and give the path. Never put the text itself on the command line: a shell would expand `$(...)` and backticks in it, and every user on the machine could read it in the process list.

```
python SCRIPTS/route.py --task - --role build|consult <<'EOF'
<the piece, in plain words>
EOF
```

(The quotes around `EOF` matter: they stop the shell from expanding anything inside.) `--task <file>` works the same way and is the right form when the piece already sits in a file.

It prints one JSON line: `route` (an agent name, `host`, or `null`), `confidence`, `fallback` (`"host"` or `null`), `candidates`, and a `reason` when there is no route.

- **`fallback: null` and `route` is an agent** (confidence at or above the threshold, default 0.8): a suggestion. Run it through sections 3 to 6 yourself. Take it only if it agrees with them. Write the line as `→ haiku (jev 0.91): <reason>`.
- **`route: "host"`**: the host does it.
- **`fallback: "host"`** (any failure: no key, timeout, an error from the API, an unreadable reply, a name that is not in the roster, confidence below the threshold): the backend gave no advice. Decide as usual, from the rules, and do not retry it or wait for it.

What does not change:

- **Hard or risky work stays with the host** (rule 1), whatever the backend says. A suggestion never moves a piece from the host to another agent unless the rules agree.
- A diff that matters still gets a panel (section 4), and review routes follow section 4, not the backend.
- The two approval points (section 8) are unchanged: the routing plan, with the backend's suggestions marked, is shown for one yes before any agent writes; each merge needs its own yes.
- Availability and cost rules (sections 5 and 6) apply. The backend is only offered agents that are `available` today, and `scarce` agents (Copilot) only when the piece names them.

Privacy: each call sends Jev the piece's text and the names and `good_for` words of the candidate agents, and nothing else. The text is cut to 8000 characters first, and exactly these things are replaced by `[redacted]` before it leaves the machine: the home folder path (shown as `~`); the value of `JEV_API_KEY`; AWS access key ids (`AKIA...`), Slack tokens (`xox...`), GitLab tokens (`glpat-...`), GitHub tokens, OpenAI-style `sk-...` keys, Google `AIza...` keys, JWTs (`eyJ...`), `Bearer ...` and `Basic <base64>` values, `user:password@` in a URL, PEM private key blocks, and `api_key=`, `token=`, `secret=` or `password=` assignments. **Everything else is sent as written**: file contents, client names, code, other paths, and secrets in any other shape. The user decides what to route: if a piece holds anything private, do not run the backend for it; decide yourself.

Setup: `python SCRIPTS/runner.py setup --host <host> --router jev [--router-threshold 0.8] [--router-model jev-1.14.0] [--router-base-url https://api.typesafe.ai]`, and `--router host` to turn it off. The key comes only from the environment variable `JEV_API_KEY` (get one at console.typesafe.ai/keys and put it in your shell profile). It is never written to `config.json`, the log or the repo. The key is sent only to `https://api.typesafe.ai` or `https://api.us.typesafe.ai` (the US-only endpoint), plus plain `http` to `localhost` or `127.0.0.1` for tests. Any other base URL is refused, by `setup` and again on every call, and a hand-edited bad value shows as `invalid` in `runner.py agents`. Allowing another host is a code change (`ALLOWED_HOSTS` in `route.py`), on purpose: anyone who can write `config.json` must not be able to send your key somewhere else.
