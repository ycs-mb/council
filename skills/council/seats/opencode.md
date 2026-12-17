# Seat: opencode (OpenCode CLI)

Draft notes from the first live captures (OpenCode v2.6.1, macOS, free model `opencode/deepseek-v4.1-flash-free`, 2026-12-17). Task 9 turns this into the full card.

- **Per-run config:** `OPENCODE_CONFIG=<file>` is honoured with `opencode run --standalone` and loads after `~/.config/opencode/opencode.json`, so it wins. `OPENCODE_CONFIG_CONTENT` (inline JSON) also exists. Nothing is ever written to the user's own config folder.
- **Config keys (v2):** `agents` (plural; `agent` also works), `permissions` (ordered list of `{action, resource, effect}`, last match wins, agent rules are appended after the defaults), `policies`.
- **Read-only agent:** deny `*`, then allow `read`/`glob`/`grep`. Denied tools are removed from the model's toolset, so the guest simply says it has no write or shell tool. A call that reaches a rule still fails with `status: "error"`, `error: "Permission denied: <action>"`.
- **`execute` (Code Mode) must be denied.** Left on, the guest can call `tools.automation.create` (shell commands on a schedule), `fetch`, and session tools. Deny `execute`, `generate_image`, `question` and the two `opencode_*_mcp_resource` actions.
- **Paths:** a path inside the working folder is matched as a relative path (`out/a.txt`); a path outside it is matched as a canonical absolute path and needs `external_directory`. So an agent that builds in its working folder needs `edit **` and an explicit `edit <read folder>/**` deny after it. macOS `/tmp` is `/private/tmp`: list both spellings.
- **Edit path rule holds** (relative allow `out/**`: `out/a.txt` written, `b.txt` refused; absolute allow outside the working folder behaved the same; writes to a read folder and to `/etc` were refused).
- **Events** (`--format json`, one object per line): `step_start`, `tool_use` (`part.tool`, `part.state.status` completed or error, `part.state.error`), `text` (`part.text`), `step_finish` (`part.reason`, `part.tokens`), `error` (`error.type`, `error.message`). Every event carries `sessionID` (`ses_...`). The model is not reported.
- **Session resume:** `--session ses_...` keeps memory and the same id.
- **Bad model:** one `error` event (`provider.no-route`), exit code 1.
- **Not switched off:** the user's plugins and skills are still discovered at startup (skill use is denied by permission, `plugin.use` is denied by policy; whether a plugin's startup hook runs is not verified).
