# Seat: copilot (GitHub Copilot CLI)

Verified live on macOS with Copilot CLI 1.0.128 (2026-12-17): one read round (one premium request, about 0.2 AI credit) and one launch with a model that does not exist. Nothing else was run.

**Consult only.** `ask.py` refuses `--write` for this seat and `runner.py` never builds with it. Copilot is a scarce, counted quota (a few free requests): use it when the user names it.

Like OpenCode, it runs several model families, and its default `auto` may route to any vendor, so a bare `copilot` seat has an unknown family. `runner.py` will not use it to review or inspect without a model: give the agent a `model` (in the roster, or `--model`) whose vendor Council can read. A `family` on the agent only labels a model whose vendor Council cannot read; it never replaces the model, and the result is refused if the model that answers is not the one asked for.

## How the script calls it

`copilot -p <short pointer to the brief> -C <project> --output-format json --no-ask-user --no-custom-instructions --disable-builtin-mcps --no-auto-update --disallow-temp-dir --session-id <uuid> --deny-tool shell --deny-tool write --deny-tool memory --deny-tool url --deny-tool 'read(.env)' --deny-tool 'read(.env.*)' --deny-tool 'read(*.env)' --available-tools view glob --add-dir <each read folder> --add-dir <run folder> [--model <id>] --max-ai-credits <n>`, with `COPILOT_ALLOW_PROCESS_SPAWN=0`, `COPILOT_ALLOW_ALL=false`, `COPILOT_PLUGIN_DIR_ONLY=true` and `COPILOT_AUTO_UPDATE=false` in its environment. No `--allow-all`, `--allow-all-tools`, `--allow-tool` or `--yolo`, ever: in `-p` mode a tool request that no rule allows is denied, and a deny rule wins over every allow.

- **`--max-ai-credits` must be at least 30.** A cap of 1 is refused at launch ("Use at least 30 AI credits"), so a roster `max_credits` below 30 is raised to 30. The read round that was checked used about 0.2 credit.
- **The session id is ours.** A new conversation takes a UUID that `ask.py` or `runner.py` chooses; the same `--session-id` resumes it, and the CLI echoes it in `session.start` and in the closing `result`. A result under a different id is treated as an unconfirmed conversation.
- The brief is a file the guest opens with its `view` tool (the run folder is added with `--add-dir`); nothing goes to standard input.

## What was verified

- **It cannot write or run anything.** Asked to create `x.txt` and run `echo 1`, the shell command (`bash`) came back `Permission to run this tool was denied due to the following rules: shell`, the patch (`apply_patch`) was denied by `write`, and no file was created. Reading `hello.txt` with `view` worked.
- **Plugins and hooks.** A plugin of the user's tried to start an MCP server and was stopped by `COPILOT_ALLOW_PROCESS_SPAWN=0` (the stream says so). No hook ran. `COPILOT_HOME` was therefore **not** relocated.
- **Added after review, checked only against `copilot --help`, `copilot help permissions` and `copilot help environment` (the flags and names parse; their effect on a live round was not run):** `--deny-tool url` (a deny wins over the user's saved `allowedUrls`, so the guest has no web), `--deny-tool 'read(.env)'` and the two other `.env` patterns, `--disallow-temp-dir`, `--available-tools view glob` (the model is offered only the file viewer and a file-name finder; `rg`, `bash`, the subagents and the dynamic-workflow tools are not offered), and the environment `COPILOT_ALLOW_ALL=false` (an inherited allow-all is overridden; exactly `true` would also trust the folder and load its hooks), `COPILOT_PLUGIN_DIR_ONLY=true`, `COPILOT_AUTO_UPDATE=false`. If a live round shows `--available-tools` leaves the model unable to read the brief, drop it and rely on the deny rules.
- **Not switched off:** the user's personal skills (`~/.copilot/skills`) are still listed to the model. Custom instructions (AGENTS.md and the like) are off.
- Commands Copilot itself calls read-only run without asking in `-p` mode, which is why `shell` is denied outright rather than left to the prompt.

## What the stream looks like

JSON lines with a `type`: `session.start` (`data.sessionId`), `assistant.message` (`data.content`, `data.model`; the final answer has `phase: "final_answer"` and earlier ones carry tool requests), `tool.execution_start` / `tool.execution_complete` (`success: false` and `error.code: "denied"` for a refused call), `session.error` (`data.message`) and a closing `result` (`exitCode`, `usage.premiumRequests`), with many `ephemeral` delta events in between. The model is reported (with the user's default `auto` it was `mai-code-2-flash`). A model that does not exist ends in `session.error: Model "x" is not available`, `exitCode: 1`, and no premium request is charged.

## Reviews

As for OpenCode: exactly one valid review object in the reply (the whole reply first, then the one object with a `verdict` found in it; two valid ones are refused), validated, one retry in the same session.

## Speed and cost

A short round took about 15 seconds. Every round is a premium request. The default timeout is 600 seconds.
