"""Pure helpers for the opencode and copilot seats: arguments, per-run config, stream parsing.

Limits come from each CLI's own permission switches, never from asking the model to behave.
See seats/opencode.md and seats/copilot.md for what was verified live.
"""
import json
import os
import re

OPENCODE_POINTER = ("Your whole task is in the attached file. Follow it exactly. Do not ask questions, "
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
    return argv + [OPENCODE_POINTER]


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
