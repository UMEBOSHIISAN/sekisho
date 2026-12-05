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
  - superseded_gate_records: records whose head_sha is gone from the
    current state but is an *ancestor* of a current state SHA — the
    change landed and was later replaced by a descendant (typically
    the next gated push on the same branch). Informational: not a
    mismatch. Ancestry comes from the fixtures commit graph
    (commits.json) offline, or the GitHub compare API live; where
    ancestry is unknown, nothing is classified superseded.

GitHub access is read-only, via the `gh` CLI (GET endpoints only),
with pagination. With --fixture <dir>, canned gh responses are read
from files in <dir> (branches.json / pulls.json, the same JSON shapes
`gh api` returns) and no network or gh call happens.

With --provider ls-remote, ground truth comes from
`git ls-remote` instead: branch heads from refs/heads/*, and every
other ref's SHA (refs/pull/N/head, tags, ...) counts as visible
state. ls-remote cannot enumerate merges, so merged-PR detection is
unavailable in that mode — merged_prs is reported as empty and no
unmatched-merge findings are produced. The same gap cuts the other
way: a merge landing moves the target branch's head to a merge
commit that no gate record carries (records name the PR head), and
ls-remote cannot link the two, so that head reads as an unmatched
branch head. Deployments that gate merges should use the gh
provider; ls-remote fits push-gated workflows. The report format
is the same.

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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))
import evidence_chain  # noqa: E402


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
    """Return (branch_heads, merged_prs, commits).

    branch_heads: list of {"branch": name, "head_sha": sha}
    merged_prs:   list of {"pr_number": n, "head_sha": sha,
                           "merge_commit_sha": sha, "merged_at": ts}
    commits:      the fixtures commit graph (commits.json), or None
                  when the fixture dir does not carry one / live mode.
    """
    commits = None
    if fixture_dir:
        branches_raw = load_fixture(fixture_dir, "branches.json")
        pulls_raw = load_fixture(fixture_dir, "pulls.json")
        commits_path = Path(fixture_dir) / "commits.json"
        if commits_path.is_file():
            commits = load_fixture(fixture_dir, "commits.json")
            if not isinstance(commits, dict):
                raise ReconcileError(
                    f"commits.json must be a JSON object: {commits_path}")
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

    return branch_heads, merged_prs, commits


def fetch_lsremote_state(repo, remote):
    """Ground truth via `git ls-remote`: (branch_heads, [], extra_shas).

    Every ref that is not a branch head (refs/pull/N/head, tags, ...)
    contributes its SHA to extra_shas — visible state a gate record
    may legitimately point at. The bare HEAD ref duplicates the
    default branch and is skipped. Merged PRs cannot be enumerated
    this way, so the merged list is empty (see the module docstring).
    """
    url = remote or f"https://github.com/{repo}.git"
    try:
        proc = subprocess.run(
            ["git", "ls-remote", url],
            capture_output=True, text=True, timeout=120,
        )
    except FileNotFoundError:
        raise ReconcileError("git CLI not found on PATH")
    except subprocess.TimeoutExpired:
        raise ReconcileError(f"git ls-remote timed out: {url}")
    if proc.returncode != 0:
        raise ReconcileError(
            f"git ls-remote failed ({url}): {proc.stderr.strip()[:400]}")
    branch_heads, extra_shas = [], []
    for line in proc.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ReconcileError(f"malformed ls-remote line: {line!r}")
        sha, ref = parts
        if ref == "HEAD":
            continue
        if ref.startswith("refs/heads/"):
            branch_heads.append({"branch": ref[len("refs/heads/"):],
                                 "head_sha": sha})
        else:
            extra_shas.append(sha)
    return branch_heads, [], extra_shas


# --------------------------------------------------------------------------
# Ancestry (for the superseded classification)
# --------------------------------------------------------------------------

def fixtures_ancestry(commits):
    """is_ancestor(ancestor, descendant) over a fixtures commit graph
    ({"<sha>": {"parents": [...]}}). True/False when both commits are
    in the graph; None when either is unknown — unknown ancestry is
    never read as superseded."""
    def resolve(ancestor, descendant):
        if ancestor not in commits or descendant not in commits:
            return None
        seen, stack = set(), [descendant]
        while stack:
            cur = stack.pop()
            if cur == ancestor:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            node = commits.get(cur)
            if isinstance(node, dict):
                stack.extend(node.get("parents") or [])
        return False
    return resolve


def gh_compare_status(repo, ancestor, descendant):
    """The GitHub compare status for ancestor...descendant, or None
    when the API answers 404 (a commit not reachable in the repo —
    e.g. force-pushed away). Other failures raise: unknown ancestry
    must not be silently read as either answer."""
    endpoint = f"repos/{repo}/compare/{ancestor}...{descendant}"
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
        if "404" in proc.stderr or "Not Found" in proc.stderr:
            return None
        raise ReconcileError(
            f"gh api failed ({endpoint}): {proc.stderr.strip()[:400]}")
    try:
        return json.loads(proc.stdout).get("status")
    except json.JSONDecodeError:
        raise ReconcileError(f"gh api returned non-JSON for {endpoint}")


class GhAncestry:
    """is_ancestor via the compare API, lazily and cached. "ahead"
    (descendant is ahead of ancestor) and "identical" mean the
    descendant descends from the ancestor."""

    def __init__(self, repo):
        self.repo = repo
        self.cache = {}

    def __call__(self, ancestor, descendant):
        key = (ancestor, descendant)
        if key not in self.cache:
            status = gh_compare_status(self.repo, ancestor, descendant)
            if status is None:
                self.cache[key] = False
            elif status in ("ahead", "identical"):
                self.cache[key] = True
            elif status in ("behind", "diverged"):
                self.cache[key] = False
            else:
                raise ReconcileError(
                    f"unexpected compare status {status!r} for "
                    f"{ancestor[:12]}...{descendant[:12]}")
        return self.cache[key]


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
    entries = []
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
        entries.append((lineno, obj))
    # The join is only as good as the log it reads: verify the hash
    # chain before trusting any consumption in it.
    try:
        evidence_chain.verify_entries([o for _, o in entries],
                                      source=str(path))
    except evidence_chain.ChainError as e:
        raise ReconcileError(f"evidence chain does not verify: {e}")
    consumed = set()
    for lineno, obj in entries:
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

def reconcile(repo, branch_heads, merged_prs, records,
              consumed_pairs=None, is_ancestor=None, extra_state_shas=()):
    # Every SHA visible anywhere in the current GitHub state.
    state_shas = set()
    for b in branch_heads:
        state_shas.add(b["head_sha"])
    for pr in merged_prs:
        state_shas.add(pr["head_sha"])
        state_shas.add(pr["merge_commit_sha"])
    state_shas.update(s for s in extra_state_shas if isinstance(s, str))
    state_shas.discard(None)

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

    # A record whose head is gone from the current state is either
    # unlanded (never landed, or its landing was overwritten by
    # something the gate never saw) or superseded: a current state
    # SHA descends from it, so the change landed and a later gated
    # head replaced it. Superseded is informational only — it never
    # reduces the mismatch count, and it is claimed only on a
    # definite ancestry answer.
    unlanded, superseded = [], []
    for r in records:
        sha = r["head_sha"]
        if sha in state_shas:
            continue
        if is_ancestor is not None and any(
                other != sha and is_ancestor(sha, other) is True
                for other in state_shas):
            superseded.append(r)
        else:
            unlanded.append(r)

    result = {
        "repository": repo,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "counts": {
            "gate_records": len(records),
            "branch_heads": len(branch_heads),
            "merged_prs": len(merged_prs),
            "unmatched_github_changes": len(unmatched),
            "unlanded_gate_records": len(unlanded),
            "superseded_gate_records": len(superseded),
        },
        "unmatched_github_changes": unmatched,
        "unlanded_gate_records": unlanded,
        "superseded_gate_records": superseded,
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

def run_target(repo, records_path, fixture_dir, evidence_path=None,
               provider="gh", remote=None):
    """Reconcile one target; returns (result_dict, mismatch_count)."""
    if not isinstance(repo, str) or repo.count("/") != 1 \
            or not all(repo.split("/")):
        raise ReconcileError(f"repo must be an owner/name slug, got: {repo!r}")
    if provider not in ("gh", "ls-remote"):
        raise ReconcileError(f"unknown provider: {provider!r} "
                             "(expected 'gh' or 'ls-remote')")
    extra_state_shas = []
    if provider == "ls-remote":
        if fixture_dir:
            raise ReconcileError(
                "--fixture is only supported with --provider gh "
                "(fixtures are canned gh responses)")
        branch_heads, merged_prs, extra_state_shas = \
            fetch_lsremote_state(repo, remote)
        is_ancestor = None  # ls-remote carries no commit graph
    else:
        branch_heads, merged_prs, commits = \
            fetch_github_state(repo, fixture_dir)
        if fixture_dir:
            is_ancestor = (fixtures_ancestry(commits)
                           if commits is not None else None)
        else:
            is_ancestor = GhAncestry(repo)
    records, ignored = load_gate_records(records_path, repo)
    consumed_pairs = None
    if evidence_path:
        consumed_pairs = load_evidence_consumed(evidence_path)
    result = reconcile(repo, branch_heads, merged_prs, records,
                       consumed_pairs=consumed_pairs,
                       is_ancestor=is_ancestor,
                       extra_state_shas=extra_state_shas)
    if provider == "ls-remote":
        result["provider"] = "ls-remote"
        result["merge_detection"] = "unavailable (ls-remote)"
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
        f"{c['unlanded_gate_records']} unlanded gate record(s), "
        f"{c.get('superseded_gate_records', 0)} superseded gate record(s)",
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
    for r in result.get("superseded_gate_records", []):
        print(f"  SUPERSEDED {r['operation']} {r['branch']} "
              f"head {r['head_sha'][:12]}… recorded {r['ts']} "
              "(landed; a descendant is current)", file=stream)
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
                         '"fixture": optional offline dir, '
                         '"provider": optional "gh"|"ls-remote", '
                         '"remote": optional ls-remote URL} objects')
    ap.add_argument("--fixture", metavar="DIR",
                    help="offline mode (single-target): read canned gh "
                         "responses from DIR instead of calling gh")
    ap.add_argument("--evidence", metavar="JSONL",
                    help="optional join: the approval service's "
                         "evidence log; records naming an approval "
                         "the evidence never shows as consumed are "
                         "reported as mismatches")
    ap.add_argument("--provider", choices=("gh", "ls-remote"),
                    default="gh",
                    help="ground-truth provider (default: gh). "
                         "ls-remote uses `git ls-remote` and cannot "
                         "detect unmatched merges")
    ap.add_argument("--remote", metavar="URL",
                    help="git remote URL for --provider ls-remote "
                         "(default: https://github.com/<repo>.git)")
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
                            t.get("evidence"),
                            t.get("provider", "gh"), t.get("remote")))
    elif args.repo and args.records:
        targets.append((args.repo, args.records, args.fixture,
                        args.evidence, args.provider, args.remote))
    else:
        ap.error("give either --config, or --repo + --records")

    any_mismatch = False
    any_error = False
    for repo, records_path, fixture_dir, evidence_path, provider, remote \
            in targets:
        try:
            result, mismatches = run_target(repo, records_path,
                                            fixture_dir, evidence_path,
                                            provider=provider,
                                            remote=remote)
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
