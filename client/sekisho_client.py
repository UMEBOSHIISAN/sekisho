#!/usr/bin/env python3
"""Hardened reference client for the sekisho approval service.

This is the adapter-side checklist of `../adapters/ADAPTER-GUIDE.md`
as runnable code. It is deliberately thin: it freezes an action,
computes its digest with the reference canonicalizer (`spec/jcs.py`),
asks the approval service, waits for the decision, consumes the
approval exactly once, and only then lets the caller run the effect.
It holds no policy, no state, and no cached decisions.

The failure vocabulary is the protocol's (PROTOCOL.md §5):

- `TransportFailure` — the service was unreachable, answered out of
  contract (wrong echo, broken (status, body) pairing, oversized or
  malformed body, a redirect), or a configured credential could not
  be obtained. A transport failure is *never* rewritten into a human
  "deny": the two have different fixes, and the audit trail keeps
  them distinct. The effect does not run.
- `NotApproved` — the gate answered and the answer is no: the keeper
  denied, or the request expired undecided. The effect does not run.

Client hardening (PROTOCOL.md §5): the configured origin is the only
trusted one — redirects are refused and no environment proxy is used;
response bodies are capped at 64 KiB; the endpoint must be https,
except http on loopback.

Stdlib only.
"""

from __future__ import annotations  # keep `X | None` annotations lazy (Python 3.9)

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))
import jcs as _jcs  # noqa: E402  (the reference action-digest implementation)

MAX_RESPONSE = 65536

#: The reference action digest (spec/jcs.py), re-exported so callers
#: freeze actions with the same function the client submits.
action_digest = _jcs.action_digest


class TransportFailure(Exception):
    """The service or the path to it failed. Never a human decision."""


class NotApproved(Exception):
    """The gate answered: denied, or expired undecided."""

    def __init__(self, outcome, body=None):
        super().__init__(outcome)
        self.outcome = outcome  # "denied" | "expired" | "persistent"
        self.body = body or {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# No environment proxies: a call must go to the configured origin
# directly, loopback or not.
_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _NoRedirect())


def _is_loopback(host: str) -> bool:
    return (host or "").lower() in ("127.0.0.1", "::1", "localhost")


class SekishoClient:
    """Ask the approval service about one gated exit at a time."""

    def __init__(self, endpoint: str, token: str | None = None,
                 token_env: str | None = None, http_timeout: float = 10.0):
        parsed = urllib.parse.urlparse(endpoint)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"endpoint must be an http(s) URL: {endpoint!r}")
        if parsed.scheme != "https" and not _is_loopback(parsed.hostname):
            raise ValueError(
                "endpoint must be https outside loopback "
                "(PROTOCOL.md §5 client hardening)")
        if token_env is not None:
            # A configured credential that cannot be obtained is an
            # explicit failure, never a silent downgrade to an
            # unauthenticated call (PROTOCOL.md §6).
            value = os.environ.get(token_env, "").strip()
            if not value:
                raise TransportFailure(
                    f"token_env names environment variable {token_env}, "
                    "which is unset or empty: a configured credential "
                    "that cannot be obtained is an explicit failure")
            token = value
        self.endpoint = endpoint.rstrip("/")
        self.token = token
        self.http_timeout = http_timeout

    # -- transport ---------------------------------------------------
    def _call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.endpoint + path, data=data,
                                     method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with _OPENER.open(req, timeout=self.http_timeout) as resp:
                raw = resp.read(MAX_RESPONSE + 1)
                status = resp.status
        except urllib.error.HTTPError as e:
            raise TransportFailure(
                f"service answered HTTP {e.code} for {method} {path}") from None
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            raise TransportFailure(
                f"service unreachable for {method} {path}: {e}") from None
        if len(raw) > MAX_RESPONSE:
            raise TransportFailure("response exceeds the 64 KiB cap")
        try:
            parsed_body = json.loads(raw.decode() or "{}")
        except (ValueError, UnicodeDecodeError):
            raise TransportFailure("response body is not valid JSON") from None
        if not isinstance(parsed_body, dict):
            raise TransportFailure("response body is not a JSON object")
        return status, parsed_body

    # -- binding checks ------------------------------------------------
    @staticmethod
    def _check_echo(body: dict, request_id: str, digest: str) -> None:
        """Every response body — including a pending one — must echo
        the request's ID and digest exactly (PROTOCOL.md §5)."""
        if body.get("request_id") != request_id:
            raise TransportFailure(
                f"response echoes request_id {body.get('request_id')!r}, "
                f"expected {request_id!r}")
        echoed = body.get("request_digest") or body.get("action_digest")
        if echoed != digest:
            raise TransportFailure(
                "response digest does not echo the frozen action digest")

    @staticmethod
    def _check_decision(body: dict, choices) -> None:
        if body.get("choice") not in choices:
            raise TransportFailure(
                f"decided choice {body.get('choice')!r} is not in the "
                f"request's allowed_choices {list(choices)!r}")

    # -- protocol ------------------------------------------------------
    def ask(self, action: dict, *, request_id: str | None = None,
            action_id: str | None = None, display: dict | None = None,
            choices=("once", "deny"), timeout_seconds: int = 600,
            surface: str = "") -> dict:
        """Freeze *action*, submit the approval request, and return
        the validated response body (pending, or already decided)."""
        digest = _jcs.action_digest(action)
        request_id = request_id or uuid.uuid4().hex
        action_id = action_id or uuid.uuid4().hex
        status, body = self._call("POST", "/v1/approval-requests", {
            "schema_version": 1,
            "request_id": request_id,
            "action_id": action_id,
            "action_digest": digest,
            "action": action,
            "display": display or {},
            "allowed_choices": list(choices),
            "timeout_seconds": timeout_seconds,
            "surface": surface,
        })
        self._check_echo(body, request_id, digest)
        # The (status, body) pairing is contractual (PROTOCOL.md §5):
        # 202 pairs with a pending body, 200 with a decision.
        if status == 202:
            if body.get("status") != "pending":
                raise TransportFailure(
                    "202 response did not carry a pending body")
        elif status == 200:
            if body.get("status") != "decided":
                raise TransportFailure(
                    "200 response did not carry a decision body")
            self._check_decision(body, choices)
        else:
            raise TransportFailure(f"unexpected HTTP {status} on create")
        return body

    def status(self, request_id: str, digest: str,
               choices=("once", "deny")) -> dict:
        """Read a request's state, with the same binding checks."""
        status, body = self._call(
            "GET", f"/v1/approval-requests/{request_id}")
        if status != 200:
            raise TransportFailure(f"unexpected HTTP {status} on status")
        self._check_echo(body, request_id, digest)
        if body.get("status") == "decided":
            self._check_decision(body, choices)
        elif body.get("status") not in ("pending", "expired"):
            raise TransportFailure(
                f"unknown request status {body.get('status')!r}")
        return body

    def wait(self, request_id: str, digest: str, *,
             choices=("once", "deny"), deadline_seconds: float = 120.0,
             poll_interval: float = 0.5) -> dict:
        """Poll until the request is decided; return the decision
        body. Raises NotApproved on a denial or on expiry, and
        TransportFailure if the local deadline overruns first — the
        host denies either way, but the records keep them distinct."""
        deadline = time.monotonic() + deadline_seconds
        while True:
            body = self.status(request_id, digest, choices)
            if body["status"] == "decided":
                if body["choice"] == "deny":
                    raise NotApproved("denied", body)
                return body
            if body["status"] == "expired":
                raise NotApproved("expired", body)
            if time.monotonic() >= deadline:
                raise TransportFailure(
                    "no decision within the local deadline")
            time.sleep(poll_interval)

    def consume(self, request_id: str, digest: str) -> dict:
        """Spend the approval exactly once (PROTOCOL.md §3 step 4)."""
        status, body = self._call(
            "POST", f"/v1/approval-requests/{request_id}/consume",
            {"action_digest": digest})
        if status != 200:
            raise TransportFailure(f"unexpected HTTP {status} on consume")
        self._check_echo(body, request_id, digest)
        return body

    def run_gated(self, action: dict, effect, **ask_kwargs):
        """The whole gate around one effect: freeze → ask → wait →
        consume → effect. *effect* is a zero-argument callable; it
        runs only after the approval is consumed, exactly as frozen.
        Returns (decision_body, effect_result)."""
        choices = ask_kwargs.get("choices", ("once", "deny"))
        digest = _jcs.action_digest(action)
        created = self.ask(action, **ask_kwargs)
        request_id = created["request_id"]
        if created.get("status") == "decided":
            if created["choice"] == "deny":
                raise NotApproved("denied", created)
            decision = created
        else:
            decision = self.wait(request_id, digest, choices=choices)
        if decision["choice"] != "once":
            # Only the single-use choice spends here. A persistent
            # choice (session/always, where a deployment opted in) is
            # a stored grant for the host to manage, not something
            # this thin client consumes silently.
            raise NotApproved("persistent", decision)
        self.consume(request_id, digest)
        return decision, effect()
