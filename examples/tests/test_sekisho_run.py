#!/usr/bin/env python3
"""Tests for examples/sekisho_run.py, the gated shell wrapper.

The client is faked at the factory seam: what is under test is the
wrapper's own contract — the frozen text is exactly what executes,
the command runs only after approval + consume, and the exit codes
separate "ran", "not approved" (3), and "transport failed" (2).

Run: python3 -m unittest discover -s examples/tests -v
"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client"))
import sekisho_run  # noqa: E402
from sekisho_client import NotApproved, TransportFailure  # noqa: E402


class FakeClient:
    """mode: "approve" | "deny" | "transport" """

    def __init__(self, mode):
        self.mode = mode
        self.consumed = False
        self.asked_action = None

    def ask(self, action, **kwargs):
        if self.mode == "transport":
            raise TransportFailure("service unreachable")
        self.asked_action = action
        return {"request_id": "req-test", "status": "pending"}

    def wait(self, request_id, digest, **kwargs):
        if self.mode == "deny":
            raise NotApproved("denied", {})
        return {"status": "decided", "choice": "once",
                "request_id": request_id}

    def consume(self, request_id, digest):
        self.consumed = True
        return {"status": "consumed"}


class TestBuildAction(unittest.TestCase):
    def test_command_text_is_the_frozen_argument(self):
        action, text = sekisho_run.build_action(
            ["rm", "-rf", "/tmp/some dir"])
        self.assertEqual(action["method"], "shell")
        self.assertEqual(action["name"], "execute")
        self.assertEqual(action["arguments"]["command"], text)
        self.assertIn("'/tmp/some dir'", text)  # quoting survives

    def test_pipes_and_redirects_freeze_verbatim(self):
        _, text = sekisho_run.build_action(
            ["sh", "-c", "echo hi > /tmp/x && cat /tmp/x"])
        self.assertIn("echo hi > /tmp/x && cat /tmp/x", text)


class TestMain(unittest.TestCase):
    def run_cli(self, mode, command_argv):
        fake = FakeClient(mode)
        rc = sekisho_run.main(
            ["--endpoint", "http://127.0.0.1:1", "--"] + command_argv,
            client_factory=lambda: fake)
        return rc, fake

    def test_approved_command_runs_and_exit_code_passes_through(self):
        marker = Path(tempfile.mkdtemp()) / "ran"
        rc, fake = self.run_cli("approve", ["touch", str(marker)])
        self.assertEqual(rc, 0)
        self.assertTrue(marker.exists())
        self.assertTrue(fake.consumed)

    def test_command_failure_code_passes_through(self):
        rc, _ = self.run_cli("approve", ["sh", "-c", "exit 7"])
        self.assertEqual(rc, 7)

    def test_denied_command_never_runs(self):
        marker = Path(tempfile.mkdtemp()) / "ran"
        rc, fake = self.run_cli("deny", ["touch", str(marker)])
        self.assertEqual(rc, sekisho_run.EXIT_NOT_APPROVED)
        self.assertFalse(marker.exists())
        self.assertFalse(fake.consumed)

    def test_transport_failure_never_runs(self):
        marker = Path(tempfile.mkdtemp()) / "ran"
        rc, _ = self.run_cli("transport", ["touch", str(marker)])
        self.assertEqual(rc, sekisho_run.EXIT_TRANSPORT)
        self.assertFalse(marker.exists())

    def test_missing_separator_is_a_usage_error(self):
        rc = sekisho_run.main(["--endpoint", "http://127.0.0.1:1",
                               "touch", "/tmp/x"],
                              client_factory=lambda: FakeClient("approve"))
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main()
