#!/usr/bin/env bash
# Self-test for the sekisho reconciler.
#
# Case 1 (fixtures/): the canned GitHub state contains a merged PR with
# no gate record -- a change that bypassed the gate -- plus one gate
# record that never landed. Expected: exit 2, exactly one unmatched
# change (merged PR #2), exactly one unlanded record (feature/ghost).
# This is the negative test: a deliberate bypass MUST be detected.
#
# Case 2 (fixtures-matched/): every landed change is explained by a
# record and every record landed. Expected: exit 0.
#
# Case 3: a malformed --config target is refused (exit 1).
#
# Case 4: --config aggregation across targets: any mismatch -> exit 2;
# errors without mismatches -> exit 1; an error in one target does not
# mask a mismatch in another, and a broken target does not abort the
# run.
#
# Case 5: pagination. A stub `gh` serves 100 branches on page 1 and the
# recorded branch only on page 2; with 101 matching gate records the
# run must exit 0, which is only possible if page 2 was consumed.
#
# Case 6 (fixtures-bypass/): the branch-head bypass shapes. A direct
# push with no record at all (feature/direct), a head that moved after
# its record (feature/swapped: the branch is unmatched AND the stale
# record is unlanded), and a record carrying the right SHA on the
# wrong branch (feature/wrong-branch) must each surface as an
# unmatched branch head. The same fixture pins the known limit for
# superseded pushes: feature/two-pushes was recorded twice, the
# branch now sits at the second head, and the first record reads
# "unlanded" — expected noise, documented in the README. A recorded
# merge (PR #1) and a closed-unmerged PR (#2) must not be flagged.
#
# Case 7 (fixtures-forged/): the --evidence join. The world and the
# records are the fully-matched set of case 2, but every record now
# carries (request_id, action_digest) binding ids. The partial
# evidence log shows consumption for only three of the four
# approvals, so the merge record for PR #2 claims an approval that
# was never spent: exit 2, exactly one records_without_consumed_
# approval. With the complete evidence log the same records pass
# (exit 0).
set -u
cd "$(dirname "$0")"
REPO="example-org/example-repo"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

check() { # check <condition-already-tested:$?> <label>
  if [ "$1" -ne 0 ]; then echo "SELFTEST FAIL: $2"; exit 1; fi
  echo "ok: $2"
}

echo "--- case 1: bypass must be detected (exit 2) ---"
python3 reconcile.py --repo "$REPO" \
  --records fixtures/gate-records.jsonl \
  --fixture fixtures >"$TMP/out1.json" 2>"$TMP/err1.txt"
RC=$?
cat "$TMP/err1.txt"
[ "$RC" -eq 2 ]; check $? "exit code 2 when a bypass exists (got $RC)"
OUT="$TMP/out1.json" python3 - <<'EOF'
import json, os, sys
r = json.load(open(os.environ["OUT"]))
c = r["counts"]
assert c["gate_records"] == 4, c
assert c["branch_heads"] == 2, c
assert c["merged_prs"] == 2, c  # closed-unmerged PR #3 ignored
u = r["unmatched_github_changes"]
assert len(u) == 1 and u[0]["kind"] == "merged_pr" and u[0]["pr_number"] == 2, u
l = r["unlanded_gate_records"]
assert len(l) == 1 and l[0]["branch"] == "feature/ghost" and l[0]["head_sha"].startswith("e5e5"), l
print("ok: case 1 classification (1 unmatched merge PR #2, 1 unlanded ghost push)")
EOF
check $? "case 1 classification"

echo "--- case 2: fully explained state (exit 0) ---"
python3 reconcile.py --repo "$REPO" \
  --records fixtures-matched/gate-records.jsonl \
  --fixture fixtures-matched >"$TMP/out2.json" 2>"$TMP/err2.txt"
RC=$?
cat "$TMP/err2.txt"
[ "$RC" -eq 0 ]; check $? "exit code 0 when everything matches (got $RC)"

echo "--- case 3: --config validation is fail-closed ---"
cat >"$TMP/targets-bad.json" <<EOF
[{"repo": "$REPO"}]
EOF
python3 reconcile.py --config "$TMP/targets-bad.json" >"$TMP/out3.json" 2>"$TMP/err3.txt"
RC=$?
[ "$RC" -eq 1 ]; check $? "exit code 1 for a malformed config target (got $RC)"

echo "--- case 4: --config aggregation across targets ---"
cat >"$TMP/targets-mixed.json" <<EOF
[{"repo": "$REPO", "records": "fixtures/gate-records.jsonl", "fixture": "fixtures"},
 {"repo": "$REPO", "records": "fixtures-matched/gate-records.jsonl", "fixture": "fixtures-matched"}]
EOF
python3 reconcile.py --config "$TMP/targets-mixed.json" >"$TMP/out4.json" 2>"$TMP/err4.txt"
RC=$?
[ "$RC" -eq 2 ]; check $? "mismatch in any target aggregates to exit 2 (got $RC)"

cat >"$TMP/targets-errmatch.json" <<EOF
[{"repo": "$REPO", "records": "$TMP/no-such-records.jsonl", "fixture": "fixtures"},
 {"repo": "$REPO", "records": "fixtures-matched/gate-records.jsonl", "fixture": "fixtures-matched"}]
EOF
python3 reconcile.py --config "$TMP/targets-errmatch.json" >"$TMP/out5.json" 2>"$TMP/err5.txt"
RC=$?
[ "$RC" -eq 1 ]; check $? "error + clean target aggregates to exit 1 (got $RC)"

cat >"$TMP/targets-errmismatch.json" <<EOF
[{"repo": "$REPO", "records": "$TMP/no-such-records.jsonl", "fixture": "fixtures"},
 {"repo": "$REPO", "records": "fixtures/gate-records.jsonl", "fixture": "fixtures"}]
EOF
python3 reconcile.py --config "$TMP/targets-errmismatch.json" >"$TMP/out6.json" 2>"$TMP/err6.txt"
RC=$?
[ "$RC" -eq 2 ]; check $? "error + mismatch aggregates to exit 2 (got $RC)"

echo "--- case 5: pagination consumes page 2 (stub gh) ---"
mkdir -p "$TMP/bin"
cat >"$TMP/bin/gh" <<'EOF'
#!/usr/bin/env python3
import json, sys
endpoint = sys.argv[2] if len(sys.argv) > 2 else ""
if "branches" in endpoint:
    if "&page=2" in endpoint:
        print(json.dumps([{"name": "feature/paged",
                           "commit": {"sha": "f" * 40}}]))
    else:
        print(json.dumps([{"name": "b-%03d" % i,
                           "commit": {"sha": "%040x" % i}}
                          for i in range(100)]))
else:
    print("[]")
EOF
chmod +x "$TMP/bin/gh"
python3 - "$TMP/paged-records.jsonl" <<'EOF'
import json, sys
with open(sys.argv[1], "w") as fh:
    for i in range(100):
        fh.write(json.dumps({
            "operation": "push", "repository": "example-org/example-repo",
            "branch": "b-%03d" % i, "head_sha": "%040x" % i,
            "ts": "2026-01-05T10:00:00Z"}) + "\n")
    fh.write(json.dumps({
        "operation": "push", "repository": "example-org/example-repo",
        "branch": "feature/paged", "head_sha": "f" * 40,
        "ts": "2026-01-05T10:00:00Z"}) + "\n")
EOF
PATH="$TMP/bin:$PATH" python3 reconcile.py --repo "$REPO" \
  --records "$TMP/paged-records.jsonl" >"$TMP/out7.json" 2>"$TMP/err7.txt"
RC=$?
cat "$TMP/err7.txt"
[ "$RC" -eq 0 ]; check $? "101 branches over 2 pages all matched (got $RC)"
OUT="$TMP/out7.json" python3 - <<'EOF'
import json, os
r = json.load(open(os.environ["OUT"]))
assert r["counts"]["branch_heads"] == 101, r["counts"]
print("ok: case 5 saw all 101 branch heads (page 2 consumed)")
EOF
check $? "case 5 pagination"

echo "--- case 6: branch-head bypass shapes (exit 2) ---"
python3 reconcile.py --repo "$REPO" \
  --records fixtures-bypass/gate-records.jsonl \
  --fixture fixtures-bypass >"$TMP/out8.json" 2>"$TMP/err8.txt"
RC=$?
cat "$TMP/err8.txt"
[ "$RC" -eq 2 ]; check $? "exit code 2 for branch-head bypasses (got $RC)"
OUT="$TMP/out8.json" python3 - <<'EOF'
import json, os
r = json.load(open(os.environ["OUT"]))
c = r["counts"]
assert c["gate_records"] == 5, c
assert c["branch_heads"] == 5, c
assert c["merged_prs"] == 1, c  # closed-unmerged PR #2 ignored
u = r["unmatched_github_changes"]
branches = sorted(x["branch"] for x in u if x["kind"] == "branch_head")
assert branches == ["feature/direct", "feature/swapped",
                    "feature/wrong-branch"], u
assert all(x["kind"] == "branch_head" for x in u), u
l = r["unlanded_gate_records"]
keys = sorted((x["branch"], x["head_sha"][:4]) for x in l)
assert keys == [("feature/swapped", "4444"),
                ("feature/two-pushes", "6666")], l
print("ok: case 6 classification (3 unmatched branch heads: direct push, "
      "swapped head, wrong-branch record; 2 unlanded: stale + superseded)")
EOF
check $? "case 6 classification"

echo "--- case 7: --evidence join flags a record with no spent approval (exit 2) ---"
python3 reconcile.py --repo "$REPO" \
  --records fixtures-forged/gate-records.jsonl \
  --fixture fixtures-forged \
  --evidence fixtures-forged/evidence.jsonl >"$TMP/out9.json" 2>"$TMP/err9.txt"
RC=$?
cat "$TMP/err9.txt"
[ "$RC" -eq 2 ]; check $? "exit code 2 when a record claims an unspent approval (got $RC)"
OUT="$TMP/out9.json" python3 - <<'EOF'
import json, os
r = json.load(open(os.environ["OUT"]))
c = r["counts"]
assert c["unmatched_github_changes"] == 0, c
assert c["unlanded_gate_records"] == 0, c
assert c["records_without_consumed_approval"] == 1, c
flagged = r["records_without_consumed_approval"]
assert flagged[0]["request_id"] == "req-merge-2", flagged
assert flagged[0]["pr_number"] == 2, flagged
print("ok: case 7 classification (exactly the PR #2 merge record flagged)")
EOF
check $? "case 7 classification"

echo "--- case 7b: complete evidence passes the join (exit 0) ---"
python3 reconcile.py --repo "$REPO" \
  --records fixtures-forged/gate-records.jsonl \
  --fixture fixtures-forged \
  --evidence fixtures-forged/evidence-full.jsonl >"$TMP/out10.json" 2>"$TMP/err10.txt"
RC=$?
cat "$TMP/err10.txt"
[ "$RC" -eq 0 ]; check $? "exit code 0 when every record's approval was spent (got $RC)"

echo "SELFTEST PASS"
