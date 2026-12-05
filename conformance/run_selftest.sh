#!/usr/bin/env bash
# Self-test for the sekisho conformance kit.
#
# 1. The kit must PASS (exit 0) against this repo's reference
#    approval service.
# 2. The kit must FAIL (exit 1) against broken_service.py, the
#    deliberately non-conformant fixture (no digest binding, no
#    decision authority, repeatable consume). If the kit ever
#    passes the broken fixture, the kit is broken.
set -u
cd "$(dirname "$0")"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"; kill $SVC_PID $BRK_PID 2>/dev/null' EXIT
SVC_PID=""; BRK_PID=""

free_port() {
  python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1]); s.close()'
}

wait_health() { # wait_health <port>
  for _ in $(seq 1 50); do
    if python3 -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:$1/health', timeout=2)" 2>/dev/null; then
      return 0
    fi
    sleep 0.2
  done
  echo "SELFTEST FAIL: service on port $1 never became healthy"
  exit 1
}

export SEKISHO_CONF_AGENT="kit-agent-token"
export SEKISHO_CONF_OPERATOR="kit-operator-token"

# --- 1. reference service -------------------------------------------
SVC_PORT="$(free_port)"
cat >"$TMP/config.json" <<EOF
{"listen": "127.0.0.1", "port": $SVC_PORT,
 "agent_token_env": "SEKISHO_CONF_AGENT",
 "operator_token_env": "SEKISHO_CONF_OPERATOR",
 "surface": {"kind": "local"},
 "evidence_path": "$TMP/evidence.jsonl"}
EOF
python3 ../service/server.py --config "$TMP/config.json" &
SVC_PID=$!
wait_health "$SVC_PORT"
python3 conformance.py --base-url "http://127.0.0.1:$SVC_PORT" \
  --agent-token "$SEKISHO_CONF_AGENT" \
  --operator-token "$SEKISHO_CONF_OPERATOR"
RC=$?
[ "$RC" -eq 0 ] || { echo "SELFTEST FAIL: kit must pass the reference service (got $RC)"; exit 1; }
echo "ok: kit passes the reference service"
kill "$SVC_PID" 2>/dev/null; SVC_PID=""

# --- 2. broken fixture ------------------------------------------------
BRK_PORT="$(free_port)"
python3 broken_service.py --port "$BRK_PORT" &
BRK_PID=$!
for _ in $(seq 1 50); do
  # Any HTTP answer at all (the fixture 404s unknown ids) is readiness.
  python3 - "$BRK_PORT" <<'EOF' 2>/dev/null && break
import sys, urllib.error, urllib.request
try:
    urllib.request.urlopen(
        f"http://127.0.0.1:{sys.argv[1]}/v1/approval-requests/nope",
        timeout=2)
except urllib.error.HTTPError:
    pass  # an HTTP response: the fixture is up
except OSError:
    raise SystemExit(1)
EOF
  sleep 0.2
done
python3 conformance.py --base-url "http://127.0.0.1:$BRK_PORT" \
  --agent-token "$SEKISHO_CONF_AGENT" \
  --operator-token "$SEKISHO_CONF_OPERATOR"
RC=$?
[ "$RC" -eq 1 ] || { echo "SELFTEST FAIL: kit must fail the broken fixture (got $RC)"; exit 1; }
echo "ok: kit fails the broken fixture"

echo "SELFTEST PASS"
