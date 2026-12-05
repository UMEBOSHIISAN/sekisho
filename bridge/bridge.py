#!/usr/bin/env python3
"""sekisho evidence bridge: evidence log -> gate records.

The approval service's evidence JSONL is the authority's own trail:
what was requested, what was decided, what was consumed. The
reconciler, however, eats *gate records* (operation / repository /
branch / head_sha). This bridge is the join between the two. It runs
on the authority side, reads the evidence file, and derives exactly
one gate record per **consumed** approval:

  - the frozen action is taken from the `requested` evidence line,
    where the service itself recorded it, and is re-verified against
    the recorded action digest before anything is derived from it;
  - a request that was denied, expired, or never consumed produces
    no record — no approval was spent, so nothing should have
    landed, and if something did land the reconciler sees it as an
    unmatched change, which is the point;
  - the record carries the approval's `request_id` and
    `action_digest`, so it can be joined back against the evidence
    (the reconciler's `--evidence` check does exactly this).

Fail-closed, like everything else here: the export is all-or-
nothing. A malformed line, an event this bridge does not understand,
a consumed approval with no frozen action, a duplicate consumption,
a digest that does not match the recorded action — any of these
stops the bridge with an error and **no output file is written**
(a pre-existing output file is left untouched). Silently skipping a
consumed approval would understate what the gate let through, which
is the one thing a records path must never do.

The bridge derives records only for the git operations the
reconciler has ground truth for (`git`/`push`, `git`/`create_pr`,
`git`/`merge_pr`, PROTOCOL.md §7). A consumed approval for anything
else stops the export, naming the request: that approval's effect
has no git-side ground truth, and inventing a record for it would
be fabrication.

Usage:
  bridge.py --evidence evidence.jsonl --out gate-records.jsonl

Exit codes: 0 = records written, 1 = error (nothing written).
Stdlib only.
"""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "spec"))
import jcs  # noqa: E402
import evidence_chain  # noqa: E402


class BridgeError(Exception):
    pass


# Every event the reference service writes (service/server.py). An
# event outside this set means the evidence came from something this
# bridge does not understand — stop, do not guess.
KNOWN_EVENTS = {
    "requested", "decided", "consumed", "expired",
    "surface_attached", "surface_attach_failed",
    "decision_unmappable", "surface_item_lost",
}

GIT_OPERATIONS = {"push", "create_pr", "merge_pr"}

_SHA_RE = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


# --------------------------------------------------------------------------
# Evidence loading (strict)
# --------------------------------------------------------------------------

def load_evidence(path):
    """Read the evidence JSONL; return the list of event objects.

    Every non-empty line must be a JSON object carrying string
    `ts`, `event` and `request_id` fields and a known event name.
    Anything else is a BridgeError: partial or garbled evidence must
    never become partial records.
    """
    p = Path(path)
    if not p.is_file():
        raise BridgeError(f"evidence file not found: {path}")
    events = []
    for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            raise BridgeError(f"{path}:{lineno}: not valid JSON")
        if not isinstance(obj, dict):
            raise BridgeError(f"{path}:{lineno}: evidence line is not a JSON object")
        for field in ("ts", "event", "request_id"):
            if not isinstance(obj.get(field), str) or not obj[field]:
                raise BridgeError(
                    f"{path}:{lineno}: evidence line needs a non-empty "
                    f"string field {field!r}")
        if obj["event"] not in KNOWN_EVENTS:
            raise BridgeError(
                f"{path}:{lineno}: unknown evidence event {obj['event']!r} "
                "(this bridge does not guess at evidence it cannot read)")
        events.append(obj)
    # The hash chain is verified before anything is derived: an
    # edited, reordered, or partially deleted log must not become
    # records. (A tail-truncated log is still a valid chain prefix —
    # the chain alone cannot see that; see spec/evidence_chain.py.)
    try:
        evidence_chain.verify_entries(events, source=str(path))
    except evidence_chain.ChainError as e:
        raise BridgeError(f"evidence chain does not verify: {e}")
    return events


# --------------------------------------------------------------------------
# Record derivation
# --------------------------------------------------------------------------

def _require_str(args, key, request_id):
    value = args.get(key)
    if not isinstance(value, str) or not value:
        raise BridgeError(
            f"request {request_id}: frozen action is missing a usable "
            f"{key!r} argument")
    return value


def _require_sha(args, key, request_id):
    value = _require_str(args, key, request_id)
    if not _SHA_RE.fullmatch(value):
        raise BridgeError(
            f"request {request_id}: argument {key!r} is not a git SHA "
            f"(40 or 64 hex chars): {value!r}")
    return value


def _record_from_action(action, request_id, digest, ts):
    """Map one verified frozen action to a gate record."""
    method, name = action["method"], action["name"]
    args = action["arguments"]
    if method != "git" or name not in GIT_OPERATIONS:
        raise BridgeError(
            f"request {request_id}: consumed approval for "
            f"{method}/{name} has no git ground truth to reconcile "
            "against; refusing to invent a gate record for it")
    repository = _require_str(args, "repository", request_id)
    if repository.count("/") != 1 or not all(repository.split("/")):
        raise BridgeError(
            f"request {request_id}: repository is not an owner/name "
            f"slug: {repository!r}")
    head_sha = _require_sha(args, "head_sha", request_id)
    if name == "push":
        branch = _require_str(args, "branch", request_id)
        pr_number = None
    elif name == "create_pr":
        # The PR does not exist at freeze time, so there is no PR
        # number to record; the record explains the head branch.
        branch = _require_str(args, "head_branch", request_id)
        pr_number = None
    else:  # merge_pr
        pr = args.get("pr_number")
        if type(pr) is not int:
            raise BridgeError(
                f"request {request_id}: merge_pr action needs an "
                "integer 'pr_number' argument")
        pr_number = pr
        base_branch = args.get("base_branch")
        branch = base_branch if isinstance(base_branch, str) and base_branch \
            else None
    return {
        "operation": name,
        "repository": repository,
        "branch": branch,
        "head_sha": head_sha,
        "pr_number": pr_number,
        "request_id": request_id,
        "action_digest": digest,
        "ts": ts,
    }


def derive_records(events):
    """Derive gate records from parsed evidence events.

    Returns (records, skipped_count): one record per consumed
    approval, in consumption order; skipped_count is the number of
    requests that never reached consumption (denied, expired, or
    still pending when the trail ends) and so produced no record.
    Raises BridgeError on any inconsistency.
    """
    groups = {}
    order = []
    for idx, ev in enumerate(events):
        rid = ev["request_id"]
        if rid not in groups:
            groups[rid] = []
            order.append(rid)
        groups[rid].append((idx, ev))

    records = []
    skipped = 0
    for rid in order:
        lines = groups[rid]

        # One digest per request, on every line that carries one.
        digests = set()
        for _, ev in lines:
            d = ev.get("action_digest")
            if d is not None:
                if not isinstance(d, str) or not d:
                    raise BridgeError(
                        f"request {rid}: action_digest is not a "
                        "non-empty string")
                digests.add(d)
        if len(digests) > 1:
            raise BridgeError(
                f"request {rid}: evidence lines disagree on the "
                "action digest — the trail is inconsistent")
        digest = digests.pop() if digests else None

        by_event = {}
        for idx, ev in lines:
            by_event.setdefault(ev["event"], []).append((idx, ev))

        requested = by_event.get("requested", [])
        if len(requested) != 1:
            raise BridgeError(
                f"request {rid}: expected exactly one 'requested' "
                f"evidence line, found {len(requested)}")
        decided = by_event.get("decided", [])
        consumed = by_event.get("consumed", [])
        if len(decided) > 1:
            raise BridgeError(
                f"request {rid}: more than one 'decided' evidence line")
        if len(consumed) > 1:
            raise BridgeError(
                f"request {rid}: duplicate 'consumed' evidence lines — "
                "an approval can be spent once; a second spend line "
                "means the trail itself is wrong")
        if not consumed:
            skipped += 1
            continue

        # A consumption the lifecycle cannot explain is an anomaly,
        # not a record.
        if not decided:
            raise BridgeError(
                f"request {rid}: 'consumed' with no preceding 'decided'")
        d_idx, d_ev = decided[0]
        c_idx, c_ev = consumed[0]
        r_idx, r_ev = requested[0]
        if not (r_idx < d_idx < c_idx):
            raise BridgeError(
                f"request {rid}: evidence lines out of lifecycle order "
                "(requested < decided < consumed required)")
        choice = d_ev.get("choice")
        if choice is None or choice == "deny":
            raise BridgeError(
                f"request {rid}: 'consumed' follows a decision that "
                "was not an approval")
        if c_ev.get("choice") is not None and c_ev["choice"] != choice:
            raise BridgeError(
                f"request {rid}: 'consumed' choice disagrees with "
                "the recorded decision")

        action = r_ev.get("action")
        if not isinstance(action, dict):
            raise BridgeError(
                f"request {rid}: consumed approval has no frozen "
                "action in the evidence (a host-bound request carries "
                "none) — its target cannot be derived, and skipping "
                "it would understate what the gate let through")
        if digest is None:
            raise BridgeError(
                f"request {rid}: no action digest anywhere in the "
                "evidence for a consumed approval")
        try:
            computed = jcs.action_digest(action)
        except ValueError as e:
            raise BridgeError(
                f"request {rid}: frozen action in evidence is not a "
                f"valid action object: {e}")
        if computed != digest:
            raise BridgeError(
                f"request {rid}: the frozen action in the evidence "
                "does not hash to the recorded action digest — the "
                "trail has been altered or corrupted")

        records.append(_record_from_action(action, rid, digest,
                                           c_ev["ts"]))
    return records, skipped


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Exit 2 is the reconciler's mismatch alarm in this
        # toolchain; usage errors are input errors and exit 1.
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def main(argv=None):
    ap = _Parser(
        description="Derive gate records from the approval service's "
                    "evidence log (authority side, read-only input).")
    ap.add_argument("--evidence", required=True,
                    help="evidence JSONL written by the approval service")
    ap.add_argument("--out", required=True,
                    help="gate records JSONL to write (reconciler input)")
    args = ap.parse_args(argv)

    try:
        events = load_evidence(args.evidence)
        records, skipped = derive_records(events)
    except BridgeError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    try:
        Path(args.out).write_text(text, encoding="utf-8")
    except OSError as e:
        print(f"error: cannot write records file: {e}", file=sys.stderr)
        return 1
    print(f"bridge: {len(records)} consumed approval(s) -> "
          f"{len(records)} gate record(s); {skipped} request(s) never "
          f"consumed, no record", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
