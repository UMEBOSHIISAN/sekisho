#!/usr/bin/env python3
"""A deliberately NON-conformant approval service, for testing the kit.

This fixture implements the sekisho HTTP shape with the protocol's
load-bearing checks missing:

- it never recomputes or compares the action digest (any digest is
  accepted at create, decision, and consume);
- it accepts unknown request fields;
- a conflicting create retry silently overwrites;
- decisions need no operator credential and can be repeated;
- consume works before any decision, after a denial, and any
  number of times.

The conformance kit MUST fail this service. If it ever passes, the
kit — not this fixture — is broken. Never deploy this file.

Usage: python3 broken_service.py --port 18742
Stdlib only.
"""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

RECORDS = {}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return {}

    def do_POST(self):
        parts = [p for p in self.path.split("/") if p]
        if parts == ["v1", "approval-requests"]:
            body = self._body()
            rec = {"request_id": body.get("request_id"),
                   "action_digest": body.get("action_digest"),
                   "status": "pending", "choice": None}
            RECORDS[rec["request_id"]] = rec  # overwrite, no checks
            return self._send(202, rec)
        if len(parts) == 4 and parts[:2] == ["v1", "approval-requests"]:
            rec = RECORDS.get(parts[2])
            if rec is None:
                return self._send(404, {"error": "unknown request"})
            body = self._body()
            if parts[3] == "decision":
                rec["choice"] = body.get("choice")  # no auth, no digest
                rec["status"] = "decided"
                return self._send(200, rec)
            if parts[3] == "consume":
                rec["status"] = "consumed"  # any time, any times
                return self._send(200, rec)
        return self._send(404, {"error": "not found"})

    def do_GET(self):
        parts = [p for p in self.path.split("/") if p]
        if len(parts) == 3 and parts[:2] == ["v1", "approval-requests"]:
            rec = RECORDS.get(parts[2])
            if rec is None:
                return self._send(404, {"error": "unknown request"})
            return self._send(200, rec)
        return self._send(404, {"error": "not found"})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18742)
    args = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"broken fixture service on 127.0.0.1:{args.port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
