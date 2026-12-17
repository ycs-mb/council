"""Seats, model families and the user's roster of named agents.

A seat is one CLI Council can drive. An agent is a name in the roster that expands to a seat plus
a model, effort and what the agent is for. A family is who trained the model: every "must be
another family" rule compares families, never seat names. Pure functions over the config dict.
"""
import re

# family None: the seat runs models from many families; the family comes from the model id.
SEATS = {
    "claude": {"exe": "claude", "name": "Claude Code", "family": "claude"},
    "codex": {"exe": "codex", "name": "Codex", "family": "codex"},
    "gemini": {"exe": "agy", "name": "Antigravity (Gemini)", "family": "gemini"},
}

# First path part of a model id (after an "openrouter/" or "opencode/" router prefix) -> family.
VENDOR_FAMILY = {
    "anthropic": "claude", "claude": "claude",
    "openai": "codex", "gpt": "codex",
    "google": "gemini", "gemini": "gemini",
    "deepseek": "deepseek", "moonshotai": "kimi", "kimi": "kimi",
    "z-ai": "glm", "glm": "glm", "qwen": "qwen", "minimax": "minimax",
}
ROUTERS = ("openrouter", "opencode")


def family_of(seat: str, model: str | None = None) -> str:
    fixed = SEATS[seat]["family"]
    if fixed:
        return fixed
    if not model:
        return "unknown"
    parts = [p.lstrip("~") for p in model.lower().split("/") if p]
    if len(parts) > 1 and parts[0] in ROUTERS:
        parts = parts[1:]
    # "vendor/model" names the vendor; a bare "model-name" starts with it ("gpt-6", "claude-…").
    vendor = parts[0] if len(parts) > 1 else re.split(r"[-_.]", parts[0])[0]
    return VENDOR_FAMILY.get(vendor, vendor)
