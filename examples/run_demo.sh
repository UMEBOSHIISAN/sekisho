#!/usr/bin/env bash
# sekisho quickstart demo: freeze -> approve -> execute -> reconcile.
#
# Starts the reference approval service with the bundled local surface,
# runs the demo agent (which freezes a push and waits), decides as the
# keeper through the operator API, and then reconciles the gate record
# against the resulting "world state": first clean (exit 0), then with
# a deliberate unrecorded merge added (the bypass MUST be detected,
# exit 2).
#
# Everything happens in a temp sandbox; no network beyond loopback.
set -u
cd "$(dirname "$0")/.."
ROOT="$(pwd)"
TMP="$(mktemp -d)"
PORT=18931
SERVER_PID=""
cleanup() {
  [ -n "$SERVER_PID" ] && kill "$SERVER_PID" 2>/dev/null
  rm -rf "$TMP"
}
trap cleanup EXIT

fail() { echo "DEMO FAIL: $1"; exit 1; }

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
  --records "$TMP/gate-records.jsonl" >"$TMP/agent.log" 2>&1 &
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
echo "pending request $REQ_ID (digest ${DIGEST:0:16}…)"
curl -s -X POST "http://127.0.0.1:$PORT/v1/approval-requests/$REQ_ID/decision" \
  -H "Authorization: Bearer $SEKISHO_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"action_digest\": \"$DIGEST\", \"choice\": \"once\", \"decided_by\": \"demo-keeper\"}" \
  | grep -q '"choice": "once"' || fail "decision was not recorded"
echo "keeper approved this one execution"

echo "--- 4. the agent consumes and lands the effect ---"
wait "$AGENT_PID" || fail "agent failed: $(cat "$TMP/agent.log")"
cat "$TMP/agent.log"
[ -f "$TMP/sandbox/pushed.txt" ] || fail "effect marker missing"
grep -q '"operation": "push"' "$TMP/gate-records.jsonl" || fail "gate record missing"

echo "--- 5. reconcile: the landed push is explained (exit 0) ---"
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

echo "--- 6. reconcile: an unrecorded merge MUST be detected (exit 2) ---"
cat >"$TMP/fixture/pulls.json" <<EOF
[{"number": 99, "state": "closed", "title": "sneaked in without the gate",
  "head": {"ref": "feature/sneak", "sha": "9999999999999999999999999999999999999999"},
  "base": {"ref": "main", "sha": "0000000000000000000000000000000000000000"},
  "merge_commit_sha": "8888888888888888888888888888888888888888",
  "merged_at": "2026-01-05T11:00:00Z"}]
EOF
python3 reconciler/reconcile.py --repo example-org/example-repo \
  --records "$TMP/gate-records.jsonl" --fixture "$TMP/fixture" \
  >"$TMP/reconcile2.json" 2>"$TMP/reconcile2.log"
RC=$?
cat "$TMP/reconcile2.log"
[ "$RC" -eq 2 ] || fail "expected reconcile exit 2 (bypass detected), got $RC"
grep -q "UNMATCHED merged PR #99" "$TMP/reconcile2.log" || fail "PR #99 not flagged"

echo "DEMO PASS: freeze -> approve -> execute -> reconcile, and the planted bypass was caught"
