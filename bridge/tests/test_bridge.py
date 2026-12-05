#!/usr/bin/env python3
"""Tests for the sekisho evidence bridge (bridge/bridge.py).

The bridge turns the approval service's evidence trail into gate
records for the reconciler. Its contract is fail-closed and
all-or-nothing: one record per consumed approval, derived only from
the service's own frozen action after re-verifying it against the
recorded digest — and any inconsistency in the trail stops the
export with nothing written.

Run: python3 -m unittest discover -s bridge/tests -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bridge  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "spec"))
import jcs  # noqa: E402
import evidence_chain  # noqa: E402

REPO = "example-org/example-repo"
PUSH = {"method": "git", "name": "push",
        "arguments": {"repository": REPO, "branch": "feature/x",
                      "head_sha": "a" * 40, "force": False}}
CREATE_PR = {"method": "git", "name": "create_pr",
             "arguments": {"repository": REPO, "head_branch": "feature/x",
                           "base_branch": "main", "head_sha": "b" * 40,
                           "title_body_sha256": "c" * 64}}
MERGE = {"method": "git", "name": "merge_pr",
         "arguments": {"repository": REPO, "pr_number": 7,
                       "head_sha": "d" * 40, "base_sha": "e" * 40}}
MERGE_BB = {"method": "git", "name": "merge_pr",
            "arguments": {"repository": REPO, "pr_number": 7,
                          "head_sha": "d" * 40, "base_sha": "e" * 40,
                          "base_branch": "main"}}
SHELL = {"method": "shell", "name": "execute",
         "arguments": {"command": "rm -rf /tmp/example-scratch"}}

TS = "2026-01-05T10:00:00+00:00"


def chained(lines):
    """Apply the evidence hash chain (spec/evidence_chain.py), the
    way the service writes it."""
    out, prev = [], evidence_chain.GENESIS
    for i, entry in enumerate(lines):
        line = evidence_chain.chain_line(entry, i, prev)
        prev = line["chain"]
        out.append(line)
    return out


def trail(rid, action, decide=True, choice="once", consume=True,
          with_action=True):
    """Evidence lines for one request, service-shaped (chained)."""
    digest = jcs.action_digest(action)
    lines = [{"ts": TS, "event": "requested", "request_id": rid,
              "action_digest": digest}]
    if with_action:
        lines[0]["action"] = action
    if decide:
        lines.append({"ts": TS, "event": "decided", "request_id": rid,
                      "action_digest": digest, "choice": choice,
                      "decided_by": "keeper"})
    if consume:
        lines.append({"ts": TS, "event": "consumed", "request_id": rid,
                      "action_digest": digest, "choice": choice})
    return chained(lines)


class TestDeriveRecords(unittest.TestCase):
    def test_push_record_exact_fields(self):
        records, skipped = bridge.derive_records(trail("req-1", PUSH))
        self.assertEqual(skipped, 0)
        self.assertEqual(records, [{
            "operation": "push", "repository": REPO,
            "branch": "feature/x", "head_sha": "a" * 40,
            "pr_number": None, "request_id": "req-1",
            "action_digest": jcs.action_digest(PUSH), "ts": TS}])

    def test_create_pr_record_uses_head_branch_and_no_pr_number(self):
        records, _ = bridge.derive_records(trail("req-2", CREATE_PR))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["operation"], "create_pr")
        self.assertEqual(records[0]["branch"], "feature/x")
        self.assertIsNone(records[0]["pr_number"])

    def test_merge_pr_record(self):
        records, _ = bridge.derive_records(trail("req-3", MERGE))
        self.assertEqual(records[0]["operation"], "merge_pr")
        self.assertEqual(records[0]["pr_number"], 7)
        # The frozen merge action names no branch; the bridge does
        # not invent one.
        self.assertIsNone(records[0]["branch"])

    def test_merge_pr_record_with_base_branch(self):
        records, _ = bridge.derive_records(trail("req-3", MERGE_BB))
        self.assertEqual(records[0]["branch"], "main")

    def test_denied_produces_no_record(self):
        records, skipped = bridge.derive_records(
            trail("req-4", PUSH, choice="deny", consume=False))
        self.assertEqual(records, [])
        self.assertEqual(skipped, 1)

    def test_undecided_and_expired_produce_no_record(self):
        lines = trail("req-5", PUSH, decide=False, consume=False)
        lines.append({"ts": TS, "event": "expired",
                      "request_id": "req-5",
                      "action_digest": jcs.action_digest(PUSH)})
        records, skipped = bridge.derive_records(lines)
        self.assertEqual(records, [])
        self.assertEqual(skipped, 1)

    def test_decided_but_not_consumed_produces_no_record(self):
        records, skipped = bridge.derive_records(
            trail("req-6", PUSH, consume=False))
        self.assertEqual(records, [])
        self.assertEqual(skipped, 1)

    def test_only_consumed_requests_are_exported(self):
        lines = (trail("req-a", PUSH)
                 + trail("req-b", PUSH, choice="deny", consume=False)
                 + trail("req-c", PUSH, decide=False, consume=False))
        records, skipped = bridge.derive_records(lines)
        self.assertEqual([r["request_id"] for r in records], ["req-a"])
        self.assertEqual(skipped, 2)


class TestFailClosed(unittest.TestCase):
    def assert_refused(self, lines):
        with self.assertRaises(bridge.BridgeError):
            bridge.derive_records(lines)

    def test_tampered_action_refused(self):
        lines = trail("req-1", PUSH)
        tampered = json.loads(json.dumps(PUSH))
        tampered["arguments"]["head_sha"] = "f" * 40
        lines[0]["action"] = tampered  # digest still names the original
        self.assert_refused(lines)

    def test_consumed_without_decision_refused(self):
        self.assert_refused(trail("req-1", PUSH, decide=False))

    def test_consumed_after_deny_refused(self):
        self.assert_refused(trail("req-1", PUSH, choice="deny"))

    def test_duplicate_consumed_refused(self):
        lines = trail("req-1", PUSH)
        lines.append(dict(lines[-1]))
        self.assert_refused(lines)

    def test_consumed_without_frozen_action_refused(self):
        # A host-bound request: decided and consumed, but the
        # requested line carries no action to derive a target from.
        self.assert_refused(trail("req-1", PUSH, with_action=False))

    def test_consumed_non_git_action_refused(self):
        self.assert_refused(trail("req-1", SHELL))

    def test_duplicate_requested_refused(self):
        lines = trail("req-1", PUSH)
        lines.insert(1, dict(lines[0]))
        self.assert_refused(lines)

    def test_lines_disagreeing_on_digest_refused(self):
        lines = trail("req-1", PUSH)
        lines[1]["action_digest"] = "0" * 64
        self.assert_refused(lines)

    def test_out_of_lifecycle_order_refused(self):
        lines = trail("req-1", PUSH)
        lines[1], lines[2] = lines[2], lines[1]  # consumed before decided
        self.assert_refused(lines)

    def test_missing_head_sha_refused(self):
        broken = json.loads(json.dumps(PUSH))
        del broken["arguments"]["head_sha"]
        self.assert_refused(trail("req-1", broken))

    def test_bad_repository_slug_refused(self):
        broken = json.loads(json.dumps(PUSH))
        broken["arguments"]["repository"] = "no-slash-here"
        self.assert_refused(trail("req-1", broken))


class TestLoadEvidence(unittest.TestCase):
    def write(self, text):
        path = Path(tempfile.mkdtemp()) / "evidence.jsonl"
        path.write_text(text, encoding="utf-8")
        return str(path)

    def test_malformed_json_refused(self):
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence(self.write('{"event": "requested",\n'))

    def test_line_missing_fields_refused(self):
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence(self.write(
                '{"event": "requested", "request_id": "r"}\n'))

    def test_unknown_event_refused(self):
        line = {"ts": TS, "event": "teleported", "request_id": "r",
                "action_digest": "x"}
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence(self.write(json.dumps(line) + "\n"))

    def test_missing_file_refused(self):
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence("/nonexistent-dir-xyz/evidence.jsonl")


class TestEvidenceChain(unittest.TestCase):
    """The bridge verifies the evidence hash chain before deriving
    anything: an edited, reordered, or gutted log is not evidence."""

    def write(self, lines):
        path = Path(tempfile.mkdtemp()) / "evidence.jsonl"
        path.write_text("".join(json.dumps(l) + "\n" for l in lines),
                        encoding="utf-8")
        return str(path)

    def test_valid_chain_loads(self):
        events = bridge.load_evidence(self.write(trail("req-1", PUSH)))
        self.assertEqual(len(events), 3)

    def test_edited_line_refused(self):
        lines = trail("req-1", PUSH)
        lines[1]["choice"] = "deny"  # rewrite history after the fact
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence(self.write(lines))

    def test_deleted_middle_line_refused(self):
        lines = trail("req-1", PUSH)
        del lines[1]
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence(self.write(lines))

    def test_reordered_lines_refused(self):
        lines = trail("req-1", PUSH)
        lines[1], lines[2] = lines[2], lines[1]
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence(self.write(lines))

    def test_unchained_log_refused(self):
        # A pre-chain (legacy) log is not silently verifiable.
        lines = [evidence_chain.entry_of(l) for l in trail("req-1", PUSH)]
        with self.assertRaises(bridge.BridgeError):
            bridge.load_evidence(self.write(lines))


class TestCli(unittest.TestCase):
    def test_success_writes_records(self):
        tmp = Path(tempfile.mkdtemp())
        ev, out = tmp / "evidence.jsonl", tmp / "gate-records.jsonl"
        ev.write_text("".join(json.dumps(l) + "\n"
                              for l in trail("req-1", PUSH)),
                      encoding="utf-8")
        rc = bridge.main(["--evidence", str(ev), "--out", str(out)])
        self.assertEqual(rc, 0)
        written = [json.loads(l) for l in
                   out.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0]["request_id"], "req-1")

    def test_failure_writes_nothing_and_preserves_existing_output(self):
        tmp = Path(tempfile.mkdtemp())
        ev, out = tmp / "evidence.jsonl", tmp / "gate-records.jsonl"
        ev.write_text("not json\n", encoding="utf-8")
        out.write_text("previous good records\n", encoding="utf-8")
        rc = bridge.main(["--evidence", str(ev), "--out", str(out)])
        self.assertEqual(rc, 1)
        self.assertEqual(out.read_text(encoding="utf-8"),
                         "previous good records\n")


if __name__ == "__main__":
    unittest.main()
