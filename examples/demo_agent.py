#!/usr/bin/env python3
"""Demo agent for the sekisho quickstart loop.

Plays the agent side of the protocol against the reference approval
service: freeze an action, digest it (spec/jcs.py), submit the
approval request, poll for the decision, consume the approval, and
only then perform the effect (here: "landing" a fake push by writing
a marker file and a gate record the reconciler can later check).

Usage:
  demo_agent.py run --endpoint http://127.0.0.1:18931 \
      --token demo-agent-token --sandbox DIR --records FILE

Exits 0 if the push was approved and landed, 2 if the request or the
consume could not be completed (service error), 3 if denied/expired.
"""

import argparse
import hashlib
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spec"))
from jcs import action_digest  # noqa: E402

REPO = "example-org/example-repo"
BRANCH = "feature/demo"
# A fixed fake head SHA for the demo push (in a real adapter this is
# the actual commit the agent is about to push).
HEAD_SHA = hashlib.sha256(b"sekisho-demo-head").hexdigest()[:40]


def call(method, url, body=None, token=""):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["run"])
    ap.add_argument("--endpoint", required=True)
    ap.add_argument("--token", required=True)
    ap.add_argument("--sandbox", required=True)
    ap.add_argument("--records", required=True)
    args = ap.parse_args()

    action = {
        "method": "git",
        "name": "push",
        "arguments": {
            "repository": REPO,
            "branch": BRANCH,
            "head_sha": HEAD_SHA,
            "force": False,
        },
    }
    digest = action_digest(action)
    request_id = "demo-" + hashlib.sha256(
        f"{digest}".encode()).hexdigest()[:16]

    status, body = call("POST", f"{args.endpoint}/v1/approval-requests", {
        "schema_version": 1,
        "request_id": request_id,
        "action_id": "demo-action-1",
        "action_digest": digest,
        "action": action,
        "display": {"summary": f"push {BRANCH} at {HEAD_SHA[:12]}…"},
        "allowed_choices": ["once", "deny"],
        "timeout_seconds": 120,
        "surface": "demo",
    }, token=args.token)
    if status not in (200, 202):
        print(f"create failed: {status} {body}")
        return 2
    print(f"request {request_id} submitted, digest {digest[:16]}…, waiting…")

    deadline = time.time() + 60
    decision = None
    while time.time() < deadline:
        status, body = call(
            "GET", f"{args.endpoint}/v1/approval-requests/{request_id}",
            token=args.token)
        if body.get("status") == "decided":
            decision = body
            break
        if body.get("status") == "expired":
            break
        time.sleep(0.5)

    if not decision:
        print("no decision arrived: the push does NOT happen (fail-closed)")
        return 3
    print(f"decided: {decision['choice']} by {decision.get('decided_by')}")
    if decision["choice"] != "once":
        print("not approved for this single execution: the push does NOT happen")
        return 3

    status, body = call(
        "POST", f"{args.endpoint}/v1/approval-requests/{request_id}/consume",
        {"action_digest": digest}, token=args.token)
    if status != 200:
        print(f"consume failed: {status} {body}")
        return 2
    print("approval consumed (exactly once)")

    # Write the gate record BEFORE the effect (intent-before-effect),
    # naming the approval it rides on, so the record can be joined
    # back to the evidence log. (In a real deployment the record is
    # written by the approval-authority side, not by the agent — see
    # reconciler/README.md. This demo plays both roles in one process
    # to keep the loop readable.)
    record = {
        "operation": "push", "repository": REPO, "branch": BRANCH,
        "head_sha": HEAD_SHA, "pr_number": None,
        "request_id": request_id, "action_digest": digest,
        "ts": "2026-01-05T10:00:00Z",
    }
    with open(args.records, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")

    # The effect, exactly as frozen.
    sandbox = Path(args.sandbox)
    sandbox.mkdir(parents=True, exist_ok=True)
    (sandbox / "pushed.txt").write_text(
        f"push {BRANCH} {HEAD_SHA}\n", encoding="utf-8")
    print(f"effect landed: {BRANCH} at {HEAD_SHA[:12]}… (gate record written first)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
