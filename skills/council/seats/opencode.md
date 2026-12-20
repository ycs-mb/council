# Seat: opencode (OpenCode CLI)

Verified live on macOS with OpenCode v2.6.1 and its free model `opencode/deepseek-v4.1-flash-free` (2026-12-17). Paid OpenRouter models were not called during verification; the permission rules do not depend on the model, but nothing here says how any paid model behaves.

OpenCode is how Council reaches DeepSeek, Kimi, GLM, Qwen and MiniMax: the seat runs any model OpenCode knows (`opencode models`), and **the family is the model's vendor**, so each of those counts as its own family. Name a model through an agent (`oc-glm`, `oc-qwen` ...) or `--model`. A bare `opencode` seat has no model, so its family is unknown, and `runner.py` will not use it for a review or inspection.

## How `ask.py` and `runner.py` call it

- `opencode run --standalone --format json --archived --agent council-review|council-build --file <brief> [-m <model>] [--session <id>] "<short pointer>"`. `--standalone` is a private server, so a background server's already-loaded config is never used. `--auto` is never passed.
- **The limits come from a per-run config file** written for the round (`r<N>-opencode.json`, or `opencode.json` in the plan runner's folder) and pointed at with `OPENCODE_CONFIG`. It is read after the user's own `~/.config/opencode/opencode.json`, and an agent's permission rules are appended after every other rule; the last matching rule wins. Nothing is written to the user's OpenCode folder.
- Two more switches are set in the child's environment: `OPENCODE_DISABLE_PROJECT_CONFIG=1` (the project's own `opencode.json` could otherwise add rules and agents) and `OPENCODE_DISABLE_CLAUDE_CODE=1` (so the user's private `CLAUDE.md` is not sent to a third-party model). Both names exist in the binary and the first was checked to hide a project agent; the second was not checked end to end.
- The brief is attached with `--file`, and nothing goes to standard input. The attach-plus-pointer form was written from `opencode run --help` and the fake-CLI tests; the pointer also names the brief's path so the guest can read it if the attachment is not shown.
- Config keys follow the v2 docs: `agents`, `permissions` (an ordered list of `{action, resource, effect}`), `policies`. The older `agent` key was also accepted.

## Read rounds

- **It cannot write or run anything.** The read agent denies `*` first, then allows only `read` and `glob`, plus `external_directory` for the project, `--read` folders and the run folder. Denied tools are not offered to the model at all, so a guest asked to write or run a command answers that it has no such tool. A call that does reach a rule comes back `Permission denied: <action>` and counts as a refused call in the result's `warning`.
- **Verified:** asked to create a file and run `echo 1`, the guest had only the read tools, and nothing was created. Asked to read `/etc/hosts` it got `Permission denied: external_directory`; asked to read a `.env` file inside the project it got `Permission denied: read`.
- **Code Mode is denied, and it matters.** OpenCode v2 gives a guest an `execute` tool that runs JavaScript with `fetch` and a catalog that includes `automation.create` (a scheduled shell command), session tools and image generation. With only the named denies left in place a reviewer would have it. The config denies `execute`, `generate_image`, `question` and the two MCP resource tools, and starts from a deny of `*` so a tool added in a later release is denied too. Policies deny all MCP servers, skills and plugins.
- **`.env` files stay unreadable.** The broad `read` allow would lift OpenCode's own default protection, so `*.env` and `*.env.*` are denied again after it (`*.env.example` is allowed). `grep` is not given to either agent: it is ripgrep with hidden files on, so a `grep` allow would read the `.env` files the `read` denies cover. A guest finds files with `glob` and reads them with `read`.
- **No web.** `webfetch` and `websearch` are denied. Do not expect it to look things up.
- **Not switched off:** the user's own plugins and skills are still discovered at startup (their skill use is denied by permission, their plugin use by policy). Whether a plugin's own startup hook runs was not verified, so this seat is not guaranteed hook-free.

## Write rounds

- The write round uses a separate `council-build` agent started **inside** the write folder. **Verified:** with `edit` allowed only for `out/**`, `out/a.txt` was written and `b.txt` was refused; with the guest started elsewhere and an absolute allow for the folder, the same held. A write into a read-only folder and one to `/etc` were refused (`Permission denied: edit` / `external_directory`).
- Paths inside the working folder are matched **relative to it** (`out/a.txt`); paths outside it are matched as absolute paths and need `external_directory`. A rule written as an absolute path for a folder the guest is started in does nothing. So the agent gets `edit **`, then an `edit <folder>/**` deny for every folder it may only read (the project, `--read` folders, earlier write folders), after it. A read folder that sits inside the write folder is also denied by its **relative** path (`ref/**`), because an absolute deny never applies to a path inside the starting folder. `.git` in the write folder (`.git`, `.git/**`, `**/.git/**`, absolute and relative) is never editable: its hooks and config would run later, outside the guest's folder. A write folder that holds a symlink pointing outside it is refused before the round. macOS spells `/tmp` as `/private/tmp`; both spellings are listed.
- **It has no shell**, so it cannot build or run tests; run those yourself and put the output in the next round's brief. For a build that has to compile, use the `codex` seat.
- `--write auto` (a folder outside every project) is the default choice. `--write <folder in the project>` also works, because the rules hold per path, but the run folder and the write folder must still not overlap.
- Through `runner.py` this seat only reviews and inspects: `build` says to use `ask.py --write`.

## What the stream looks like

`--format json` is one object per line, each with the `sessionID` (`ses_...`): `step_start`, `tool_use` (`part.tool`, `part.state.status` `completed` or `error`), `text`, `step_finish` (`part.tokens` for that step only; the parser adds them up), and `error`. **The model that answered is not reported**, so the record says `requested`. A bad model is a single `error` event (`provider.no-route`) and exit code 1. `--session <id>` keeps memory and the same id.

## Reviews

This CLI has no schema flag, so `runner.py` asks for one JSON object in the reply, takes the reply as the review (the whole reply first, then the one object with a `verdict` found in it; two valid ones are refused), and runs it through the same `validate_review` as the other seats. A reply that is not a valid review gets **one** retry in the same conversation with the reason; the record shows `retried: true`.

## Speed and cost

Free `opencode/...` models cost nothing and are slow to start (several seconds per step). OpenRouter models are paid per token, and **free OpenRouter endpoints may log prompts**; do not send this seat material that must not leave the machine. The default timeout is 1,500 seconds.
