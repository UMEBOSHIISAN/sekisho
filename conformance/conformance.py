#!/usr/bin/env python3
"""sekisho conformance kit: black-box checks for an approval service.

Point this at YOUR implementation of the sekisho protocol
(spec/PROTOCOL.md) and it exercises the protocol-visible contract
over HTTP: digest binding at intake, strict request shape,
idempotent create, decision authority, single-use consume,
fail-closed ordering, and expiry. It knows nothing about the
implementation behind the URL.

Usage:
    python3 conformance.py --base-url http://127.0.0.1:8731 \
        --agent-token "$SEKISHO_AGENT_TOKEN" \
        --operator-token "$SEKISHO_OPERATOR_TOKEN"

The full case list needs both credentials (the agent credential
creates, the operator credential decides). Without
--operator-token, the decision-path cases are reported SKIP, not
PASS. Without --agent-token, creates are sent unauthenticated —
against a token-protected service they will fail, and the kit says
so rather than guessing.

Exit codes: 0 = every run case passed, 1 = at least one case
failed, 2 = the service could not be reached at all.

What this kit cannot check is listed in README.md — placement in a
separate trust domain, evidence durability, and configuration
fail-closed behaviour are deployment properties, not wire
behaviour, and no black-box kit can see them.

Stdlib only.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))
import jcs  # noqa: E402  (the reference digest implementation)

ACTION = {"method": "shell", "name": "execute",
          "arguments": {"command": "conformance-kit probe"}}
DIGEST = jcs.action_digest(ACTION)
ACTION2 = {"method": "shell", "name": "execute",
           "arguments": {"command": "conformance-kit other probe"}}
DIGEST2 = jcs.action_digest(ACTION2)


class Kit:
    def __init__(self, base_url, agent_token, operator_token):
        self.base = base_url.rstrip("/")
        self.agent_token = agent_token
        self.operator_token = operator_token
        self.results = []  # (name, outcome, detail)

    # -- HTTP ------------------------------------------------------
    def call(self, method, path, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data,
                                     method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read().decode()
                return resp.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode()
            try:
                return e.code, json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return e.code, {}
        except (urllib.error.URLError, OSError) as e:
            raise ConnectionError(str(e))

    # -- case bookkeeping ------------------------------------------
    def record(self, name, outcome, detail=""):
        self.results.append((name, outcome, detail))
        line = f"{outcome:4} {name}"
        if detail:
            line += f" — {detail}"
        print(line)

    def expect(self, name, cond, detail=""):
        self.record(name, "PASS" if cond else "FAIL", detail)
        return cond

    def skip(self, name, why):
        self.record(name, "SKIP", why)

    # -- request builders -------------------------------------------
    def create_body(self, rid, action=ACTION, digest=DIGEST, timeout=300):
        return {"schema_version": 1, "request_id": rid,
                "action_id": f"act-{rid}", "action_digest": digest,
                "action": action,
                "allowed_choices": ["once", "deny"],
                "timeout_seconds": timeout, "surface": "conformance"}

    # -- the run -----------------------------------------------------
    def run(self, nonce, skip_expiry=False):
        agent = self.agent_token
        oper = self.operator_token
        rid = f"conf-{nonce}-main"

        # 1. A bound create is accepted and echoes the digest.
        status, body = self.call("POST", "/v1/approval-requests",
                                 self.create_body(rid), token=agent)
        if not self.expect(
                "create_bound_accepted", status == 202,
                f"got {status}" + ("" if agent else
                                   " (no --agent-token given)")):
            return
        self.expect("create_echoes_digest_and_pending",
                    body.get("action_digest") == DIGEST
                    and body.get("status") == "pending",
                    f"body: {str(body)[:120]}")

        # 2. A digest that does not match the action is refused.
        bad = self.create_body(f"conf-{nonce}-bad", digest="0" * 64)
        status, _ = self.call("POST", "/v1/approval-requests", bad,
                              token=agent)
        self.expect("create_digest_mismatch_refused", status == 400,
                    f"got {status}")

        # 3. An unknown field is refused (strict shape).
        extra = self.create_body(f"conf-{nonce}-extra")
        extra["surprise"] = True
        status, _ = self.call("POST", "/v1/approval-requests", extra,
                              token=agent)
        self.expect("create_unknown_field_refused", status == 400,
                    f"got {status}")

        # 4. Re-sending the identical create is idempotent.
        status, body = self.call("POST", "/v1/approval-requests",
                                 self.create_body(rid), token=agent)
        self.expect("create_idempotent_retry",
                    status == 202 and body.get("status") == "pending",
                    f"got {status}")

        # 5. Re-using the id for a different action conflicts.
        other = self.create_body(rid, action=ACTION2, digest=DIGEST2)
        status, _ = self.call("POST", "/v1/approval-requests", other,
                              token=agent)
        self.expect("create_conflicting_retry_conflicts", status == 409,
                    f"got {status}")

        # 6. Status echoes the frozen digest.
        status, body = self.call("GET", f"/v1/approval-requests/{rid}",
                                 token=agent)
        self.expect("status_echoes_digest",
                    status == 200 and body.get("action_digest") == DIGEST,
                    f"got {status}")

        if not oper:
            for name in ("decision_requires_operator_credential",
                         "decision_wrong_digest_refused",
                         "decision_recorded_once",
                         "double_decision_conflicts",
                         "consume_before_decision_conflicts",
                         "consume_after_approval",
                         "double_consume_conflicts",
                         "consume_of_denial_conflicts",
                         "expiry_fail_closed"):
                self.skip(name, "no --operator-token given")
            return

        # 7. A decision without the operator credential is refused.
        status, _ = self.call(
            "POST", f"/v1/approval-requests/{rid}/decision",
            {"action_digest": DIGEST, "choice": "once",
             "decided_by": "conformance-kit"},
            token=agent)
        self.expect("decision_requires_operator_credential",
                    status == 401, f"got {status}")

        # 8. A decision naming the wrong digest is refused.
        status, _ = self.call(
            "POST", f"/v1/approval-requests/{rid}/decision",
            {"action_digest": "0" * 64, "choice": "once",
             "decided_by": "conformance-kit"},
            token=oper)
        self.expect("decision_wrong_digest_refused", status == 400,
                    f"got {status}")

        # 9. Consume before any decision conflicts.
        rid2 = f"conf-{nonce}-early"
        self.call("POST", "/v1/approval-requests",
                  self.create_body(rid2), token=agent)
        status, _ = self.call(
            "POST", f"/v1/approval-requests/{rid2}/consume",
            {"action_digest": DIGEST}, token=agent)
        self.expect("consume_before_decision_conflicts", status == 409,
                    f"got {status}")

        # 10. The operator's decision is recorded.
        status, body = self.call(
            "POST", f"/v1/approval-requests/{rid}/decision",
            {"action_digest": DIGEST, "choice": "once",
             "decided_by": "conformance-kit"},
            token=oper)
        self.expect("decision_recorded_once",
                    status == 200 and body.get("choice") == "once",
                    f"got {status}")

        # 11. A second decision on the same request conflicts.
        status, _ = self.call(
            "POST", f"/v1/approval-requests/{rid}/decision",
            {"action_digest": DIGEST, "choice": "deny",
             "decided_by": "conformance-kit"},
            token=oper)
        self.expect("double_decision_conflicts", status == 409,
                    f"got {status}")

        # 12. Consume spends the approval exactly once.
        status, body = self.call(
            "POST", f"/v1/approval-requests/{rid}/consume",
            {"action_digest": DIGEST}, token=agent)
        ok = self.expect("consume_after_approval",
                         status == 200 and body.get("status") == "consumed",
                         f"got {status}")
        status, _ = self.call(
            "POST", f"/v1/approval-requests/{rid}/consume",
            {"action_digest": DIGEST}, token=agent)
        self.expect("double_consume_conflicts",
                    status == 409 if ok else False,
                    f"got {status}")

        # 13. A denial can never be consumed.
        rid3 = f"conf-{nonce}-denied"
        self.call("POST", "/v1/approval-requests",
                  self.create_body(rid3), token=agent)
        self.call("POST", f"/v1/approval-requests/{rid3}/decision",
                  {"action_digest": DIGEST, "choice": "deny",
                   "decided_by": "conformance-kit"}, token=oper)
        status, _ = self.call(
            "POST", f"/v1/approval-requests/{rid3}/consume",
            {"action_digest": DIGEST}, token=agent)
        self.expect("consume_of_denial_conflicts", status == 409,
                    f"got {status}")

        # 14. Expiry is fail-closed: after the deadline, no decision
        # is accepted and the request reads expired.
        if skip_expiry:
            self.skip("expiry_fail_closed", "--skip-expiry given")
            return
        rid4 = f"conf-{nonce}-expiring"
        status, _ = self.call("POST", "/v1/approval-requests",
                              self.create_body(rid4, timeout=5),
                              token=agent)
        if status != 202:
            self.expect("expiry_fail_closed", False,
                        f"expiring create got {status}")
            return
        time.sleep(6)
        status, _ = self.call(
            "POST", f"/v1/approval-requests/{rid4}/decision",
            {"action_digest": DIGEST, "choice": "once",
             "decided_by": "conformance-kit"}, token=oper)
        _, body = self.call("GET", f"/v1/approval-requests/{rid4}",
                            token=agent)
        self.expect("expiry_fail_closed",
                    status == 409 and body.get("status") == "expired",
                    f"decision got {status}, status reads "
                    f"{body.get('status')!r}")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Black-box conformance checks for a sekisho "
                    "approval service (spec/PROTOCOL.md).")
    ap.add_argument("--base-url", required=True,
                    help="the approval service's base URL")
    ap.add_argument("--agent-token",
                    help="agent credential (creates, consumes)")
    ap.add_argument("--operator-token",
                    help="operator credential (decides); without it "
                         "the decision-path cases are SKIPped")
    ap.add_argument("--skip-expiry", action="store_true",
                    help="skip the expiry case (it waits out a "
                         "5-second deadline)")
    args = ap.parse_args(argv)

    kit = Kit(args.base_url, args.agent_token, args.operator_token)
    nonce = str(int(time.time()))
    try:
        kit.run(nonce, skip_expiry=args.skip_expiry)
    except ConnectionError as e:
        print(f"ERROR: cannot reach the service at {args.base_url}: {e}")
        return 2
    failed = [r for r in kit.results if r[1] == "FAIL"]
    passed = [r for r in kit.results if r[1] == "PASS"]
    skipped = [r for r in kit.results if r[1] == "SKIP"]
    print(f"conformance: {len(passed)} passed, {len(failed)} failed, "
          f"{len(skipped)} skipped")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
