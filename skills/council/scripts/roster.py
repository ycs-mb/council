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
    "opencode": {"exe": "opencode", "name": "OpenCode", "family": None},
    "copilot": {"exe": "copilot", "name": "GitHub Copilot", "family": None},
}

# First path part of a model id (after a router prefix) -> family. A vendor that is not listed is
# "unknown", never a family of its own: an unknown family cannot review or inspect.
VENDOR_FAMILY = {
    "anthropic": "claude", "claude": "claude",
    "openai": "codex", "gpt": "codex",
    "google": "gemini", "gemini": "gemini",
    "deepseek": "deepseek", "moonshotai": "kimi", "kimi": "kimi",
    "z-ai": "glm", "glm": "glm", "qwen": "qwen", "minimax": "minimax",
}
# Providers that only route to other vendors' models: the vendor is the next part of the id. Names are
# the ones `opencode models` prints plus the cloud routers OpenCode and Copilot can be configured with.
ROUTERS = ("openrouter", "opencode", "github-copilot", "azure", "azure-openai", "amazon-bedrock", "bedrock",
           "vertex", "google-vertex", "google-vertex-anthropic")


def family_of(seat: str, model: str | None = None) -> str:
    fixed = SEATS[seat]["family"]
    if fixed:
        return fixed
    parts = [p for p in (x.lstrip("~") for x in (model or "").strip().lower().split("/")) if p]
    if parts and parts[0] in ROUTERS:
        parts = parts[1:]
    if not parts:
        return "unknown"
    # "vendor/model" names the vendor; a bare "model-name" starts with it ("gpt-6", "claude-...").
    vendor = parts[0] if len(parts) > 1 else re.split(r"[-_.]", parts[0])[0]
    if re.fullmatch(r"o\d+", vendor):          # OpenAI's reasoning models: o3, o4-mini
        return "codex"
    return VENDOR_FAMILY.get(vendor, "unknown") if vendor else "unknown"


def agent_family(seat: str, model: str | None, override: str | None = None) -> str:
    """The family a run will really be: fixed for single-family seats; on a multi-family seat the model
    decides when its vendor is known, and only otherwise does the roster's own `family` word count."""
    derived = family_of(seat, model)
    if SEATS[seat]["family"] or derived != "unknown":
        return derived
    return override or "unknown"


ROLES = ("consult", "build")
COSTS = ("free", "low", "premium", "scarce")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")


def validate_agent(name: str, entry) -> dict:
    """Return a clean copy of a roster entry, or raise ValueError saying what is wrong."""
    if not NAME.match(name or ""):
        raise ValueError(f"agent name '{name}': use lowercase letters, digits and dashes")
    if name in SEATS:
        raise ValueError(f"agent name '{name}' is a seat name; pick another")
    if not isinstance(entry, dict) or entry.get("seat") not in SEATS:
        raise ValueError(f"agent '{name}': seat must be one of {', '.join(SEATS)}")
    clean = {"seat": entry["seat"]}
    if entry.get("model") is not None:
        model = entry["model"]
        if not isinstance(model, str) or not model.strip():
            raise ValueError(f"agent '{name}': model must be a non-empty string")
        if model != model.strip() or model.startswith("-") or re.search(r"\s", model):
            raise ValueError(f"agent '{name}': model must be one id with no spaces and no leading dash")
        clean["model"] = model
    if entry.get("family") is not None:
        if SEATS[entry["seat"]]["family"] is not None:
            raise ValueError(f"agent '{name}': family can only be set on a seat that runs many families; "
                             f"{entry['seat']} is always {SEATS[entry['seat']]['family']}")
        if not isinstance(entry["family"], str) or not entry["family"].strip():
            raise ValueError(f"agent '{name}': family must be a non-empty string")
        clean["family"] = entry["family"].strip().lower()
    if entry.get("effort") is not None:
        if entry["effort"] not in EFFORTS:
            raise ValueError(f"agent '{name}': effort must be one of {', '.join(EFFORTS)}")
        clean["effort"] = entry["effort"]
    roles = entry.get("roles", list(ROLES))
    if not isinstance(roles, list) or not roles or any(r not in ROLES for r in roles):
        raise ValueError(f"agent '{name}': roles must be a list of {', '.join(ROLES)}")
    clean["roles"] = list(dict.fromkeys(roles))
    if entry.get("cost") is not None:
        if entry["cost"] not in COSTS:
            raise ValueError(f"agent '{name}': cost must be one of {', '.join(COSTS)}")
        clean["cost"] = entry["cost"]
    good_for = entry.get("good_for", [])
    if not isinstance(good_for, list) or any(not isinstance(g, str) or not g for g in good_for):
        raise ValueError(f"agent '{name}': good_for must be a list of words")
    clean["good_for"] = list(good_for)
    if entry.get("max_credits") is not None:
        if (not isinstance(entry["max_credits"], int) or isinstance(entry["max_credits"], bool)
                or entry["max_credits"] < 1):
            raise ValueError(f"agent '{name}': max_credits must be a whole number of at least 1")
        clean["max_credits"] = entry["max_credits"]
    return clean


def check_agents(config: dict) -> tuple[dict, dict]:
    """(valid entries, {name: why it was skipped}). A broken entry is never guessed at."""
    raw = config.get("agents") if isinstance(config, dict) else None
    if raw is None:
        return {}, {}
    if not isinstance(raw, dict):
        return {}, {"agents": "config 'agents' is not an object; fix config.json by hand"}
    valid, errors = {}, {}
    for name, entry in raw.items():
        try:
            valid[name] = validate_agent(name, entry)
        except ValueError as exc:
            errors[name] = str(exc)
    return valid, errors


def agents(config: dict) -> dict:
    """The valid roster entries."""
    return check_agents(config)[0]


def resolve(name: str, config: dict, model: str | None = None) -> dict:
    """An agent or seat name -> what to launch and which family it is. KeyError if unknown.
    `model` is a command-line override: it decides the family but leaves the entry's own model as is."""
    key = (name or "").lower()
    roster = agents(config)
    if key in roster:
        e = roster[key]
        return {"agent": key, "seat": e["seat"], "model": e.get("model"), "effort": e.get("effort"),
                "family": agent_family(e["seat"], model or e.get("model"), e.get("family")),
                "roles": e["roles"], "cost": e.get("cost"), "good_for": e["good_for"],
                "max_credits": e.get("max_credits")}
    if key in SEATS:
        return {"agent": None, "seat": key, "model": None, "effort": None, "family": family_of(key, model),
                "roles": list(ROLES), "cost": None, "good_for": [], "max_credits": None}
    raise KeyError(name)


def names(config: dict) -> list[str]:
    return list(SEATS) + sorted(agents(config))


def add_agent(config: dict, name: str, entry: dict) -> None:
    config.setdefault("agents", {})
    if not isinstance(config["agents"], dict):
        raise ValueError("config 'agents' is not an object; fix config.json by hand first")
    config["agents"][name] = validate_agent(name, entry)


def remove_agent(config: dict, name: str) -> None:
    if not isinstance(config.get("agents"), dict) or name not in config["agents"]:
        raise ValueError(f"no agent named '{name}'")
    del config["agents"][name]
