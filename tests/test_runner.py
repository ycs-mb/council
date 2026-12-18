"""Contract tests use real subprocesses and disposable Git repositories, no model calls."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("runner", ROOT / "skills/council/scripts/runner.py")
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)
SESSION = "12345678-1234-4567-8123-123456789abc"
GOOD = {"verdict": "APPROVED", "summary": "The supplied acceptance criteria are consistent.",
        "findings": [], "coverage": ["docs/custom plan.md"], "limitations": []}

FAKE_CLI = r'''
import json, os, pathlib, sys, time
if '--version' in sys.argv:
    print('fake-cli 1.0')
    sys.exit(0)
if sys.argv[1:3] == ['mcp', 'list']:
    print(os.environ.get('FAKE_MCP', '[]'))
    sys.exit(0)
if sys.argv[1:] in (['models'], ['login', 'status'], ['auth', 'status'], ['auth', 'list']):
    sys.exit(int(os.environ.get('FAKE_SIGNED_OUT', '0')))
prompt = sys.stdin.read()
case = os.environ.get('FAKE_CASE', 'ok')
if case == 'timeout':
    time.sleep(30)
if case == 'exit':
    print('Authentication failed', file=sys.stderr)
    sys.exit(7)
if case == 'exit_quota':
    print('Error: rate limit exceeded for your plan', file=sys.stderr)
    sys.exit(7)
if case == 'empty':
    sys.exit(0)
if case == 'mutate_plan':
    pathlib.Path(os.environ['FAKE_PLAN']).write_text('Changed after launch')
if case == 'mutate_code':
    pathlib.Path('new.py').write_text('changed during inspection')
if case == 'build':
    pathlib.Path('built.py').write_text('print(42)\n')
session = '12345678-1234-4567-8123-123456789abc'
if case == 'wrong_session':
    session = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
review = {'verdict':'APPROVED', 'summary':'Inspected supplied plan.',
          'findings':[], 'coverage':['custom plan.md'], 'limitations':[]}
if case == 'revise':
    review.update(verdict='REVISE', findings=[{'id':'R1','severity':'high','path':'plan',
                  'evidence':'Deletion before successful copy loses the only copy.',
                  'fix':'Verify the new copy before removing the old one.'}])
if case == 'blocked':
    review.update(verdict='BLOCKED', coverage=[], limitations=['Required schema unavailable.'])
if case == 'malformed':
    review = {'verdict':'APPROVED'}
if case == 'arrow':
    review['summary'] = 'Sound ' + chr(0x2192) + ' ok'
def reply_text():
    """What an OpenCode or Copilot guest says: prose around the review object, as models do."""
    mark = pathlib.Path(os.environ.get('FAKE_MARK', '/nonexistent-mark'))
    bad = case == 'always_bad' or (case == 'bad_then_good' and not mark.exists())
    if case == 'bad_then_good':
        mark.write_text('seen')
    if bad:
        return 'I looked at the plan and it seems fine. {not json}'
    return 'Here is my review.\n```json\n' + json.dumps(review) + '\n```\n'
if sys.argv[1:2] == ['run']:  # OpenCode: one JSON event per line, session id on every event
    sid = sys.argv[sys.argv.index('--session') + 1] if '--session' in sys.argv else 'ses_fake1234567890'
    if case == 'wrong_session':
        sid = 'ses_other'
    if case == 'turn_failed':
        print(json.dumps({'type':'error','sessionID':sid,'error':{'type':'x','message':'quota exhausted'}}))
        sys.exit(1)
    pathlib.Path(os.environ.get('FAKE_RECORD', os.devnull)).write_text(json.dumps(
        {'argv': sys.argv[1:], 'config': os.environ.get('OPENCODE_CONFIG'), 'cwd': os.getcwd()}))
    print(json.dumps({'type':'step_start','sessionID':sid,'part':{}}))
    if case != 'incomplete':
        print(json.dumps({'type':'text','sessionID':sid,'part':{'type':'text','text':reply_text()}}))
    print(json.dumps({'type':'step_finish','sessionID':sid,'part':{'reason':'stop','tokens':{'input':10,'output':5}}}))
elif '--no-ask-user' in sys.argv:  # Copilot: JSONL events, the session id we passed is echoed
    sid = sys.argv[sys.argv.index('--session-id') + 1]
    if case == 'wrong_session':
        sid = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    pathlib.Path(os.environ.get('FAKE_RECORD', os.devnull)).write_text(json.dumps(
        {'argv': sys.argv[1:], 'spawn': os.environ.get('COPILOT_ALLOW_PROCESS_SPAWN'), 'cwd': os.getcwd()}))
    print(json.dumps({'type':'session.start','data':{'sessionId':sid}}))
    if case == 'turn_failed':
        print(json.dumps({'type':'session.error','data':{'message':'quota exhausted'}}))
        print(json.dumps({'type':'result','sessionId':sid,'exitCode':1,'usage':{'premiumRequests':0}}))
        sys.exit(1)
    if case != 'incomplete':
        print(json.dumps({'type':'assistant.message','data':{'content':reply_text(),'model':os.environ.get('FAKE_COPILOT_MODEL', sys.argv[sys.argv.index('--model') + 1] if '--model' in sys.argv else 'copilot-test'),
                                                             'phase':'final_answer'}}))
    print(json.dumps({'type':'result','sessionId':sid,'exitCode':0,'usage':{'premiumRequests':1}}))
elif '--disable-slash-commands' in sys.argv:  # Antigravity (agy): stream-json events, prompt in a file
    print('agy: starting up')
    print(json.dumps({'event':'init','conversation_id':session,'init':{'model':'gemini-test'}}))
    print(json.dumps({'event':'step_update','step_update':{'state':'ACTIVE','tool_name':'read_file'}}))
    print(json.dumps({'event':'step_update','step_update':{'state':'ERROR','tool_name':'write_file'}}))
    if case != 'incomplete':
        result = {'conversation_id':session,'status':'SUCCESS','response':json.dumps(review),
                  'structured_output':review,'usage':{'input_tokens':10}}
        if case == 'turn_failed':
            result.update(status='ERROR', error='quota exhausted')
        print(json.dumps({'event':'result','result':result}))
elif 'exec' in sys.argv:
    output = pathlib.Path(sys.argv[sys.argv.index('-o')+1])
    output.write_text('Built; proof passed.' if case == 'build' else json.dumps(review))
    print(json.dumps({'type':'thread.started', 'thread_id':session}))
    if case == 'turn_failed':
        print(json.dumps({'type':'turn.failed', 'error':{'message':'quota'}}))
    elif case != 'incomplete':
        print(json.dumps({'type':'turn.completed','usage':{'input_tokens':10,'output_tokens':5}}))
else:
    value = {'type':'result','subtype':'success','is_error':False,'session_id':session,
             'structured_output':review, 'result':'Built; proof passed.',
             'modelUsage':{'claude-test':{'inputTokens':10}},'usage':{'input_tokens':10}}
    if case == 'turn_failed':
        value.update(subtype='error_during_execution',is_error=True)
    print(json.dumps([{'type':'system','subtype':'init'}, value] if case == 'array' else value))
'''


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="claudex-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.plan = self.root / "custom plan.md"
        self.plan.write_text("# Work order\nKeep the original until the copy is verified.\n", encoding="utf-8")
        self.artifacts = self.root / "runs"
        # Saved first-use choices live under COUNCIL_HOME; never read the developer's own.
        self.home = self.root / "council-home"
        isolate = patch.dict(os.environ, {"COUNCIL_HOME": str(self.home)})
        isolate.start()
        self.addCleanup(isolate.stop)
        os.environ.pop("COUNCIL_GUEST", None)  # restored by the patch above; set when a guest runs this suite
        self.cli = self.root / "fake_cli.py"
        self.cli.write_text(FAKE_CLI)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        (self.repo / "existing.py").write_text("original\n")
        (self.repo / "delete.py").write_text("delete me\n")
        self.git("add", ".")
        self.git("commit", "-qm", "baseline")
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, stderr=subprocess.PIPE).decode()

    def invoke(self, host="claude", mode="review", case="ok", extra=()):
        args = [mode, "--host", host, "--repo", str(self.repo), "--plan", str(self.plan),
                "--artifacts", str(self.artifacts), *extra]
        old = set(self.artifacts.glob("*/result.json")) if self.artifacts.exists() else set()
        output, error = io.StringIO(), io.StringIO()
        with patch.object(runner, "cli_prefix", return_value=[sys.executable, str(self.cli)]), \
             patch.dict(os.environ, {"FAKE_CASE": case, "FAKE_PLAN": str(self.plan)}), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = runner.main(args)
        self.last_output = output.getvalue()
        new = set(self.artifacts.glob("*/result.json")) - old if self.artifacts.exists() else set()
        path = next(iter(new)) if new else None
        return code, json.loads(path.read_text()) if path else None, path, error.getvalue()

    def test_a_completed_review_is_logged(self):
        code, record, path, _ = self.invoke("claude")
        self.assertEqual(code, 0, record)
        lines = [json.loads(x) for x in (self.home / "usage.jsonl").read_text().splitlines()]
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["mode"], lines[0]["seat"], lines[0]["ok"]), ("review", record["provider"], True))
        self.assertEqual((lines[0]["agent"], lines[0]["family"]), (record["agent"], record["family"]))
        self.assertEqual(lines[0]["run_dir"], str(path.parent))

    def test_a_failing_cli_is_checked_for_quota_on_stderr_but_stderr_is_not_logged(self):
        code, record, path, _ = self.invoke("claude", case="exit_quota")
        self.assertEqual(code, 1)
        (line,) = [json.loads(x) for x in (self.home / "usage.jsonl").read_text().splitlines()]
        self.assertEqual((line["ok"], line["quota_hit"]), (False, True))
        self.assertNotIn("rate limit", line["error"])
        self.assertNotIn("rate limit", json.dumps(line))

    def test_host_role_defaults_and_builder_override(self):
        self.assertEqual(runner.resolve_roles("claude")["reviewer"], "codex")
        self.assertEqual(runner.resolve_roles("codex")["reviewer"], "claude")
        roles = runner.resolve_roles("codex", builder="claude")
        self.assertEqual((roles["planner"], roles["builder"], roles["inspector"]), ("codex", "claude", "codex"))
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("codex", "codex")

    def test_both_review_adapters_complete_and_bind_custom_plan(self):
        for host in ("claude", "codex"):
            with self.subTest(host=host):
                code, record, path, _ = self.invoke(host)
                self.assertEqual(code, 0, record)
                self.assertEqual(record["session_id"], SESSION)
                self.assertEqual(record["plan"], str(self.plan))
                self.assertEqual(record["plan_sha256"], runner.digest(self.plan.read_bytes()))
                self.assertIn(str(self.plan), (path.parent / "prompt.txt").read_text())
                self.assertEqual(record["response"]["verdict"], "APPROVED")

    def test_watch_follows_a_review_revision_build_and_inspection(self):
        spec = importlib.util.spec_from_file_location("watch", ROOT / "skills/council/scripts/watch.py")
        watch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(watch)
        room = self.home / "rooms" / "copy"
        inbox = room / "inbox"
        inbox.mkdir(parents=True)
        (inbox / "n.md").write_text("Check Windows too", encoding="utf-8")
        code, record, first, _ = self.invoke(case="revise", extra=["--room", "copy", "--message", "Is it safe?"])
        self.assertEqual(code, 0, record)
        self.assertIn("Check Windows too", self.last_output)
        self.assertNotIn("user_notes", record)
        self.assertNotIn("Check Windows too", (first.parent / "prompt.txt").read_text())
        self.assertIn("Is it safe?", (first.parent / "prompt.txt").read_text())
        code, record, approved, _ = self.invoke(extra=["--resume", str(first), "--message", "I fixed the order."])
        self.assertEqual(code, 0, record)
        self.assertNotIn("Check Windows too", self.last_output)
        self.assertEqual(record["room"], "copy")
        code, record, _, _ = self.invoke(mode="build", case="build",
                                        extra=["--builder", "codex", "--room", "copy",
                                               "--approval", str(approved), "--proof", "unit tests"])
        self.assertEqual(code, 0, record)
        code, record, _, _ = self.invoke(mode="inspect", extra=["--base", self.base, "--room", "copy",
                                                               "--builder", "codex", "--inspector", "claude"])
        self.assertEqual(code, 0, record)
        state = watch.room_state(room)
        self.assertEqual(state["working"], [])
        self.assertNotIn("Keep the original until", json.dumps(state))
        turns = [m for m in state["items"] if m["type"] == "turn"]
        self.assertEqual([m["phase"] for m in turns], ["review", "review", "build", "inspect"])
        self.assertEqual([m["verdict"] for m in turns], ["REVISE", "APPROVED", None, "APPROVED"])
        self.assertEqual(turns[0]["review"]["findings"][0]["id"], "R1")
        self.assertEqual(turns[2]["answer"], "Built; proof passed.")
        self.assertEqual(turns[-1]["seat"], "claude")

    def test_unpinned_and_explicit_model_selection(self):
        for provider in runner.PROVIDERS:
            args = runner.command(provider, "review", self.root)
            self.assertNotIn("--model", args)
            self.assertNotIn("-m", args)
            pinned = runner.command(provider, "review", self.root, "chosen-model", "high")
            self.assertIn("chosen-model", pinned)

    def test_claude_exposes_only_read_tools_and_no_mcp(self):
        args = runner.command("claude", "review", self.root)
        self.assertEqual(args[args.index("--tools")+1], "Read,Glob,Grep")
        self.assertIn("--safe-mode", args)
        self.assertIn("--strict-mcp-config", args)
        self.assertEqual(args[args.index("--permission-mode")+1], "dontAsk")

    def test_codex_resume_keeps_read_only_and_explicit_session(self):
        args = runner.command("codex", "review", self.root, session=SESSION)
        self.assertEqual(args[:3], ["exec", "resume", SESSION])
        self.assertIn('sandbox_mode="read-only"', args)
        self.assertNotIn("-s", args)
        self.assertNotIn("--last", args)

    def test_failures_never_approve_and_keep_diagnostics(self):
        for host in ("claude", "codex"):
            for case in ("exit", "empty", "malformed", "turn_failed"):
                with self.subTest(host=host, case=case):
                    code, record, path, _ = self.invoke(host, case=case)
                    self.assertEqual(code, 1)
                    self.assertEqual(record["status"], "failed")
                    self.assertTrue((path.parent / "stderr.txt").exists())
                    if case == "exit":
                        self.assertIn("Authentication failed", (path.parent / "stderr.txt").read_text())

    def test_missing_codex_completion_is_failure(self):
        code, record, _, _ = self.invoke(case="incomplete")
        self.assertEqual(code, 1)
        self.assertEqual(record["status"], "failed")

    def test_claude_array_envelope(self):
        code, record, _, _ = self.invoke("codex", case="array")
        self.assertEqual(code, 0)
        self.assertEqual(record["observed_models"], ["claude-test"])

    def test_revise_and_blocked_are_completed_but_not_approval(self):
        for case in ("revise", "blocked"):
            code, record, _, _ = self.invoke(case=case)
            self.assertEqual(code, 0)
            with self.assertRaises(runner.RunError):
                runner.check_approval(record, self.plan, self.repo)

    def test_empty_findings_allowed_but_contradictory_approval_rejected(self):
        runner.validate_review(copy.deepcopy(GOOD))
        value = copy.deepcopy(GOOD)
        value["findings"] = [{"id":"1", "severity":"high", "path":"plan", "evidence":"data loss", "fix":"retain copy"}]
        with self.assertRaises(runner.RunError):
            runner.validate_review(value)

    def test_changed_plan_invalidates_approval(self):
        _, record, _, _ = self.invoke()
        runner.check_approval(record, self.plan, self.repo)
        self.plan.write_text("Different requirements")
        with self.assertRaises(runner.RunError):
            runner.check_approval(record, self.plan, self.repo)

    def test_changed_plan_during_review_fails(self):
        code, record, _, _ = self.invoke(case="mutate_plan")
        self.assertEqual(code, 1)
        self.assertIn("changed during", record["error"])

    def test_resume_revised_plan_same_session(self):
        _, _, previous, _ = self.invoke(case="revise")
        self.plan.write_text("New revision")
        code, record, _, _ = self.invoke(extra=("--resume", str(previous)))
        self.assertEqual(code, 0, record)
        self.assertEqual(record["session_id"], SESSION)

    def test_wrong_session_is_refused(self):
        _, _, previous, _ = self.invoke()
        code, record, _, _ = self.invoke(case="wrong_session", extra=("--resume", str(previous)))
        self.assertEqual(code, 1)
        self.assertIn("different session", record["error"])

    def test_resume_wrong_provider_or_model_rejected_before_launch(self):
        _, _, previous, _ = self.invoke()
        code, record, _, error = self.invoke("codex", extra=("--resume", str(previous)))
        self.assertEqual(code, 1)
        self.assertIsNone(record)
        self.assertIn("provider", error)
        code, record, _, error = self.invoke(extra=("--resume", str(previous), "--model", "new-model"))
        self.assertEqual(code, 1)
        self.assertIsNone(record)
        self.assertIn("requested_model", error)

    def test_timeout_records_failure(self):
        code, record, _, _ = self.invoke(case="timeout", extra=("--timeout", "1"))
        self.assertEqual(code, 1)
        self.assertIn("timed out", record["error"])

    def test_unique_artifacts_and_failed_round_does_not_reuse_reply(self):
        _, _, first, _ = self.invoke()
        code, record, second, _ = self.invoke(case="empty")
        self.assertNotEqual(first, second)
        self.assertEqual(code, 1)
        self.assertNotIn("response", record)

    def test_snapshot_covers_staged_unstaged_deleted_and_new_files(self):
        (self.repo / "existing.py").write_text("staged version\n")
        self.git("add", "existing.py")
        (self.repo / "existing.py").write_text("unstaged final version\n")
        (self.repo / "delete.py").unlink()
        (self.repo / "new.py").write_text("brand new\n")
        snap = runner.snapshot(self.repo, self.base)
        self.assertEqual({f["path"] for f in snap["files"]}, {"existing.py", "delete.py", "new.py"})
        self.assertEqual(next(f for f in snap["files"] if f["path"] == "delete.py")["kind"], "deleted")
        self.assertEqual(next(f for f in snap["files"] if f["path"] == "existing.py")["sha256"],
                         runner.digest((self.repo / "existing.py").read_bytes()))

    def test_inspection_requires_other_provider_and_fresh_session(self):
        code, _, _, error = self.invoke(mode="inspect", extra=("--base", self.base, "--provider", "claude"))
        self.assertEqual(code, 1)
        self.assertIn("another model family than the builder", error)
        _, _, previous, _ = self.invoke()
        code, _, _, error = self.invoke(mode="inspect", extra=("--base", self.base, "--resume", str(previous)))
        self.assertEqual(code, 1)
        self.assertIn("fresh session", error)

    def test_changed_code_during_inspection_fails(self):
        (self.repo / "new.py").write_text("original new file")
        code, record, _, _ = self.invoke(mode="inspect", case="mutate_code", extra=("--base", self.base))
        self.assertEqual(code, 1)
        self.assertIn("Code changed", record["error"])

    def test_build_requires_explicit_review_override_and_clean_tree(self):
        code, _, _, error = self.invoke(mode="build", extra=("--proof", "python -m unittest"))
        self.assertEqual(code, 1)
        self.assertIn("--approval", error)
        (self.repo / "user_work.py").write_text("preserve me")
        code, _, _, error = self.invoke(mode="build", extra=("--unreviewed-spec", "--proof", "test"))
        self.assertEqual(code, 1)
        self.assertIn("clean checkout", error)
        self.assertEqual((self.repo / "user_work.py").read_text(), "preserve me")

    def test_build_rejects_provider_that_contradicts_builder_before_launch(self):
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            code, record, _, error = self.invoke(
                host="codex", mode="build", case="build",
                extra=("--builder", "codex", "--provider", "claude",
                       "--unreviewed-spec", "--proof", "python -m unittest"))
        self.assertEqual(code, 1, record)
        launch.assert_not_called()
        self.assertIsNone(record)
        self.assertIn("builder", error.lower())
        self.assertFalse((self.repo / "built.py").exists())
        self.assertFalse(self.artifacts.exists() and any(self.artifacts.iterdir()))

    def test_a_runner_build_is_visible_to_busy_writers_while_it_runs_and_not_after(self):
        seen = []
        real = runner.execute

        def spy(*args, **kwargs):
            seen.append(runner.worktrees.busy_writers(self.repo))
            return real(*args, **kwargs)
        self.assertEqual(runner.worktrees.busy_writers(self.repo), [])
        with patch.object(runner, "execute", side_effect=spy):
            code, record, _, _ = self.invoke(
                host="codex", mode="build", case="build",
                extra=("--builder", "codex", "--unreviewed-spec", "--proof", "python -m unittest"))
        self.assertEqual(code, 0, record)
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(seen[0]), 1, "the build was not registered as writing in the project")
        self.assertEqual(runner.worktrees.busy_writers(self.repo), [])
        self.assertFalse((Path(seen[0][0]) / "host.pid").exists())

    def test_build_accepts_explicit_provider_matching_builder(self):
        code, record, _, _ = self.invoke(
            host="codex", mode="build", case="build",
            extra=("--builder", "codex", "--provider", "codex",
                   "--unreviewed-spec", "--proof", "python -m unittest"))
        self.assertEqual(code, 0, record)
        self.assertEqual(record["provider"], record["roles"]["builder"])
        self.assertEqual(record["roles"]["inspector"], "claude")
        self.assertTrue((self.repo / "built.py").exists())

    def test_build_dispatches_approved_snapshot_and_rejects_changed_live_plan(self):
        self.plan.write_bytes(b"# Work order\r\nKeep the original until the copy is verified.\r\n")
        approved_bytes = self.plan.read_bytes()
        approved_body = self.plan.read_text(encoding="utf-8")
        _, _, approval, _ = self.invoke(host="codex")
        real_check = runner.check_approval
        unapproved_body = "UNAPPROVED REPLACEMENT: delete the original before verification."

        def change_after_check(*args, **kwargs):
            result = real_check(*args, **kwargs)
            self.plan.write_text(unapproved_body, encoding="utf-8")
            return result

        with patch.object(runner, "check_approval", side_effect=change_after_check):
            code, record, path, _ = self.invoke(
                host="codex", mode="build", case="build",
                extra=("--approval", str(approval), "--proof", "python -m unittest"))
        self.assertIsNotNone(path, record)
        prompt = (path.parent / "prompt.txt").read_text(encoding="utf-8")
        prompt_bytes = (path.parent / "prompt.txt").read_bytes()
        self.assertIn(approved_bytes, prompt_bytes)
        self.assertNotIn(b"\r\r\n", prompt_bytes)
        self.assertNotIn(unapproved_body, prompt)
        self.assertIn(approved_body, prompt)
        self.assertEqual(record["plan_sha256"], runner.digest(approved_bytes))
        self.assertEqual(code, 1, record)
        self.assertEqual(record["status"], "failed")
        self.assertTrue((self.repo / "built.py").exists())

    def test_missing_feedback_finalizes_created_run_as_failed(self):
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            code, record, _, _ = self.invoke(extra=("--feedback", str(self.root / "missing.txt")))
        self.assertEqual(code, 1)
        self.assertIsNotNone(record)
        self.assertEqual(record["status"], "failed")
        self.assertTrue(record["error"])
        self.assertGreaterEqual(record["elapsed_seconds"], 0)
        launch.assert_not_called()

    def test_invalid_utf8_feedback_finalizes_created_run_as_failed(self):
        feedback = self.root / "feedback.txt"
        feedback.write_bytes(b"Invalid UTF-8: \xff")
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            code, record, _, _ = self.invoke(extra=("--feedback", str(feedback)))
        self.assertEqual(code, 1)
        self.assertIsNotNone(record)
        self.assertEqual(record["status"], "failed")
        self.assertTrue(record["error"])
        self.assertGreaterEqual(record["elapsed_seconds"], 0)
        launch.assert_not_called()

    def test_invalid_utf8_plan_finalizes_created_run_as_failed(self):
        self.plan.write_bytes(b"Invalid UTF-8: \xff")
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            code, record, _, _ = self.invoke()
        self.assertEqual(code, 1)
        self.assertIsNotNone(record)
        self.assertEqual(record["status"], "failed")
        self.assertTrue(record["error"])
        self.assertGreaterEqual(record["elapsed_seconds"], 0)
        launch.assert_not_called()

    def test_build_resume_keeps_initial_baseline_and_existing_build_changes(self):
        extra = ("--builder", "codex", "--unreviewed-spec", "--proof", "python -m unittest")
        code, record, path, _ = self.invoke(mode="build", case="build", extra=extra)
        self.assertEqual(code, 0, record)
        self.assertEqual(record["base"], self.base)
        code, record, _, _ = self.invoke(mode="build", case="build", extra=extra+("--resume", str(path)))
        self.assertEqual(code, 0, record)
        self.assertEqual(record["base"], self.base)
        (self.repo / "user_work.py").write_text("intervening edit")
        code, _, _, error = self.invoke(mode="build", case="build", extra=extra+("--resume", str(path)))
        self.assertEqual(code, 1)
        self.assertIn("Checkout changed", error)

    def test_completed_round_exits_0_when_stdout_cannot_encode_the_record(self):
        # Issue #31: a reply character outside the console code page turned a saved,
        # completed round into exit 1. U+2192 is outside cp1252 (an em dash is not).
        out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with patch.object(runner, "cli_prefix", return_value=[sys.executable, str(self.cli)]), \
             patch.dict(os.environ, {"FAKE_CASE": "arrow"}), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = runner.main(["review", "--host", "codex", "--repo", str(self.repo), "--plan",
                                str(self.plan), "--artifacts", str(self.artifacts)])
        record = json.loads(next(self.artifacts.glob("*/result.json")).read_text(encoding="utf-8"))
        self.assertEqual((code, record["status"]), (0, "completed"))

    def test_builders_load_no_user_hooks_or_mcp_tools(self):
        claude = runner.command("claude", "build", self.root)
        self.assertEqual(json.loads(claude[claude.index("--settings") + 1]), {"disableAllHooks": True})
        self.assertEqual(claude[claude.index("--mcp-config") + 1], '{"mcpServers":{}}')
        self.assertIn("--strict-mcp-config", claude)
        codex = runner.command("codex", "build", self.root)
        self.assertEqual(codex.count("--disable"), 3)
        self.assertIn("notify=[]", codex)

    def test_staged_rename_lists_old_path_as_deleted(self):
        self.git("mv", "delete.py", "moved.py")
        files = {f["path"]: f["kind"] for f in runner.snapshot(self.repo, self.base)["files"]}
        self.assertEqual((files.get("delete.py"), files.get("moved.py")), ("deleted", "file"))

    def test_git_subdirectory_is_refused_as_repo(self):
        # Manifest paths are repository-root relative; a subfolder would misread them.
        (self.repo / "sub").mkdir()
        code, _, _, error = self.invoke(mode="inspect", extra=("--base", self.base, "--repo", str(self.repo / "sub")))
        self.assertEqual(code, 1)
        self.assertIn("repository root", error)

    def test_codex_reviews_switch_off_plugins_apps_and_every_mcp_server(self):
        # Issue #28: MCP and plugin tools act outside the read-only shell sandbox.
        servers = json.dumps([{"name": "github", "enabled": True}, {"name": "off", "enabled": False}])
        with patch.dict(os.environ, {"FAKE_MCP": servers}):
            code, record, _, _ = self.invoke()  # Claude host: Codex reviews
        self.assertEqual(code, 0)
        argv = json.loads((Path(record["artifacts"]) / "command.json").read_text(encoding="utf-8"))
        self.assertEqual(record["disabled_mcp_servers"], ["github"])
        self.assertIn("mcp_servers.github.enabled=false", argv)
        self.assertNotIn("mcp_servers.off.enabled=false", argv)
        self.assertEqual(argv.count("--disable"), 3)

    def test_codex_review_fails_closed_when_mcp_listing_is_unusable(self):
        for listing in ("not json", json.dumps([{"name": "bad name; rm", "enabled": True}])):
            with patch.dict(os.environ, {"FAKE_MCP": listing}):
                code, record, _, _ = self.invoke()
            self.assertEqual((code, record["status"]), (1, "failed"))
            self.assertIn("MCP server", record["error"])
            self.assertFalse((Path(record["artifacts"]) / "command.json").exists())

    def test_codex_records_effective_settings_from_its_rollout(self):
        # Issue #38: the effective model/effort/sandbox live in Codex's session rollout.
        home = self.root / "codex-home"
        day = home / "sessions" / "2026" / "10" / "14"
        day.mkdir(parents=True)
        context = {"type": "turn_context", "payload": {"model": "gpt-test", "effort": "low",
                                                       "sandbox_policy": {"type": "read-only"}}}
        (day / f"rollout-2026-10-14T00-00-00-{SESSION}.jsonl").write_text(
            "\n".join([json.dumps({"type": "session_meta"}), json.dumps(context), ""]), encoding="utf-8")
        with patch.dict(os.environ, {"CODEX_HOME": str(home)}):
            code, record, _, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertEqual((record["effective_model"], record["effective_effort"], record["effective_sandbox"]),
                         ("gpt-test", "low", "read-only"))
        self.assertEqual(record["observed_models"], [])

    def test_codex_run_without_rollout_still_completes(self):
        with patch.dict(os.environ, {"CODEX_HOME": str(self.root / "missing")}):
            code, record, _, _ = self.invoke()
        self.assertEqual(code, 0)
        self.assertNotIn("effective_model", record)

    def test_artifacts_cannot_contaminate_target_checkout(self):
        code, _, _, error = self.invoke(extra=("--artifacts", str(self.repo / "runs")))
        self.assertEqual(code, 1)
        self.assertIn("outside", error)

    # --- Council: a third family (Gemini through Antigravity), saved choices, connectors ---

    def configure(self, **values):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps(values), encoding="utf-8")

    def argv_of(self, record):
        return json.loads((Path(record["artifacts"]) / "command.json").read_text(encoding="utf-8"))

    def test_agent_name_launches_its_seat_with_its_model_and_effort(self):
        self.configure(agents={"codex-deep": {"seat": "codex", "model": "gpt-6-astra", "effort": "high"}})
        code, record, path, _ = self.invoke("claude", extra=("--reviewer", "codex-deep"))
        self.assertEqual(code, 0)
        argv = json.loads((path.parent / "command.json").read_text(encoding="utf-8"))
        self.assertIn("gpt-6-astra", argv)                       # -m from the agent
        self.assertIn('model_reasoning_effort="high"', argv)     # effort from the agent
        self.assertEqual((record["provider"], record["agent"], record["family"]),
                         ("codex", "codex-deep", "codex"))
        self.assertEqual(record["requested_model"], "gpt-6-astra")

    def test_same_family_agent_cannot_review_for_its_host(self):
        self.configure(agents={"opus": {"seat": "claude", "model": "opus"}})
        code, _, _, error = self.invoke("claude", extra=("--reviewer", "opus"))
        self.assertEqual(code, 1)
        self.assertIn("another model family", error)

    def test_nothing_saved_keeps_two_provider_roles(self):
        expected = {("claude", None): ("codex", "codex"), ("claude", "codex"): ("codex", "claude"),
                    ("codex", None): ("claude", "claude"), ("codex", "claude"): ("claude", "codex")}
        for (host, builder), (reviewer, inspector) in expected.items():
            roles = runner.resolve_roles(host, builder=builder, config=runner.load_config())
            self.assertEqual((roles["reviewer"], roles["inspector"]), (reviewer, inspector), (host, builder))

    def test_three_seats_pick_a_cold_inspector_and_never_the_builder(self):
        config = {"seats": ["claude", "codex", "gemini"], "default_guest": {"claude": "gemini"}}
        roles = runner.resolve_roles("claude", config=config)
        self.assertEqual((roles["reviewer"], roles["builder"], roles["inspector"]), ("gemini", "claude", "codex"))
        self.assertEqual(runner.resolve_roles("claude", builder="codex", config=config)["inspector"], "gemini")
        roles = runner.resolve_roles("codex", config=config)  # no guest saved for this host
        self.assertEqual((roles["reviewer"], roles["inspector"]), ("claude", "gemini"))
        self.assertEqual(runner.resolve_roles("claude", reviewer="codex", config=config)["reviewer"], "codex")
        for bad in ({"reviewer": "claude"}, {"builder": "codex", "inspector": "codex"}):
            with self.assertRaises(runner.RunError):
                runner.resolve_roles("claude", config=config, **bad)

    def test_saved_default_guest_reviews_and_explicit_reviewer_wins(self):
        self.configure(seats=["claude", "codex", "gemini"], default_guest={"claude": "gemini"})
        _, record, _, _ = self.invoke()
        self.assertEqual((record["provider"], record["roles"]["reviewer"]), ("gemini", "gemini"))
        _, record, _, _ = self.invoke(extra=("--reviewer", "codex"))
        self.assertEqual((record["provider"], record["roles"]["reviewer"]), ("codex", "codex"))

    def test_gemini_review_is_read_only_structured_and_bound_to_the_plan(self):
        code, record, path, _ = self.invoke(extra=("--reviewer", "gemini"))
        self.assertEqual(code, 0, record)
        self.assertEqual((record["provider"], record["session_id"]), ("gemini", SESSION))
        self.assertEqual(record["response"]["verdict"], "APPROVED")
        self.assertEqual(record["observed_models"], ["gemini-test"])
        self.assertEqual((record["tools_used"], record["refused_tool_calls"]), ({"read_file": 1}, 1))
        run, argv = path.parent, self.argv_of(record)
        rules = json.loads((run / "gemini-settings.json").read_text(encoding="utf-8"))["permissions"]
        self.assertEqual(rules["deny"][:3], ["write_file(*)", "command(*)", "mcp(*)"])
        self.assertTrue({"read_url(*)", "execute_url(*)", "download_url(*)"} <= set(rules["deny"]))
        self.assertEqual(argv[argv.index("--mode") + 1], "accept-edits")
        self.assertEqual(len(rules["allow"]), 2)
        self.assertTrue(all(rule.startswith("read_file(") and "\\" not in rule for rule in rules["allow"]))
        self.assertEqual(argv[argv.index("--settings") + 1], str(run / "gemini-settings.json"))
        self.assertEqual(argv[argv.index("--json-schema") + 1], str(run / "schema.json"))
        self.assertIn("prompt.txt", argv[argv.index("-p") + 1])
        self.assertNotIn(self.plan.read_text(encoding="utf-8"), argv[argv.index("-p") + 1])
        for flag in ("--dangerously-skip-permissions", "--agent", "--add-dir"):
            self.assertNotIn(flag, argv)
        self.assertIn("--disable-slash-commands", argv)
        runner.check_approval(record, self.plan, self.repo)
        self.plan.write_text("Different requirements")
        with self.assertRaises(runner.RunError):
            runner.check_approval(record, self.plan, self.repo)

    def test_gemini_resume_uses_the_explicit_conversation_and_refuses_another(self):
        _, _, previous, _ = self.invoke(case="revise", extra=("--reviewer", "gemini"))
        code, record, _, _ = self.invoke(extra=("--reviewer", "gemini", "--resume", str(previous)))
        self.assertEqual(code, 0, record)
        argv = self.argv_of(record)
        self.assertEqual(argv[argv.index("--conversation") + 1], SESSION)
        code, record, _, _ = self.invoke(case="wrong_session",
                                         extra=("--reviewer", "gemini", "--resume", str(previous)))
        self.assertEqual(code, 1)
        self.assertIn("different session", record["error"])

    def test_gemini_failures_never_approve(self):
        for case in ("exit", "empty", "malformed", "turn_failed", "incomplete"):
            with self.subTest(case=case):
                code, record, _, _ = self.invoke(case=case, extra=("--reviewer", "gemini"))
                self.assertEqual((code, record["status"]), (1, "failed"))
                with self.assertRaises(runner.RunError):
                    runner.check_approval(record, self.plan, self.repo)

    def test_review_schema_and_validation_agree_on_severity(self):
        item = runner.REVIEW_SCHEMA["properties"]["findings"]["items"]["properties"]["severity"]
        self.assertEqual(item["enum"], ["high", "medium", "low"])
        value = copy.deepcopy(GOOD)
        value.update(verdict="REVISE", findings=[{"id": "1", "severity": "critical", "path": "plan",
                                                  "evidence": "data loss", "fix": "retain copy"}])
        with self.assertRaises(runner.RunError):
            runner.validate_review(value)

    def test_gemini_inspects_as_third_seat_but_is_never_a_delegated_builder(self):
        self.configure(seats=["claude", "codex", "gemini"], default_guest={"claude": "gemini"})
        (self.repo / "new.py").write_text("print(1)\n")
        code, record, path, _ = self.invoke(mode="inspect", extra=("--base", self.base, "--builder", "codex"))
        self.assertEqual(code, 0, record)
        self.assertEqual((record["provider"], record["roles"]["inspector"]), ("gemini", "gemini"))
        self.assertIn("new.py", (path.parent / "prompt.txt").read_text(encoding="utf-8"))
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            code, record, _, error = self.invoke(mode="build", case="build", extra=(
                "--builder", "gemini", "--unreviewed-spec", "--proof", "python -m unittest"))
        self.assertEqual(code, 1)
        launch.assert_not_called()
        self.assertIn("Gemini cannot be a delegated builder", error)
        self.assertFalse((self.repo / "built.py").exists())

    def test_provider_cannot_contradict_a_named_role_and_gemini_can_host(self):
        code, record, _, error = self.invoke(extra=("--reviewer", "gemini", "--provider", "codex"))
        self.assertEqual((code, record), (1, None))
        self.assertIn("contradicts", error)
        roles = runner.resolve_roles("gemini")  # an Antigravity host builds directly, as any host does
        self.assertEqual((roles["reviewer"], roles["builder"], roles["inspector"]), ("claude", "gemini", "codex"))
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", builder="gemini")  # but is never a delegated builder
        code, record, _, _ = self.invoke(host="gemini")
        self.assertEqual((code, record["provider"]), (0, "claude"))

    def test_inspector_stays_cold_when_the_approval_names_another_reviewer(self):
        self.configure(seats=["claude", "codex", "gemini"], default_guest={"claude": "gemini"})
        _, _, approval, _ = self.invoke(extra=("--reviewer", "codex"))  # the user overrode the saved guest
        (self.repo / "new.py").write_text("print(1)\n")
        _, record, _, _ = self.invoke(mode="inspect", extra=("--base", self.base, "--approval", str(approval)))
        self.assertEqual(record["roles"]["inspector"], "gemini")
        _, record, _, _ = self.invoke(mode="inspect", extra=("--base", self.base))
        self.assertEqual(record["roles"]["inspector"], "codex")

    def test_inspector_is_chosen_against_the_agent_that_reviewed(self):
        self.configure(seats=["claude", "codex", "gemini"], agents={"cx": {"seat": "codex", "model": "gpt-x"}})
        code, review, approval, _ = self.invoke(extra=("--reviewer", "cx"))
        self.assertEqual((code, review["agent"], review["provider"]), (0, "cx", "codex"))
        (self.repo / "new.py").write_text("print(1)\n")
        code, record, _, _ = self.invoke(mode="inspect", extra=("--base", self.base, "--approval", str(approval)))
        self.assertEqual(code, 0, record)
        self.assertEqual((record["roles"]["reviewer"], record["roles"]["inspector"]), ("cx", "gemini"))

    def new_seat_agents(self):
        self.configure(seats=["claude", "codex", "gemini"], agents={
            "oc-glm": {"seat": "opencode", "model": "openrouter/z-ai/glm-5.4", "roles": ["consult"]},
            "oc-coder": {"seat": "opencode", "model": "openrouter/moonshotai/kimi-k2.7-code", "roles": ["build"]},
            "cp-kimi": {"seat": "copilot", "family": "kimi", "model": "kimi-pro", "roles": ["consult"], "max_credits": 40},
            "cp-std": {"seat": "copilot", "family": "kimi", "roles": ["consult"]}})   # no model: refused
        self.record = self.root / "fake-record.json"

    def invoke_new(self, reviewer, case="ok", extra=(), mode="review"):
        env = {"FAKE_RECORD": str(self.record), "FAKE_MARK": str(self.root / "fake-mark")}
        with patch.dict(os.environ, env):
            return self.invoke(mode=mode, case=case, extra=("--reviewer", reviewer, *extra))

    def test_an_opencode_agent_reviews_with_its_own_family_and_a_locked_config(self):
        self.new_seat_agents()
        code, record, path, error = self.invoke_new("oc-glm")
        self.assertEqual((code, record["status"]), (0, "completed"), (record, error))
        self.assertEqual((record["provider"], record["agent"], record["family"]), ("opencode", "oc-glm", "glm"))
        self.assertEqual(record["response"]["verdict"], "APPROVED")
        self.assertEqual(record["session_id"], "ses_fake1234567890")
        self.assertEqual(record["usage"], {"input": 10, "output": 5})
        argv = self.argv_of(record)
        self.assertEqual(argv[argv.index("--agent") + 1], "council-review")
        self.assertEqual(argv[argv.index("-m") + 1], "openrouter/z-ai/glm-5.4")
        self.assertNotIn("--auto", argv)
        run_dir = path.parent
        cfg = json.loads((run_dir / "opencode.json").read_text(encoding="utf-8"))
        self.assertNotIn("council-build", cfg["agents"])
        self.assertEqual(json.loads(self.record.read_text())["config"], str(run_dir / "opencode.json"))
        self.assertIn("exactly these keys", (run_dir / "prompt.txt").read_text(encoding="utf-8"))

    def test_a_copilot_agent_reviews_read_only_with_the_session_it_was_given(self):
        self.new_seat_agents()
        code, record, path, error = self.invoke_new("cp-kimi")
        self.assertEqual((code, record["status"]), (0, "completed"), (record, error))
        self.assertEqual((record["provider"], record["family"]), ("copilot", "kimi"))
        seen = json.loads(self.record.read_text())
        self.assertEqual(seen["spawn"], "0")
        argv = seen["argv"]
        self.assertEqual(sorted(argv[i + 1] for i, x in enumerate(argv) if x == "--deny-tool"),
                         sorted(["memory", "shell", "write", "url", "read(.env)", "read(.env.*)", "read(*.env)"]))
        self.assertIn("--available-tools", argv)
        self.assertEqual(argv[argv.index("--max-ai-credits") + 1], "40")
        self.assertEqual(argv[argv.index("--model") + 1], "kimi-pro")
        self.assertEqual(record["session_id"], argv[argv.index("--session-id") + 1])
        self.assertEqual(seen["cwd"], str(self.repo))

    def test_a_model_override_cannot_launder_a_same_family_reviewer(self):
        self.new_seat_agents()
        for extra in (("--model", "openrouter/anthropic/claude-x"), ("--model", "claude-sonnet-5-5")):
            with self.subTest(extra=extra), patch.object(runner, "execute", wraps=runner.execute) as launch:
                code, record, _, error = self.invoke_new("oc-glm", extra=extra)
                self.assertEqual((code, record), (1, None))
                self.assertIn("another model family", error)
                launch.assert_not_called()
        # the same override with a model from a different family than the host is fine
        code, record, _, error = self.invoke_new("oc-glm", extra=("--model", "openrouter/z-ai/glm-5.3"))
        self.assertEqual((code, record["family"]), (0, "glm"), error)

    def test_a_model_override_cannot_launder_an_inspector_of_the_builders_family(self):
        self.new_seat_agents()
        (self.repo / "new.py").write_text("print(1)\n")
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            env = {"FAKE_RECORD": str(self.record), "FAKE_MARK": str(self.root / "fake-mark")}
            with patch.dict(os.environ, env):
                code, record, _, error = self.invoke(mode="inspect", extra=(
                    "--inspector", "oc-glm", "--builder", "codex", "--base", self.base,
                    "--model", "openrouter/openai/gpt-6"))
        self.assertEqual((code, record), (1, None))
        self.assertIn("another model family", error)
        launch.assert_not_called()

    def test_a_multi_family_agent_needs_a_model_to_review_or_inspect(self):
        self.new_seat_agents()
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            code, record, _, error = self.invoke_new("cp-std")           # family set, model left to Copilot's `auto`
            self.assertEqual((code, record), (1, None))
            self.assertIn("needs a model", error)
            launch.assert_not_called()
        # naming one on the command line is enough
        code, record, _, error = self.invoke_new("cp-std", extra=("--model", "kimi-pro"))
        self.assertEqual((code, record["family"]), (0, "kimi"), error)

    def test_a_result_from_a_model_of_another_family_than_claimed_is_refused(self):
        self.new_seat_agents()
        with patch.dict(os.environ, {"FAKE_COPILOT_MODEL": "claude-sonnet-5-5"}):
            code, record, _, _ = self.invoke_new("cp-kimi")
        self.assertEqual((code, record["status"]), (1, "failed"))
        self.assertIn("family", record["error"])

    def test_a_result_from_a_model_with_an_unreadable_vendor_is_accepted_only_if_it_is_the_one_asked_for(self):
        self.new_seat_agents()
        config = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        config["agents"]["cp-odd"] = {"seat": "copilot", "family": "kimi", "model": "opaque-x", "roles": ["consult"]}
        (self.home / "config.json").write_text(json.dumps(config), encoding="utf-8")
        # Copilot answered with some other model whose vendor cannot be read: nothing says it is the claimed family
        with patch.dict(os.environ, {"FAKE_COPILOT_MODEL": "copilot-test"}):
            code, record, _, _ = self.invoke_new("cp-odd")
        self.assertEqual((code, record["status"]), (1, "failed"))
        self.assertIn("cannot be tied to the kimi family", record["error"])
        # the same opaque id the agent was asked to run is what it was checked against
        code, record, _, _ = self.invoke_new("cp-odd")
        self.assertEqual((code, record["status"]), (0, "completed"))

    def test_the_retry_runs_inside_the_same_timeout_budget(self):
        self.new_seat_agents()
        timeouts = []
        real = runner.execute

        def spy(argv, prompt, repo, run_dir, timeout, **kw):
            timeouts.append(timeout)
            return real(argv, prompt, repo, run_dir, timeout, **kw)
        with patch.object(runner, "execute", side_effect=spy):
            code, record, _, error = self.invoke_new("oc-glm", case="bad_then_good", extra=("--timeout", "100"))
        self.assertEqual((code, record.get("retried")), (0, True), (record, error))
        self.assertEqual(timeouts[0], 100)
        self.assertLessEqual(timeouts[1], 99)

    def test_a_reply_without_a_valid_review_gets_one_retry_in_the_same_session(self):
        self.new_seat_agents()
        for agent in ("oc-glm", "cp-kimi"):
            with self.subTest(agent=agent):
                (self.root / "fake-mark").unlink(missing_ok=True)
                code, record, path, error = self.invoke_new(agent, case="bad_then_good")
                self.assertEqual((code, record["status"], record.get("retried")), (0, "completed", True), (record, error))
                self.assertIn("No structured review", record["first_error"])
                feedback = (path.parent / "retry.txt").read_text(encoding="utf-8")
                self.assertIn("not a valid review", feedback)
                self.assertTrue((path.parent / "stdout-1.txt").is_file())
                argv = json.loads((path.parent / "command-retry.json").read_text(encoding="utf-8"))
                self.assertIn(record["session_id"], argv)           # resumed, not started again
                self.assertTrue(any("retry.txt" in a for a in argv))

    def test_two_bad_replies_are_a_failed_review_that_cannot_approve(self):
        self.new_seat_agents()
        code, record, path, _ = self.invoke_new("oc-glm", case="always_bad")
        self.assertEqual((code, record["status"]), (1, "failed"))
        self.assertIn("No structured review", record["error"])
        with self.assertRaises(runner.RunError):
            runner.check_approval(record, self.plan, self.repo)
        code, record, _, _ = self.invoke_new("oc-glm", case="malformed")      # JSON, but not a review
        self.assertEqual((code, record["status"]), (1, "failed"))

    def test_failed_or_mismatched_new_seat_runs_do_not_approve(self):
        self.new_seat_agents()
        for agent in ("oc-glm", "cp-kimi"):
            for case in ("turn_failed", "incomplete", "exit"):
                with self.subTest(agent=agent, case=case):
                    code, record, _, _ = self.invoke_new(agent, case=case)
                    self.assertEqual((code, record["status"]), (1, "failed"))

    def test_new_seats_never_build_through_the_runner(self):
        self.new_seat_agents()
        with patch.object(runner, "execute", wraps=runner.execute) as launch:
            code, record, _, error = self.invoke(mode="build", extra=(
                "--builder", "cp-kimi", "--unreviewed-spec", "--proof", "python -m unittest"))
            self.assertEqual((code, record), (1, None))
            self.assertIn("not allowed to build", error)
            code, record, _, error = self.invoke(mode="build", extra=(
                "--builder", "oc-coder", "--unreviewed-spec", "--proof", "python -m unittest"))
            self.assertEqual((code, record), (1, None))
            self.assertIn("hand-off level", error)
            # a Copilot agent whose roster entry says it may build is still refused
            self.configure(agents={"cp-b": {"seat": "copilot", "family": "kimi", "roles": ["consult", "build"]}})
            code, record, _, error = self.invoke(mode="build", extra=(
                "--builder", "cp-b", "--unreviewed-spec", "--proof", "python -m unittest"))
            self.assertEqual(code, 1)
            self.assertIn("only gives opinions", error)
        launch.assert_not_called()
        with self.assertRaises(runner.RunError):
            runner.command("copilot", "build", Path("/r"))
        with self.assertRaises(runner.RunError):
            runner.command("opencode", "build", Path("/r"))

    def test_a_bare_new_seat_or_an_agent_of_unknown_family_cannot_review(self):
        self.new_seat_agents()
        self.configure(agents={"oc-none": {"seat": "opencode", "roles": ["consult"]}})
        for name in ("opencode", "copilot", "oc-none"):
            with self.subTest(name=name):
                code, record, _, error = self.invoke(extra=("--reviewer", name))
                self.assertEqual((code, record), (1, None))
                self.assertIn("family", error)
                code, record, _, error = self.invoke(extra=("--provider", name))
                self.assertEqual((code, record), (1, None))
                self.assertIn("family", error)

    def test_an_opencode_agent_on_the_hosts_family_cannot_review_without_the_same_family_setup(self):
        self.configure(agents={"oc-claude": {"seat": "opencode", "model": "openrouter/anthropic/claude-x"}})
        code, record, _, error = self.invoke(extra=("--reviewer", "oc-claude"))
        self.assertEqual((code, record), (1, None))
        self.assertIn("another model family", error)

    def test_session_ids_are_checked_in_each_seats_own_format(self):
        valid = runner.valid_session
        self.assertTrue(valid("claude", SESSION) and valid("copilot", SESSION) and valid("gemini", SESSION))
        self.assertTrue(valid("opencode", "ses_d7a91d95effeknA1b63hWXh4F7"))
        self.assertFalse(valid("opencode", SESSION))
        self.assertFalse(valid("opencode", "ses_"))
        self.assertFalse(valid("opencode", "ses_a b"))
        self.assertFalse(valid("claude", "ses_d7a91d95effe"))
        self.assertFalse(valid("copilot", None))

    def test_opencode_gets_the_long_default_timeout_and_copilot_the_short_one(self):
        self.new_seat_agents()
        with patch.object(runner, "execute", return_value=0) as launch:
            self.invoke_new("oc-glm")
            self.invoke_new("cp-kimi")
        self.assertEqual([call.args[4] for call in launch.call_args_list], [1500, 600])

    def test_a_consult_only_agent_cannot_be_the_builder(self):
        self.configure(agents={"ro": {"seat": "codex", "roles": ["consult"]}})
        code, record, _, error = self.invoke(mode="build", extra=(
            "--builder", "ro", "--unreviewed-spec", "--proof", "python -m unittest"))
        self.assertEqual((code, record), (1, None))
        self.assertIn("not allowed to build", error)
        self.assertFalse((self.repo / "built.py").exists())

    def test_a_guest_cannot_call_guests_and_children_are_marked(self):
        with patch.dict(os.environ, {"COUNCIL_GUEST": "1"}):
            code, record, _, error = self.invoke()
            self.assertEqual((code, record), (1, None))
            self.assertIn("guest", error)
            self.assertEqual(self.run_main("seats")[0], 0)  # looking is still allowed
        with patch.object(runner.subprocess, "Popen", wraps=runner.subprocess.Popen) as popen:
            self.invoke()
        launches = [call for call in popen.call_args_list if call.kwargs.get("stdin") == subprocess.PIPE]
        self.assertEqual(launches[-1].kwargs["env"]["COUNCIL_GUEST"], "1")

    def test_old_runner_path_forwards_to_the_moved_runner(self):
        stub = ROOT / "skills/claudex-loop/scripts/runner.py"
        result = subprocess.run([sys.executable, str(stub), "roles", "--host", "claude"],
                                capture_output=True, text=True, env={**os.environ, "COUNCIL_HOME": str(self.home)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["reviewer"], "codex")

    def test_gemini_gets_a_longer_default_timeout(self):
        with patch.object(runner, "execute", return_value=0) as launch:
            self.invoke(extra=("--reviewer", "gemini"))
            self.invoke()
        self.assertEqual([call.args[4] for call in launch.call_args_list], [1500, 600])

    def test_builders_get_connectors_only_when_the_user_chose_them(self):
        servers = json.dumps([{"name": "github", "enabled": True}])
        build = ("--builder", "codex", "--unreviewed-spec", "--proof", "python -m unittest")
        with patch.dict(os.environ, {"FAKE_MCP": servers}):
            _, off, _, _ = self.invoke(mode="build", case="build", extra=build)  # nothing saved: off (#43)
            self.git("clean", "-fdq")
            self.configure(build_connectors=True)
            _, on, _, _ = self.invoke(mode="build", case="build", extra=build)
        self.assertEqual((off["build_connectors"], off["disabled_mcp_servers"]), (False, ["github"]))
        self.assertIn("mcp_servers.github.enabled=false", self.argv_of(off))
        self.assertEqual((on["build_connectors"], on["disabled_mcp_servers"]), (True, []))
        self.assertNotIn("mcp_servers.github.enabled=false", self.argv_of(on))
        self.assertIn("--strict-mcp-config", runner.command("claude", "build", self.root))
        opted_in = runner.command("claude", "build", self.root, connectors=True)
        self.assertNotIn("--strict-mcp-config", opted_in)
        self.assertEqual(json.loads(opted_in[opted_in.index("--settings") + 1]), {"disableAllHooks": True})

    def run_main(self, *args, env=None):
        output, error = io.StringIO(), io.StringIO()
        with patch.object(runner, "cli_prefix", return_value=[sys.executable, str(self.cli)]), \
             patch.dict(os.environ, env or {}), \
             contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = runner.main(list(args))
        return code, output.getvalue(), error.getvalue()

    def test_windows_claude_login_only_targets_the_native_cli_for_the_current_user(self):
        name = "CLAUDE_CODE_OAUTH_TOKEN"
        native = self.root / ".local" / "bin" / "claude.exe"
        native.parent.mkdir(parents=True, exist_ok=True)
        native.touch()
        registry = MagicMock(REG_SZ=1, REG_EXPAND_SZ=2)
        registry.QueryValueEx.return_value = ("fictional-login", 1)
        with patch.object(sys, "platform", "win32"), patch.object(Path, "home", return_value=self.root), \
             patch.dict(sys.modules, {"winreg": registry}), patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(runner.windows_claude_env(["other/claude.exe"]))
            self.assertIsNone(runner.windows_claude_env(["node", str(native)]))
            for variable in (name, "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CONFIG_DIR"):
                with patch.dict(os.environ, {variable: "explicit"}):
                    self.assertIsNone(runner.windows_claude_env([str(native)]))
            registry.OpenKey.assert_not_called()
            self.assertEqual(runner.windows_claude_env([str(native)]), {name: "fictional-login"})
            registry.OpenKey.assert_called_once_with(registry.HKEY_CURRENT_USER, "Environment")
            self.assertEqual(registry.QueryValueEx.call_args.args[-1], name)
            self.assertNotIn(name, os.environ)
            registry.QueryValueEx.side_effect = FileNotFoundError()
            self.assertIsNone(runner.windows_claude_env([str(native)]))

    def test_clean_profile_uses_windows_login_after_an_explicit_signed_out_response(self):
        native = self.root / ".local" / "bin" / "claude.exe"
        native.parent.mkdir(parents=True, exist_ok=True)
        native.touch()
        name = "CLAUDE_CODE_OAUTH_TOKEN"
        registry = MagicMock(REG_SZ=1, REG_EXPAND_SZ=2)
        registry.QueryValueEx.return_value = ("fictional-login", 1)
        def run(cmd, **kwargs):
            if cmd[1:] == ["--version"]:
                return subprocess.CompletedProcess(cmd, 0, b"Claude Code")
            self.assertEqual(cmd[1:], ["auth", "status"])
            if (kwargs.get("env") or {}).get(name) == "fictional-login":
                return subprocess.CompletedProcess(cmd, 0, b'{"loggedIn":true,"authMethod":"oauth_token"}')
            return subprocess.CompletedProcess(cmd, 1, b'{"loggedIn":false,"authMethod":"none","apiProvider":"firstParty"}')
        with patch.object(sys, "platform", "win32"), patch.object(Path, "home", return_value=self.root), \
             patch.dict(sys.modules, {"winreg": registry}), patch.dict(os.environ, {}, clear=True), \
             patch.object(runner, "cli_prefix", return_value=[str(native)]), \
             patch.object(runner.subprocess, "run", side_effect=run) as child:
            report = runner.probe_seat("claude")
            self.assertTrue(report["signed_in"])
            self.assertEqual(child.call_count, 3)
            self.assertFalse(child.call_args_list[1].kwargs.get("env"))
            self.assertNotIn(name, os.environ)
            self.assertNotIn("fictional-login", json.dumps(report))
            self.assertFalse((runner.council_home() / "config.json").exists())
            # Direct Ask and Loop launches use the same decision without needing a prior discovery.
            self.assertEqual(runner.provider_env("claude", [str(native)], {}), {name: "fictional-login"})
            self.assertEqual(registry.QueryValueEx.call_count, 2)
            self.assertFalse(runner.probe_seat("claude", windows_claude_login=False)["signed_in"])
            self.assertEqual(registry.QueryValueEx.call_count, 2)

    def test_auto_login_respects_active_sessions_and_ambiguous_auth_results(self):
        with patch.object(runner, "windows_claude_candidate", return_value=True), \
             patch.object(runner, "windows_claude_env") as login:
            for code, text in ((0, b'{"loggedIn":true}'), (1, b'not valid JSON'), (1, b'{}'),
                               (2, b'{"loggedIn":false}'), (1, b'{"loggedIn":false,"authMethod":"api_key"}'),
                               (1, b'{"loggedIn":false,"apiProvider":"bedrock"}')):
                check = subprocess.CompletedProcess([], code, text)
                self.assertIsNone(runner.provider_env("claude", ["claude"], {}, status=check))
            with patch.object(runner, "login_status", side_effect=subprocess.TimeoutExpired("claude", 1)):
                self.assertIsNone(runner.provider_env("claude", ["claude"], {}))
            login.assert_not_called()

    def test_automatic_login_handles_absent_credentials_and_respects_opt_out(self):
        with patch.object(runner, "windows_claude_candidate", return_value=True), \
             patch.object(runner, "windows_claude_env", return_value=None) as login, \
             patch.object(runner, "login_status", return_value=subprocess.CompletedProcess(
                 [], 1, b'{"loggedIn":false}')) as status:
            self.assertIsNone(runner.provider_env("claude", ["claude"], {"windows_claude_login":False}))
            self.assertIsNone(runner.provider_env("gemini", ["agy"], {}))
            self.assertIsNone(runner.provider_env("codex", ["codex"], {}))
            status.assert_not_called()
            login.assert_not_called()
            self.assertIsNone(runner.provider_env("claude", ["claude"], {}))
            login.assert_called_once()

    def test_explicit_claude_login_override_only_applies_to_claude_auth_status(self):
        env = {"CLAUDE_CODE_OAUTH_TOKEN": "fictional-login"}
        with patch.object(runner, "cli_prefix", side_effect=lambda p: [p]), \
             patch.object(runner, "windows_claude_env", return_value=env) as login, \
             patch.object(runner.subprocess, "run", return_value=subprocess.CompletedProcess(
                 [], 0, b'{"loggedIn": true}')) as child:
            runner.probe_seat("claude")
            for other in ("codex", "gemini"):
                runner.probe_seat(other, windows_claude_login=True)
            login.assert_not_called()
            report = runner.probe_seat("claude", windows_claude_login=True)
            login.assert_called_once_with(["claude"])
            launches = [c for c in child.call_args_list if c.kwargs.get("env")]
            self.assertEqual([c.args[0] for c in launches], [["claude", "auth", "status"]])
            self.assertEqual(launches[0].kwargs["env"], env)
            self.assertTrue(report["signed_in"])
            self.assertNotIn("fictional-login", json.dumps(report))

    def test_saved_claude_login_preserves_setup_and_can_be_switched_off(self):
        original = {"version": 1, "seats": ["claude", "codex", "gemini"],
                    "default_guest": {"claude": "gemini"}, "build_connectors": True,
                    "models": {"gemini": {"model": "demo"}}, "checked": {"claude": {"works": True}}}
        self.configure(**original)
        args = ("setup", "--host", "codex", "--windows-claude-login")
        with patch.object(runner, "windows_claude_env",
                          side_effect=lambda _: {**os.environ, "FAKE_SIGNED_OUT": "0"}) as login:
            code, output, error = self.run_main(*args, "on")
            self.assertEqual(code, 0, error)
            self.assertEqual(json.loads(output), {**original, "windows_claude_login": True})
            login.assert_not_called()
            code, output, error = self.run_main("seats", "--host", "codex", env={"FAKE_SIGNED_OUT": "1"})
            self.assertEqual(code, 0, error)
            self.assertEqual(json.loads(output)["usable_guests"], ["claude"])
            login.assert_called_once()
            code, _, error = self.run_main(*args, "off")
            self.assertEqual(code, 0, error)
            self.assertEqual(runner.load_config(), {**original, "windows_claude_login": False})
            _, output, _ = self.run_main("seats", "--host", "codex", env={"FAKE_SIGNED_OUT": "1"})
            self.assertFalse(json.loads(output)["seats"]["claude"]["signed_in"])
            login.assert_called_once()
            self.assertEqual(self.run_main(*args, "auto")[0], 0)
            self.assertEqual(runner.load_config(), original)

    def test_verified_seats_set_defaults_for_every_host_without_overwriting_preferences(self):
        config = {"checked": {p:{"works":True} for p in runner.PROVIDERS}}
        self.assertEqual(runner.saved_guest(config, "codex"), "gemini")
        self.assertEqual(runner.saved_guest(config, "gemini"), "codex")
        self.assertEqual(runner.saved_guest(config, "claude"), "gemini")
        roles = runner.resolve_roles("codex", config=config)
        self.assertEqual((roles["reviewer"], roles["inspector"]), ("gemini", "claude"))
        self.assertNotIn("default_guest", config)
        config["checked"]["gemini"]["works"] = False
        self.assertEqual(runner.saved_guest(config, "codex"), "claude")
        self.assertEqual(runner.resolve_roles("codex", config=config)["inspector"], "claude")
        config["checked"]["claude"]["works"] = False
        self.assertEqual(runner.saved_guest(config, "codex"), "codex")
        self.assertIn("same_family", runner.resolve_roles("codex", config=config))
        config["default_guest"] = {"codex":"claude"}
        self.assertEqual(runner.saved_guest(config, "codex"), "claude")
        config["seats"] = ["codex", "gemini"]
        self.assertIsNone(runner.saved_guest(config, "codex"))

    def test_login_setup_uses_the_requested_choice_before_checking_the_default_guest(self):
        args = ("setup", "--host", "codex", "--default-guest", "claude", "--windows-claude-login")
        with patch.object(runner, "windows_claude_env",
                          side_effect=lambda _: {**os.environ, "FAKE_SIGNED_OUT": "0"}):
            code, _, error = self.run_main(*args, "on", env={"FAKE_SIGNED_OUT": "1"})
            self.assertEqual(code, 0, error)
            code, _, error = self.run_main(*args, "off", env={"FAKE_SIGNED_OUT": "1"})
            self.assertEqual(code, 1)
            self.assertIn("not signed in", error)
            self.assertIs(runner.load_config()["windows_claude_login"], True)
            self.assertEqual(self.run_main("setup", "--host", "claude", "--default-guest", "codex")[0], 0)
            self.assertIs(runner.load_config()["windows_claude_login"], True)

    def test_login_setup_refuses_to_overwrite_unreadable_choices(self):
        self.home.mkdir()
        path = self.home / "config.json"
        for data in ("{", "[]"):
            path.write_text(data, encoding="utf-8")
            code, _, error = self.run_main("setup", "--host", "codex", "--windows-claude-login", "on")
            self.assertEqual(code, 1)
            self.assertIn("No settings changed", error)
            self.assertEqual(path.read_text(encoding="utf-8"), data)
            self.assertEqual(runner.load_config(), {})

    def test_saved_login_only_accepts_a_boolean_and_respects_session_override(self):
        with patch.object(runner, "windows_claude_env", return_value={"login":"test"}) as login:
            for value in (False, None, 1, "true", "false", "on", {}):
                self.assertIsNone(runner.provider_env("claude", ["claude"], {"windows_claude_login":value}))
            config = {"windows_claude_login":True}
            for seat in ("gemini", "codex"):
                self.assertIsNone(runner.provider_env(seat, [seat], config))
            self.assertIsNone(runner.provider_env("claude", ["claude"], config, windows_claude_login=False))
            login.assert_not_called()
            self.assertEqual(runner.provider_env("claude", ["claude"], config), {"login":"test"})
            login.assert_called_once_with(["claude"])

    def test_loop_uses_saved_login_only_in_claude_children(self):
        self.configure(windows_claude_login=True)
        cases = [("review", ()), ("inspect", ("--base", self.base)),
                 ("build", ("--builder", "claude", "--unreviewed-spec", "--proof", "python -m unittest"))]
        with patch.object(runner, "windows_claude_env",
                          side_effect=lambda _: {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": "fictional-login"}) as login:
            for mode, extra in cases:
                with self.subTest(mode=mode), patch.object(runner.subprocess, "Popen", wraps=runner.subprocess.Popen) as proc:
                    code, record, path, error = self.invoke(host="codex", mode=mode, extra=extra)
                    self.assertEqual(code, 0, error)
                    self.assertEqual(record["provider"], "claude")
                    calls = [c for c in proc.call_args_list if (c.kwargs.get("env") or {}).get(
                        "CLAUDE_CODE_OAUTH_TOKEN") == "fictional-login"]
                    self.assertEqual(len(calls), 1)
                    self.assertIn("-p", calls[0].args[0])
                    self.assertEqual(calls[0].kwargs["env"]["COUNCIL_GUEST"], "1")
                    self.assertNotIn("fictional-login", json.dumps([record, self.argv_of(record)]))
            self.assertEqual(login.call_count, 3)
            self.assertEqual(self.invoke(host="claude")[0], 0)
            self.assertEqual(login.call_count, 3)

    def test_seats_reports_what_is_installed_and_suggests_a_guest(self):
        code, output, _ = self.run_main("seats", "--host", "claude")
        report = json.loads(output)
        self.assertEqual(code, 0)
        self.assertEqual(set(report["seats"]), set(runner.PROVIDERS))
        self.assertTrue(all(seat["installed"] and seat["version"] == "fake-cli 1.0"
                            for seat in report["seats"].values()))
        # Copilot has no cheap local sign-in check, and `opencode auth list` exits 0 whether or not anything
        # is configured (and a free model needs no login): unknown, not a guess.
        self.assertTrue(all(seat["signed_in"] for name, seat in report["seats"].items()
                            if name not in ("copilot", "opencode")))
        self.assertIsNone(report["seats"]["copilot"]["signed_in"])
        self.assertIsNone(report["seats"]["opencode"]["signed_in"])
        self.assertEqual((report["needs_setup"], report["suggested_default_guest"]), (True, "gemini"))
        self.assertEqual(report["usable_guests"], ["gemini", "codex"])
        code, output, _ = self.run_main("seats", "--host", "claude", env={"FAKE_SIGNED_OUT": "1"})
        report = json.loads(output)
        self.assertEqual((report["suggested_default_guest"], report["usable_guests"]), (None, []))
        with patch.object(runner, "cli_prefix", side_effect=runner.RunError("missing")):
            self.assertFalse(runner.probe_seat("gemini")["installed"])

    def test_one_working_tool_falls_back_to_a_fresh_copy_of_the_host(self):
        def only_claude(provider, override=None):
            if provider != "claude":
                raise runner.RunError("missing")
            return [sys.executable, str(self.cli)]
        output = io.StringIO()
        with patch.object(runner, "cli_prefix", side_effect=only_claude), contextlib.redirect_stdout(output):
            self.assertEqual(runner.main(["seats", "--host", "claude"]), 0)
            report = json.loads(output.getvalue())
            self.assertEqual((report["usable_guests"], report["suggested_default_guest"],
                              report["same_family_fallback"], report["needs_setup"]), ([], "claude", True, True))
            self.assertEqual(runner.main(["setup", "--host", "claude", "--default-guest", "claude"]), 0)
            output.seek(0), output.truncate()
            self.assertEqual(runner.main(["seats", "--host", "claude"]), 0)
            self.assertFalse(json.loads(output.getvalue())["needs_setup"])
        config = runner.load_config()
        self.assertEqual((config["seats"], config["default_guest"]), (["claude"], {"claude": "claude"}))
        roles = runner.resolve_roles("claude", config=config)
        self.assertEqual((roles["reviewer"], roles["builder"], roles["inspector"]), ("claude", "claude", "claude"))
        self.assertEqual(roles["same_family"], ["reviewer", "inspector"])

    def test_same_family_is_only_allowed_when_the_user_saved_it(self):
        with self.assertRaisesRegex(runner.RunError, "must be another model family"):
            runner.resolve_roles("claude", "claude")
        with self.assertRaisesRegex(runner.RunError, "different model family from the builder"):
            runner.resolve_roles("claude", inspector="claude")
        three = {"seats": ["claude", "codex", "gemini"], "default_guest": {"claude": "claude"}}
        roles = runner.resolve_roles("claude", config=three)
        self.assertEqual(roles["reviewer"], "claude")
        self.assertNotEqual(roles["inspector"], "claude")      # another family is there, so it inspects
        self.assertEqual(roles["same_family"], ["reviewer"])
        self.assertNotIn("same_family", runner.resolve_roles("claude"))

    def test_a_seat_that_failed_the_live_test_is_not_offered(self):
        self.home.mkdir(parents=True, exist_ok=True)
        (self.home / "config.json").write_text(json.dumps(
            {"checked": {"gemini": {"works": False}, "codex": {"works": True}}}), encoding="utf-8")
        code, output, _ = self.run_main("seats", "--host", "claude")
        report = json.loads(output)
        self.assertEqual((report["usable_guests"], report["suggested_default_guest"]), (["codex"], "codex"))
        self.assertEqual([report["seats"][p]["works"] for p in ("gemini", "codex", "claude")], [False, True, None])

    def test_setup_saves_choices_per_host_and_rejects_a_bad_guest(self):
        code, _, error = self.run_main("setup", "--host", "claude")
        self.assertEqual(code, 1)
        self.assertIn("setup needs --default-guest", error)
        code, _, _ = self.run_main("setup", "--host", "claude", "--default-guest", "gemini",
                                   "--build-connectors", "on")
        self.assertEqual(code, 0)
        code, _, _ = self.run_main("setup", "--host", "codex", "--default-guest", "claude")
        saved = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["default_guest"], {"claude": "gemini", "codex": "claude"})
        self.assertEqual((saved["seats"], saved["build_connectors"]), (["claude", "codex", "gemini"], True))
        code, output, _ = self.run_main("seats", "--host", "claude")
        self.assertFalse(json.loads(output)["needs_setup"])
        code, output, _ = self.run_main("roles", "--host", "claude")
        self.assertEqual(json.loads(output)["reviewer"], "gemini")
        code, _, error = self.run_main("roles")
        self.assertEqual(code, 1)
        self.assertIn("--host is required", error)
        code, _, error = self.run_main("roles", "--host", "claude", "--reviewer", "gemini", "--provider", "codex")
        self.assertEqual(code, 1)
        self.assertIn("contradicts", error)

    def test_setup_keeps_an_earlier_choice_of_seats(self):
        self.run_main("setup", "--host", "claude", "--default-guest", "codex", "--seats", "claude,codex")
        self.run_main("setup", "--host", "codex", "--default-guest", "claude")
        saved = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["seats"], ["claude", "codex"])  # Gemini was left out and stays out
        self.run_main("setup", "--host", "codex", "--default-guest", "gemini")
        saved = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["seats"], ["claude", "codex", "gemini"])  # naming it as the guest adds it

    def test_run_records_default_to_the_council_home_not_the_temp_folder(self):
        output, error = io.StringIO(), io.StringIO()
        with patch.object(runner, "cli_prefix", return_value=[sys.executable, str(self.cli)]),              patch.dict(os.environ, {"FAKE_CASE": "ok", "FAKE_PLAN": str(self.plan)}),              contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = runner.main(["review", "--host", "claude", "--repo", str(self.repo), "--plan", str(self.plan)])
        self.assertEqual(code, 0, error.getvalue())
        records = list((self.home / "runs").glob("*/result.json"))
        self.assertEqual(len(records), 1)

    def test_saved_seats_decide_the_fallback_reviewer_and_signed_out_seats_are_left_out(self):
        config = {"seats": ["codex", "gemini"], "default_guest": {"gemini": "codex"}}
        self.assertEqual(runner.resolve_roles("codex", config=config)["reviewer"], "gemini")
        with patch.object(runner, "probe_seat", side_effect=lambda p: {"installed": True, "signed_in": p != "codex"}):
            self.run_main("setup", "--host", "claude", "--default-guest", "gemini")
        saved = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["seats"], ["claude", "gemini"])
        self.assertEqual(runner.resolve_roles("claude", config=saved)["inspector"], "gemini")
        self.assertEqual(list(self.home.glob("*.tmp")), [])

    def test_formal_codex_calls_switch_hooks_and_saved_rules_off(self):
        for mode, session in (("review", None), ("review", SESSION), ("build", None), ("build", SESSION)):
            args = runner.command("codex", mode, self.root, session=session)
            self.assertIn("hooks", [args[i + 1] for i, a in enumerate(args) if a == "--disable"])
            self.assertIn("--ignore-rules", args)
            self.assertEqual("sandbox_workspace_write.writable_roots=[]" in args, mode == "build")

    def test_setup_drops_defaults_that_point_outside_the_seats_and_refuses_a_signed_out_guest(self):
        self.run_main("setup", "--host", "claude", "--default-guest", "gemini")
        self.run_main("setup", "--host", "codex", "--default-guest", "claude", "--seats", "claude,codex")
        saved = json.loads((self.home / "config.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["seats"], saved["default_guest"]), (["claude", "codex"], {"codex": "claude"}))
        self.assertEqual(runner.resolve_roles("claude", config=saved)["reviewer"], "codex")
        self.assertEqual(list(self.home.glob("*.tmp")), [])
        code, _, error = self.run_main("setup", "--host", "claude", "--default-guest", "gemini",
                                       env={"FAKE_SIGNED_OUT": "1"})
        self.assertEqual(code, 1)
        self.assertIn("not signed in", error)

    def test_a_relative_council_home_is_resolved_before_the_checkout_check(self):
        here = os.getcwd()
        os.chdir(self.repo)  # a relative path only means something from a known folder
        self.addCleanup(os.chdir, here)
        inside = "council-home"
        output, error = io.StringIO(), io.StringIO()
        with patch.object(runner, "cli_prefix", return_value=[sys.executable, str(self.cli)]),              patch.dict(os.environ, {"FAKE_CASE": "ok", "COUNCIL_HOME": inside}),              contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            code = runner.main(["review", "--host", "claude", "--repo", str(self.repo), "--plan", str(self.plan)])
        self.assertEqual(code, 1)
        self.assertIn("outside", error.getvalue())

    @unittest.skipUnless(os.name == "nt", "npm .cmd shims exist only on Windows")
    def test_only_known_npm_shims_are_unwrapped_on_windows(self):
        shim = self.root / "agy.cmd"
        shim.write_text("@echo off")
        with self.assertRaises(runner.RunError):
            runner.cli_prefix("gemini", str(shim))


class AgentRoleTests(unittest.TestCase):
    CONFIG = {"seats": ["claude", "codex", "gemini"], "agents": {
        "opus": {"seat": "claude", "model": "opus"},
        "codex-fast": {"seat": "codex", "model": "gpt-6-luna"},
        "agy-pro": {"seat": "gemini", "model": "gemini-pro"},
    }}

    def test_agent_names_are_accepted_for_every_role(self):
        roles = runner.resolve_roles("claude", reviewer="agy-pro", builder="claude",
                                     inspector="codex-fast", config=self.CONFIG)
        self.assertEqual((roles["reviewer"], roles["builder"], roles["inspector"]),
                         ("agy-pro", "claude", "codex-fast"))
        self.assertNotIn("same_family", roles)

    def test_same_family_agent_as_reviewer_is_refused_without_same_family_setup(self):
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", reviewer="opus", config=self.CONFIG)

    def test_inspector_of_builders_family_is_refused(self):
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", reviewer="agy-pro", builder="codex-fast",
                                 inspector="codex", config=self.CONFIG)

    def test_unknown_name_is_a_runerror(self):
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", reviewer="ghost", config=self.CONFIG)

    def test_an_agent_can_be_the_builder_and_the_inspector_avoids_its_family(self):
        roles = runner.resolve_roles("claude", builder="codex-fast", config=self.CONFIG)
        self.assertEqual((roles["builder"], roles["reviewer"], roles["inspector"]),
                         ("codex-fast", "codex", "gemini"))
        self.assertEqual(roles.get("same_family"), None)

    def test_a_gemini_agent_is_not_a_delegated_builder(self):
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", builder="agy-pro", config=self.CONFIG)


class RetryBudgetTests(unittest.TestCase):
    def test_the_retry_gets_what_is_left_of_the_timeout_not_a_second_full_one(self):
        self.assertEqual(runner.retry_budget(1500, 400.4), 1099)
        self.assertEqual(runner.retry_budget(600, 0), 600)
        with self.assertRaisesRegex(runner.RunError, "no time left"):
            runner.retry_budget(600, 590)
        with self.assertRaises(runner.RunError):
            runner.retry_budget(600, 900)


class NewSeatReplyTests(unittest.TestCase):
    def reply(self, text):
        event = {"type": "text", "sessionID": "ses_abc123", "part": {"id": "p1", "type": "text", "text": text}}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "stdout.txt").write_text(json.dumps(event) + "\n", encoding="utf-8")
            return runner.parse_result("opencode", "review", Path(tmp))

    def test_a_deeply_nested_reply_is_a_retryable_invalid_review_not_a_crash(self):
        for text in ('{"a":' + "[" * 100000, "{" * 200000):
            with self.subTest(text=text[:12]), self.assertRaises(runner.InvalidReview) as caught:
                self.reply(text)
            self.assertEqual(caught.exception.session, "ses_abc123")

    def test_a_quoted_review_next_to_the_real_one_is_refused_as_ambiguous(self):
        good = {"verdict": "APPROVED", "summary": "ok", "findings": [], "coverage": ["a.py"], "limitations": []}
        other = dict(good, summary="quoted from the repo")
        got = self.reply(json.dumps(good))
        self.assertEqual(got["response"]["verdict"], "APPROVED")
        with self.assertRaises(runner.InvalidReview):
            self.reply(json.dumps(other) + "\n" + json.dumps(good))


class NewSeatRoleTests(unittest.TestCase):
    """OpenCode and Copilot run many families: only a named agent with a known family can take a role."""
    CONFIG = {"seats": ["claude", "codex", "gemini", "opencode", "copilot"], "agents": {
        "oc-glm": {"seat": "opencode", "model": "openrouter/z-ai/glm-5.4"},
        "oc-gpt": {"seat": "opencode", "model": "openrouter/openai/gpt-6"},
        "oc-nomodel": {"seat": "opencode"},
        "copilot-std": {"seat": "copilot"},
        "copilot-gpt": {"seat": "copilot", "model": "gpt-6-luna"},
    }}

    def test_an_opencode_agent_can_review_and_has_its_models_family(self):
        roles = runner.resolve_roles("claude", reviewer="oc-glm", config=self.CONFIG)
        self.assertEqual(roles["reviewer"], "oc-glm")
        self.assertEqual(runner.roster.resolve("oc-glm", self.CONFIG)["family"], "glm")

    def test_a_bare_seat_or_an_agent_of_unknown_family_cannot_take_a_role(self):
        for role in ("reviewer", "builder", "inspector"):
            for name in ("opencode", "copilot", "oc-nomodel", "copilot-std"):
                with self.subTest(role=role, name=name), self.assertRaisesRegex(runner.RunError, "family"):
                    runner.resolve_roles("claude", **{role: name}, config=self.CONFIG)

    def test_unknown_family_seats_are_never_picked_for_you(self):
        # verified, saved, and listed: still not the default inspector
        config = {**self.CONFIG, "checked": {p: {"works": True} for p in runner.PROVIDERS}}
        roles = runner.resolve_roles("codex", config=config)
        self.assertNotIn("opencode", roles.values())
        self.assertNotIn("copilot", roles.values())

    def test_whoever_builds_never_grades_by_family_across_seats(self):
        # an OpenCode agent on an OpenAI model is the codex family: it cannot inspect a codex build
        with self.assertRaises(runner.RunError):
            runner.resolve_roles("claude", reviewer="oc-glm", builder="codex", inspector="oc-gpt", config=self.CONFIG)
        # and an OpenCode agent on a GLM model can
        roles = runner.resolve_roles("claude", reviewer="oc-gpt", builder="codex", inspector="oc-glm",
                                     config=self.CONFIG)
        self.assertEqual(roles["inspector"], "oc-glm")

    def test_the_two_new_seats_cannot_host(self):
        for seat in ("opencode", "copilot"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                runner.main(["roles", "--host", seat])
        self.assertEqual(runner.HOSTS, ("claude", "codex", "gemini"))

    def test_setup_does_not_add_the_new_seats_to_the_default_lineup(self):
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"COUNCIL_HOME": home}), \
             patch.object(runner, "cli_prefix", return_value=[sys.executable, "-c", ""]), \
             patch.object(runner, "probe_seat", return_value={"signed_in": True}), \
             contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.main(["setup", "--host", "claude", "--default-guest", "codex"]), 0)
            self.assertEqual(runner.load_config()["seats"], ["claude", "codex", "gemini"])
            self.assertEqual(runner.main(["setup", "--host", "claude", "--default-guest", "codex",
                                          "--seats", "claude,codex,opencode"]), 0)
            self.assertEqual(runner.load_config()["seats"], ["claude", "codex", "opencode"])


class AgentSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.dict(os.environ, {"COUNCIL_HOME": self.temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = runner.main(list(argv))
        self.stderr = err.getvalue()
        return code, out.getvalue()

    def test_add_list_remove(self):
        code, _ = self.main("setup", "--host", "claude", "--add-agent", "oc-kimi", "--seat", "codex",
                            "--model", "gpt-6-luna", "--roles", "consult,build", "--cost", "free",
                            "--good-for", "tests,small-features")
        self.assertEqual(code, 0)
        code, out = self.main("agents")
        listed = json.loads(out)
        self.assertEqual(listed["agents"]["oc-kimi"]["model"], "gpt-6-luna")
        self.assertEqual(listed["agents"]["oc-kimi"]["family"], "codex")
        self.assertEqual(self.main("setup", "--host", "claude", "--remove-agent", "oc-kimi")[0], 0)
        self.assertNotIn("oc-kimi", json.loads(self.main("agents")[1])["agents"])

    def test_agents_lists_entries_that_were_skipped_with_the_error(self):
        (Path(self.temp.name) / "config.json").write_text(json.dumps({"agents": {
            "ok-one": {"seat": "codex"}, "broken": {"seat": "nope"}, "liar": {"seat": "claude", "family": "gemini"}}}),
            encoding="utf-8")
        report = json.loads(self.main("agents")[1])
        self.assertEqual(list(report["agents"]), ["ok-one"])
        self.assertIn("seat must be one of", report["skipped"]["broken"])
        self.assertIn("family", report["skipped"]["liar"])

    def test_agents_show_today_and_drop_an_agent_whose_quota_ran_out(self):
        (Path(self.temp.name) / "config.json").write_text(json.dumps({"agents": {
            "codex-fast": {"seat": "codex"}, "agy-pro": {"seat": "gemini"}}}), encoding="utf-8")
        runner.usage.record({"agent": "codex-fast", "seat": "codex", "ok": True, "seconds": 3})
        runner.usage.record({"agent": "codex-fast", "seat": "codex", "ok": False, "error": "429 rate limit"})
        report = json.loads(self.main("agents")[1])
        fast, pro = report["agents"]["codex-fast"], report["agents"]["agy-pro"]
        self.assertEqual((fast["today"]["calls"], fast["today"]["quota_hit"], fast["available"]), (2, True, False))
        self.assertEqual((pro["today"], pro["available"]), ({}, True))
        self.assertEqual(report["seats_today"]["codex"], {})        # the agent's calls are not the bare seat's
        self.assertEqual(set(report["seats_today"]), {"claude", "codex", "gemini", "opencode", "copilot"})

    def configure_agents(self, **agents):
        (Path(self.temp.name) / "config.json").write_text(json.dumps({"agents": agents}), encoding="utf-8")

    def available(self):
        report = json.loads(self.main("agents")[1])
        return {n: a["available"] for n, a in report["agents"].items()}, report

    def test_quota_is_per_account_for_codex_so_a_sibling_agent_is_unavailable_too(self):
        self.configure_agents(**{"codex-fast": {"seat": "codex"}, "codex-deep": {"seat": "codex"},
                                 "agy-pro": {"seat": "gemini"}})
        runner.usage.record({"agent": "codex-fast", "seat": "codex", "ok": False, "error": "429 too many requests"})
        got, report = self.available()
        self.assertEqual(got, {"codex-fast": False, "codex-deep": False, "agy-pro": True})
        self.assertEqual(report["seat_quota_hit"], {"claude": False, "codex": True, "gemini": False,
                                                    "opencode": False, "copilot": False})

    def test_quota_is_per_account_for_opencode_even_across_model_families(self):
        self.configure_agents(**{"oc-gpt": {"seat": "opencode", "model": "openrouter/openai/gpt-6"},
                                 "oc-glm": {"seat": "opencode", "model": "openrouter/z-ai/glm-5.4"},
                                 "codex-fast": {"seat": "codex"}})
        runner.usage.record({"agent": "oc-glm", "seat": "opencode", "ok": False, "error": "429 rate limit"})
        got, report = self.available()
        self.assertEqual(got, {"oc-gpt": False, "oc-glm": False, "codex-fast": True})
        self.assertTrue(report["seat_quota_hit"]["opencode"])

    def test_a_quota_hit_on_the_bare_seat_makes_its_agents_unavailable(self):
        self.configure_agents(**{"codex-fast": {"seat": "codex"}})
        runner.usage.record({"agent": None, "seat": "codex", "ok": False, "error": "usage limit reached"})
        self.assertEqual(self.available()[0], {"codex-fast": False})

    def test_claude_limits_are_per_model_so_only_the_agents_own_hit_counts(self):
        self.configure_agents(opus={"seat": "claude", "model": "opus"}, haiku={"seat": "claude", "model": "haiku"})
        runner.usage.record({"agent": "opus", "seat": "claude", "ok": False, "error": "usage limit reached"})
        self.assertEqual(self.available()[0], {"opus": False, "haiku": True})

    def test_a_later_good_call_makes_the_agent_available_again(self):
        self.configure_agents(**{"codex-fast": {"seat": "codex"}, "codex-deep": {"seat": "codex"}})
        runner.usage.record({"agent": "codex-fast", "seat": "codex", "ok": False, "error": "429 too many requests"})
        runner.usage.record({"agent": "codex-fast", "seat": "codex", "ok": True})
        self.assertEqual(self.available()[0], {"codex-fast": True, "codex-deep": True})

    def test_a_bare_seat_call_with_a_quota_hit_shows_under_seats_today(self):
        runner.usage.record({"agent": None, "seat": "gemini", "ok": False, "error": "quota exceeded"})
        report = json.loads(self.main("agents")[1])
        self.assertTrue(report["seats_today"]["gemini"]["quota_hit"])

    def test_names_are_lowercased(self):
        self.assertEqual(self.main("setup", "--host", "claude", "--add-agent", "Opus-X", "--seat", "codex",
                                   "--roles", "consult")[0], 0)
        self.assertIn("opus-x", json.loads(self.main("agents")[1])["agents"])
        self.assertEqual(self.main("setup", "--host", "claude", "--remove-agent", "OPUS-X")[0], 0)
        self.assertEqual(json.loads(self.main("agents")[1])["agents"], {})

    def test_setup_refuses_contradictory_or_mixed_agent_flags(self):
        base = ("setup", "--host", "claude")
        for extra in (("--add-agent", "a", "--seat", "codex", "--remove-agent", "a"),
                      ("--add-agent", "a", "--seat", "codex", "--default-guest", "codex"),
                      ("--remove-agent", "a", "--seats", "claude,codex"),
                      ("--add-agent", "a", "--seat", "codex", "--build-connectors", "on"),
                      ("--remove-agent", "a", "--windows-claude-login", "on")):
            with self.subTest(extra=extra):
                code, _ = self.main(*base, *extra)
                self.assertEqual(code, 1)
                self.assertIn("setup", self.stderr)
        self.assertFalse((Path(self.temp.name) / "config.json").exists())

    def test_an_agent_named_like_an_alias_for_another_seat_warns_but_is_saved(self):
        code, out = self.main("setup", "--host", "claude", "--add-agent", "anthropic", "--seat", "codex")
        self.assertEqual(code, 0)
        self.assertIn("alias", self.stderr)
        self.assertIn("anthropic", json.loads(out)["agents"])
        self.assertIn("alias", " ".join(json.loads(out)["warnings"]))
        code, out = self.main("setup", "--host", "claude", "--add-agent", "opus", "--seat", "claude")
        self.assertEqual((code, self.stderr), (0, ""))
        self.assertNotIn("warnings", json.loads(out))

    def test_delegate_workspace_is_saved_alone_and_keeps_the_rest_of_the_setup(self):
        config = Path(self.temp.name) / "config.json"
        original = {"version": 1, "seats": ["claude", "codex"], "default_guest": {"claude": "codex"},
                    "build_connectors": True}
        config.write_text(json.dumps(original), encoding="utf-8")
        code, out = self.main("setup", "--host", "claude", "--delegate-workspace", "same")
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual(json.loads(out), {**original, "delegate_workspace": "same"})
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {**original, "delegate_workspace": "same"})
        self.assertEqual(self.main("setup", "--host", "claude", "--delegate-workspace", "worktree")[0], 0)
        self.assertEqual(json.loads(config.read_text(encoding="utf-8"))["delegate_workspace"], "worktree")

    def test_delegate_workspace_refuses_other_values_and_other_modes(self):
        with self.assertRaises(SystemExit):
            self.main("setup", "--host", "claude", "--delegate-workspace", "elsewhere")
        code, _ = self.main("seats", "--host", "claude", "--delegate-workspace", "same")
        self.assertEqual(code, 1)
        self.assertIn("setup", self.stderr)
        code, _ = self.main("setup", "--host", "claude", "--add-agent", "a", "--seat", "codex",
                            "--delegate-workspace", "same")
        self.assertEqual(code, 1)
        self.assertFalse((Path(self.temp.name) / "config.json").exists())

    def make_repo_with_worktree(self):
        isolate = patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        isolate.start()
        self.addCleanup(isolate.stop)
        repo = Path(self.temp.name).resolve() / "proj"
        repo.mkdir()
        ident = ("-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")
        for args in (("init", "-q", "-b", "main"), (*ident, "commit", "-q", "--allow-empty", "-m", "base")):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        wt = runner.worktrees.create(repo, agent="x", label="y")
        return repo, wt

    def test_worktrees_lists_and_prunes_only_on_yes(self):
        repo, wt = self.make_repo_with_worktree()
        code, out = self.main("worktrees", "--repo", str(repo))
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual([w["path"] for w in json.loads(out)["worktrees"]], [wt["path"]])
        code, out = self.main("worktrees", "--repo", str(repo), "--prune")
        self.assertEqual(code, 0, self.stderr)
        report = json.loads(out)
        self.assertEqual((report["would_remove"], report["removed"], report["failed"]), ([wt["path"]], [], []))
        self.assertTrue(Path(wt["path"]).is_dir())
        code, out = self.main("worktrees", "--repo", str(repo), "--prune", "--yes")
        self.assertEqual(json.loads(out)["removed"], [wt["path"]])
        self.assertFalse(Path(wt["path"]).exists())

    def test_worktrees_yes_without_prune_is_an_error_and_removes_nothing(self):
        repo, wt = self.make_repo_with_worktree()
        code, out = self.main("worktrees", "--repo", str(repo), "--yes")
        self.assertEqual(code, 1)
        self.assertIn("--prune", self.stderr)
        self.assertEqual(out, "")
        self.assertTrue(Path(wt["path"]).is_dir())
        code, _ = self.main("seats", "--host", "claude", "--prune")
        self.assertEqual(code, 1)

    def test_worktrees_prune_prints_what_it_left_alone_and_why(self):
        repo, wt = self.make_repo_with_worktree()
        subprocess.run(["git", "worktree", "lock", wt["path"]], cwd=repo, check=True, capture_output=True)
        code, out = self.main("worktrees", "--repo", str(repo), "--prune", "--yes")
        self.assertEqual(code, 0, self.stderr)
        report = json.loads(out)
        self.assertEqual(report["removed"], [])
        self.assertEqual(report["skipped"], [{"path": wt["path"], "reason": "locked"}])

    def test_a_run_against_a_council_worktree_is_refused_before_any_git_runs_there(self):
        repo, wt = self.make_repo_with_worktree()
        plan = Path(self.temp.name) / "plan.md"
        plan.write_text("# plan\n", encoding="utf-8")
        real = subprocess.run
        seen = []

        def spy(argv, *a, **k):
            seen.append(str(k.get("cwd")))
            return real(argv, *a, **k)

        for mode in ("inspect", "review", "build", "check"):
            with self.subTest(mode=mode), patch.object(runner.subprocess, "run", side_effect=spy):
                seen.clear()
                code, _ = self.main(mode, "--host", "claude", "--repo", wt["path"], "--plan", str(plan),
                                    "--base", wt["base"])
                self.assertEqual(code, 1)
                self.assertIn("council worktree", self.stderr)
                self.assertEqual([c for c in seen if Path(c).resolve().is_relative_to(Path(wt["path"]).resolve())], [])
        with patch.object(runner, "cli_prefix", side_effect=runner.RunError("no CLI in this test")):
            self.main("inspect", "--host", "claude", "--repo", str(repo), "--plan", str(plan), "--base", wt["base"])
        self.assertNotIn("council worktree", self.stderr)       # the project itself is not refused

    def test_the_builder_of_a_council_worktree_never_inspects_it(self):
        repo, _ = self.make_repo_with_worktree()
        (Path(self.temp.name) / "config.json").write_text(json.dumps({"agents": {
            "oc-coder": {"seat": "opencode", "model": "openrouter/qwen/qwen4-max", "roles": ["consult", "build"]},
            "oc-other": {"seat": "opencode", "model": "openrouter/z-ai/glm-5.4"}}}), encoding="utf-8")
        built = runner.worktrees.create(repo, agent="oc-coder", label="feature", family="qwen")
        plan = Path(self.temp.name) / "plan.md"
        plan.write_text("# plan\n", encoding="utf-8")
        flags = ("--host", "claude", "--repo", str(repo), "--plan", str(plan), "--base", built["base"])
        with patch.object(runner, "cli_prefix", side_effect=runner.RunError("no CLI in this test")):
            # no --builder: the builder is the agent recorded for the worktree, not the host
            code, _ = self.main("inspect", "--inspector", "oc-coder", *flags)
            self.assertEqual(code, 1)
            self.assertIn("builder", self.stderr)
            self.assertNotIn("no CLI", self.stderr)
            # naming another builder does not hide who wrote the worktree
            code, _ = self.main("inspect", "--builder", "claude", "--inspector", "oc-coder", *flags)
            self.assertEqual(code, 1)
            self.assertNotIn("no CLI", self.stderr)
            # another family may inspect it, and a base nobody built on is not touched
            code, out = self.main("inspect", "--inspector", "oc-other", "--model", "openrouter/z-ai/glm-5.4", *flags)
            self.assertIn("no CLI", out)        # it got as far as starting the guest

    def test_the_marker_names_who_built_the_worktree(self):
        repo, _ = self.make_repo_with_worktree()
        built = runner.worktrees.create(repo, agent="oc-coder", label="feature", family="qwen")
        self.assertEqual((built["agent"], built["family"]), ("oc-coder", "qwen"))
        found = runner.worktrees.builders_at(repo, built["base"])
        self.assertIn(("oc-coder", "qwen"), [(b["agent"], b["family"]) for b in found])
        self.assertEqual(runner.worktrees.builders_at(repo, "0" * 40), [])

    def test_worktrees_outside_a_repository_is_a_plain_error(self):
        plain = Path(self.temp.name) / "plain"
        plain.mkdir()
        code, _ = self.main("worktrees", "--repo", str(plain))
        self.assertEqual(code, 1)
        self.assertIn("claudex-loop:", self.stderr)

    def test_bad_agent_changes_nothing(self):
        code, _ = self.main("setup", "--host", "claude", "--add-agent", "Bad Name", "--seat", "codex")
        self.assertEqual(code, 1)
        self.assertFalse((Path(self.temp.name) / "config.json").exists())


if __name__ == "__main__":
    unittest.main()
