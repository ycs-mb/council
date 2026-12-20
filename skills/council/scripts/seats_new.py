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
    # No `grep`: it is ripgrep with hidden files on, so it would read the .env files the rules below deny.
    reads = [_rule("read", "*", "allow"), _rule("glob", "*", "allow")]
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
                real = os.path.realpath(d)
                if real == os.path.realpath(write_dir):
                    continue
                edits += [_rule("edit", s + "/**", "deny") for s in _spellings(d)]
                # Inside the starting folder a path is matched relative to it, so a read folder that sits
                # in the write folder is only protected by its relative path (the absolute deny never applies).
                rel = os.path.relpath(real, os.path.realpath(write_dir))
                if not rel.startswith(".."):
                    edits.append(_rule("edit", rel.replace(os.sep, "/") + "/**", "deny"))
        # Git data in the write folder is never the guest's to change (hooks and config run later, outside it).
        for w in _spellings(write_dir):
            edits += [_rule("edit", w + "/.git/**", "deny"), _rule("edit", w + "/.git", "deny")]
        edits += [_rule("edit", ".git/**", "deny"), _rule("edit", ".git", "deny"), _rule("edit", "**/.git/**", "deny")]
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


def escaping_symlinks(folder):
    """Every symlink under `folder` whose target is not inside it (or does not exist). A write round
    through such a link would change files outside the folder the guest was given."""
    root = os.path.realpath(folder)
    found = []
    for here, dirs, files in os.walk(folder, followlinks=False):
        for name in dirs + files:
            path = os.path.join(here, name)
            if os.path.islink(path):
                target = os.path.realpath(path)
                if target != root and not target.startswith(root + os.sep):
                    found.append(path)
        # a link to a folder is listed in dirs but never descended into (followlinks=False)
    return found


REPLY_SCAN_LIMIT = 256 * 1024     # only the end of a reply is searched for the review
_DECODE_ATTEMPTS = 1000           # failed starts tried before giving up; keeps a hostile reply linear


def _loads(text):
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _is_review(value):
    return isinstance(value, dict) and "verdict" in value


def extract_review(text, valid=None):
    """The one review object in a reply. These CLIs have no schema flag, so the reply is searched.

    The whole reply (a code fence around it removed) is tried first. Otherwise every top-level JSON
    object with a "verdict" in the last 256 KB is a candidate, and exactly one may pass `valid` (a
    callable that raises when the review is not valid; None accepts any): a guest that quotes a verdict
    object from the repository next to its own review cannot pick which one counts. When no candidate
    passes but there is only one, that one is returned so the caller can say what is wrong with it.
    Deep nesting and brace floods raise ValueError like any other reply without a review.
    """
    text = (text or "")[-REPLY_SCAN_LIMIT:]

    def passes(value):
        if valid is None:
            return True
        try:
            valid(value)
            return True
        except Exception:      # the validator's own error type; any failure means "not a valid review"
            return False

    whole = text.strip()
    if whole.startswith("```"):
        whole = re.sub(r"^```[A-Za-z0-9_-]*[ \t]*\n?", "", whole)
        whole = re.sub(r"\n?```\s*$", "", whole).strip()
    value = _loads(whole)
    if _is_review(value) and passes(value):
        return value
    decoder, found, pos, attempts = json.JSONDecoder(), [], 0, 0
    while attempts < _DECODE_ATTEMPTS:
        start = text.find("{", pos)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(text, start)
        except (ValueError, RecursionError):
            attempts += 1
            pos = start + 1
            continue
        pos = end                      # the inside of a parsed object is not a separate candidate
        if _is_review(value):
            found.append(value)
    good = [v for v in found if passes(v)]
    if len(good) == 1:
        return good[0]
    if len(good) > 1:
        raise ValueError(f"more than one valid review object in the reply ({len(good)}); reply with only one")
    if len(found) == 1:
        return found[0]
    raise ValueError("no JSON review object in the reply" if not found else
                     f"none of the {len(found)} JSON objects with a verdict is a valid review")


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
# ALLOW_PROCESS_SPAWN was verified live: the user's plugin MCP server could not start, and nothing else
# spawned. The others are named in `copilot help environment` for 1.0.128: ALLOW_ALL=false overrides an
# inherited allow-all (exactly "true" would also trust the folder and load its hooks), PLUGIN_DIR_ONLY turns
# off automatic plugin discovery, AUTO_UPDATE=false stops a download at launch.
COPILOT_ENV = {"COPILOT_ALLOW_PROCESS_SPAWN": "0", "COPILOT_ALLOW_ALL": "false",
               "COPILOT_PLUGIN_DIR_ONLY": "true", "COPILOT_AUTO_UPDATE": "false"}
# `read(.env)` matches a file of that name in any folder; `url` is every URL the shell and web tools could fetch.
COPILOT_DENY = ("shell", "write", "memory", "url", "read(.env)", "read(.env.*)", "read(*.env)")
# The only tools the model is offered: the file viewer and a file-name finder (names as listed live).
COPILOT_TOOLS = ("view", "glob")


def copilot_args(*, model, brief, run_dir, repo, read_dirs, session, max_credits):
    argv = ["-p", COPILOT_POINTER.format(brief=brief), "-C", repo, "--output-format", "json",
            "--no-ask-user", "--no-custom-instructions", "--disable-builtin-mcps", "--no-auto-update",
            "--disallow-temp-dir", "--session-id", session]
    for rule in COPILOT_DENY:
        argv += ["--deny-tool", rule]
    argv += ["--available-tools", *COPILOT_TOOLS]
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
