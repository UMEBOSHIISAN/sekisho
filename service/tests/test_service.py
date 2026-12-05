#!/usr/bin/env python3
"""Tests for the sekisho reference approval service.

Covers the fail-closed cases the protocol requires (PROTOCOL.md §6):
expiry, digest mismatch, double decision, double consume, decisions
without the operator credential, and configuration errors refusing to
start — plus the happy paths and the pluggable http-queue surface.

Run: python3 -m unittest discover -s service/tests -v
"""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server as svc  # noqa: E402

AGENT = "test-agent-token"
OPERATOR = "test-operator-token"
DIGEST = "a" * 64
DIGEST2 = "b" * 64


def make_config(**overrides):
    raw = {
        "listen": "127.0.0.1",
        "port": 0,
        "agent_token_env": "SEKISHO_TEST_AGENT",
        "operator_token_env": "SEKISHO_TEST_OPERATOR",
        "surface": {"kind": "local"},
        "evidence_path": None,
    }
    raw.update(overrides)
    if raw["evidence_path"] is None:
        raw.pop("evidence_path")
    return svc.Config(raw)


class RunningService:
    def __init__(self, config, now_fn=None):
        self.clock = [1_000_000.0]
        self.server = svc.build_server(config, now_fn=now_fn or (lambda: self.clock[0]))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def call(self, method, path, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw or "{}")
            except json.JSONDecodeError:
                return e.code, {}

    def create(self, digest=DIGEST, request_id="req-1", choices=("once", "deny"),
               timeout=300):
        return self.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": request_id,
            "action_id": "act-1", "action_digest": digest,
            "action": {"method": "shell", "name": "execute",
                       "arguments": {"command": "rm -rf /tmp/example-scratch"}},
            "display": {"command": "rm -rf /tmp/example-scratch"},
            "allowed_choices": list(choices), "timeout_seconds": timeout,
            "surface": "cli",
        }, token=AGENT)


class ServiceTestCase(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR
        self.running = RunningService(make_config())
        self.addCleanup(self.running.stop)


class TestHappyPaths(ServiceTestCase):
    def test_approve_flow_and_single_consume(self):
        status, body = self.running.create()
        self.assertEqual(status, 202)
        self.assertEqual(body["status"], "pending")
        self.assertEqual(body["request_digest"], DIGEST)

        status, body = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "once", "decided_by": "keeper"},
            token=OPERATOR)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "decided")
        self.assertEqual(body["choice"], "once")
        self.assertEqual(body["decided_by"], "keeper")

        status, body = self.running.call(
            "GET", "/v1/approval-requests/req-1", token=AGENT)
        self.assertEqual(body["status"], "decided")

        status, body = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "consumed")
        self.assertEqual(body["choice"], "once")

    def test_deny_flow(self):
        self.running.create()
        status, body = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "deny"}, token=OPERATOR)
        self.assertEqual(status, 200)
        self.assertEqual(body["choice"], "deny")

    def test_idempotent_create_retry(self):
        self.running.create()
        status, body = self.running.create()
        self.assertEqual(status, 202)  # still pending: POST pairs 202+pending
        self.assertEqual(body["status"], "pending")
        self.running.call("POST", "/v1/approval-requests/req-1/decision",
                          {"action_digest": DIGEST, "choice": "once"},
                          token=OPERATOR)
        status, body = self.running.create()
        self.assertEqual(status, 200)  # decided: POST pairs 200+decision
        self.assertEqual(body["status"], "decided")


class TestFailClosed(ServiceTestCase):
    def test_expiry_blocks_decision_and_consume(self):
        self.running.create(timeout=300)
        self.running.clock[0] += 301  # past the deadline
        status, body = self.running.call(
            "GET", "/v1/approval-requests/req-1", token=AGENT)
        self.assertEqual(body["status"], "expired")
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "once"}, token=OPERATOR)
        self.assertEqual(status, 409)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 409)

    def test_digest_mismatch_rejected_everywhere(self):
        self.running.create()
        status, _ = self.running.create(digest=DIGEST2)  # same id, other digest
        self.assertEqual(status, 409)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST2, "choice": "once"}, token=OPERATOR)
        self.assertEqual(status, 400)
        self.running.call("POST", "/v1/approval-requests/req-1/decision",
                          {"action_digest": DIGEST, "choice": "once"},
                          token=OPERATOR)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST2}, token=AGENT)
        self.assertEqual(status, 400)

    def test_double_decision_rejected(self):
        self.running.create()
        self.running.call("POST", "/v1/approval-requests/req-1/decision",
                          {"action_digest": DIGEST, "choice": "once"},
                          token=OPERATOR)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "deny"}, token=OPERATOR)
        self.assertEqual(status, 409)

    def test_double_consume_rejected(self):
        self.running.create()
        self.running.call("POST", "/v1/approval-requests/req-1/decision",
                          {"action_digest": DIGEST, "choice": "once"},
                          token=OPERATOR)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 200)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 409)

    def test_consume_without_decision_rejected(self):
        self.running.create()
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 409)

    def test_decision_requires_operator_credential(self):
        self.running.create()
        for token in (AGENT, None, "wrong-token"):
            status, _ = self.running.call(
                "POST", "/v1/approval-requests/req-1/decision",
                {"action_digest": DIGEST, "choice": "once"}, token=token)
            self.assertEqual(status, 401, f"token={token!r}")

    def test_create_requires_agent_credential(self):
        status, _ = self.running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-x", "action_digest": DIGEST,
            "allowed_choices": ["once"], "timeout_seconds": 60}, token=None)
        self.assertEqual(status, 401)

    def test_choice_outside_allowed_set_rejected(self):
        self.running.create(choices=("once", "deny"))
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "always"}, token=OPERATOR)
        self.assertEqual(status, 400)

    def test_invalid_request_rejected(self):
        status, _ = self.running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-bad",
            "action_digest": "not-a-digest",
            "allowed_choices": ["once"], "timeout_seconds": 60}, token=AGENT)
        self.assertEqual(status, 400)


class TestConfigErrors(unittest.TestCase):
    def test_bad_json_refused(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            f.write("{not json")
            path = f.name
        with self.assertRaises(svc.ConfigError):
            svc.load_config(path)

    def test_unknown_surface_refused(self):
        with self.assertRaises(svc.ConfigError):
            make_config(surface={"kind": "carrier-pigeon"})

    def test_no_operator_credential_refused(self):
        os.environ.pop("SEKISHO_TEST_OPERATOR", None)
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        with self.assertRaises(svc.ConfigError):
            make_config()

    def test_unauthenticated_requires_loopback(self):
        with self.assertRaises(svc.ConfigError):
            svc.Config({"listen": "0.0.0.0", "port": 8931,
                        "allow_unauthenticated": True,
                        "surface": {"kind": "local"}})

    def test_unknown_config_key_refused(self):
        with self.assertRaises(svc.ConfigError):
            svc.Config({"operator_token_env": "SEKISHO_TEST_OPERATOR",
                        "surprise": True})


class StubQueue:
    """A minimal external approval queue (the http-queue surface's peer)."""

    def __init__(self, decision="allow"):
        self.decision = decision
        self.items = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, payload):
                raw = json.dumps(payload).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                json.loads(self.rfile.read(length).decode() or "{}")
                outer.items["q1"] = {"status": "pending"}
                self._send(200, {"id": "q1"})

            def do_GET(self):
                item = outer.items.get("q1")
                if item is None:
                    return self._send(404, {})
                if item["status"] == "pending":
                    item["status"] = "decided"
                    return self._send(200, {"status": "decided",
                                            "decision": outer.decision})
                return self._send(200, item)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class TestHttpQueueSurface(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR

    def test_queue_allow_folds_to_once(self):
        queue = StubQueue(decision="allow")
        self.addCleanup(queue.stop)
        config = make_config(surface={
            "kind": "http-queue",
            "base_url": f"http://127.0.0.1:{queue.port}", "tool": "test"})
        running = RunningService(config)
        self.addCleanup(running.stop)
        status, _ = running.create()
        self.assertEqual(status, 202)
        status, body = running.call("GET", "/v1/approval-requests/req-1",
                                    token=AGENT)
        self.assertEqual(body["status"], "decided")
        self.assertEqual(body["choice"], "once")
        self.assertEqual(body["decided_by"], "http-queue")

    def test_unreachable_queue_degrades_to_expiry(self):
        config = make_config(surface={
            "kind": "http-queue", "base_url": "http://127.0.0.1:1",
            "tool": "test"})
        running = RunningService(config)
        self.addCleanup(running.stop)
        status, _ = running.create(timeout=300)
        self.assertEqual(status, 202)
        running.clock[0] += 301
        status, body = running.call("GET", "/v1/approval-requests/req-1",
                                    token=AGENT)
        self.assertEqual(body["status"], "expired")


if __name__ == "__main__":
    unittest.main()
