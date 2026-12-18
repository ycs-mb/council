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
import threading
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import usage  # noqa: E402

DEFAULT_BASE_URL = "https://api.typesafe.ai"
ALLOWED_HOSTS = ("api.typesafe.ai", "api.us.typesafe.ai")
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
    """Where the API key may be sent: https to the TypeSafe API hosts, or plain http to this machine (a test server).

    Whoever can write config.json must not be able to point the key elsewhere, so other hosts are refused here
    and allowing one is a code change (ALLOWED_HOSTS). Any whitespace or control character is refused, so a
    value cannot be read one way here and another way by the HTTP library. Returns the URL without a trailing slash.
    """
    if not isinstance(url, str) or not url:
        raise ValueError("router base URL must be a non-empty string")
    if re.search(r"[\s\x00-\x1f\x7f]", url):
        raise ValueError("router base URL must not contain spaces or control characters")
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    try:
        port_ok = parts.port is None or 0 < parts.port < 65536
    except ValueError:
        port_ok = False
    if not host or not port_ok or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("router base URL must be a plain scheme://host[:port][/path] address")
    if (parts.scheme == "https" and host in ALLOWED_HOSTS) or (parts.scheme == "http" and _is_loopback(host)):
        return url.rstrip("/")
    raise ValueError(f"router base URL not allowed: the API key is sent only to https://{' or https://'.join(ALLOWED_HOSTS)} "
                     "(plain http only to localhost or 127.0.0.1); allowing another host needs a code change")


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
    key = os.environ.get(KEY_ENV, "").strip()
    if len(key) >= 8:                      # the key itself, whatever shape it has
        text = text.replace(key, "[redacted]")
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the Authorization header to wherever it points. Treat it as a failure."""

    def redirect_request(self, *args, **kwargs):
        return None


def _post(req, handlers, timeout: float):
    """The blocking part of the call. Runs in a worker thread so the caller can enforce a total time limit."""
    try:
        with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as resp:
            chunks, size = [], 0
            while chunk := resp.read(65536):
                size += len(chunk)
                if size > MAX_REPLY_BYTES:
                    return None, "reply too large"
                chunks.append(chunk)
        return json.loads(b"".join(chunks).decode("utf-8")), None
    except urllib.error.HTTPError as exc:
        exc.close()
        return None, f"http {exc.code}"
    except (ValueError, UnicodeDecodeError, RecursionError) as exc:
        bad_reply = isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError, RecursionError))
        return None, "bad reply" if bad_reply else "bad request"
    except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
        inner = getattr(exc, "reason", exc)
        return None, "timeout" if isinstance(inner, TimeoutError) or isinstance(exc, TimeoutError) else "network error"
    except Exception:
        return None, "network error"


def call_jev(body: dict, *, base_url: str, key, timeout: float = TIMEOUT):
    """POST the request. Returns (reply, None) or (None, reason). Never raises, and never takes much longer than `timeout`.

    `reason` is one of a fixed set of short phrases, never exception text, so the key cannot leak into it.
    The time limit covers the whole call (name lookup, connect, headers, body): a socket timeout alone
    only limits each single read, so the work runs in a daemon thread that the caller stops waiting for.
    """
    key = key.strip() if isinstance(key, str) else ""
    if not key:
        return None, "no key"
    if not re.fullmatch(r"[\x21-\x7e]+", key):
        return None, "bad key"
    try:
        base = validate_base_url(base_url)
        req = urllib.request.Request(base + ENDPOINT, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                                              "Accept": "application/json"})
    except ValueError:
        return None, "bad base url"
    except Exception:
        return None, "bad request"
    local = _is_loopback(urllib.parse.urlsplit(base).hostname or "")
    handlers = [_NoRedirect] + ([urllib.request.ProxyHandler({})] if local else [])
    done: list = []
    worker = threading.Thread(target=lambda: done.append(_post(req, handlers, timeout)), daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive() or not done:
        return None, "timeout" if worker.is_alive() else "network error"
    return done[0]


def settings(config: dict) -> dict:
    """The router settings in config.json, each one checked. A bad value falls back to its default."""
    on = isinstance(config, dict) and config.get("router") == "jev"
    threshold = config.get("router_threshold") if isinstance(config, dict) else None
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
        threshold = DEFAULT_THRESHOLD
    get = config.get if isinstance(config, dict) else (lambda *_: None)
    return {"backend": "jev" if on else "host", "threshold": threshold,
            "base_url": get("router_base_url") or DEFAULT_BASE_URL, "model": get("router_model") or DEFAULT_MODEL}


def describe(config: dict) -> dict:
    """What `runner.py agents` shows: whether routing is on, and only whether a key is set, never the key."""
    cfg = settings(config)
    if cfg["backend"] != "jev":
        return {"backend": "host"}
    try:
        base_url = validate_base_url(cfg["base_url"])
    except ValueError:
        base_url = "invalid"                # never echo a hand-edited value: it may hold credentials
    return {**cfg, "base_url": base_url, "key_set": bool(os.environ.get(KEY_ENV, "").strip())}


def route_task(task: str, agents: dict, role: str, cfg: dict, *, timeout: float | None = None) -> dict:
    """Ask Jev about one piece of work. Always returns a result; a failure is {"fallback": "host"} with a reason."""
    names = candidates(agents, role, task)
    out = {"backend": "jev", "role": role, "candidates": names}
    if not str(task).strip():
        return {**out, **fallback("empty task")}
    try:
        model = validate_model(cfg["model"])
    except ValueError:
        return {**out, **fallback("bad model")}
    reply, why = call_jev(build_request(task, agents, role, model=model), base_url=cfg["base_url"],
                          key=os.environ.get(KEY_ENV), timeout=TIMEOUT if timeout is None else timeout)
    if reply is None:
        return {**out, **fallback(why)}
    return {**out, **interpret(reply, ["host", *names], cfg["threshold"]), "model": model}


def read_task(source: str) -> str:
    """The task text from a file, or from standard input for `-`. At most a few times the size that is sent on."""
    limit = 4 * MAX_TASK_CHARS
    if source == "-":
        return sys.stdin.read(limit)
    with open(source, "rb") as f:
        return f.read(limit).decode("utf-8", errors="replace")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Propose an agent for one piece of work. The host decides.")
    ap.add_argument("--task", required=True, metavar="FILE",
                    help="a file holding the piece of work in plain words, or - for standard input (never the text itself, "
                         "which a shell would expand and show to other users in the process list)")
    ap.add_argument("--role", choices=("build", "consult"), required=True)
    a = ap.parse_args(argv)
    out = {"backend": "host", "role": a.role, "candidates": [], "route": None, "confidence": None, "fallback": "host"}
    try:
        task = read_task(a.task)
    except (OSError, ValueError):           # a missing file, a folder, a binary file: the host decides
        print(json.dumps({**out, **fallback("cannot read task")}))
        return 0
    try:
        import runner                       # same folder: the roster and today's usage
        config = runner.load_config()
        cfg = settings(config)
        agents = runner.agents_report()["agents"]
        out["candidates"] = candidates(agents, a.role, task)
        if cfg["backend"] == "jev":
            out = route_task(task, agents, a.role, cfg)
        else:
            out["reason"] = "router off"
    except Exception:                       # never let a router problem reach the host as a crash
        out = {**out, **fallback("internal error")}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
