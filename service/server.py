#!/usr/bin/env python3
"""sekisho reference approval service.

Server side of the sekisho protocol (see ../spec/PROTOCOL.md). It holds
pending approval requests, routes them to a pluggable *decision
surface*, folds decisions back, and enforces the protocol's binding
rules: a decision is bound to (request_id, action_digest), can be
recorded exactly once, can be consumed exactly once, and expires
fail-closed. Every state change is appended to an evidence JSONL.

Decision surfaces (config key "surface"):
  - "local"      — decisions are entered through this service's own
                   operator API / minimal web queue (the bundled
                   default). Operator credential required.
  - "http-queue" — requests are enqueued on an external queue API
                   (POST/GET {base_url}/approvals[/{id}]) and its
                   allow|deny vocabulary is folded back: allow -> the
                   single-use choice "once", deny -> "deny". This is
                   the generalized form of a chat/watch/phone queue
                   wiring: your queue becomes one surface behind this
                   interface.
  - "none"       — no surface: every request expires undecided.
                   Useful to demonstrate fail-closed behaviour.

Credentials are separate for asking and answering (PROTOCOL.md §6):
the agent token authorizes creating/polling/consuming requests; the
operator token authorizes decisions and the queue view. Unauthenticated
operation is possible only as an explicit opt-in
("allow_unauthenticated": true) AND only on a loopback bind — and even
then, loopback reachability is not caller authentication.

Configuration errors are fatal: a service that cannot load a valid
configuration refuses to start rather than run in a degraded mode.

Stdlib only. Run: python3 server.py --config config.json
"""

import argparse
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KNOWN_CHOICES = {"once", "session", "always", "deny"}
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_BODY = 65536


class ConfigError(Exception):
    pass


class StoreError(Exception):
    def __init__(self, status, error):
        super().__init__(error)
        self.status = status
        self.error = error


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

class Config:
    def __init__(self, raw: dict):
        if not isinstance(raw, dict):
            raise ConfigError("config must be a JSON object")
        unknown = set(raw) - {"listen", "port", "agent_token_env",
                              "operator_token_env", "allow_unauthenticated",
                              "surface", "evidence_path"}
        if unknown:
            raise ConfigError(f"unknown config keys: {sorted(unknown)}")
        self.listen = raw.get("listen", "127.0.0.1")
        self.port = raw.get("port", 8931)
        if not isinstance(self.port, int) or not (0 <= self.port <= 65535):
            raise ConfigError("port must be an integer in 0..65535 "
                              "(0 = ephemeral, for tests)")
        self.allow_unauthenticated = raw.get("allow_unauthenticated", False)
        if not isinstance(self.allow_unauthenticated, bool):
            raise ConfigError("allow_unauthenticated must be a boolean")

        def token_from(env_key, label):
            env_name = raw.get(env_key)
            if env_name is None:
                return ""
            if not isinstance(env_name, str) or not env_name:
                raise ConfigError(f"{env_key} must name an environment variable")
            return os.environ.get(env_name, "").strip()

        self.agent_token = token_from("agent_token_env", "agent")
        self.operator_token = token_from("operator_token_env", "operator")

        loopback = self.listen in ("127.0.0.1", "::1", "localhost")
        if self.allow_unauthenticated:
            if not loopback:
                raise ConfigError(
                    "allow_unauthenticated is only permitted on a loopback bind")
            if self.agent_token or self.operator_token:
                raise ConfigError(
                    "allow_unauthenticated conflicts with configured tokens")
        else:
            if not self.operator_token:
                raise ConfigError(
                    "no operator credential configured: decisions would be "
                    "unanswerable or unprotected. Set operator_token_env, or "
                    "set allow_unauthenticated=true for loopback-only use.")
            if not loopback and not self.agent_token:
                raise ConfigError(
                    "a non-loopback bind requires an agent token as well")

        surface = raw.get("surface", {"kind": "local"})
        if not isinstance(surface, dict) or "kind" not in surface:
            raise ConfigError('surface must be an object with a "kind"')
        self.surface = surface
        kind = surface["kind"]
        if kind == "http-queue":
            base = surface.get("base_url", "")
            if not isinstance(base, str) or not base.startswith(("http://", "https://")):
                raise ConfigError("surface http-queue requires an http(s) base_url")
            extra = set(surface) - {"kind", "base_url", "key_env", "tool"}
            if extra:
                raise ConfigError(f"unknown http-queue surface keys: {sorted(extra)}")
        elif kind in ("local", "none"):
            extra = set(surface) - {"kind"}
            if extra:
                raise ConfigError(f"unknown {kind} surface keys: {sorted(extra)}")
        else:
            raise ConfigError(f"unknown surface kind: {kind!r}")

        self.evidence_path = raw.get("evidence_path", "evidence.jsonl")


def load_config(path: str) -> Config:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise ConfigError(f"cannot read config {path}: {e}")
    except json.JSONDecodeError as e:
        raise ConfigError(f"config {path} is not valid JSON: {e}")
    return Config(raw)


# ---------------------------------------------------------------------------
# Pending-request store (the minimal built-in ledger)
# ---------------------------------------------------------------------------

def _clean_decided_by(value) -> str:
    s = "".join(ch for ch in str(value or "") if ch.isprintable())
    return s[:128] or "operator"


class ApprovalStore:
    """In-memory pending store + append-only evidence.

    A pending request dies with the process (PROTOCOL.md §12); the
    evidence JSONL is the durable trail. `now_fn` is injectable for
    tests. All public methods are thread-safe and raise StoreError
    with an HTTP status on protocol violations.
    """

    def __init__(self, evidence_path=None, now_fn=time.time):
        self._now = now_fn
        self._lock = threading.Lock()
        self._requests: dict[str, dict] = {}
        self._evidence_path = Path(evidence_path) if evidence_path else None

    # -- evidence ------------------------------------------------------
    def _evidence(self, event: str, rec: dict, **extra) -> None:
        if not self._evidence_path:
            return
        line = {
            "ts": datetime.fromtimestamp(self._now(), timezone.utc).isoformat(),
            "event": event,
            "request_id": rec.get("request_id"),
            "action_digest": rec.get("action_digest"),
        }
        line.update(extra)
        try:
            with open(self._evidence_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        except OSError:
            # Evidence write failure must not turn into an approval;
            # callers treat store errors as fail-closed. The decision
            # path checks durability separately in a full deployment
            # (mothership); here we surface it as an exception.
            raise StoreError(500, "evidence write failed")

    # -- helpers -------------------------------------------------------
    def _expire_if_due(self, rec: dict) -> None:
        if (not rec.get("decision") and not rec.get("expired")
                and self._now() > rec["deadline"]):
            rec["expired"] = True
            self._evidence("expired", rec)

    def status_of(self, rec: dict) -> str:
        if rec.get("decision"):
            return "decided"
        if rec.get("expired"):
            return "expired"
        return "pending"

    def get(self, request_id: str):
        with self._lock:
            rec = self._requests.get(request_id)
            if rec is not None:
                self._expire_if_due(rec)
            return rec

    def pending(self):
        with self._lock:
            out = []
            for rec in self._requests.values():
                self._expire_if_due(rec)
                if self.status_of(rec) == "pending":
                    out.append(rec)
            return out

    # -- lifecycle -----------------------------------------------------
    def create(self, fields: dict):
        """Store a new pending request. Returns (rec, created).

        Same request_id + same digest -> idempotent retry (created
        False). Same request_id + different digest -> 409 conflict.
        """
        with self._lock:
            existing = self._requests.get(fields["request_id"])
            if existing is not None:
                if existing["action_digest"] != fields["action_digest"]:
                    raise StoreError(409, "request id bound to another digest")
                return existing, False
            now = self._now()
            rec = dict(fields)
            rec.update({"created_at": now,
                        "deadline": now + fields["timeout_seconds"],
                        "decision": None, "expired": False, "consumed": False,
                        "surface_ref": None})
            self._requests[rec["request_id"]] = rec
            self._evidence("requested", rec)
            return rec, True

    def decide(self, request_id: str, digest: str, choice: str, decided_by: str):
        with self._lock:
            rec = self._requests.get(request_id)
            if rec is None:
                raise StoreError(404, "unknown request")
            if rec["action_digest"] != digest:
                raise StoreError(400, "digest mismatch")
            self._expire_if_due(rec)
            if rec.get("decision"):
                raise StoreError(409, "already decided")
            if rec.get("expired"):
                raise StoreError(409, "request expired")
            if rec.get("consumed"):
                raise StoreError(409, "already consumed")
            if choice not in rec["allowed_choices"]:
                raise StoreError(400, "choice not in allowed_choices")
            rec["decision"] = {
                "choice": choice,
                "decided_by": _clean_decided_by(decided_by),
                "decided_at": datetime.fromtimestamp(
                    self._now(), timezone.utc).isoformat(),
            }
            self._evidence("decided", rec, choice=choice,
                           decided_by=rec["decision"]["decided_by"])
            return rec

    def consume(self, request_id: str, digest: str):
        """Consume a decided approval exactly once (PROTOCOL.md §3.4)."""
        with self._lock:
            rec = self._requests.get(request_id)
            if rec is None:
                raise StoreError(404, "unknown request")
            if rec["action_digest"] != digest:
                raise StoreError(400, "digest mismatch")
            self._expire_if_due(rec)
            if rec.get("consumed"):
                raise StoreError(409, "already consumed")
            if not rec.get("decision"):
                raise StoreError(409, "no decision to consume")
            rec["consumed"] = True
            self._evidence("consumed", rec, choice=rec["decision"]["choice"])
            return rec

    def mark_expired(self, rec: dict, reason: str) -> None:
        with self._lock:
            if not rec.get("decision") and not rec.get("expired"):
                rec["expired"] = True
                self._evidence("expired", rec, reason=reason)


# ---------------------------------------------------------------------------
# Decision surfaces
# ---------------------------------------------------------------------------

class LocalSurface:
    """Decisions are entered via this service's operator API."""
    kind = "local"

    def attach(self, store: ApprovalStore, rec: dict) -> None:
        pass

    def poll(self, store: ApprovalStore, rec: dict) -> None:
        pass


class NoneSurface:
    """No surface: everything expires undecided (fail-closed demo)."""
    kind = "none"

    def attach(self, store: ApprovalStore, rec: dict) -> None:
        pass

    def poll(self, store: ApprovalStore, rec: dict) -> None:
        pass


class HttpQueueSurface:
    """Fold an external queue's allow|deny back into protocol choices.

    The queue API is the generic shape many chat/watch/phone approval
    queues already expose:
      POST {base}/approvals  {tool, summary, detail, ttl} -> {"id": ...}
      GET  {base}/approvals/{id} -> {"status": "pending"|"decided"|"expired",
                                     "decision": "allow"|"deny"}
    A queue failure degrades to expiry, never to an approval.
    """
    kind = "http-queue"

    def __init__(self, base_url: str, key: str = "", tool: str = "sekisho"):
        self.base = base_url.rstrip("/")
        self.key = key
        self.tool = tool
        self.decided_by = "http-queue"

    def _call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if self.key:
            req.add_header("X-Key", self.key)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode() or "{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode() or "{}")
            except Exception:
                return exc.code, {}
        except (urllib.error.URLError, OSError, TimeoutError):
            return 0, {}

    def attach(self, store: ApprovalStore, rec: dict) -> None:
        action = rec.get("action") or {}
        summary = f"[{action.get('method', '')}/{action.get('name', '')}] " \
                  f"digest {rec['action_digest'][:16]}…"
        detail = json.dumps(rec.get("display") or {}, ensure_ascii=False,
                            indent=2, sort_keys=True)
        ttl = int(max(30, min(rec["timeout_seconds"], 900)))
        status, payload = self._call("POST", "/approvals", {
            "tool": self.tool, "summary": summary[:300],
            "detail": detail[:2000], "ttl": ttl,
        })
        if status == 200 and payload.get("id"):
            rec["surface_ref"] = payload["id"]
            store._evidence("surface_attached", rec, surface_ref=payload["id"])
        else:
            store._evidence("surface_attach_failed", rec, http_status=status)

    def poll(self, store: ApprovalStore, rec: dict) -> None:
        ref = rec.get("surface_ref")
        if not ref or rec.get("decision"):
            return
        status, payload = self._call("GET", f"/approvals/{ref}")
        if status != 200:
            return  # transient; a later poll retries, the deadline rules
        qstatus = payload.get("status")
        if qstatus == "decided":
            qdecision = payload.get("decision")
            if qdecision == "allow":
                choice = "once" if "once" in rec["allowed_choices"] else None
            elif qdecision == "deny":
                choice = "deny" if "deny" in rec["allowed_choices"] else None
            else:
                choice = None
            if choice is None:
                store._evidence("decision_unmappable", rec,
                                queue_decision=qdecision)
                store.mark_expired(rec, "decision_unmappable")
                return
            try:
                store.decide(rec["request_id"], rec["action_digest"],
                             choice, self.decided_by)
            except StoreError:
                pass  # raced with expiry/decision; store state rules
        elif qstatus == "expired":
            store._evidence("surface_item_lost", rec, surface_ref=ref)
            store.mark_expired(rec, "surface_item_lost")


def build_surface(config: Config):
    kind = config.surface["kind"]
    if kind == "local":
        return LocalSurface()
    if kind == "none":
        return NoneSurface()
    key = ""
    key_env = config.surface.get("key_env")
    if key_env:
        key = os.environ.get(key_env, "").strip()
    return HttpQueueSurface(config.surface["base_url"], key=key,
                            tool=config.surface.get("tool", "sekisho"))


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------

UI_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>sekisho — pending approvals</title></head>
<body>
<h1>sekisho checkpoint</h1>
<p>Operator token: <input type="password" id="tok" size="40">
<button onclick="load()">Load pending</button></p>
<div id="list"></div>
<script>
async function load(){
  const tok=document.getElementById('tok').value;
  const r=await fetch('/queue',{headers:{'Authorization':'Bearer '+tok}});
  const items=await r.json();
  const el=document.getElementById('list'); el.innerHTML='';
  if(!items.length){el.textContent='No pending requests.';return;}
  for(const it of items){
    const d=document.createElement('div');
    d.style.border='1px solid #888'; d.style.margin='8px'; d.style.padding='8px';
    d.innerHTML='<pre></pre>';
    d.querySelector('pre').textContent=JSON.stringify(it,null,2);
    for(const choice of it.allowed_choices){
      const b=document.createElement('button'); b.textContent=choice;
      b.onclick=async()=>{await fetch('/v1/approval-requests/'+it.request_id+'/decision',
        {method:'POST',headers:{'Authorization':'Bearer '+tok,'Content-Type':'application/json'},
         body:JSON.stringify({action_digest:it.action_digest,choice:choice,decided_by:'web-queue'})});
        load();};
      d.appendChild(b);
    }
    el.appendChild(d);
  }
}
</script>
</body></html>
"""


def make_handler(config: Config, store: ApprovalStore, surface):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, payload, ctype="application/json"):
            raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _bearer_ok(self, token):
            if config.allow_unauthenticated:
                return True
            if not token:
                return False
            header = self.headers.get("Authorization") or ""
            return hmac.compare_digest(header, f"Bearer {token}")

        def _agent_ok(self):
            # If no agent token is configured, config validation has
            # already guaranteed a loopback bind with an operator token
            # (or the explicit unauthenticated opt-in): creating pending
            # requests is then unauthenticated, decisions never are.
            if not config.agent_token:
                return True
            return self._bearer_ok(config.agent_token)

        def _operator_ok(self):
            return self._bearer_ok(config.operator_token)

        def _read_json(self):
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > MAX_BODY:
                    raise ValueError("bad length")
                return json.loads(self.rfile.read(length).decode())
            except Exception:
                return None

        # -- agent-facing ----------------------------------------------
        def do_POST(self):
            if self.path == "/v1/approval-requests":
                if not self._agent_ok():
                    return self._send(401, {"error": "unauthorized"})
                data = self._read_json()
                if data is None:
                    return self._send(400, {"error": "bad json"})
                return self._create(data)
            prefix = "/v1/approval-requests/"
            if self.path.startswith(prefix):
                rest = self.path[len(prefix):]
                parts = rest.split("/")
                if len(parts) == 2 and parts[1] == "decision":
                    if not self._operator_ok():
                        return self._send(401, {"error": "unauthorized"})
                    data = self._read_json()
                    if data is None:
                        return self._send(400, {"error": "bad json"})
                    return self._decide(parts[0], data)
                if len(parts) == 2 and parts[1] == "consume":
                    if not self._agent_ok():
                        return self._send(401, {"error": "unauthorized"})
                    data = self._read_json()
                    if data is None:
                        return self._send(400, {"error": "bad json"})
                    return self._consume(parts[0], data)
            return self._send(404, {"error": "not found"})

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ok": True, "service": "sekisho-approval-service"})
            if self.path == "/ui":
                return self._send(200, UI_PAGE.encode(), "text/html; charset=utf-8")
            if self.path == "/queue":
                if not self._operator_ok():
                    return self._send(401, {"error": "unauthorized"})
                items = [{
                    "request_id": r["request_id"],
                    "action_digest": r["action_digest"],
                    "action": r.get("action"),
                    "display": r.get("display"),
                    "allowed_choices": r["allowed_choices"],
                    "deadline": r["deadline"],
                } for r in store.pending()]
                return self._send(200, items)
            prefix = "/v1/approval-requests/"
            if self.path.startswith(prefix):
                if not self._agent_ok():
                    return self._send(401, {"error": "unauthorized"})
                request_id = self.path[len(prefix):].strip("/")
                return self._status(request_id)
            return self._send(404, {"error": "not found"})

        # -- operations --------------------------------------------------
        def _create(self, data):
            digest = data.get("action_digest") or data.get("request_digest") or ""
            request_id = str(data.get("request_id") or "")
            choices = data.get("allowed_choices") or []
            try:
                timeout = int(data.get("timeout_seconds") or 0)
            except (TypeError, ValueError):
                timeout = 0
            if (data.get("schema_version") != 1 or not request_id
                    or not DIGEST_RE.match(str(digest))
                    or not isinstance(choices, list) or not choices
                    or any(c not in KNOWN_CHOICES for c in choices)
                    or not (5 <= timeout <= 3600)):
                return self._send(400, {"error": "invalid approval request"})
            fields = {
                "request_id": request_id,
                "action_id": str(data.get("action_id") or ""),
                "action_digest": str(digest),
                "action": data.get("action"),
                "display": data.get("display") or {},
                "allowed_choices": list(choices),
                "timeout_seconds": timeout,
                "surface": str(data.get("surface") or ""),
            }
            try:
                rec, created = store.create(fields)
            except StoreError as e:
                return self._send(e.status, {"error": e.error})
            if created:
                try:
                    surface.attach(store, rec)
                except Exception:
                    store._evidence("surface_attach_failed", rec,
                                    http_status=0)
            return self._status_response(rec, created=True)

        def _status(self, request_id):
            rec = store.get(request_id)
            if rec is None:
                return self._send(200, {"status": "expired"})
            try:
                surface.poll(store, rec)
            except Exception:
                pass  # a broken surface degrades to expiry, never approval
            rec = store.get(request_id)
            return self._status_response(rec, created=False)

        def _status_response(self, rec, created):
            base = {"request_id": rec["request_id"],
                    "request_digest": rec["action_digest"],
                    "action_digest": rec["action_digest"]}
            status = store.status_of(rec)
            if status == "decided":
                body = {**base, "status": "decided",
                        "choice": rec["decision"]["choice"],
                        "decided_by": rec["decision"]["decided_by"]}
                if rec.get("consumed"):
                    body["consumed"] = True
                return self._send(200, body)
            if status == "expired":
                return self._send(200, {**base, "status": "expired"})
            # POST create pairs 202 with a pending body (PROTOCOL.md
            # §5); GET status reads may answer 200.
            return self._send(202 if created else 200,
                              {**base, "status": "pending"})

        def _decide(self, request_id, data):
            digest = str(data.get("action_digest") or data.get("request_digest") or "")
            choice = str(data.get("choice") or "")
            if choice not in KNOWN_CHOICES:
                return self._send(400, {"error": "unknown choice"})
            try:
                rec = store.decide(request_id, digest, choice,
                                   data.get("decided_by") or "operator")
            except StoreError as e:
                return self._send(e.status, {"error": e.error})
            return self._status_response(rec, created=False)

        def _consume(self, request_id, data):
            digest = str(data.get("action_digest") or data.get("request_digest") or "")
            try:
                rec = store.consume(request_id, digest)
            except StoreError as e:
                return self._send(e.status, {"error": e.error})
            return self._send(200, {
                "request_id": rec["request_id"],
                "action_digest": rec["action_digest"],
                "status": "consumed",
                "choice": rec["decision"]["choice"],
                "decided_by": rec["decision"]["decided_by"],
            })

    return Handler


def build_server(config: Config, now_fn=time.time):
    store = ApprovalStore(evidence_path=config.evidence_path, now_fn=now_fn)
    surface = build_surface(config)
    server = ThreadingHTTPServer((config.listen, config.port),
                                 make_handler(config, store, surface))
    server.store = store  # for tests/diagnostics
    return server


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="sekisho reference approval service")
    ap.add_argument("--config", required=True, help="path to config JSON")
    args = ap.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    server = build_server(config)
    print(f"sekisho approval service on {config.listen}:{config.port} "
          f"(surface={config.surface['kind']}, "
          f"auth={'off (loopback opt-in)' if config.allow_unauthenticated else 'token'})",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
