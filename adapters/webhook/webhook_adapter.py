#!/usr/bin/env python3
"""Generic HTTP tool-call adapter for sekisho.

Many agent stacks can do exactly one thing reliably: make an HTTP
POST. This adapter is the gate for those stacks. It listens for
tool calls over HTTP, freezes each call as the action
`{"method": "webhook", "name": <tool>, "arguments": <arguments>}`,
runs it through the approval service with the hardened reference
client (freeze → ask → wait → consume), and only then invokes the
tool's handler — a Python callable the *deployment* registers.
The handler's return value goes back as the HTTP response.

    POST /v1/tool-calls
    {"tool": "send_message",
     "arguments": {"to": "…", "body": "…"},
     "request_id": "optional"}

Responses:

- `200 {"status": "executed", "result": …}` — approved, consumed,
  and the handler ran;
- `403 {"status": "not-approved", "outcome": …}` — the gate
  answered no (denied, expired, or a persistent choice this
  adapter does not spend); the handler did not run;
- `404 {"status": "unknown-tool"}` — no handler is registered
  under that name; refused before asking, so an unregistered tool
  never reaches the keeper;
- `401` — the caller credential (when configured) is missing or
  wrong;
- `400` — the call body is malformed;
- `502 {"status": "transport-failure", …}` — the approval service
  was unreachable or answered out of contract; the handler did
  not run.

Verified scope, stated plainly: this adapter is tested end to end
against the reference approval service in this repository, with
in-process handlers (see tests/). That is what "works" means
here. Wiring a specific agent stack to POST to it is deployment
code, and any stack-side path that invokes the tool without going
through this endpoint is outside the gate — see
`../PATTERNS.md` for the per-stack shapes and their fail-open
modes, which are patterns, not tested integrations.

Stdlib only.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent
                       / "client"))
from sekisho_client import (  # noqa: E402
    NotApproved, SekishoClient, TransportFailure,
)
import jcs as _jcs  # noqa: E402  (sekisho_client put spec/ on sys.path)

MAX_BODY = 262144


class UnknownTool(Exception):
    """No handler is registered under the requested tool name."""


class ToolGate:
    """The gate around a registry of tool handlers."""

    def __init__(self, client, handlers):
        self.client = client
        self.handlers = dict(handlers)

    def call(self, tool, arguments, request_id=None,
             timeout_seconds=600, wait_seconds=300):
        """Run one tool call through the gate. Returns the
        handler's result. Raises UnknownTool, NotApproved, or
        TransportFailure — in every raising case the handler did
        not run."""
        handler = self.handlers.get(tool)
        if handler is None:
            raise UnknownTool(tool)
        if not isinstance(arguments, dict):
            raise ValueError("arguments must be a JSON object")
        action = {"method": "webhook", "name": tool,
                  "arguments": arguments}
        ask_kwargs = {"timeout_seconds": timeout_seconds,
                      "surface": "webhook-adapter"}
        if request_id:
            ask_kwargs["request_id"] = request_id
        # The reference client's loop (freeze → ask → wait →
        # consume → effect), spelled out so the wait deadline is
        # this adapter's own. The handler runs only after the
        # approval is consumed, exactly as frozen.
        digest = _jcs.action_digest(action)
        created = self.client.ask(action, **ask_kwargs)
        request_id = created["request_id"]
        if created.get("status") == "decided":
            if created["choice"] == "deny":
                raise NotApproved("denied", created)
            decision = created
        else:
            decision = self.client.wait(
                request_id, digest, deadline_seconds=wait_seconds)
        if decision["choice"] != "once":
            raise NotApproved("persistent", decision)
        self.client.consume(request_id, digest)
        return handler(arguments)


def build_server(gate: ToolGate, listen: str, port: int,
                 caller_token: str | None = None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send(self, code, payload):
            raw = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _caller_ok(self):
            if caller_token is None:
                return True
            header = self.headers.get("Authorization", "")
            return hmac.compare_digest(
                header, f"Bearer {caller_token}")

        def do_GET(self):
            if self.path == "/health":
                self._send(200, {"ok": True})
            else:
                self._send(404, {"status": "not-found"})

        def do_POST(self):
            if self.path != "/v1/tool-calls":
                self._send(404, {"status": "not-found"})
                return
            if not self._caller_ok():
                self._send(401, {"status": "unauthorized"})
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if length < 0 or length > MAX_BODY:
                self._send(400, {"status": "malformed",
                                 "detail": "bad Content-Length"})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                self._send(400, {"status": "malformed",
                                 "detail": "body is not valid JSON"})
                return
            if not isinstance(body, dict) \
                    or not isinstance(body.get("tool"), str):
                self._send(400, {"status": "malformed",
                                 "detail": "a call needs a string "
                                           "'tool'"})
                return
            try:
                result = gate.call(
                    body["tool"], body.get("arguments") or {},
                    request_id=body.get("request_id"))
            except UnknownTool:
                self._send(404, {"status": "unknown-tool"})
            except NotApproved as e:
                self._send(403, {"status": "not-approved",
                                 "outcome": e.outcome})
            except TransportFailure as e:
                self._send(502, {"status": "transport-failure",
                                 "detail": str(e)})
            except ValueError as e:
                self._send(400, {"status": "malformed",
                                 "detail": str(e)})
            else:
                self._send(200, {"status": "executed",
                                 "result": result})

    return ThreadingHTTPServer((listen, port), Handler)


def _echo(arguments):
    """The one tool the CLI registers: a smoke-test echo. Real
    deployments import ToolGate and register their own tools."""
    return {"echo": arguments}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="webhook_adapter")
    ap.add_argument("--endpoint", required=True,
                    help="approval service base URL")
    ap.add_argument("--token-env", default="SEKISHO_AGENT_TOKEN",
                    help="env var holding the agent credential "
                         "for the approval service")
    ap.add_argument("--caller-token-env", default=None,
                    help="env var holding the credential callers "
                         "must present; unset = no caller check "
                         "(loopback development only)")
    ap.add_argument("--listen", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8740)
    args = ap.parse_args(argv)

    caller_token = None
    if args.caller_token_env:
        caller_token = os.environ.get(args.caller_token_env, "")
        if not caller_token:
            print("webhook_adapter: caller token env var is unset "
                  "or empty; refusing to start", file=sys.stderr)
            return 1
    gate = ToolGate(
        SekishoClient(args.endpoint,
                      os.environ.get(args.token_env)),
        {"echo": _echo})
    server = build_server(gate, args.listen, args.port, caller_token)
    print(f"webhook_adapter: listening on {args.listen}:{args.port} "
          "with tools: echo (smoke test only — register real tools "
          "by importing ToolGate)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
