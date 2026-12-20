"""route.py: Jev routing backend. No real network calls: a local fake server on 127.0.0.1 only."""
import contextlib
import importlib.util
import io
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("route", ROOT / "skills/council/scripts/route.py")
route = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(route)

RUNNER_SPEC = importlib.util.spec_from_file_location("runner_for_route", ROOT / "skills/council/scripts/runner.py")
runner = importlib.util.module_from_spec(RUNNER_SPEC)
RUNNER_SPEC.loader.exec_module(runner)
KEY = "sk-jevtest-0123456789abcdef"

AGENTS = {
    "haiku": {"seat": "claude", "roles": ["build"], "cost": "low", "good_for": ["docs", "typos"], "available": True},
    "codex-fast": {"seat": "codex", "roles": ["consult", "build"], "cost": "free",
                   "good_for": ["tests-required"], "available": False},
    "oc-kimi": {"seat": "opencode", "roles": ["consult"], "cost": "low", "good_for": [], "available": True},
    "copilot-x": {"seat": "copilot", "roles": ["consult"], "cost": "scarce",
                  "good_for": ["second opinion"], "available": True},
}


class RequestTests(unittest.TestCase):
    def test_candidates_filter_by_role_and_availability(self):
        self.assertEqual(route.candidates(AGENTS, "build"), ["haiku"])
        self.assertEqual(route.candidates(AGENTS, "consult"), ["oc-kimi"])

    def test_scarce_agents_are_candidates_only_when_the_task_names_them(self):
        self.assertEqual(route.candidates(AGENTS, "consult", "ask copilot-x about this"), ["copilot-x", "oc-kimi"])
        self.assertEqual(route.candidates(AGENTS, "consult", "a copilot-xyz thing"), ["oc-kimi"])

    def test_request_uses_the_confirmed_shape(self):
        body = route.build_request("Rename cfg to config", AGENTS, "build", model="jev-1.14.0")
        self.assertEqual(body["model"], "jev-1.14.0")
        self.assertIn("Rename cfg to config", body["state"])
        q = body["questions"]["route"]
        self.assertEqual(q["type"], "choice")
        self.assertEqual(list(q["criteria"]), ["host", "haiku"])
        self.assertEqual(q["criteria"]["haiku"], "docs, typos")
        self.assertIn("ambiguous", q["criteria"]["host"])
        self.assertTrue(q["instructions"])
        self.assertEqual(set(body), {"model", "state", "questions"})

    def test_request_sends_only_names_and_good_for_text(self):
        wire = json.dumps(route.build_request("x", AGENTS, "consult", model="m"))
        for leaked in ("opencode", "claude", "codex", '"cost"', '"seat"', "available"):
            self.assertNotIn(leaked, wire)

    def test_agent_without_good_for_gets_a_general_description(self):
        q = route.build_request("x", AGENTS, "consult", model="m")["questions"]["route"]
        self.assertEqual(q["criteria"]["oc-kimi"], "general work")

    def test_task_is_truncated_and_home_paths_and_secrets_are_removed(self):
        home = str(Path.home())
        task = f"Fix {home}/secret/proj/app.py with api_key=sk-abcdefghijklmnop " + "x" * 20000
        state = route.build_request(task, AGENTS, "build", model="m")["state"]
        self.assertNotIn(home, state)
        self.assertNotIn("sk-abcdefghijklmnop", state)
        self.assertIn("~/secret/proj/app.py", state)
        self.assertLessEqual(len(state), route.MAX_TASK_CHARS)

    def test_an_agent_called_host_is_never_offered(self):
        agents = {**AGENTS, "host": {"seat": "claude", "roles": ["build"], "good_for": [], "available": True}}
        self.assertEqual(route.candidates(agents, "build"), ["haiku"])


def reply(choice, confidence):
    return {"model": "jev-1.14.0", "answers": {"route": {"type": "choice", "choice": choice, "confidence": confidence,
                                                         "probabilities": {}}}}


class InterpretTests(unittest.TestCase):
    ALLOWED = ["host", "haiku"]

    def test_confident_known_route_is_proposed(self):
        got = route.interpret(reply("haiku", 0.91), self.ALLOWED, 0.8)
        self.assertEqual(got, {"route": "haiku", "confidence": 0.91, "fallback": None})

    def test_confidence_exactly_at_the_threshold_is_accepted(self):
        self.assertEqual(route.interpret(reply("haiku", 0.8), self.ALLOWED, 0.8)["route"], "haiku")

    def test_low_confidence_falls_back_to_host(self):
        got = route.interpret(reply("haiku", 0.5), self.ALLOWED, 0.8)
        self.assertEqual((got["route"], got["fallback"], got["confidence"]), (None, "host", 0.5))
        self.assertEqual(got["reason"], "below threshold")

    def test_unknown_route_or_bad_reply_falls_back(self):
        bad = (reply("ghost", 0.99), {"answers": {"route": {"confidence": 0.99}}}, {"answers": {}}, {"answers": []},
               "nonsense", None, [], reply("haiku", "high"), reply("haiku", True), reply("haiku", 1.5),
               reply("haiku", -0.1), reply("haiku", float("nan")), reply(["haiku"], 0.99))
        for item in bad:
            with self.subTest(reply=item):
                got = route.interpret(item, self.ALLOWED, 0.8)
                self.assertEqual((got["route"], got["fallback"]), (None, "host"))
                self.assertTrue(got["reason"])

    def test_host_route_is_accepted_as_host(self):
        got = route.interpret(reply("host", 0.95), self.ALLOWED, 0.8)
        self.assertEqual((got["route"], got["fallback"]), ("host", None))


class BaseUrlTests(unittest.TestCase):
    def test_https_and_loopback_http_are_accepted(self):
        for url, want in (("https://api.typesafe.ai", "https://api.typesafe.ai"),
                          ("https://api.us.typesafe.ai/", "https://api.us.typesafe.ai"),
                          ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
                          ("http://localhost:9/x/", "http://localhost:9/x")):
            with self.subTest(url=url):
                self.assertEqual(route.validate_base_url(url), want)

    def test_everything_else_is_refused(self):
        for url in ("http://api.typesafe.ai", "http://127.0.0.1.evil.example", "http://localhost.evil.example",
                    "http://10.0.0.5", "http://[::1]:80", "file:///etc/passwd", "ftp://example.com", "javascript:alert(1)",
                    "https://user:pw@example.com", "https://api.typesafe.ai@evil.example", "https://example.com?x=1", "https://example.com#f", "https://",
                    "", "api.typesafe.ai", "https://api.typesafe.ai:99999", None, 5,
                    "http://loc\talhost:9", "http://127.0.0.1\r\n", "http://127.0.0.1\r\nHost: x", " https://api.typesafe.ai",
                    "https://api.typesafe.ai\n", "https://api.typesafe.ai/a b", "http://127.0.0.1:80\x00"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                route.validate_base_url(url)

    def test_the_key_goes_only_to_typesafe_hosts(self):
        for url in ("https://example.com", "https://evil.typesafe.ai", "https://api.typesafe.ai.evil.example",
                    "https://typesafe.ai", "https://notapi.typesafe.ai",
                    "https://openrouter.ai/api"):
            with self.subTest(url=url), self.assertRaises(ValueError) as caught:
                route.validate_base_url(url)
            self.assertIn("api.typesafe.ai", str(caught.exception))
        self.assertEqual(route.validate_base_url("https://API.typesafe.ai"), "https://API.typesafe.ai")

    def test_model_names(self):
        self.assertEqual(route.validate_model("jev-1.14.0"), "jev-1.14.0")
        for bad in ("", " x", "a b", "x" * 65, "-x", "a;b", None, 3):
            with self.subTest(model=bad), self.assertRaises(ValueError):
                route.validate_model(bad)


class FakeServerCase(unittest.TestCase):
    """A fake Jev on 127.0.0.1; self.mode picks what it answers. Nothing leaves this machine."""

    def setUp(self):
        self.mode, self.seen, self.release = "ok", {}, threading.Event()
        case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                release = case.release          # this request's own event: a test may replace case.release
                case.seen = {"path": self.path, "auth": self.headers.get("Authorization"),
                             "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())}
                try:
                    if case.mode == "slow":
                        release.wait(3)
                    elif case.mode == "stall_after_status":
                        self.wfile.write(b"HTTP/1.0 200 OK\r\n")
                        release.wait(10)
                        return
                    elif case.mode in ("drip_header", "drip_body"):
                        # one byte every 0.3 s: each socket read succeeds, so only a total deadline stops it
                        head = b"HTTP/1.0 200 OK\r\nContent-Type: application/json\r\nContent-Length: 400\r\n\r\n"
                        if case.mode == "drip_body":
                            self.wfile.write(head)
                        for byte in (b" " * 400 if case.mode == "drip_body" else head):
                            self.wfile.write(bytes([byte]))
                            if release.wait(0.3):
                                return
                        return
                    elif case.mode == "redirect":
                        self.send_response(302)
                        self.send_header("Location", "http://127.0.0.1:1/elsewhere")
                        self.end_headers()
                        return
                    code, body = {"ok": (200, json.dumps(reply("haiku", 0.9))), "500": (500, "oops"),
                                  "401": (401, "{}"), "429": (429, "{}"), "garbage": (200, "not json"),
                                  "slow": (200, "{}")}[case.mode]
                    self.send_response(code)
                    self.end_headers()
                    self.wfile.write(body.encode())
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

        def stop():
            self.release.set()
            self.server.shutdown()
            self.server.server_close()
        self.addCleanup(stop)


class CallTests(FakeServerCase):
    def call(self, key="k-123", timeout=5, base=None):
        return route.call_jev({"state": "x"}, base_url=base or self.url, key=key, timeout=timeout)

    def test_call_sends_key_and_body_and_returns_json(self):
        got, why = self.call()
        self.assertEqual(got, reply("haiku", 0.9))
        self.assertIsNone(why)
        self.assertEqual(self.seen["path"], "/v1/systemone")
        self.assertEqual(self.seen["auth"], "Bearer k-123")
        self.assertEqual(self.seen["body"], {"state": "x"})

    def test_errors_return_a_short_reason_and_no_reply(self):
        for mode, want in (("500", "http 500"), ("401", "http 401"), ("429", "http 429"), ("garbage", "bad reply"),
                           ("redirect", "http 302")):
            with self.subTest(mode=mode):
                self.mode = mode
                self.assertEqual(self.call(), (None, want))

    def test_a_slow_server_times_out(self):
        self.mode = "slow"
        start = time.monotonic()
        self.assertEqual(self.call(timeout=0.5), (None, "timeout"))
        self.assertLess(time.monotonic() - start, 2.5)

    def test_a_server_that_drips_bytes_cannot_hold_the_call_past_the_total_limit(self):
        for mode in ("drip_header", "drip_body", "stall_after_status"):
            with self.subTest(mode=mode):
                self.mode = mode
                start = time.monotonic()
                self.assertEqual(self.call(timeout=1.0), (None, "timeout"))
                self.assertLess(time.monotonic() - start, 1.5)
                self.release.set()
                self.release = threading.Event()   # the handler thread of this mode is let go; next mode gets a fresh one

    def test_a_hang_in_name_lookup_is_cut_at_the_total_limit(self):
        stuck = threading.Event()
        with patch.object(urllib.request.OpenerDirector, "open", lambda *a, **k: stuck.wait(5)):
            start = time.monotonic()
            self.assertEqual(self.call(timeout=0.5), (None, "timeout"))
            self.assertLess(time.monotonic() - start, 1.0)
        stuck.set()

    def test_a_recursion_error_is_a_failure_not_a_crash(self):
        real = json.loads

        def deep(text, *a, **k):          # the fake server parses requests with the same json module
            if "answers" in str(text):
                raise RecursionError
            return real(text, *a, **k)
        with patch.object(json, "loads", deep):
            self.assertEqual(self.call(), (None, "bad reply"))

    def test_the_error_response_body_is_closed(self):
        body = io.BytesIO(b"nope")
        err = urllib.error.HTTPError(self.url, 500, "x", {}, body)
        with patch.object(urllib.request.OpenerDirector, "open", side_effect=err):
            self.assertEqual(self.call(), (None, "http 500"))
        self.assertTrue(body.closed)

    def test_unreachable_server_is_a_network_error(self):
        self.server.shutdown()
        self.server.server_close()
        self.assertEqual(self.call(), (None, "network error"))

    def test_missing_key_never_calls(self):
        for key in (None, "", "   "):
            self.assertEqual(self.call(key=key), (None, "no key"))
        self.assertEqual(self.seen, {})

    def test_a_key_the_header_cannot_carry_is_a_failure_not_a_crash(self):
        got, why = self.call(key="bad\nkey")
        self.assertIsNone(got)
        self.assertEqual(self.seen, {})

    def test_a_refused_base_url_is_never_called(self):
        self.assertEqual(self.call(base="http://example.com"), (None, "bad base url"))
        self.assertEqual(self.call(base="file:///etc/passwd"), (None, "bad base url"))
        self.assertEqual(self.seen, {})

    def test_the_key_never_appears_in_a_reason(self):
        for mode in ("500", "garbage", "redirect"):
            self.mode = mode
            self.assertNotIn("k-123", json.dumps(self.call()))


CONFIG = {"version": 1, "agents": {
    "haiku": {"seat": "claude", "model": "haiku", "roles": ["build"], "cost": "low", "good_for": ["docs"]},
    "codex-fast": {"seat": "codex", "roles": ["build", "consult"], "cost": "free", "good_for": ["tests"]},
    "oc-kimi": {"seat": "opencode", "model": "openrouter/moonshotai/kimi-k3.1-pro", "roles": ["consult"],
                "cost": "low", "good_for": ["review"]}}}


class CliTests(FakeServerCase):
    def setUp(self):
        super().setUp()
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patcher = patch.dict(os.environ, {"COUNCIL_HOME": self.home.name, route.KEY_ENV: KEY})
        patcher.start()
        self.addCleanup(patcher.stop)

    def config(self, **router):
        cfg = {**CONFIG, **router}
        (Path(self.home.name) / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = route.main(list(argv))
        self.assertNotIn(KEY, out.getvalue() + err.getvalue())
        return code, json.loads(out.getvalue())

    def task_file(self, text):
        path = Path(self.home.name) / f"task-{len(list(Path(self.home.name).glob('task-*')))}.txt"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def jev(self, **extra):
        self.config(router="jev", router_base_url=self.url, router_model="jev-1.14.0", router_threshold=0.8, **extra)

    def test_off_by_default_makes_no_call_and_lists_candidates(self):
        self.config()
        with patch.object(route, "call_jev", side_effect=AssertionError("network")):
            code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
        self.assertEqual(code, 0)
        self.assertEqual((out["backend"], out["route"], out["fallback"]), ("host", None, "host"))
        self.assertEqual(out["candidates"], ["codex-fast", "haiku"])

    def test_jev_proposes_a_route(self):
        self.jev()
        code, out = self.run_cli("--task", self.task_file("Fix a typo in the README"), "--role", "build")
        self.assertEqual(code, 0)
        self.assertEqual((out["backend"], out["route"], out["fallback"], out["confidence"]), ("jev", "haiku", None, 0.9))
        self.assertEqual(self.seen["auth"], f"Bearer {KEY}")
        self.assertEqual(self.seen["path"], "/v1/systemone")
        self.assertEqual(self.seen["body"]["model"], "jev-1.14.0")
        criteria = self.seen["body"]["questions"]["route"]["criteria"]
        self.assertEqual(sorted(criteria), ["codex-fast", "haiku", "host"])

    def test_agents_whose_quota_ran_out_today_are_not_offered(self):
        self.jev()
        route.usage.record({"agent": "codex-fast", "seat": "codex", "ok": False, "error": "quota"},
                           quota_text="rate limit exceeded")
        self.run_cli("--task", self.task_file("Add a test"), "--role", "build")
        self.assertEqual(sorted(self.seen["body"]["questions"]["route"]["criteria"]), ["haiku", "host"])

    def test_consult_role_offers_consult_agents(self):
        self.jev()
        self.run_cli("--task", self.task_file("Review this diff"), "--role", "consult")
        self.assertEqual(sorted(self.seen["body"]["questions"]["route"]["criteria"]), ["codex-fast", "host", "oc-kimi"])

    def test_the_request_never_carries_the_key_the_home_folder_or_the_config(self):
        self.jev()
        task = f"Edit {Path.home()}/proj/a.py and token={KEY}"
        self.run_cli("--task", self.task_file(task), "--role", "build")
        wire = json.dumps(self.seen["body"])
        for private in (KEY, str(Path.home()), self.home.name, "version"):
            self.assertNotIn(private, wire)

    def test_a_route_that_is_not_in_the_roster_falls_back(self):
        self.jev()
        self.mode = "ok"           # the fake answers "haiku"; for a consult role haiku is not a candidate
        code, out = self.run_cli("--task", self.task_file("Review this"), "--role", "consult")
        self.assertEqual((code, out["route"], out["fallback"]), (0, None, "host"))

    def test_every_failure_falls_back_to_host_with_exit_zero(self):
        self.jev()
        for mode in ("500", "401", "429", "garbage", "redirect"):
            with self.subTest(mode=mode):
                self.mode = mode
                code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
                self.assertEqual((code, out["route"], out["fallback"]), (0, None, "host"))
                self.assertTrue(out["reason"])

    def test_a_slow_router_does_not_hold_the_host(self):
        self.jev()
        self.mode = "slow"
        start = time.monotonic()
        with patch.object(route, "TIMEOUT", 0.5):
            code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertEqual((out["fallback"], out["reason"]), ("host", "timeout"))

    def test_no_key_means_no_call(self):
        self.jev()
        with patch.dict(os.environ):
            os.environ.pop(route.KEY_ENV)
            code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
        self.assertEqual((out["fallback"], out["reason"]), ("host", "no key"))
        self.assertEqual(self.seen, {})

    def test_a_key_in_config_json_is_ignored(self):
        self.jev(key=KEY, jev_api_key=KEY)
        with patch.dict(os.environ):
            os.environ.pop(route.KEY_ENV)
            code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
        self.assertEqual(out["reason"], "no key")
        self.assertEqual(self.seen, {})

    def test_an_unsafe_base_url_in_config_is_never_called(self):
        for url in ("http://example.com", "https://example.com", "file:///etc/passwd", "http://127.0.0.1.evil.example"):
            with self.subTest(url=url):
                self.config(router="jev", router_base_url=url)
                code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
                self.assertEqual((out["fallback"], out["reason"]), ("host", "bad base url"))
        self.assertEqual(self.seen, {})

    def test_bad_threshold_or_model_in_config_cannot_break_it(self):
        self.config(router="jev", router_base_url=self.url, router_threshold="high", router_model="a b")
        code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
        self.assertEqual((code, out["fallback"]), (0, "host"))
        self.config(router="jev", router_base_url=self.url, router_threshold=7)
        code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
        self.assertEqual(out["route"], "haiku")        # an invalid threshold uses the 0.8 default

    def test_a_shell_looking_task_is_data(self):
        self.jev()
        marker = Path(self.home.name) / "pwned"
        text = f"Fix $(touch {marker}) and `touch {marker}`; echo $HOME\n"
        code, out = self.run_cli("--task", self.task_file(text), "--role", "build")
        self.assertEqual(out["route"], "haiku")
        self.assertIn("$(touch", self.seen["body"]["state"])
        self.assertFalse(marker.exists())

    def test_a_task_that_is_not_a_file_is_never_sent_as_text(self):
        self.jev()
        for value in ("$(touch /tmp/x)", "Fix a typo", str(Path(self.home.name))):
            with self.subTest(value=value):
                code, out = self.run_cli("--task", value, "--role", "build")
                self.assertEqual((code, out["fallback"], out["reason"]), (0, "host", "cannot read task"))
        self.assertEqual(self.seen, {})

    def test_an_empty_task_makes_no_call(self):
        self.jev()
        code, out = self.run_cli("--task", self.task_file("   "), "--role", "build")
        self.assertEqual((out["fallback"], out["reason"]), ("host", "empty task"))
        self.assertEqual(self.seen, {})

    def test_task_can_come_from_standard_input(self):
        self.jev()
        with patch.object(sys, "stdin", io.StringIO("Fix a typo\n")):
            code, out = self.run_cli("--task", "-", "--role", "build")
        self.assertEqual(out["route"], "haiku")
        self.assertIn("Fix a typo", self.seen["body"]["state"])

    def test_an_unexpected_error_still_prints_a_host_fallback(self):
        self.jev()
        with patch.object(route.usage, "summary", side_effect=RuntimeError("boom")):
            code, out = self.run_cli("--task", self.task_file("Fix a typo"), "--role", "build")
        self.assertEqual((code, out["fallback"]), (0, "host"))


class RouterSetupTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patcher = patch.dict(os.environ, {"COUNCIL_HOME": self.home.name, route.KEY_ENV: KEY})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = Path(self.home.name) / "config.json"

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = runner.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        self.stderr = err.getvalue()
        self.assertNotIn(KEY, out.getvalue() + self.stderr)
        return code, out.getvalue()

    def saved(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_setup_saves_the_router_settings_and_no_key(self):
        code, _ = self.main("setup", "--host", "claude", "--router", "jev", "--router-threshold", "0.85",
                            "--router-base-url", "http://127.0.0.1:8123/", "--router-model", "jev-1.14.0")
        self.assertEqual(code, 0)
        cfg = self.saved()
        self.assertEqual((cfg["router"], cfg["router_threshold"], cfg["router_base_url"], cfg["router_model"]),
                         ("jev", 0.85, "http://127.0.0.1:8123", "jev-1.14.0"))
        self.assertNotIn(KEY, self.path.read_text(encoding="utf-8"))

    def test_router_alone_keeps_the_rest_of_the_config(self):
        self.path.write_text(json.dumps(CONFIG), encoding="utf-8")
        self.assertEqual(self.main("setup", "--host", "claude", "--router", "jev")[0], 0)
        cfg = self.saved()
        self.assertEqual(sorted(cfg["agents"]), ["codex-fast", "haiku", "oc-kimi"])
        self.assertEqual(cfg["router"], "jev")
        self.assertNotIn("router_base_url", cfg)

    def test_threshold_alone_updates_just_the_threshold(self):
        self.main("setup", "--host", "claude", "--router", "jev", "--router-model", "jev-preview")
        self.main("setup", "--host", "claude", "--router-threshold", "0.9")
        cfg = self.saved()
        self.assertEqual((cfg["router"], cfg["router_model"], cfg["router_threshold"]), ("jev", "jev-preview", 0.9))

    def test_router_host_switches_it_off_and_drops_the_settings(self):
        self.main("setup", "--host", "claude", "--router", "jev", "--router-threshold", "0.9")
        self.assertEqual(self.main("setup", "--host", "claude", "--router", "host")[0], 0)
        self.assertFalse([k for k in self.saved() if k.startswith("router")])

    def test_invalid_values_are_refused_and_nothing_is_saved(self):
        for extra in (("--router-threshold", "1.5"), ("--router-threshold", "-0.1"), ("--router-threshold", "nan"),
                      ("--router-threshold", "inf"), ("--router-threshold", "high"),
                      ("--router-base-url", "http://example.com"), ("--router-base-url", "https://example.com"), ("--router-base-url", "file:///etc/passwd"),
                      ("--router-base-url", "https://user:pw@example.com"),
                      ("--router-model", "a b"), ("--router-model", ""), ("--router-model=-x",),
                      ("--router", "host", "--router-threshold", "0.5")):
            with self.subTest(extra=extra):
                code, _ = self.main("setup", "--host", "claude", *extra)
                self.assertEqual(code, 1)
                self.assertIn("router", self.stderr)
        self.assertFalse(self.path.exists())

    def test_router_flags_do_not_combine_with_roster_changes(self):
        for extra in (("--add-agent", "a", "--seat", "codex", "--router", "jev"),
                      ("--add-agent", "a", "--seat", "codex", "--router-threshold", "0.9"),
                      ("--remove-agent", "a", "--router-model", "jev-preview"),
                      ("--remove-agent", "a", "--router-base-url", "https://api.typesafe.ai")):
            with self.subTest(extra=extra):
                code, _ = self.main("setup", "--host", "claude", *extra)
                self.assertEqual(code, 1)
                self.assertIn("cannot be combined", self.stderr)
        self.assertFalse(self.path.exists())

    def test_router_flags_belong_to_setup(self):
        code, _ = self.main("agents", "--router", "jev")
        self.assertEqual(code, 1)
        self.assertIn("setup", self.stderr)

    def test_the_agents_view_says_whether_the_router_is_on(self):
        self.assertEqual(json.loads(self.main("agents")[1])["router"], {"backend": "host"})
        self.main("setup", "--host", "claude", "--router", "jev", "--router-threshold", "0.9")
        self.assertEqual(json.loads(self.main("agents")[1])["router"],
                         {"backend": "jev", "threshold": 0.9, "base_url": route.DEFAULT_BASE_URL,
                          "model": route.DEFAULT_MODEL, "key_set": True})

    def test_a_hand_edited_base_url_is_shown_as_invalid_without_its_credentials(self):
        for bad in ("https://user:pw-secret@example.com", "https://example.com", "http://example.com", 7):
            with self.subTest(bad=bad):
                self.path.write_text(json.dumps({"router": "jev", "router_base_url": bad}), encoding="utf-8")
                code, out = self.main("agents")
                self.assertEqual(json.loads(out)["router"]["base_url"], "invalid")
                self.assertNotIn("pw-secret", out + self.stderr)

    def test_setup_does_not_read_or_echo_the_key(self):
        with patch.dict(os.environ):
            os.environ.pop(route.KEY_ENV)
            code, out = self.main("setup", "--host", "claude", "--router", "jev")
        self.assertEqual(code, 0)
        self.assertIn(route.KEY_ENV, self.stderr)         # a hint to set it; never its value


class MaskingTests(unittest.TestCase):
    SECRETS = {
        "aws": "AKIAIOSFODNN7EXAMPLE",
        "slack": "xoxb-123456789012-abcdefABCDEF",
        "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk",
        "gitlab": "glpat-abcdefghij0123456789",
        "github": "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "openai-style": "sk-abcdefghijklmnop",
        "basic": "Basic dXNlcjpwYXNzd29yZDEyMw==",
        "bearer": "Bearer abc.def-123",
        "assignment": "password=hunter2hunter2",
    }

    def test_each_kind_of_secret_is_masked(self):
        for name, secret in self.SECRETS.items():
            with self.subTest(kind=name):
                text = route.redact(f"before {secret} after")
                self.assertNotIn(secret.split()[-1], text)
                self.assertIn("before", text)
                self.assertIn("after", text)

    def test_url_credentials_are_masked_but_the_host_stays(self):
        text = route.redact("clone https://alice:s3cr3tpw@git.example.com/repo.git now")
        self.assertNotIn("s3cr3tpw", text)
        self.assertNotIn("alice", text)
        self.assertIn("git.example.com/repo.git", text)

    def test_a_private_key_block_is_masked_even_when_it_is_cut_off(self):
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
        whole = f"x -----BEGIN RSA PRIVATE KEY-----\n{body}\n-----END RSA PRIVATE KEY----- y"
        cut = f"x -----BEGIN PRIVATE KEY-----\n{body}\nmore"
        for text in (whole, cut):
            with self.subTest(text=text[:30]):
                self.assertNotIn(body, route.redact(text))
        self.assertTrue(route.redact(whole).endswith(" y"))

    def test_the_literal_api_key_is_masked_wherever_it_appears(self):
        with patch.dict(os.environ, {route.KEY_ENV: "plainkey-without-a-known-shape"}):
            self.assertNotIn("plainkey-without", route.redact("use plainkey-without-a-known-shape here"))

    def test_ordinary_prose_is_left_alone(self):
        text = "Add a basic retry to fetch_user() and document the token bucket in README.md"
        self.assertEqual(route.redact(text), text)

    def test_the_usage_log_masks_the_same_shapes(self):
        for name, secret in self.SECRETS.items():
            with self.subTest(kind=name):
                self.assertNotIn(secret.split()[-1], route.usage.SECRET.sub("[x]", f"error: {secret}"))


if __name__ == "__main__":
    unittest.main()
