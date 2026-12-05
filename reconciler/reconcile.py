#!/usr/bin/env python3
"""sekisho reconciler: compare gate records against the world's state.

The ledger is a claim; the world is the truth. This read-only tool
compares GitHub-side ground truth (current branch heads + merged PRs)
against gate records (a JSONL file) and reports both directions of
mismatch:

  - unmatched_github_changes: changes that landed with no gate record
    (a merged PR nobody recorded, a branch head no record explains).
    This is where a gate bypass shows up.
  - unlanded_gate_records: gate records whose head_sha appears nowhere
    in the current GitHub state (recorded but never landed, or landed
    and since overwritten/deleted -- state-based comparison cannot
    distinguish these, and this tool does not pretend to).

GitHub access is read-only, via the `gh` CLI (GET endpoints only),
with pagination. With --fixture <dir>, canned gh responses are read
from files in <dir> (branches.json / pulls.json, the same JSON shapes
`gh api` returns) and no network or gh call happens.

Targets can also be given as a JSON config (--config): a list of
{"repo": "owner/name", "records": "path/to/records.jsonl"} objects,
reconciled in one run. The aggregate exit code is 2 if any target has
mismatches, 1 if any target errored, else 0.

With --evidence (or an "evidence" key per config target), records
are additionally joined against the approval service's evidence log:
a record carrying (request_id, action_digest) for which the evidence
shows no `consumed` event is reported as a mismatch — a record
claiming an approval that was never spent.

Exit codes: 0 = everything matches, 2 = mismatches found, 1 = error.
Stdlib only.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


class ReconcileError(Exception):
    pass


# --------------------------------------------------------------------------
# Ground truth acquisition
# --------------------------------------------------------------------------

def gh_api(endpoint):
    """Run one read-only gh api GET and return the parsed JSON."""
    try:
        proc = subprocess.run(
            ["gh", "api", endpoint],
            capture_output=True, text=True, timeout=60,
        )
    except FileNotFoundError:
        raise ReconcileError("gh CLI not found on PATH")
    except subprocess.TimeoutExpired:
        raise ReconcileError(f"gh api timed out: {endpoint}")
    if proc.returncode != 0:
        raise ReconcileError(
            f"gh api failed ({endpoint}): {proc.stderr.strip()[:400]}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ReconcileError(f"gh api returned non-JSON for {endpoint}")


def gh_api_paginated(path):
    """Fetch all pages of a list endpoint (per_page=100)."""
    items, page = [], 1
    sep = "&" if "?" in path else "?"
    while True:
        batch = gh_api(f"{path}{sep}per_page=100&page={page}")
        if not isinstance(batch, list):
            raise ReconcileError(f"unexpected gh response shape for {path} "
                                 "(expected a JSON array)")
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def load_fixture(fixture_dir, name):
    path = Path(fixture_dir) / name
    if not path.is_file():
        raise ReconcileError(f"fixture file missing: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ReconcileError(f"fixture file is not valid JSON: {path}: {e}")


def fetch_github_state(repo, fixture_dir):
    """Return (branch_heads, merged_prs).

    branch_heads: list of {"branch": name, "head_sha": sha}
    merged_prs:   list of {"pr_number": n, "head_sha": sha,
                           "merge_commit_sha": sha, "merged_at": ts}
    """
    if fixture_dir:
        branches_raw = load_fixture(fixture_dir, "branches.json")
        pulls_raw = load_fixture(fixture_dir, "pulls.json")
    else:
        branches_raw = gh_api_paginated(f"repos/{repo}/branches")
        pulls_raw = gh_api_paginated(f"repos/{repo}/pulls?state=closed")

    if not isinstance(branches_raw, list) or not isinstance(pulls_raw, list):
        raise ReconcileError("unexpected gh response shape (expected JSON arrays)")

    branch_heads = []
    for b in branches_raw:
        try:
            branch_heads.append({"branch": b["name"], "head_sha": b["commit"]["sha"]})
        except (KeyError, TypeError):
            raise ReconcileError(f"malformed branch entry in gh response: {b!r}")

    merged_prs = []
    for p in pulls_raw:
        if not isinstance(p, dict) or p.get("merged_at") is None:
            continue  # closed but never merged -> not a landed change
        try:
            merged_prs.append({
                "pr_number": p["number"],
                "head_sha": p["head"]["sha"],
                "merge_commit_sha": p["merge_commit_sha"],
                "merged_at": p["merged_at"],
            })
        except (KeyError, TypeError):
            raise ReconcileError(f"malformed pull entry in gh response: {p!r}")

    return branch_heads, merged_prs


# --------------------------------------------------------------------------
# Gate records
# --------------------------------------------------------------------------

def load_gate_records(path, repo):
    """Load JSONL gate records; return (records_for_repo, ignored_count)."""
    p = Path(path)
    if not p.is_file():
        raise ReconcileError(f"gate records file not found: {path}")
    records, ignored = [], 0
    for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            raise ReconcileError(f"{path}:{lineno}: not valid JSON")
        if not isinstance(rec, dict):
            raise ReconcileError(f"{path}:{lineno}: record is not a JSON object")
        for field in ("operation", "repository", "branch", "head_sha", "ts"):
            if field not in rec:
                raise ReconcileError(f"{path}:{lineno}: missing field {field!r}")
        if rec["repository"] != repo:
            ignored += 1
            continue
        records.append(rec)
    return records, ignored


# --------------------------------------------------------------------------
# Evidence join (optional)
# --------------------------------------------------------------------------

def load_evidence_consumed(path):
    """Load the approval service's evidence JSONL; return the set of
    (request_id, action_digest) pairs that reached a `consumed` event.

    Used by the --evidence join: a gate record that names an approval
    the evidence never shows as consumed is a claim with nothing
    behind it. Parsing is strict — if the operator asked for the
    join, broken evidence is an error, not silence.
    """
    p = Path(path)
    if not p.is_file():
        raise ReconcileError(f"evidence file not found: {path}")
    consumed = set()
    for lineno, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            raise ReconcileError(f"{path}:{lineno}: not valid JSON")
        if not isinstance(obj, dict):
            raise ReconcileError(f"{path}:{lineno}: evidence line is not a JSON object")
        if obj.get("event") == "consumed":
            rid, digest = obj.get("request_id"), obj.get("action_digest")
            if not isinstance(rid, str) or not isinstance(digest, str):
                raise ReconcileError(
                    f"{path}:{lineno}: consumed evidence line lacks "
                    "request_id / action_digest")
            consumed.add((rid, digest))
    return consumed


# --------------------------------------------------------------------------
# Reconciliation
# --------------------------------------------------------------------------

def reconcile(repo, branch_heads, merged_prs, records, consumed_pairs=None):
    # Every SHA visible anywhere in the current GitHub state.
    state_shas = set()
    for b in branch_heads:
        state_shas.add(b["head_sha"])
    for pr in merged_prs:
        state_shas.add(pr["head_sha"])
        state_shas.add(pr["merge_commit_sha"])

    def pr_is_recorded(pr):
        """A merged PR is explained by a merge_pr gate record for the same PR
        number and head SHA, or by any record carrying its merge commit SHA."""
        for r in records:
            if (r["operation"] == "merge_pr"
                    and r.get("pr_number") == pr["pr_number"]
                    and r["head_sha"] == pr["head_sha"]):
                return True
            if r["head_sha"] == pr["merge_commit_sha"]:
                return True
        return False

    unmatched = []

    matched_merge_commits = set()
    for pr in merged_prs:
        if pr_is_recorded(pr):
            matched_merge_commits.add(pr["merge_commit_sha"])
        else:
            unmatched.append({
                "kind": "merged_pr",
                "pr_number": pr["pr_number"],
                "head_sha": pr["head_sha"],
                "merge_commit_sha": pr["merge_commit_sha"],
                "merged_at": pr["merged_at"],
            })

    for b in branch_heads:
        explained = any(
            r["branch"] == b["branch"] and r["head_sha"] == b["head_sha"]
            for r in records
        ) or b["head_sha"] in matched_merge_commits
        if not explained:
            unmatched.append({
                "kind": "branch_head",
                "branch": b["branch"],
                "head_sha": b["head_sha"],
            })

    unlanded = [r for r in records if r["head_sha"] not in state_shas]

    result = {
        "repository": repo,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "counts": {
            "gate_records": len(records),
            "branch_heads": len(branch_heads),
            "merged_prs": len(merged_prs),
            "unmatched_github_changes": len(unmatched),
            "unlanded_gate_records": len(unlanded),
        },
        "unmatched_github_changes": unmatched,
        "unlanded_gate_records": unlanded,
    }

    if consumed_pairs is not None:
        # The --evidence join: a record carrying both binding ids is
        # claiming a specific approval. If the evidence shows no
        # consumption for that (request_id, action_digest) pair, the
        # claim has nothing behind it — worth investigating exactly
        # like an unmatched change. Records without both ids cannot
        # be joined and are only counted: carrying the ids is
        # optional, so their absence is not an accusation.
        without_approval = []
        without_ids = 0
        for r in records:
            rid, digest = r.get("request_id"), r.get("action_digest")
            if isinstance(rid, str) and isinstance(digest, str):
                if (rid, digest) not in consumed_pairs:
                    without_approval.append(r)
            else:
                without_ids += 1
        result["records_without_consumed_approval"] = without_approval
        result["records_without_binding_ids"] = without_ids
        result["counts"]["records_without_consumed_approval"] = \
            len(without_approval)

    return result


# --------------------------------------------------------------------------
# One target / main
# --------------------------------------------------------------------------

def run_target(repo, records_path, fixture_dir, evidence_path=None):
    """Reconcile one target; returns (result_dict, mismatch_count)."""
    if not isinstance(repo, str) or repo.count("/") != 1 \
            or not all(repo.split("/")):
        raise ReconcileError(f"repo must be an owner/name slug, got: {repo!r}")
    branch_heads, merged_prs = fetch_github_state(repo, fixture_dir)
    records, ignored = load_gate_records(records_path, repo)
    consumed_pairs = None
    if evidence_path:
        consumed_pairs = load_evidence_consumed(evidence_path)
    result = reconcile(repo, branch_heads, merged_prs, records,
                       consumed_pairs=consumed_pairs)
    if ignored:
        result["records_for_other_repos_ignored"] = ignored
    c = result["counts"]
    mismatches = c["unmatched_github_changes"] + c["unlanded_gate_records"]
    if consumed_pairs is not None:
        mismatches += c["records_without_consumed_approval"]
    return result, mismatches


def report(result, stream):
    c = result["counts"]
    print(
        f"reconcile {result['repository']}: {c['gate_records']} gate records, "
        f"{c['branch_heads']} branch heads, {c['merged_prs']} merged PRs -> "
        f"{c['unmatched_github_changes']} unmatched GitHub change(s), "
        f"{c['unlanded_gate_records']} unlanded gate record(s)",
        file=stream,
    )
    for u in result["unmatched_github_changes"]:
        if u["kind"] == "merged_pr":
            print(f"  UNMATCHED merged PR #{u['pr_number']} "
                  f"(head {u['head_sha'][:12]}…, merged {u['merged_at']})",
                  file=stream)
        else:
            print(f"  UNMATCHED branch head {u['branch']} "
                  f"at {u['head_sha'][:12]}…", file=stream)
    for r in result["unlanded_gate_records"]:
        print(f"  UNLANDED {r['operation']} {r['branch']} "
              f"head {r['head_sha'][:12]}… recorded {r['ts']}", file=stream)
    for r in result.get("records_without_consumed_approval", []):
        print(f"  NO APPROVAL {r['operation']} {r['branch']} "
              f"head {r['head_sha'][:12]}… claims request "
              f"{r.get('request_id')} but the evidence shows no "
              "consumption for it", file=stream)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # Exit 2 is the mismatch alarm (see the module docstring and
        # PROTOCOL.md §10); usage errors are input errors and exit 1
        # like every other bad-input path.
        self.print_usage(sys.stderr)
        self.exit(1, f"{self.prog}: error: {message}\n")


def main(argv=None):
    ap = _Parser(
        description="Reconcile gate records against GitHub state (read-only).")
    ap.add_argument("--repo", help="owner/name slug (single-target mode)")
    ap.add_argument("--records", help="gate records JSONL file (single-target mode)")
    ap.add_argument("--config", metavar="JSON",
                    help="multi-target config: a JSON list of "
                         '{"repo": ..., "records": ..., '
                         '"fixture": optional offline dir} objects')
    ap.add_argument("--fixture", metavar="DIR",
                    help="offline mode (single-target): read canned gh "
                         "responses from DIR instead of calling gh")
    ap.add_argument("--evidence", metavar="JSONL",
                    help="optional join: the approval service's "
                         "evidence log; records naming an approval "
                         "the evidence never shows as consumed are "
                         "reported as mismatches")
    args = ap.parse_args(argv)

    targets = []
    if args.config:
        try:
            cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"error: cannot load config: {e}", file=sys.stderr)
            return 1
        if not isinstance(cfg, list) or not cfg:
            print("error: config must be a non-empty JSON list of targets",
                  file=sys.stderr)
            return 1
        for i, t in enumerate(cfg):
            if not isinstance(t, dict) or "repo" not in t or "records" not in t:
                print(f"error: config target #{i} needs 'repo' and 'records'",
                      file=sys.stderr)
                return 1
            targets.append((t["repo"], t["records"], t.get("fixture"),
                            t.get("evidence")))
    elif args.repo and args.records:
        targets.append((args.repo, args.records, args.fixture,
                        args.evidence))
    else:
        ap.error("give either --config, or --repo + --records")

    any_mismatch = False
    any_error = False
    for repo, records_path, fixture_dir, evidence_path in targets:
        try:
            result, mismatches = run_target(repo, records_path,
                                            fixture_dir, evidence_path)
        except ReconcileError as e:
            print(f"error: {e}", file=sys.stderr)
            any_error = True
            continue
        except Exception as e:
            # A target that breaks unexpectedly must not abort the
            # run: the aggregate exit code (2 if any target found
            # mismatches, 1 if any errored) spans ALL targets.
            print(f"error: {repo}: unexpected {type(e).__name__}: {e}",
                  file=sys.stderr)
            any_error = True
            continue
        print(json.dumps(result, indent=2, ensure_ascii=False))
        report(result, sys.stderr)
        if mismatches:
            any_mismatch = True
    if any_mismatch:
        return 2
    return 1 if any_error else 0


if __name__ == "__main__":
    sys.exit(main())
