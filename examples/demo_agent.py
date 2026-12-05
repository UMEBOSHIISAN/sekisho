#!/usr/bin/env python3
"""Demo agent for the sekisho quickstart loop.

Plays the agent side of the protocol against the reference approval
service, using the hardened reference client (../client): freeze an
action, digest it, submit the approval request, wait for the
decision, consume the approval, and only then perform the effect
(here: "landing" a fake push by writing a marker file and a gate
record the reconciler can later check).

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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from sekisho_client import (  # noqa: E402
    NotApproved, SekishoClient, TransportFailure, action_digest)

REPO = "example-org/example-repo"
BRANCH = "feature/demo"
# A fixed fake head SHA for the demo push (in a real adapter this is
# the actual commit the agent is about to push).
HEAD_SHA = hashlib.sha256(b"sekisho-demo-head").hexdigest()[:40]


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
    client = SekishoClient(args.endpoint, token=args.token)
    digest = action_digest(action)
    request_id = "demo-" + hashlib.sha256(
        f"{digest}".encode()).hexdigest()[:16]

    try:
        client.ask(action, request_id=request_id, action_id="demo-action-1",
                   display={"summary": f"push {BRANCH} at {HEAD_SHA[:12]}…"},
                   timeout_seconds=120, surface="demo")
    except TransportFailure as e:
        print(f"create failed: {e}")
        return 2
    print(f"request {request_id} submitted, digest {digest[:16]}…, waiting…")

    try:
        decision = client.wait(request_id, digest, deadline_seconds=60)
    except NotApproved as e:
        if e.outcome == "denied":
            print(f"decided: deny by {e.body.get('decided_by')}")
            print("not approved for this single execution: "
                  "the push does NOT happen")
        else:
            print("no decision arrived: the push does NOT happen "
                  "(fail-closed)")
        return 3
    except TransportFailure as e:
        print(f"waiting failed: {e}")
        return 2
    print(f"decided: {decision['choice']} by {decision.get('decided_by')}")
    if decision["choice"] != "once":
        print("not approved for this single execution: the push does NOT happen")
        return 3

    try:
        client.consume(request_id, digest)
    except TransportFailure as e:
        print(f"consume failed: {e}")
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
