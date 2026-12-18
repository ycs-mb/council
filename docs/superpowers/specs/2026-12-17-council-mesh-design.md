# Council Mesh — design

Date: 2026-12-17 · Branch: `feat/council-mesh` · Status: approved in conversation, pending written review

## Goal

Claude Code running **Sonnet** is the only host and makes every decision. It works with a **global roster of named agents** — several per CLI, each on its own model — to get opinions and to hand out builds. Hard code stays with Claude (Sonnet, or Opus when difficult); bounded, checkable code goes to cheaper agents. Whoever writes a piece never grades it: a different model family reviews it.

## Constraints that shaped it

- Personal projects. Budget: Claude Pro ($20), free Codex and Antigravity, OpenRouter (~$20/month, used through OpenCode), a few free GitHub Copilot questions.
- Sonnet stays the decider: the best judge is worth the quota. Other agents save Claude quota by doing the bounded work.
- No new host. Hermes was considered and dropped. OpenCode and Copilot are guests only.
- Existing guarantees stay: limits are set with each CLI's own switches, never by asking the guest; guests never commit or push; merging into the project needs the user's yes.

## Concepts

- **Seat** — one CLI Council can drive: `claude`, `codex`, `gemini` (via `agy`), and new `opencode`, `copilot`.
- **Agent (profile)** — a name in the roster that expands to `seat + model + effort + roles + cost + good_for`. Any place that takes a seat name today also takes an agent name.
- **Family** — who trained the model. Fixed for single-family seats (`claude`, `codex`, `gemini`); derived from the model prefix for `opencode` and `copilot` (`deepseek/…` → deepseek, `moonshotai/…` → kimi, `z-ai/…` → glm, `qwen/…` → qwen, `minimax/…` → minimax, `anthropic/…` → claude, `openai/…` → codex, `google/…` → gemini). An agent entry may set `family` explicitly only on a multi-family seat (`opencode`, `copilot`); on a single-family seat it is refused, so a Claude agent can never be recorded as another family. Every "must be another family" rule compares families, not seats.

## Parts

| Part | What | Depends on |
|---|---|---|
| 1 | Profiles and the global roster in `~/.council/config.json` | — |
| 2 | `opencode` (consult + build) and `copilot` (consult only) seats; Chinese-model profiles; builder bake-off | 1 |
| 3 | Router: routing guidance for the host, usage log, `agents` view | 1 |
| 3b | Optional Jev routing backend (backend set in config via `runner.py setup --router jev`; `route.py` proposes, the host decides) | 3, Jev API docs confirmed |
| 4 | Workspace policy: `--write worktree`, `delegate_workspace`, worktree listing and prune | 1 |

Each part is its own plan in `docs/superpowers/plans/` and its own PR from a branch off `feat/council-mesh`. Parts 3 and 4 can run in parallel once Part 1 merges.

## Starter roster (added by the `setup --add-agent` lines pasted from `SKILL.md`, edited by the user)

`/council setup` only checks seats and saves choices; it does not write the roster. Each starter agent below is one paste-in command in `SKILL.md`.

An agent name must differ from every seat name (`copilot` is a seat, so its starter agent is `copilot-std`).

| Agent | Seat | Model | Roles | Cost |
|---|---|---|---|---|
| `opus` | claude | `opus` (effort high) | consult, build | premium |
| `sonnet` | claude | `sonnet` | build | premium |
| `haiku` | claude | `haiku` | build | low |
| `codex-fast` | codex | small GPT (user's choice) | consult, build | free |
| `agy-pro` | gemini | Gemini Pro (from `agy models`) | consult | free |
| `oc-deepseek` | opencode | `openrouter/deepseek/deepseek-v4-pro` | consult | low |
| `oc-kimi` | opencode | `openrouter/moonshotai/kimi-k3.1-pro` | consult | low |
| `oc-glm` | opencode | `openrouter/z-ai/glm-5.4` | consult | low |
| `oc-qwen` | opencode | `openrouter/qwen/qwen4-max` | consult | low |
| `oc-minimax` | opencode | `openrouter/minimax/minimax-m4` | consult | low |
| `oc-free` | opencode | `openrouter/z-ai/glm-5.3:free` | consult | free |
| `oc-coder` | opencode | bake-off winner; provisional `openrouter/moonshotai/kimi-k2.7-code` | build | low |
| `copilot-std` | copilot | Copilot default (no model, so family unknown) | consult | scarce, `max_credits: 30` |

Copilot refuses a cap below 30 AI credits, so `max_credits` is clamped up to 30. `sonnet`, `haiku` and `oc-coder` are build-only; `codex-fast` and `agy-pro` ship without a model (the CLI default) and the user adds one. Model ids are pinned (no `~…-latest` aliases) so run records say exactly which model reviewed what. "Newest flagship" was read from version numbers in `opencode models`, not from benchmarks; the bake-off picks the builder on the user's own code.

## How the host decides (Part 3)

Per piece of work, Sonnet writes one routing line (`→ codex-fast: bounded, has tests, free quota left`):

1. Ambiguous, architectural, or costly if wrong (auth, migrations, concurrency, data loss) → Sonnet builds; Opus if hard.
2. Bounded with a pass/fail check → delegate to a `build` agent whose `good_for` matches, cheapest cost tier first.
3. Needs to compile or run tests while building → a Codex agent (the only seat whose shell is sandboxed to its folder).
4. Large reading load → an Antigravity agent.
5. Bulk work, or free quotas exhausted → an OpenCode agent.
6. Reviews: 1 consultant for routine work; a panel of 2–3 different families for plans that matter. The reviewer's family differs from the builder's, and from the host's where possible.
7. Agents with a quota hit today are skipped; Copilot and Opus are used only when named or when rule 1 says hard.

Optional 3b: a Jev call proposes `route + confidence`; Sonnet accepts at confidence ≥ 0.8 after a sanity check, otherwise decides itself; any Jev failure falls back to Sonnet.

## Interaction

- Everything goes through Claude Code. `/council setup` (detect CLIs, list models, propose roster), `/council agents` (roster + today's usage), `/council ask`, `/council route <task>` (dry run, no calls), `/council build`, `/council live`.
- Two approval points per build: the routing plan (one yes covers the batch) and each merge.
- Distribution: manual copy while developing each part; the user's fork `ycs-mb/council` as a plugin marketplace once merged. Plugin id stays `claudex-loop`.

## Safety boundaries per new seat

- **OpenCode read round**: `opencode run --standalone --format json --agent council-review`, with a per-run config whose `council-review` agent denies `edit`, `shell`, `subagent`, `webfetch`, `skill`, and whose policies deny all MCP, skills and plugins. Agent rules are appended last, so the run's agent rules win over the user's global ones. `--standalone` so a background server's already-loaded config is not used. Never `--auto`.
- **OpenCode write round**: a separate `council-build` agent that allows `edit` only inside the write folder; shell denied in the standard setup. Writes go to a staging folder or a council worktree until a live test shows path rules hold.
- **Copilot read round**: `copilot -p … --output-format json --no-ask-user --no-custom-instructions --disable-builtin-mcps --deny-tool shell --deny-tool write --deny-tool memory --max-ai-credits N`, `COPILOT_ALLOW_PROCESS_SPAWN=0`; never `--allow-all*` or `--yolo`. Deny rules win over every allow.
- Both: one JSON review object extracted from the reply (the whole reply first, then the one object with a `verdict`; two valid ones are refused), checked by `validate_review()`, one retry with the validation error.
- Every boundary is verified live once and recorded in the seat card and `VALIDATION.md` before the seat is offered.

## Out of scope

Hermes; OpenCode or Copilot as host; Copilot building; automatic provider switching after a failure (Council reports and suggests, never switches silently); a per-project roster.

## Risks

- OpenCode config precedence and the exact env var for a per-run config must be confirmed live (Part 2, Task 0).
- Copilot may load user plugins or hooks in `-p` mode; confirm live, and fall back to a throwaway `COPILOT_HOME` if needed.
- Antigravity inside a council worktree may reach the main repository's `.git/worktrees/` entry; Gemini agents keep the staging folder until verified (Part 4).
- Jev's provenance is unclear and its API is not documented on its site; 3b is gated on docs.
