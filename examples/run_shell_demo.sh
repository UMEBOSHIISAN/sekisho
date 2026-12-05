#!/usr/bin/env bash
# sekisho_run demo: an arbitrary shell command through the gate.
#
# Starts the reference approval service (local surface), then:
#   1. runs `sekisho_run.py -- touch <marker>` in the background and
#      approves it as the keeper -> the marker appears, exit 0.
#   2. runs it again for a second marker and denies -> no marker,
#      exit 3.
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
fail() { echo "SHELL DEMO FAIL: $1"; exit 1; }

export SEKISHO_AGENT_TOKEN="shell-demo-""agent-token"
export SEKISHO_OPERATOR_TOKEN="shell-demo-""operator-token"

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

python3 "$ROOT/service/server.py" --config "$TMP/config.json" &
SERVER_PID=$!
for _ in $(seq 1 50); do
  curl -sf "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
  sleep 0.2
done
curl -sf "http://127.0.0.1:$PORT/health" >/dev/null || fail "service did not start"

decide_latest() { # decide_latest <once|deny>
  python3 - "$PORT" "$1" <<'EOF'
import json, os, sys, urllib.request
port, choice = sys.argv[1], sys.argv[2]
token = os.environ["SEKISHO_OPERATOR_TOKEN"]
def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}",
                                 data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode() or "{}")
queue = call("GET", "/queue")
assert queue, "queue is empty: nothing to decide"
item = queue[0]
call("POST", f"/v1/approval-requests/{item['request_id']}/decision",
     {"action_digest": item["action_digest"], "choice": choice,
      "decided_by": "shell-demo-keeper"})
print(f"decided {choice} for {item['request_id']}")
EOF
}

echo "--- 1. approved command runs ---"
python3 "$ROOT/examples/sekisho_run.py" --endpoint "http://127.0.0.1:$PORT" \
  --wait-seconds 30 -- touch "$TMP/approved.marker" &
RUN_PID=$!
sleep 1
decide_latest once || fail "approve decision failed"
wait $RUN_PID || fail "approved run exited nonzero ($?)"
[ -f "$TMP/approved.marker" ] || fail "approved command did not run"
echo "ok: marker created after approval"

echo "--- 2. denied command does not run ---"
python3 "$ROOT/examples/sekisho_run.py" --endpoint "http://127.0.0.1:$PORT" \
  --wait-seconds 30 -- touch "$TMP/denied.marker" &
RUN_PID=$!
sleep 1
decide_latest deny || fail "deny decision failed"
wait $RUN_PID
RC=$?
[ "$RC" -eq 3 ] || fail "denied run should exit 3 (got $RC)"
[ ! -f "$TMP/denied.marker" ] || fail "denied command ran"
echo "ok: no marker, exit 3"

echo "SHELL DEMO PASS"
