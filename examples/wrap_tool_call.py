#!/usr/bin/env python3
"""Wrap one tool call in the sekisho gate (the generic adapter shape).

This is the second worked adapter after Hermes, and the smallest
honest one: a plain function call. `run_gated` freezes the action,
asks the approval service, waits for the keeper, consumes the
approval, and only then invokes the wrapped callable — the same
freeze → ask → consume → effect order every adapter follows,
whatever the host.

What this does NOT do (the adapter guide's thinness rules): no
policy, no pattern lists, no caching of decisions, no state. And it
cannot stop the agent from calling the wrapped function directly —
this is a Level 1 integration: the gate is on the path the agent is
given, and anything that goes around it is reconciliation's job to
notice, not this wrapper's job to prevent.

Usage:
  wrap_tool_call.py --endpoint http://127.0.0.1:8931 \
      --token-env SEKISHO_AGENT_TOKEN

Exits 0 if the tool call was approved and ran, 3 if it was denied
or expired, 2 on transport failure.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from sekisho_client import NotApproved, SekishoClient, TransportFailure  # noqa: E402


def send_message(channel: str, text: str) -> str:
    """The 'tool call' being gated — a stand-in for a real send."""
    return f"sent to {channel}: {text!r}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", required=True)
    ap.add_argument("--token", default=None)
    ap.add_argument("--token-env", default=None)
    args = ap.parse_args()

    try:
        client = SekishoClient(args.endpoint, token=args.token,
                               token_env=args.token_env)
    except (TransportFailure, ValueError) as e:
        print(f"client setup failed: {e}")
        return 2

    action = {
        "method": "message",
        "name": "send",
        "arguments": {"channel": "ops-room", "text": "deploy finished"},
    }
    try:
        decision, result = client.run_gated(
            action,
            lambda: send_message("ops-room", "deploy finished"),
            display={"summary": "send 'deploy finished' to ops-room"},
            timeout_seconds=120, surface="example")
    except NotApproved as e:
        print(f"not approved ({e.outcome}): the tool call does NOT run")
        return 3
    except TransportFailure as e:
        print(f"transport failure: {e}: the tool call does NOT run")
        return 2
    print(f"approved once by {decision.get('decided_by')}; {result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
