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

echo "SELFTEST PASS"
