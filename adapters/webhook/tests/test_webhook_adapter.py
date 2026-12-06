#!/usr/bin/env python3
"""Tests for the generic HTTP tool-call adapter.

End to end against the real reference approval service (imported
from ../../../service): approvals are decided over the service's
operator API, tool calls arrive over real HTTP, and the handler
runs only after consumption. Denial, unknown tools, caller
authentication, and a dead approval service each get a test.

Run: python3 -m unittest discover -s adapters/webhook/tests -v
"""

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webhook_adapter as wa  # noqa: E402
from webhook_adapter import ToolGate, UnknownTool, build_server  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "client"))
from sekisho_client import NotApproved, SekishoClient  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "service"))
import server as svc  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "spec"))
import jcs as _jcs  # noqa: E402

AGENT = "test-agent-token"
OPERATOR = "test-operator-token"
CALLER = "test-caller-token"


class RunningService:
    def __init__(self, tmp):
        self.evidence_path = Path(tmp) / "evidence.jsonl"
        raw = {
            "listen": "127.0.0.1", "port": 0,
            "agent_token_env": "SEKISHO_TEST_AGENT",
            "operator_token_env": "SEKISHO_TEST_OPERATOR",
            "surface": {"kind": "local"},
            "evidence_path": str(self.evidence_path),
        }
        config = svc.Config(raw)
        self.server = svc.build_server(config)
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


class WebhookCase(unittest.TestCase):
    def setUp(self):
        os.environ["SEKISHO_TEST_AGENT"] = AGENT
        os.environ["SEKISHO_TEST_OPERATOR"] = OPERATOR
        self.tmp = tempfile.mkdtemp()
        self.running = RunningService(self.tmp)
        self.addCleanup(self.running.stop)
        self.client = SekishoClient(
            f"http://127.0.0.1:{self.running.port}", token=AGENT)
        self.calls = []
        self.gate = ToolGate(self.client, {
            "send_message": self._send_message,
        })
        self.adapter = build_server(self.gate, "127.0.0.1", 0,
                                    caller_token=CALLER)
        self.adapter_port = self.adapter.server_address[1]
        self.thread = threading.Thread(
            target=self.adapter.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.adapter.shutdown)

    def _send_message(self, arguments):
        self.calls.append(arguments)
        return {"sent": True, "to": arguments["to"]}

    # -- helpers ------------------------------------------------------
    def decide_async(self, request_id, tool, arguments, choice):
        action = {"method": "webhook", "name": tool,
                  "arguments": arguments}
        digest = _jcs.action_digest(action)

        def _decide():
            for _ in range(250):
                if any(e.get("event") == "requested"
                       and e.get("request_id") == request_id
                       for e in self.running.evidence()):
                    self.running.decide(request_id, digest, choice)
                    return
                threading.Event().wait(0.02)
            raise AssertionError("request never appeared")

        t = threading.Thread(target=_decide)
        t.start()
        return t

    def post_call(self, payload, token=CALLER):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.adapter_port}/v1/tool-calls",
            data=json.dumps(payload).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        if token is not None:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    # -- tests ----------------------------------------------------------
    def test_approved_call_runs_handler_and_returns_result(self):
        payload = {"tool": "send_message",
                   "arguments": {"to": "keeper@example.invalid",
                                 "body": "hello"},
                   "request_id": "req-w1"}
        t = self.decide_async("req-w1", "send_message",
                              payload["arguments"], "once")
        status, body = self.post_call(payload)
        t.join()
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "executed")
        self.assertEqual(body["result"],
                         {"sent": True, "to": "keeper@example.invalid"})
        self.assertEqual(len(self.calls), 1)
        consumed = [e for e in self.running.evidence()
                    if e.get("event") == "consumed"]
        self.assertEqual(len(consumed), 1)

    def test_denied_call_never_runs_handler(self):
        payload = {"tool": "send_message",
                   "arguments": {"to": "keeper@example.invalid"},
                   "request_id": "req-w2"}
        t = self.decide_async("req-w2", "send_message",
                              payload["arguments"], "deny")
        status, body = self.post_call(payload)
        t.join()
        self.assertEqual(status, 403)
        self.assertEqual(body["status"], "not-approved")
        self.assertEqual(self.calls, [])

    def test_unknown_tool_refused_before_asking(self):
        with self.assertRaises(UnknownTool):
            self.gate.call("rm_rf", {})
        status, body = self.post_call({"tool": "rm_rf",
                                       "arguments": {}})
        self.assertEqual(status, 404)
        self.assertEqual(body["status"], "unknown-tool")
        # Nothing reached the approval service: an unregistered
        # tool never becomes the keeper's problem.
        self.assertEqual(self.running.evidence(), [])

    def test_wrong_caller_token_is_unauthorized(self):
        status, body = self.post_call(
            {"tool": "send_message", "arguments": {"to": "x"}},
            token="wrong-token")
        self.assertEqual(status, 401)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.running.evidence(), [])

    def test_dead_service_is_a_transport_failure(self):
        dead = SekishoClient("http://127.0.0.1:1", token=AGENT,
                             http_timeout=1.0)
        gate = ToolGate(dead, {"send_message": self._send_message})
        with self.assertRaises(Exception) as ctx:
            gate.call("send_message", {"to": "x"})
        self.assertEqual(type(ctx.exception).__name__,
                         "TransportFailure")
        self.assertEqual(self.calls, [])

    def test_library_level_denial_raises_not_approved(self):
        t = self.decide_async("req-w3", "send_message",
                              {"to": "keeper@example.invalid"}, "deny")
        with self.assertRaises(NotApproved):
            self.gate.call("send_message",
                           {"to": "keeper@example.invalid"},
                           request_id="req-w3")
        t.join()
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
