#!/usr/bin/env python3
"""Tests for the hardened reference client.

The happy paths and the gate's answers run against the real
reference approval service (imported from ../../service). The
binding checks — echo, (status, body) pairing, redirect refusal,
choice membership — run against a deliberately broken stub, because
a conforming service never produces those responses.

Run: python3 -m unittest discover -s client/tests -v
"""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sekisho_client as client_mod  # noqa: E402
from sekisho_client import NotApproved, SekishoClient, TransportFailure  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "service"))
import server as svc  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "spec"))
import jcs as _jcs  # noqa: E402

AGENT = "test-agent-token"
OPERATOR = "test-operator-token"
ACTION = {"method": "git", "name": "push",
          "arguments": {"repository": "example-org/example-repo",
                        "branch": "feature/demo", "force": False}}
DIGEST = _jcs.action_digest(ACTION)


class RunningService:
    def __init__(self):
        self.clock = [1_000_000.0]
        raw = {
            "listen": "127.0.0.1", "port": 0,
            "agent_token_env": "SEKISHO_TEST_AGENT",
            "operator_token_env": "SEKISHO_TEST_OPERATOR",
            "surface": {"kind": "local"},
            "evidence_path": str(Path(tempfile.mkdtemp()) / "evidence.jsonl"),
        }
        config = svc.Config(raw)
        self.server = svc.build_server(config, now_fn=lambda: self.clock[0])
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def decide(self, request_id, choice):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/v1/approval-requests/"
            f"{request_id}/decision",
            data=json.dumps({"action_digest": DIGEST,
                             "choice": choice}).encode(),
            method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("Authorization", f"Bearer {OPERATOR}")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status


class TestAgainstRealService(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR
        self.running = RunningService()
        self.addCleanup(self.running.stop)
        self.client = SekishoClient(
            f"http://127.0.0.1:{self.running.port}", token=AGENT)

    def test_run_gated_executes_effect_once_after_consume(self):
        effects = []
        created = self.client.ask(ACTION, request_id="req-c1",
                                  timeout_seconds=300)
        self.assertEqual(created["status"], "pending")
        self.running.decide("req-c1", "once")
        decision, result = self.client.run_gated(
            ACTION, lambda: effects.append("ran") or "done",
            request_id="req-c1", timeout_seconds=300)
        # run_gated re-asks with the same id (idempotent retry reads
        # the decided state), consumes, then runs the effect.
        self.assertEqual(decision["choice"], "once")
        self.assertEqual(result, "done")
        self.assertEqual(effects, ["ran"])

    def test_denial_raises_not_approved_and_effect_never_runs(self):
        self.client.ask(ACTION, request_id="req-c2", timeout_seconds=300)
        self.running.decide("req-c2", "deny")
        with self.assertRaises(NotApproved) as ctx:
            self.client.run_gated(ACTION, lambda: 1 / 0,
                                  request_id="req-c2", timeout_seconds=300)
        self.assertEqual(ctx.exception.outcome, "denied")

    def test_expiry_raises_not_approved(self):
        self.client.ask(ACTION, request_id="req-c3", timeout_seconds=300)
        self.running.clock[0] += 301
        with self.assertRaises(NotApproved) as ctx:
            self.client.wait("req-c3", DIGEST, deadline_seconds=5)
        self.assertEqual(ctx.exception.outcome, "expired")

    def test_double_consume_is_a_transport_failure(self):
        self.client.ask(ACTION, request_id="req-c4", timeout_seconds=300)
        self.running.decide("req-c4", "once")
        self.client.consume("req-c4", DIGEST)
        with self.assertRaises(TransportFailure):
            self.client.consume("req-c4", DIGEST)


class BrokenStub:
    """An HTTP stub that answers out of contract, per `mode`."""

    def __init__(self, mode):
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, payload, headers=None):
                raw = payload if isinstance(payload, bytes) \
                    else json.dumps(payload).encode()
                self.send_response(code)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                if outer.mode == "wrong-digest":
                    return self._send(202, {
                        "request_id": "req-s1", "status": "pending",
                        "request_digest": "0" * 64})
                if outer.mode == "pairing":
                    return self._send(202, {
                        "request_id": "req-s1", "status": "decided",
                        "request_digest": DIGEST, "choice": "once",
                        "decided_by": "stub"})
                if outer.mode == "redirect":
                    return self._send(302, b"", headers={
                        "Location": "http://127.0.0.1:1/elsewhere"})
                if outer.mode == "bad-choice":
                    return self._send(200, {
                        "request_id": "req-s1", "status": "decided",
                        "request_digest": DIGEST, "choice": "always",
                        "decided_by": "stub"})
                return self._send(500, {})

            def do_GET(self):
                return self._send(500, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class TestBindingChecks(unittest.TestCase):
    def _client(self, mode):
        stub = BrokenStub(mode)
        self.addCleanup(stub.stop)
        return SekishoClient(f"http://127.0.0.1:{stub.port}", token=AGENT)

    def test_wrong_digest_echo_is_a_transport_failure(self):
        with self.assertRaises(TransportFailure):
            self._client("wrong-digest").ask(ACTION, request_id="req-s1")

    def test_202_with_decided_body_is_a_transport_failure(self):
        with self.assertRaises(TransportFailure):
            self._client("pairing").ask(ACTION, request_id="req-s1")

    def test_redirect_is_refused(self):
        with self.assertRaises(TransportFailure):
            self._client("redirect").ask(ACTION, request_id="req-s1")

    def test_choice_outside_allowed_set_is_a_transport_failure(self):
        with self.assertRaises(TransportFailure):
            self._client("bad-choice").ask(ACTION, request_id="req-s1")


class TestCredentialRules(unittest.TestCase):
    def test_unset_token_env_is_an_explicit_failure(self):
        os.environ.pop("SEKISHO_TEST_MISSING", None)
        with self.assertRaises(TransportFailure):
            SekishoClient("http://127.0.0.1:8931",
                          token_env="SEKISHO_TEST_MISSING")

    def test_cleartext_non_loopback_endpoint_refused(self):
        with self.assertRaises(ValueError):
            SekishoClient("http://example.com:8931", token=AGENT)


if __name__ == "__main__":
    unittest.main()
