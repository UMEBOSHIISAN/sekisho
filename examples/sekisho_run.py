#!/usr/bin/env python3
"""sekisho_run: run one shell command through the approval gate.

    python3 sekisho_run.py --endpoint http://127.0.0.1:8731 \
        -- rm -rf /tmp/example-scratch

The command line after `--` is frozen, exactly as given, as the
action {"method": "shell", "name": "execute", "arguments":
{"command": <the joined command text>}} — the shell-command
binding of spec/PROTOCOL.md §2/§4. The approval is requested,
waited for, and consumed; only then does the command run, through
the shell, as exactly the frozen text. What the keeper approved is
character-for-character what executes: the effect re-uses the
frozen string, never a re-typed or re-assembled one.

Exit codes:
  - the command's own exit code, when it ran;
  - 3 when the gate did not approve (denied, expired, or a
    persistent choice this wrapper does not spend);
  - 2 on transport/protocol failure (the command did NOT run);
  - 1 on usage errors.

The agent credential comes from the environment variable named by
--token-env (default SEKISHO_AGENT_TOKEN). The approval service
must be reachable and its keeper surface is wherever the service
is configured to ask — this wrapper only waits.

Honest scope: this gates the command as a whole. It records the
approval in the service's evidence; it cannot reconcile the
command's effects afterwards (a shell command has no external
ground truth to reconcile against — see docs/COVERAGE.md), and a
command that itself spawns ungated work is the caller's problem,
exactly as with any wrapper.
"""

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "client"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))

import jcs  # noqa: E402
from sekisho_client import (  # noqa: E402
    NotApproved, SekishoClient, TransportFailure,
)

EXIT_NOT_APPROVED = 3
EXIT_TRANSPORT = 2


def build_action(argv):
    """Freeze a command line as the shell action. Returns
    (action, command_text); the text is what will be executed."""
    text = shlex.join(argv)
    action = {"method": "shell", "name": "execute",
              "arguments": {"command": text}}
    return action, text


def main(argv=None, client_factory=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" not in argv:
        print("usage: sekisho_run.py --endpoint URL [--token-env NAME] "
              "[--timeout-seconds N] [--wait-seconds N] -- <command...>",
              file=sys.stderr)
        return 1
    sep = argv.index("--")
    front, command_argv = argv[:sep], argv[sep + 1:]
    if not command_argv:
        print("sekisho_run: no command after --", file=sys.stderr)
        return 1

    ap = argparse.ArgumentParser(prog="sekisho_run")
    ap.add_argument("--endpoint", required=True,
                    help="approval service base URL")
    ap.add_argument("--token-env", default="SEKISHO_AGENT_TOKEN",
                    help="env var holding the agent credential")
    ap.add_argument("--timeout-seconds", type=int, default=600,
                    help="approval request TTL (service-side expiry)")
    ap.add_argument("--wait-seconds", type=float, default=300,
                    help="how long to wait locally for a decision")
    args = ap.parse_args(front)

    token = os.environ.get(args.token_env)
    factory = client_factory or (lambda: SekishoClient(args.endpoint, token))
    client = factory()
    action, text = build_action(command_argv)
    digest = jcs.action_digest(action)

    try:
        created = client.ask(action, display={"command": text},
                             timeout_seconds=args.timeout_seconds,
                             surface="sekisho-run")
        request_id = created["request_id"]
        if created.get("status") == "decided":
            decision = created
        else:
            decision = client.wait(request_id, digest,
                                   deadline_seconds=args.wait_seconds)
        if decision.get("choice") != "once":
            raise NotApproved(str(decision.get("choice")), decision)
        client.consume(request_id, digest)
    except NotApproved as e:
        print(f"sekisho_run: not approved ({e.outcome}); "
              "command not run", file=sys.stderr)
        return EXIT_NOT_APPROVED
    except TransportFailure as e:
        print(f"sekisho_run: approval transport failed ({e}); "
              "command not run", file=sys.stderr)
        return EXIT_TRANSPORT

    # The effect: exactly the frozen text, through the shell.
    return subprocess.run(text, shell=True).returncode


if __name__ == "__main__":
    sys.exit(main())
