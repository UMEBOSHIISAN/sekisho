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

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "spec"))
import jcs as _jcs  # noqa: E402
import evidence_chain as _chain  # noqa: E402

AGENT = "test-agent-token"
OPERATOR = "test-operator-token"
ACTION = {"method": "shell", "name": "execute",
          "arguments": {"command": "rm -rf /tmp/example-scratch"}}
DIGEST = _jcs.action_digest(ACTION)
ACTION2 = {"method": "shell", "name": "execute",
           "arguments": {"command": "rm -rf /tmp/other-scratch"}}
DIGEST2 = _jcs.action_digest(ACTION2)


def make_config(**overrides):
    raw = {
        "listen": "127.0.0.1",
        "port": 0,
        "agent_token_env": "SEKISHO_TEST_AGENT",
        "operator_token_env": "SEKISHO_TEST_OPERATOR",
        "surface": {"kind": "local"},
        # Tests always write evidence to a throwaway path — never the
        # default evidence.jsonl in the working directory.
        "evidence_path": str(Path(tempfile.mkdtemp()) / "evidence.jsonl"),
    }
    raw.update(overrides)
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

    def raw(self, method, path, raw_body=None, headers=None):
        """Low-level call for malformed bodies / unusual headers,
        where the outcome of interest includes 'the connection was
        answered at all' (a dropped connection raises here)."""
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=raw_body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read().decode()
            try:
                return resp.status, json.loads(raw or "{}")
            except json.JSONDecodeError:
                return resp.status, {}
        finally:
            conn.close()

    def create(self, digest=DIGEST, request_id="req-1", choices=("once", "deny"),
               timeout=300):
        return self.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": request_id,
            "action_id": "act-1", "action_digest": digest,
            "action": ACTION,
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


class TestEvidenceTrail(ServiceTestCase):
    """The evidence trail is the authority's own record; the bridge
    (bridge/bridge.py) derives gate records from it, so what each
    line carries is a contract, not an implementation detail."""

    def setUp(self):
        super().setUp()
        self.evidence_path = Path(tempfile.mkdtemp()) / "evidence.jsonl"
        self.running.stop()
        self.running = RunningService(
            make_config(evidence_path=str(self.evidence_path)))
        self.addCleanup(self.running.stop)

    def evidence_lines(self):
        return [json.loads(line) for line in
                self.evidence_path.read_text(encoding="utf-8").splitlines()]

    def test_requested_line_carries_the_frozen_action(self):
        self.running.create()
        self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "once",
             "decided_by": "keeper"}, token=OPERATOR)
        self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        lines = self.evidence_lines()
        self.assertEqual([l["event"] for l in lines],
                         ["requested", "decided", "consumed"])
        # The frozen action rides on the requested line, verbatim, so
        # the bridge can re-verify it against the recorded digest.
        self.assertEqual(lines[0]["action"], ACTION)
        for line in lines:
            self.assertEqual(line["request_id"], "req-1")
            self.assertEqual(line["action_digest"], DIGEST)

    def test_host_bound_requested_line_has_no_action(self):
        status, _ = self.running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-free",
            "request_digest": DIGEST,
            "command": "rm -rf /tmp/example-scratch",
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300,
        }, token=AGENT)
        self.assertEqual(status, 202)
        lines = self.evidence_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["event"], "requested")
        self.assertNotIn("action", lines[0])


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

    def test_queue_deny_folds_to_deny(self):
        queue = StubQueue(decision="deny")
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
        self.assertEqual(body["choice"], "deny")

    def test_operator_api_cannot_decide_under_http_queue(self):
        queue = StubQueue(decision="allow")
        self.addCleanup(queue.stop)
        config = make_config(surface={
            "kind": "http-queue",
            "base_url": f"http://127.0.0.1:{queue.port}", "tool": "test"})
        running = RunningService(config)
        self.addCleanup(running.stop)
        running.create()
        status, _ = running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "deny"}, token=OPERATOR)
        self.assertEqual(status, 409)


class TestDigestBinding(ServiceTestCase):
    def test_digest_must_match_the_action(self):
        # A digest of a DIFFERENT action than the one submitted.
        status, _ = self.running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-tampered",
            "action_id": "act-1", "action_digest": DIGEST2,
            "action": ACTION,
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300,
        }, token=AGENT)
        self.assertEqual(status, 400)

    def test_bindable_request_without_action_rejected(self):
        status, _ = self.running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-noaction",
            "action_digest": DIGEST,
            "allowed_choices": ["once"], "timeout_seconds": 60}, token=AGENT)
        self.assertEqual(status, 400)

    def test_freeform_request_is_host_bound_not_action_bound(self):
        status, body = self.running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-free",
            "request_digest": DIGEST,
            "command": "rm -rf /tmp/example-scratch",
            "description": "delete the scratch dir",
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300,
        }, token=AGENT)
        self.assertEqual(status, 202)
        self.assertEqual(body["binding"], "host")
        status, body = self.running.call(
            "POST", "/v1/approval-requests/req-free/decision",
            {"request_digest": DIGEST, "choice": "once",
             "decided_by": "keeper"}, token=OPERATOR)
        self.assertEqual(status, 200)
        status, body = self.running.call(
            "POST", "/v1/approval-requests/req-free/consume",
            {"request_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "consumed")


class TestConsumeRules(ServiceTestCase):
    def test_consume_after_deadline_rejected(self):
        self.running.create(timeout=300)
        self.running.call("POST", "/v1/approval-requests/req-1/decision",
                          {"action_digest": DIGEST, "choice": "once"},
                          token=OPERATOR)
        self.running.clock[0] += 301  # past the deadline AFTER deciding
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 409)
        # The decision itself remains a fact.
        status, body = self.running.call(
            "GET", "/v1/approval-requests/req-1", token=AGENT)
        self.assertEqual(body["status"], "decided")

    def test_consume_of_denied_decision_rejected(self):
        self.running.create()
        self.running.call("POST", "/v1/approval-requests/req-1/decision",
                          {"action_digest": DIGEST, "choice": "deny"},
                          token=OPERATOR)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 409)

    def test_idempotent_retry_with_different_parameters_conflicts(self):
        self.running.create(choices=("once", "deny"))
        status, _ = self.running.create(choices=("once",))
        self.assertEqual(status, 409)

    def test_decided_by_is_cleaned(self):
        self.running.create()
        status, body = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "once",
             "decided_by": "\nhttp-queue"}, token=OPERATOR)
        self.assertEqual(status, 200)
        self.assertEqual(body["decided_by"], "http-queue")

    def test_unknown_request_id_echoes_id(self):
        status, body = self.running.call(
            "GET", "/v1/approval-requests/nope", token=AGENT)
        self.assertEqual(status, 200)
        self.assertEqual(body["request_id"], "nope")
        self.assertEqual(body["status"], "expired")


class TestNoneSurface(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR
        self.running = RunningService(make_config(surface={"kind": "none"}))
        self.addCleanup(self.running.stop)

    def test_operator_api_cannot_decide_under_none(self):
        status, _ = self.running.create()
        self.assertEqual(status, 202)
        status, _ = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "once"}, token=OPERATOR)
        self.assertEqual(status, 409)

    def test_requests_expire_undecided_under_none(self):
        self.running.create(timeout=300)
        self.running.clock[0] += 301
        status, body = self.running.call(
            "GET", "/v1/approval-requests/req-1", token=AGENT)
        self.assertEqual(body["status"], "expired")


class TestMalformedRequests(ServiceTestCase):
    def _post_raw(self, raw, ctype="application/json", token=AGENT):
        return self.running.raw(
            "POST", "/v1/approval-requests", raw_body=raw,
            headers={"Content-Type": ctype,
                     "Authorization": f"Bearer {token}"})

    def test_non_object_body_gets_400(self):
        status, _ = self._post_raw("[]")
        self.assertEqual(status, 400)

    def test_unhashable_choice_element_gets_400(self):
        status, _ = self._post_raw(json.dumps({
            "schema_version": 1, "request_id": "req-x",
            "action_digest": DIGEST, "action": ACTION,
            "allowed_choices": [{}], "timeout_seconds": 60}))
        self.assertEqual(status, 400)

    def test_huge_timeout_gets_400(self):
        status, _ = self._post_raw(
            '{"schema_version": 1, "request_id": "req-x",'
            f' "action_digest": "{DIGEST}",'
            ' "allowed_choices": ["once"], "timeout_seconds": 1e999}')
        self.assertEqual(status, 400)

    def test_boolean_schema_version_gets_400(self):
        status, _ = self._post_raw(json.dumps({
            "schema_version": True, "request_id": "req-x",
            "action_digest": DIGEST, "action": ACTION,
            "allowed_choices": ["once"], "timeout_seconds": 60}))
        self.assertEqual(status, 400)

    def test_unknown_field_gets_400(self):
        status, _ = self._post_raw(json.dumps({
            "schema_version": 1, "request_id": "req-x",
            "action_digest": DIGEST, "action": ACTION,
            "allowed_choices": ["once"], "timeout_seconds": 60,
            "bogus": 1}))
        self.assertEqual(status, 400)

    def test_non_ascii_authorization_gets_401_not_a_dropped_connection(self):
        status, _ = self.running.raw(
            "POST", "/v1/approval-requests", raw_body="{}",
            headers={"Content-Type": "application/json",
                     "Authorization": "Bearer café"})
        self.assertEqual(status, 401)


class TestTokenlessMode(unittest.TestCase):
    def setUp(self):
        self.running = RunningService(svc.Config({
            "listen": "127.0.0.1", "port": 0,
            "allow_unauthenticated": True,
            "surface": {"kind": "local"},
            "evidence_path": str(Path(tempfile.mkdtemp()) / "evidence.jsonl"),
        }))
        self.addCleanup(self.running.stop)

    def _body(self):
        return json.dumps({
            "schema_version": 1, "request_id": "req-t",
            "action_digest": DIGEST, "action": ACTION,
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300})

    def test_tokenless_create_works_on_loopback(self):
        status, _ = self.running.raw(
            "POST", "/v1/approval-requests", raw_body=self._body(),
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 202)

    def test_simple_request_content_type_rejected(self):
        # A cross-origin "simple" request from a web page uses
        # text/plain and no preflight; it must not reach the service.
        status, _ = self.running.raw(
            "POST", "/v1/approval-requests", raw_body=self._body(),
            headers={"Content-Type": "text/plain"})
        self.assertEqual(status, 400)

    def test_non_loopback_host_rejected(self):
        status, _ = self.running.raw(
            "POST", "/v1/approval-requests", raw_body=self._body(),
            headers={"Content-Type": "application/json",
                     "Host": "evil.example"})
        self.assertEqual(status, 403)


class TestMoreConfigErrors(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR

    def test_named_but_empty_agent_env_refused(self):
        os.environ["SEKISHO_TEST_AGENT"] = ""
        try:
            with self.assertRaises(svc.ConfigError):
                make_config()
        finally:
            os.environ["SEKISHO_TEST_AGENT"] = AGENT

    def test_equal_agent_operator_tokens_refused(self):
        os.environ["SEKISHO_TEST_OPERATOR"] = AGENT
        try:
            with self.assertRaises(svc.ConfigError):
                make_config()
        finally:
            os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR

    def test_evidence_path_empty_refused(self):
        with self.assertRaises(svc.ConfigError):
            make_config(evidence_path="")

    def test_evidence_path_wrong_type_refused(self):
        with self.assertRaises(svc.ConfigError):
            make_config(evidence_path=5)

    def test_unwritable_evidence_path_refused_at_build(self):
        config = make_config(
            evidence_path="/nonexistent-dir-xyz/evidence.jsonl")
        with self.assertRaises(svc.ConfigError):
            svc.build_server(config)

    def test_http_queue_cleartext_non_loopback_refused(self):
        with self.assertRaises(svc.ConfigError):
            make_config(surface={"kind": "http-queue",
                                 "base_url": "http://example.com"})

    def test_http_queue_key_env_unset_refused_at_build(self):
        os.environ.pop("SEKISHO_TEST_QUEUE_KEY", None)
        config = make_config(surface={
            "kind": "http-queue", "base_url": "http://127.0.0.1:1",
            "key_env": "SEKISHO_TEST_QUEUE_KEY"})
        with self.assertRaises(svc.ConfigError):
            svc.build_server(config)


class TestPersistentChoices(ServiceTestCase):
    def test_persistent_choices_refused_by_default(self):
        for choices in (("always",), ("session", "deny"), ("once", "always")):
            status, _ = self.running.create(choices=choices)
            self.assertEqual(status, 400, f"choices={choices}")

    def test_deny_is_always_recordable(self):
        # The agent picks allowed_choices; it must not be able to
        # take refusal off the keeper's table.
        status, _ = self.running.create(choices=("once",))
        self.assertEqual(status, 202)
        status, body = self.running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "deny"}, token=OPERATOR)
        self.assertEqual(status, 200)
        self.assertEqual(body["choice"], "deny")

    def test_persistent_choices_with_opt_in(self):
        running = RunningService(make_config(allow_persistent_choices=True))
        self.addCleanup(running.stop)
        status, _ = running.create(choices=("always", "deny"))
        self.assertEqual(status, 202)
        status, body = running.call(
            "POST", "/v1/approval-requests/req-1/decision",
            {"action_digest": DIGEST, "choice": "always"}, token=OPERATOR)
        self.assertEqual(status, 200)
        status, body = running.call(
            "POST", "/v1/approval-requests/req-1/consume",
            {"action_digest": DIGEST}, token=AGENT)
        self.assertEqual(status, 200)
        self.assertEqual(body["choice"], "always")


class TestQueueMaterialLimit(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR

    def test_oversized_approval_material_is_never_sent_truncated(self):
        queue = StubQueue(decision="allow")
        self.addCleanup(queue.stop)
        # Assert on the service side: the request must never be
        # attached to the queue, so it can never be decided from
        # material the keeper only partially saw.
        config = make_config(surface={
            "kind": "http-queue",
            "base_url": f"http://127.0.0.1:{queue.port}", "tool": "test"})
        running = RunningService(config)
        self.addCleanup(running.stop)
        big_action = {"method": "shell", "name": "execute",
                      "arguments": {"command": "x" * 3000}}
        big_digest = _jcs.action_digest(big_action)
        status, _ = running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-big",
            "action_id": "act-big", "action_digest": big_digest,
            "action": big_action,
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300,
        }, token=AGENT)
        self.assertEqual(status, 202)
        rec = running.server.store.get("req-big")
        self.assertIsNone(rec["surface_ref"])
        # The stub queue flips to "decided" on first GET *if* it was
        # attached; with no attach there is nothing to fold, and the
        # request must expire undecided (fail-closed).
        running.clock[0] += 301
        status, body = running.call(
            "GET", "/v1/approval-requests/req-big", token=AGENT)
        self.assertEqual(body["status"], "expired")


class TestStrictRequestFields(ServiceTestCase):
    def _create_raw(self, **overrides):
        body = {
            "schema_version": 1, "request_id": "req-strict",
            "action_id": "act-1", "action_digest": DIGEST,
            "action": ACTION,
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300,
        }
        body.update(overrides)
        return self.running.call("POST", "/v1/approval-requests", body,
                                 token=AGENT)

    def test_digest_with_trailing_newline_rejected(self):
        status, _ = self._create_raw(action_digest=DIGEST + "\n")
        self.assertEqual(status, 400)

    def test_request_id_with_slash_rejected(self):
        status, _ = self._create_raw(request_id="a/b")
        self.assertEqual(status, 400)

    def test_string_timeout_rejected(self):
        status, _ = self._create_raw(timeout_seconds="30")
        self.assertEqual(status, 400)

    def test_float_timeout_rejected(self):
        status, _ = self._create_raw(timeout_seconds=5.9)
        self.assertEqual(status, 400)

    def test_queue_marks_display_as_agent_authored(self):
        self.running.create()
        status, items = self.running.call("GET", "/queue", token=OPERATOR)
        self.assertEqual(status, 200)
        self.assertEqual(items[0]["display_origin"], "agent-authored")


class TestTokenlessGetGuard(unittest.TestCase):
    def setUp(self):
        self.running = RunningService(svc.Config({
            "listen": "127.0.0.1", "port": 0,
            "allow_unauthenticated": True,
            "surface": {"kind": "local"},
            "evidence_path": str(Path(tempfile.mkdtemp()) / "evidence.jsonl"),
        }))
        self.addCleanup(self.running.stop)

    def test_get_queue_with_rebinding_host_rejected(self):
        status, _ = self.running.raw(
            "GET", "/queue", headers={"Host": "evil.example"})
        self.assertEqual(status, 403)

    def test_get_queue_with_loopback_host_works(self):
        status, body = self.running.raw("GET", "/queue")
        self.assertEqual(status, 200)
        self.assertEqual(body, [])


class TestRequireBoundAction(unittest.TestCase):
    """require_bound_action=true refuses the free-form shape at
    intake; the bound shape is unaffected. Default stays off."""

    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR

    def test_free_form_refused_when_required(self):
        running = RunningService(make_config(require_bound_action=True))
        self.addCleanup(running.stop)
        status, body = running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-ff",
            "action_id": "act-ff",
            "request_digest": "f" * 64,
            "command": "rm -rf /tmp/example-scratch",
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300,
        }, token=os.environ["SEKISHO_TEST_AGENT"])
        self.assertEqual(status, 400)
        self.assertIn("require_bound_action", body["error"])

    def test_bound_shape_still_accepted(self):
        running = RunningService(make_config(require_bound_action=True))
        self.addCleanup(running.stop)
        status, _ = running.create()
        self.assertEqual(status, 202)

    def test_free_form_accepted_by_default(self):
        running = RunningService(make_config())
        self.addCleanup(running.stop)
        status, _ = running.call("POST", "/v1/approval-requests", {
            "schema_version": 1, "request_id": "req-ff",
            "action_id": "act-ff",
            "request_digest": "f" * 64,
            "command": "rm -rf /tmp/example-scratch",
            "allowed_choices": ["once", "deny"], "timeout_seconds": 300,
        }, token=os.environ["SEKISHO_TEST_AGENT"])
        self.assertEqual(status, 202)

    def test_non_bool_config_refused(self):
        with self.assertRaises(svc.ConfigError):
            make_config(require_bound_action="yes")


class TestQueueRenderedMaterial(ServiceTestCase):
    def test_queue_carries_authority_rendered_material(self):
        self.running.create()
        status, items = self.running.call(
            "GET", "/queue", token=os.environ["SEKISHO_TEST_OPERATOR"])
        self.assertEqual(status, 200)
        rendered = items[0]["rendered"]
        self.assertEqual(rendered["kind"], "action")
        self.assertEqual(rendered["digest"], DIGEST)
        labels = [f["label"] for f in rendered["fields"]]
        self.assertIn("arguments.command", labels)


class TestEvidenceChain(unittest.TestCase):
    """Every evidence line is hash-chained (spec/evidence_chain.py);
    a restarted service verifies the existing log before extending
    it and refuses to start over a broken or unchained one."""

    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR
        self.evidence_path = Path(tempfile.mkdtemp()) / "evidence.jsonl"

    def config(self):
        return make_config(evidence_path=str(self.evidence_path))

    def lines(self):
        return [json.loads(l) for l in
                self.evidence_path.read_text(encoding="utf-8").splitlines()]

    def test_written_lines_form_a_verifiable_chain(self):
        running = RunningService(self.config())
        self.addCleanup(running.stop)
        running.create()
        running.call("POST", "/v1/approval-requests/req-1/decision",
                     {"action_digest": DIGEST, "choice": "once",
                      "decided_by": "keeper"},
                     token=os.environ["SEKISHO_TEST_OPERATOR"])
        lines = self.lines()
        self.assertEqual([l["seq"] for l in lines], [0, 1])
        self.assertEqual(lines[0]["prev"], _chain.GENESIS)
        head = _chain.verify_entries(lines)
        self.assertEqual(head, lines[-1]["chain"])

    def test_restart_continues_the_chain(self):
        first = RunningService(self.config())
        first.create()
        first.stop()
        second = RunningService(self.config())
        self.addCleanup(second.stop)
        second.create(request_id="req-2")
        lines = self.lines()
        self.assertEqual([l["seq"] for l in lines], [0, 1])
        _chain.verify_entries(lines)  # raises on a broken chain

    def test_edited_log_refuses_to_start(self):
        running = RunningService(self.config())
        running.create()
        running.stop()
        lines = self.lines()
        lines[0]["event"] = "decided"  # rewrite history
        self.evidence_path.write_text(
            "".join(json.dumps(l) + "\n" for l in lines), encoding="utf-8")
        with self.assertRaises(svc.ConfigError):
            svc.build_server(self.config())

    def test_unchained_legacy_log_refuses_to_start(self):
        # A log written before chaining existed is not silently
        # adopted as verifiable: rotate it, do not extend it.
        self.evidence_path.write_text(json.dumps({
            "ts": "2026-01-05T10:00:00+00:00", "event": "requested",
            "request_id": "req-old", "action_digest": DIGEST}) + "\n",
            encoding="utf-8")
        with self.assertRaises(svc.ConfigError):
            svc.build_server(self.config())


if __name__ == "__main__":
    unittest.main()
