#!/usr/bin/env python3
"""Optional routing backend: ask a decision API (Jev) which agent should take a piece of work.

The host always decides. This only proposes a route with a confidence; the host accepts it above the
threshold, after its own sanity check. Off unless config.json has "router": "jev". Any failure returns
{"fallback": "host"}: this never raises to the caller and never waits long.

Privacy: the request carries the task text (redacted and cut) and the roster's agent names with their
good_for text. The API key is read from the environment (JEV_API_KEY) and is never stored or printed.
Standard library only. Python 3.10+.
"""
from __future__ import annotations

import argparse
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage  # noqa: E402

DEFAULT_BASE_URL = "https://api.typesafe.ai"
DEFAULT_MODEL = "jev-1.14.0"
DEFAULT_THRESHOLD = 0.8
ENDPOINT = "/v1/systemone"
KEY_ENV = "JEV_API_KEY"
TIMEOUT = 5.0                 # seconds for the whole call; the host must not wait on a router
MAX_TASK_CHARS = 8000
MAX_REPLY_BYTES = 1 << 20
MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
HOST_CRITERIA = ("ambiguous, architectural, risky or costly if wrong (auth, payments, migrations, "
                 "concurrency, data loss, a public API), or no agent fits")
INSTRUCTIONS = {
    "build": "Choose who should build this piece of work. Choose host when it is unclear, risky, or no agent fits.",
    "consult": "Choose who should review or answer this piece of work. Choose host when it is unclear, risky, "
               "or no agent fits.",
}


def validate_base_url(url) -> str:
    """https anywhere, plain http only to this machine (a local test server). Returns the URL without a trailing slash."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("router base URL must be a non-empty string")
    parts = urllib.parse.urlsplit(url.strip())
    host = parts.hostname or ""
    try:
        port_ok = parts.port is None or 0 < parts.port < 65536
    except ValueError:
        port_ok = False
    if not host or not port_ok or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("router base URL must be a plain scheme://host[:port][/path] address")
    if parts.scheme == "https" or (parts.scheme == "http" and _is_loopback(host)):
        return url.strip().rstrip("/")
    raise ValueError("router base URL must be https (http is allowed only for localhost or 127.0.0.1)")


def _is_loopback(host: str) -> bool:
    return host in ("localhost", "127.0.0.1")


def validate_model(model) -> str:
    if not isinstance(model, str) or not MODEL_NAME.match(model):
        raise ValueError("router model must be 1-64 letters, digits, '.', '_', ':' or '-', starting with a letter or digit")
    return model


def candidates(agents: dict, role: str, task: str = "") -> list[str]:
    """Agents that may take the work: right role and available today. Scarce ones only when the task names them."""
    out = []
    for name, info in sorted(agents.items()):
        if name == "host" or role not in info.get("roles", []) or not info.get("available", True):
            continue
        if info.get("cost") == "scarce" and not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", task or "", re.I):
            continue
        out.append(name)
    return out


def redact(task: str) -> str:
    """Cut the task to a sane size, hide the user's home folder and anything shaped like a secret."""
    text = str(task).strip()
    home = str(Path.home())
    if home and home != "/":
        text = text.replace(home, "~")
    return usage.SECRET.sub("[redacted]", text)[:MAX_TASK_CHARS]


def _criteria(info: dict) -> str:
    words = [str(w).strip()[:60] for w in (info.get("good_for") or []) if str(w).strip()][:10]
    return ", ".join(words) or "general work"


def build_request(task: str, agents: dict, role: str, *, model: str) -> dict:
    names = candidates(agents, role, task)
    criteria = {"host": HOST_CRITERIA, **{n: _criteria(agents[n]) for n in names}}
    return {"model": model, "state": redact(task),
            "questions": {"route": {"type": "choice", "instructions": INSTRUCTIONS[role], "criteria": criteria}}}


def fallback(reason: str, confidence=None) -> dict:
    return {"route": None, "confidence": confidence, "fallback": "host", "reason": reason}


def interpret(reply, allowed: list[str], threshold: float) -> dict:
    """Read answers.route.choice and .confidence. Anything odd, or below the threshold, means: the host decides."""
    answer = reply.get("answers") if isinstance(reply, dict) else None
    answer = answer.get("route") if isinstance(answer, dict) else None
    if not isinstance(answer, dict):
        return fallback("unreadable reply")
    choice, conf = answer.get("choice"), answer.get("confidence")
    if not isinstance(choice, str) or choice not in allowed:
        return fallback("route not in the roster")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        return fallback("unreadable confidence")
    if conf < threshold:
        return fallback("below threshold", conf)
    return {"route": choice, "confidence": conf, "fallback": None}
