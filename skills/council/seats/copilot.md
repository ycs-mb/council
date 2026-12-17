# Seat: copilot (GitHub Copilot CLI)

Draft notes from the first live capture (Copilot CLI 1.0.128, macOS, 2026-12-17). Task 9 turns this into the full card.

- **Call:** `copilot -p <short instruction pointing at the brief> --output-format json --no-ask-user --no-custom-instructions --disable-builtin-mcps --no-auto-update --deny-tool shell --deny-tool write --deny-tool memory --session-id <uuid> --max-ai-credits N`, with `COPILOT_ALLOW_PROCESS_SPAWN=0`.
- **`--max-ai-credits` must be at least 30.** `1` is refused at launch ("Use at least 30 AI credits"). A trivial read round used about 0.2 credit and 1 premium request.
- **Verified:** with the deny rules, `bash` (shell) and `apply_patch` (write) were refused (`tool.execution_complete`, `success: false`, `error.code: "denied"`); no file was created; reading `hello.txt` worked (tool `view`).
- **Session id:** the id passed with `--session-id` is echoed in `session.start`, in the final `result` event and by `--session-id` on resume.
- **Model:** reported on `assistant.message` (`data.model`). With the user's default (`auto`) the model was `mai-code-2-flash`.
- **Events:** `session.start`, `assistant.turn_start`, `tool.execution_start/complete`, `assistant.message` (the final answer has `phase: "final_answer"`, earlier ones have tool requests and empty content), `session.error` (`data.message`) for a bad model, then `result` (`exitCode`, `usage.premiumRequests`). Many `ephemeral` delta events in between.
- **Plugins:** the user's `awesome-copilot` plugin tried to start an MCP server and was blocked by `COPILOT_ALLOW_PROCESS_SPAWN=0`. No hooks ran. The user's personal skills (`~/.copilot/skills`) are still listed to the model. `COPILOT_HOME` is therefore not relocated.
- **Not switched off:** URLs the user already approved in `~/.copilot/settings.json` (`allowedUrls`) stay approved; skills stay visible; custom instructions are off.
