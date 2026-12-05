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
# Case 3: both targets through a --config file aggregate to exit 2.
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

echo "SELFTEST PASS"
