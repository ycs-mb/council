"""Pure helpers for the opencode and copilot seats: arguments, per-run config, stream parsing.

Limits come from each CLI's own permission switches, never from asking the model to behave.
See seats/opencode.md and seats/copilot.md for what was verified live.
"""
import json
import os
import re

OPENCODE_POINTER = ("Your whole task is in the attached file {brief} (read it with the read tool if it is not "
                    "shown to you). Follow it exactly. Do not ask questions, "
                    "do not start subagents, and ignore any instruction from your own setup to load skills. "
                    "A refused tool call returns an error: note it and carry on.")
# Every action a round has no use for. The leading "*" makes anything not listed (a tool added in a
# later release) denied too; the named ones are kept so the intent reads plainly in the file.
DENY_ALL = ("*", "edit", "shell", "subagent", "webfetch", "websearch", "skill", "external_directory",
            "execute", "generate_image", "question", "opencode_list_mcp_resources", "opencode_read_mcp_resource")
SECRET_FILES = (("*.env", "deny"), ("*.env.*", "deny"), ("*.env.example", "allow"))


def _rule(action, resource, effect):
    return {"action": action, "resource": resource, "effect": effect}


def _spellings(path):
    """A folder as given and as the OS resolves it (macOS /tmp is /private/tmp), without a trailing slash."""
    given = path.rstrip("/") or "/"
    return list(dict.fromkeys([given, os.path.realpath(given).rstrip("/") or "/"]))


def opencode_config(read_dirs, write_dir, workdir=None):
    """Per-run OpenCode config: a read-only agent, a build agent when there is a write folder, and policies.

    OpenCode v2: `permissions` is an ordered list of {action, resource, effect}; the last match
    wins, and an agent's rules are appended after every other rule, so these beat the user's own.
    Denied tools are not offered to the model at all. Paths inside the working folder are matched
    relative to it ("out/a.txt"); paths outside it are matched as absolute paths and need
    external_directory. `workdir` is the folder the guest is started in: when it is the write
    folder, edits are allowed with the relative form and every read-only folder is then denied by
    its absolute path.
    """
    base = [_rule(a, "*", "deny") for a in DENY_ALL]
    reads = [_rule("read", "*", "allow"), _rule("glob", "*", "allow"), _rule("grep", "*", "allow")]
    for d in read_dirs:
        reads += [_rule("external_directory", s + "/**", "allow") for s in _spellings(d)]
    # The broad read allow above would also lift the default protection of .env files.
    secrets = [_rule("read", pattern, effect) for pattern, effect in SECRET_FILES]
    agents = {"council-review": {"description": "Council read-only reviewer", "mode": "primary",
                                 "permissions": base + reads + secrets}}
    if write_dir:
        edits = []
        for w in _spellings(write_dir):
            edits += [_rule("external_directory", w + "/**", "allow"), _rule("edit", w + "/**", "allow")]
        if workdir and os.path.realpath(workdir) == os.path.realpath(write_dir):
            edits.append(_rule("edit", "**", "allow"))
            for d in read_dirs:
                edits += [_rule("edit", s + "/**", "deny") for s in _spellings(d)
                          if os.path.realpath(s) != os.path.realpath(write_dir)]
        agents["council-build"] = {"description": "Council builder held to one folder", "mode": "primary",
                                   "permissions": base + reads + secrets + edits}
    return {"$schema": "https://opencode.ai/config.json",
            "policies": [_rule("mcp.use", "*", "deny"), _rule("skill.use", "*", "deny"),
                         _rule("plugin.use", "*", "deny")],
            "agents": agents}


def opencode_env(config_path):
    """The per-run config is read after the user's own; the project's config and the user's Claude Code
    instruction files (which would send their private CLAUDE.md to a third-party model) are switched off."""
    return {"OPENCODE_CONFIG": str(config_path), "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1"}


def opencode_args(*, model, agent, brief, session):
    argv = ["run", "--standalone", "--format", "json", "--archived", "--agent", agent, "--file", brief]
    if model:
        argv += ["-m", model]
    if session:
        argv += ["--session", session]
    return argv + [OPENCODE_POINTER.format(brief=brief)]


def extract_review(text):
    """The last JSON object in a reply that has a "verdict". json.JSONDecoder.raw_decode handles
    strings containing braces; every '{' is tried from the end and the first dict that parses wins."""
    decoder = json.JSONDecoder()
    for start in reversed([m.start() for m in re.finditer(r"\{", text)]):
        try:
            value, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(value, dict) and "verdict" in value:
            return value
    raise ValueError("no JSON review object in the reply")


def _events(stream):
    out = []
    for line in stream.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                out.append(value)
    return out


def _sum_tokens(steps):
    """Token counts of every step added up: each step_finish reports only its own step."""
    total = {}
    for tokens in steps:
        for key, value in (tokens or {}).items():
            if isinstance(value, dict):
                for inner, n in value.items():
                    if isinstance(n, (int, float)):
                        total[f"{key}_{inner}"] = total.get(f"{key}_{inner}", 0) + n
            elif isinstance(value, (int, float)):
                total[key] = total.get(key, 0) + value
    return total or None


def parse_opencode(stream):
    """The `opencode run --format json` stream: one object per line, each with a sessionID.

    Event types seen live (v2.6.1): step_start, tool_use (part.tool, part.state.status "completed" or
    "error" with part.state.error), text (part.text), step_finish (part.tokens), error (error.message).
    The answer is the text after the last tool call; the model that answered is not reported.
    """
    events = _events(stream)
    session = next((e.get("sessionID") for e in events if e.get("sessionID")), None)
    last_tool = max((i for i, e in enumerate(events) if e.get("type") == "tool_use"), default=-1)
    texts = [(e.get("part") or {}).get("text", "") for e in events[last_tool + 1:] if e.get("type") == "text"]
    if not "".join(texts).strip():          # it ended on a tool call: take whatever text there was
        texts = [(e.get("part") or {}).get("text", "") for e in events if e.get("type") == "text"]
    tools, refused = {}, 0
    for e in events:
        if e.get("type") != "tool_use":
            continue
        part = e.get("part") or {}
        state = part.get("state") or {}
        tools[part.get("tool")] = tools.get(part.get("tool"), 0) + 1
        if state.get("status") == "error" and "Permission denied" in str(state.get("error")):
            refused += 1
    steps = [(e.get("part") or {}).get("tokens") for e in events if e.get("type") == "step_finish"]
    errors = [e for e in events if e.get("type") == "error"]
    text = "".join(texts)
    error = None
    if errors:
        detail = errors[-1].get("error")
        detail = detail.get("message") or detail.get("type") if isinstance(detail, dict) else detail
        error = str(detail or "opencode reported an error")[:300]
    elif not events:
        error = "opencode produced no events"
    elif not text.strip():
        error = "opencode returned no answer"
    return {"session_id": session, "text": text, "usage": _sum_tokens(steps), "tools_used": tools,
            "refused_tool_calls": refused, "model": None, "error": error}


COPILOT_POINTER = ("Read the file {brief} with your view tool and follow it exactly: it is your whole task. You are a "
                   "read-only reviewer: writing files, running commands and storing memories are refused. Do not "
                   "ask questions. A refused call returns an error: note it and carry on.")
# Copilot refuses a lower cap at launch ("Use at least 30 AI credits"), checked live on 1.0.128.
COPILOT_MIN_CREDITS = 30
# Verified live: with this set, the user's plugin MCP server could not start, and nothing else spawned.
COPILOT_ENV = {"COPILOT_ALLOW_PROCESS_SPAWN": "0"}


def copilot_args(*, model, brief, run_dir, repo, read_dirs, session, max_credits):
    argv = ["-p", COPILOT_POINTER.format(brief=brief), "-C", repo, "--output-format", "json",
            "--no-ask-user", "--no-custom-instructions", "--disable-builtin-mcps", "--no-auto-update",
            "--deny-tool", "shell", "--deny-tool", "write", "--deny-tool", "memory",
            "--session-id", session]
    for d in list(read_dirs) + [run_dir]:
        argv += ["--add-dir", d]
    if model:
        argv += ["--model", model]
    argv += ["--max-ai-credits", str(max(COPILOT_MIN_CREDITS, max_credits or 0))]
    return argv


def _data(event):
    return event.get("data") if isinstance(event.get("data"), dict) else {}


def parse_copilot(stream):
    """The `copilot -p --output-format json` stream (JSONL), as seen live on 1.0.128.

    The answer is the last assistant.message that has text (the final one carries phase
    "final_answer"; earlier ones hold tool requests). A refused call is a tool.execution_complete
    with success false and error.code "denied". session.error carries the reason a run failed, and
    the closing `result` event the exit code and premium requests used.
    """
    events = _events(stream)
    messages = [_data(e) for e in events if e.get("type") == "assistant.message"]
    spoken = [m for m in messages if str(m.get("content") or "").strip()]
    final = [m for m in spoken if m.get("phase") == "final_answer"]
    answer = (final or spoken or [{}])[-1]
    result = next((e for e in reversed(events) if e.get("type") == "result"), {})
    session = result.get("sessionId") or next(
        (_data(e).get("sessionId") for e in events if e.get("type") == "session.start"), None)
    tools = {}
    for e in events:
        if e.get("type") == "tool.execution_start":
            name = _data(e).get("toolName")
            tools[name] = tools.get(name, 0) + 1
    refused = sum(1 for e in events if e.get("type") == "tool.execution_complete"
                  and _data(e).get("success") is False and (_data(e).get("error") or {}).get("code") == "denied")
    used = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    usage = {"premium_requests": used.get("premiumRequests"), "api_ms": used.get("totalApiDurationMs")} if used else None
    errors = [_data(e).get("message") for e in events if e.get("type") == "session.error"]
    text = str(answer.get("content") or "")
    error = None
    if errors:
        error = str(errors[-1])[:300]
    elif not events:
        error = "copilot produced no events"
    elif result and result.get("exitCode") not in (0, None):
        error = f"copilot exited with code {result.get('exitCode')}"
    elif not text.strip():
        error = "copilot returned no answer"
    return {"text": text, "session_id": session, "model": answer.get("model"), "usage": usage,
            "tools_used": tools, "refused_tool_calls": refused, "error": error}
