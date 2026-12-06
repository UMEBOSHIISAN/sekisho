#!/usr/bin/env python3
"""Tests for the Level 2 reference executor.

The gate's answers come from the real reference approval service
(imported from ../../service); git effects land in real local
repositories. The refusal cases are first-class citizens here:
denial, expiry, digest mismatch, replay, unknown actions, bad
arguments, a failed consume, and a broken execution log each get
their own test, and each asserts the effect did *not* happen.

Run: python3 -m unittest discover -s executor/tests -v
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import executor as ex  # noqa: E402
from executor import Executor, Refusal  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client"))
from sekisho_client import SekishoClient, TransportFailure  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "service"))
import server as svc  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "spec"))
import evidence_chain as chain  # noqa: E402
import jcs as _jcs  # noqa: E402

AGENT = "test-agent-token"
OPERATOR = "test-operator-token"


def git(*argv, cwd=None):
    done = subprocess.run(["git", *argv], cwd=cwd,
                          capture_output=True, text=True)
    assert done.returncode == 0, f"git {argv}: {done.stderr}"
    return done.stdout.strip()


class RunningService:
    def __init__(self, tmp):
        self.clock = [1_000_000.0]
        self.evidence_path = Path(tmp) / "evidence.jsonl"
        raw = {
            "listen": "127.0.0.1", "port": 0,
            "agent_token_env": "SEKISHO_TEST_AGENT",
            "operator_token_env": "SEKISHO_TEST_OPERATOR",
            "surface": {"kind": "local"},
            "evidence_path": str(self.evidence_path),
        }
        config = svc.Config(raw)
        self.server = svc.build_server(config,
                                       now_fn=lambda: self.clock[0])
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def decide(self, request_id, digest, choice):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/approval-requests/"
            f"{request_id}/decision",
            data=json.dumps({"action_digest": digest,
                             "choice": choice}).encode(),
            method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {OPERATOR}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status

    def evidence(self):
        if not self.evidence_path.exists():
            return []
        return [json.loads(line) for line in
                self.evidence_path.read_text().splitlines()
                if line.strip()]


class ExecutorCase(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(self._cleanup_tmp)
        self.running = RunningService(self.tmp)
        self.addCleanup(self.running.stop)
        self.client = SekishoClient(
            f"http://127.0.0.1:{self.running.port}", token=AGENT)
        self.log_path = Path(self.tmp) / "execution-log.jsonl"
        self.executor = Executor(self.client, self.log_path)

        # A bare remote and a working tree with one commit on main.
        self.remote = Path(self.tmp) / "remote.git"
        git("init", "--bare", "-b", "main", str(self.remote))
        self.work = Path(self.tmp) / "work"
        git("init", "-b", "main", str(self.work))
        git("config", "user.email", "test@example.invalid", cwd=self.work)
        git("config", "user.name", "Executor Test", cwd=self.work)
        (self.work / "file.txt").write_text("one\n")
        git("add", ".", cwd=self.work)
        git("commit", "-m", "one", cwd=self.work)
        git("remote", "add", "origin", str(self.remote), cwd=self.work)

    def _cleanup_tmp(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers ------------------------------------------------------
    def push_job(self, request_id="req-x1", **arg_overrides):
        args = {"repository": str(self.work), "remote": "origin",
                "branch": "main"}
        args.update(arg_overrides)
        action = {"method": "git", "name": "push", "arguments": args}
        return {"action": action, "request_id": request_id,
                "action_digest": _jcs.action_digest(action),
                "timeout_seconds": 300}

    def decide_async(self, job, choice):
        """Decide from a thread once the request exists, so the
        executor's blocking wait can proceed."""
        digest = _jcs.action_digest(job["action"])

        def _decide():
            for _ in range(200):
                if any(e.get("event") == "requested"
                       and e.get("request_id") == job["request_id"]
                       for e in self.running.evidence()):
                    self.running.decide(job["request_id"], digest,
                                        choice)
                    return
                threading.Event().wait(0.02)
            raise AssertionError("request never appeared")

        t = threading.Thread(target=_decide)
        t.start()
        return t

    def remote_branches(self):
        out = git("branch", "--format=%(refname:short)",
                  cwd=self.remote)
        return out.splitlines() if out else []

    def log_entries(self):
        if not self.log_path.exists():
            return []
        return [json.loads(line) for line in
                self.log_path.read_text().splitlines() if line.strip()]

    # -- happy path -----------------------------------------------------
    def test_git_push_executes_after_consume(self):
        job = self.push_job()
        t = self.decide_async(job, "once")
        record = self.executor.execute_job(job)
        t.join()
        self.assertEqual(record["event"], "executed")
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(self.remote_branches(), ["main"])
        # The record joins back to the service's evidence: same
        # request_id and digest as the consumed approval.
        consumed = [e for e in self.running.evidence()
                    if e.get("event") == "consumed"]
        self.assertEqual(len(consumed), 1)
        self.assertEqual(consumed[0]["request_id"], "req-x1")
        self.assertEqual(record["action_digest"],
                         consumed[0]["action_digest"])
        # The executor's own log verifies as a hash chain.
        chain.verify_entries(self.log_entries(),
                             source="execution log")

    def test_process_exec_passes_metachars_literally(self):
        action = {"method": "process", "name": "exec",
                  "arguments": {"argv": ["/bin/echo", "a;", "echo",
                                         "PWNED"]}}
        job = {"action": action, "request_id": "req-x2",
               "timeout_seconds": 300}
        t = self.decide_async(job, "once")
        record = self.executor.execute_job(job)
        t.join()
        self.assertEqual(record["event"], "executed")
        # No shell ever saw this: the semicolon is data, and the
        # output is the literal argument string.
        self.assertEqual(record["output_tail"], "a; echo PWNED")

    # -- refusals -------------------------------------------------------
    def test_denied_refuses_and_nothing_executes(self):
        job = self.push_job()
        t = self.decide_async(job, "deny")
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        t.join()
        self.assertEqual(ctx.exception.reason, "not-approved:denied")
        self.assertEqual(self.remote_branches(), [])
        refused = [e for e in self.log_entries()
                   if e["event"] == "refused"]
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused[0]["reason"], "not-approved:denied")

    def test_expired_refuses(self):
        job = self.push_job()
        job["timeout_seconds"] = 60

        def expire():
            for _ in range(200):
                if self.running.evidence():
                    self.running.clock[0] += 61
                    return
                threading.Event().wait(0.02)

        t = threading.Thread(target=expire)
        t.start()
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        t.join()
        self.assertEqual(ctx.exception.reason, "not-approved:expired")
        self.assertEqual(self.remote_branches(), [])

    def test_digest_mismatch_refused_before_asking(self):
        job = self.push_job()
        job["action_digest"] = "0" * 64
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        self.assertTrue(ctx.exception.reason.startswith(
            "digest-mismatch"))
        # The keeper was never bothered: no request reached the
        # service at all.
        self.assertEqual(self.running.evidence(), [])
        self.assertEqual(self.remote_branches(), [])

    def test_unknown_action_refused_at_intake(self):
        job = {"action": {"method": "mail", "name": "send",
                          "arguments": {"to": "x@example.invalid"}},
               "request_id": "req-x3"}
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        self.assertTrue(ctx.exception.reason.startswith(
            "unknown-action"))
        self.assertEqual(self.running.evidence(), [])

    def test_option_like_branch_refused_at_intake(self):
        job = self.push_job(branch="--upload-pack=touch /tmp/pwn")
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        self.assertTrue(ctx.exception.reason.startswith(
            "invalid-arguments"))
        self.assertEqual(self.running.evidence(), [])
        self.assertFalse(Path("/tmp/pwn").exists())

    def test_non_worktree_repository_refused_at_intake(self):
        plain = Path(self.tmp) / "plain"
        plain.mkdir()
        job = self.push_job(repository=str(plain))
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        self.assertTrue(ctx.exception.reason.startswith(
            "invalid-arguments"))
        self.assertEqual(self.running.evidence(), [])

    def test_replay_refused(self):
        job = self.push_job()
        t = self.decide_async(job, "once")
        self.executor.execute_job(job)
        t.join()
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        self.assertTrue(ctx.exception.reason.startswith("replay"))
        executed = [e for e in self.log_entries()
                    if e["event"] == "executed"]
        self.assertEqual(len(executed), 1)

    def test_consume_failure_means_no_execution(self):
        ran = []

        class StubClient:
            def ask(self, action, **kw):
                return {"request_id": kw["request_id"],
                        "status": "pending"}

            def wait(self, request_id, digest, **kw):
                return {"request_id": request_id, "status": "decided",
                        "choice": "once"}

            def consume(self, request_id, digest):
                raise TransportFailure("service answered HTTP 409")

        handlers = {("process", "exec"): (
            lambda args, runner: None,
            lambda args, runner: ran.append(True) or (0, ""))}
        executor = Executor(StubClient(), self.log_path,
                            handlers=handlers)
        job = {"action": {"method": "process", "name": "exec",
                          "arguments": {"argv": ["/bin/true"]}},
               "request_id": "req-x4"}
        with self.assertRaises(Refusal) as ctx:
            executor.execute_job(job)
        self.assertTrue(ctx.exception.reason.startswith(
            "consume-failed"))
        self.assertEqual(ran, [])

    def test_broken_execution_log_refuses_to_start(self):
        job = self.push_job()
        t = self.decide_async(job, "once")
        self.executor.execute_job(job)
        t.join()
        lines = self.log_path.read_text().splitlines()
        entry = json.loads(lines[0])
        entry["exit_code"] = 99  # an in-place edit breaks the chain
        self.log_path.write_text(json.dumps(entry) + "\n")
        with self.assertRaises(Refusal) as ctx:
            Executor(self.client, self.log_path)
        self.assertTrue(ctx.exception.reason.startswith(
            "execution-log-broken"))

    def test_undigestible_action_refused(self):
        job = {"action": {"method": "process", "name": "exec",
                          "arguments": {"argv": ["/bin/echo"],
                                        "delay": 1.5}},
               "request_id": "req-x5"}
        with self.assertRaises(Refusal) as ctx:
            self.executor.execute_job(job)
        self.assertTrue(ctx.exception.reason.startswith(
            "invalid-action"))
        self.assertEqual(self.log_entries(), [])

    # -- execution failure is recorded, not refused ---------------------
    def test_failed_push_is_recorded_not_refused(self):
        job = self.push_job()
        t = self.decide_async(job, "once")
        self.executor.execute_job(job)
        t.join()
        # Diverge: rewrite the local commit so the next push is not
        # a fast-forward.
        (self.work / "file.txt").write_text("rewritten\n")
        git("add", ".", cwd=self.work)
        git("commit", "--amend", "-m", "rewritten", cwd=self.work)
        job2 = self.push_job(request_id="req-x6")
        t2 = self.decide_async(job2, "once")
        record = self.executor.execute_job(job2)
        t2.join()
        self.assertEqual(record["event"], "execution-failed")
        self.assertNotEqual(record["exit_code"], 0)
        chain.verify_entries(self.log_entries(),
                             source="execution log")


if __name__ == "__main__":
    unittest.main()
