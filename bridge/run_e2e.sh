#!/usr/bin/env bash
# sekisho bridge end-to-end: service evidence -> bridge -> reconciler.
#
# Runs the real approval service and the real demo agent, but the
# gate records used for reconciliation come ONLY from the bridge,
# derived from the service's own evidence log — the agent's
# self-written record file is deliberately ignored. Then:
#   1. reconcile the bridged records against the landed world (exit 0);
#   2. reconcile again with the --evidence join (exit 0);
#   3. append a forged record claiming an approval that was never
#      spent — the join must flag it (exit 2);
#   4. plant an unrecorded merge — the reconciler must flag it (exit 2).
#
# Everything happens in a temp sandbox; no network beyond loopback.
set -u
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
TMP="$(mktemp -d)"
PORT=18932
SERVER_PID=""
cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null
  rm -rf "$TMP"
}
trap cleanup EXIT

fail() { echo "BRIDGE E2E FAIL: $1"; exit 1; }

export SEKISHO_AGENT_TOKEN="demo-agent-token"
export SEKISHO_OPERATOR_TOKEN="demo-operator-token"

cat >"$TMP/config.json" <<EOF
{
  "listen": "127.0.0.1",
  "port": $PORT,
  "agent_token_env": "SEKISHO_AGENT_TOKEN",
  "operator_token_env": "SEKISHO_OPERATOR_TOKEN",
  "surface": {"kind": "local"},
  "evidence_path": "$TMP/evidence.jsonl"
}
EOF

echo "--- 1. start the approval service ---"
python3 service/server.py --config "$TMP/config.json" >"$TMP/server.log" 2>&1 &
SERVER_PID=$!
for i in $(seq 1 50); do
  curl -s "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  sleep 0.2
  [ "$i" -eq 50 ] && fail "service did not start: $(cat "$TMP/server.log")"
done
echo "service up on 127.0.0.1:$PORT"

echo "--- 2. the agent freezes a push and asks ---"
python3 examples/demo_agent.py run \
  --endpoint "http://127.0.0.1:$PORT" \
  --token "$SEKISHO_AGENT_TOKEN" \
  --sandbox "$TMP/sandbox" \
  --records "$TMP/agent-self-written.jsonl" >"$TMP/agent.log" 2>&1 &
AGENT_PID=$!

echo "--- 3. the keeper decides (operator API) ---"
REQ_JSON=""
for i in $(seq 1 50); do
  REQ_JSON="$(curl -s http://127.0.0.1:$PORT/queue \
    -H "Authorization: Bearer $SEKISHO_OPERATOR_TOKEN")"
  echo "$REQ_JSON" | grep -q '"request_id"' && break
  sleep 0.2
  [ "$i" -eq 50 ] && fail "no pending request appeared: $(cat "$TMP/agent.log")"
done
REQ_ID="$(echo "$REQ_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["request_id"])')"
DIGEST="$(echo "$REQ_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["action_digest"])')"
curl -s -X POST "http://127.0.0.1:$PORT/v1/approval-requests/$REQ_ID/decision" \
  -H "Authorization: Bearer $SEKISHO_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"action_digest\": \"$DIGEST\", \"choice\": \"once\", \"decided_by\": \"demo-keeper\"}" \
  | grep -q '"choice": "once"' || fail "decision was not recorded"
echo "keeper approved request $REQ_ID"

echo "--- 4. the agent consumes and lands the effect ---"
wait "$AGENT_PID" || fail "agent failed: $(cat "$TMP/agent.log")"
[ -f "$TMP/sandbox/pushed.txt" ] || fail "effect marker missing"
[ -f "$TMP/evidence.jsonl" ] || fail "evidence log missing"

echo "--- 5. the bridge derives gate records from the evidence only ---"
python3 bridge/bridge.py --evidence "$TMP/evidence.jsonl" \
  --out "$TMP/gate-records.jsonl" || fail "bridge refused clean evidence"
REQ_ID="$REQ_ID" DIGEST="$DIGEST" RECORDS="$TMP/gate-records.jsonl" python3 - <<'EOF'
import json, os
lines = open(os.environ["RECORDS"], encoding="utf-8").read().splitlines()
assert len(lines) == 1, lines
r = json.loads(lines[0])
assert r["operation"] == "push", r
assert r["repository"] == "example-org/example-repo", r
assert r["branch"] == "feature/demo", r
assert r["request_id"] == os.environ["REQ_ID"], r
assert r["action_digest"] == os.environ["DIGEST"], r
print("ok: one bridged record, bound to the consumed approval")
EOF
[ $? -eq 0 ] || fail "bridged record does not match the approval"

echo "--- 6. reconcile the bridged records (exit 0) ---"
HEAD_SHA="$(python3 -c 'import hashlib; print(hashlib.sha256(b"sekisho-demo-head").hexdigest()[:40])')"
mkdir -p "$TMP/fixture"
cat >"$TMP/fixture/branches.json" <<EOF
[{"name": "feature/demo", "commit": {"sha": "$HEAD_SHA"}, "protected": false}]
EOF
echo "[]" >"$TMP/fixture/pulls.json"
python3 reconciler/reconcile.py --repo example-org/example-repo \
  --records "$TMP/gate-records.jsonl" --fixture "$TMP/fixture" \
  >"$TMP/reconcile1.json" 2>"$TMP/reconcile1.log"
RC=$?
cat "$TMP/reconcile1.log"
[ "$RC" -eq 0 ] || fail "expected reconcile exit 0, got $RC"

echo "--- 7. reconcile with the --evidence join (exit 0) ---"
python3 reconciler/reconcile.py --repo example-org/example-repo \
  --records "$TMP/gate-records.jsonl" --fixture "$TMP/fixture" \
  --evidence "$TMP/evidence.jsonl" \
  >"$TMP/reconcile2.json" 2>"$TMP/reconcile2.log"
RC=$?
cat "$TMP/reconcile2.log"
[ "$RC" -eq 0 ] || fail "expected join exit 0, got $RC"

echo "--- 8. a forged record claiming an unspent approval is flagged (exit 2) ---"
cp "$TMP/gate-records.jsonl" "$TMP/forged-records.jsonl"
python3 - "$TMP/forged-records.jsonl" <<'EOF'
import json, sys
rec = json.loads(open(sys.argv[1], encoding="utf-8").read().splitlines()[0])
rec["request_id"] = "req-forged"
with open(sys.argv[1], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(rec) + "\n")
EOF
python3 reconciler/reconcile.py --repo example-org/example-repo \
  --records "$TMP/forged-records.jsonl" --fixture "$TMP/fixture" \
  --evidence "$TMP/evidence.jsonl" \
  >"$TMP/reconcile3.json" 2>"$TMP/reconcile3.log"
RC=$?
cat "$TMP/reconcile3.log"
[ "$RC" -eq 2 ] || fail "expected join exit 2 for the forged record, got $RC"
grep -q "NO APPROVAL" "$TMP/reconcile3.log" || fail "forged record not flagged"

echo "--- 9. an unrecorded merge is still detected (exit 2) ---"
cat >"$TMP/fixture/pulls.json" <<EOF
[{"number": 99, "state": "closed", "title": "sneaked in without the gate",
  "head": {"ref": "feature/sneak", "sha": "9999999999999999999999999999999999999999"},
  "base": {"ref": "main", "sha": "0000000000000000000000000000000000000000"},
  "merge_commit_sha": "8888888888888888888888888888888888888888",
  "merged_at": "2026-01-05T11:00:00Z"}]
EOF
python3 reconciler/reconcile.py --repo example-org/example-repo \
  --records "$TMP/gate-records.jsonl" --fixture "$TMP/fixture" \
  >"$TMP/reconcile4.json" 2>"$TMP/reconcile4.log"
RC=$?
cat "$TMP/reconcile4.log"
[ "$RC" -eq 2 ] || fail "expected reconcile exit 2 (bypass detected), got $RC"
grep -q "UNMATCHED merged PR #99" "$TMP/reconcile4.log" || fail "PR #99 not flagged"

echo "BRIDGE E2E PASS: evidence -> bridge -> reconcile, forged record and planted bypass both caught"
