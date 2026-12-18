"""route.py: Jev routing backend. No real network calls: a local fake server on 127.0.0.1 only."""
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("route", ROOT / "skills/council/scripts/route.py")
route = importlib.util.module_from_spec(SPEC)
with patch.object(sys, "path", sys.path.copy()):
    SPEC.loader.exec_module(route)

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
        self.assertLessEqual(len(state), route.MAX_TASK_CHARS + 600)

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
                    "https://user:pw@example.com", "https://example.com?x=1", "https://example.com#f", "https://",
                    "", "api.typesafe.ai", "https://example.com:99999", None, 5):
            with self.subTest(url=url), self.assertRaises(ValueError):
                route.validate_base_url(url)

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
                case.seen = {"path": self.path, "auth": self.headers.get("Authorization"),
                             "body": json.loads(self.rfile.read(int(self.headers["Content-Length"])).decode())}
                try:
                    if case.mode == "slow":
                        case.release.wait(3)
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
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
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


if __name__ == "__main__":
    unittest.main()
