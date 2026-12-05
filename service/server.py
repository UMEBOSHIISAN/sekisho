#!/usr/bin/env python3
"""sekisho reference approval service.

Server side of the sekisho protocol (see ../spec/PROTOCOL.md). It holds
pending approval requests, routes them to a pluggable *decision
surface*, folds decisions back, and enforces the protocol's binding
rules: a decision is bound to (request_id, action_digest), can be
recorded exactly once, can be consumed exactly once, and expires
fail-closed. Every state change is written to an evidence JSONL
before it takes effect. For requests carrying the frozen action, the
service recomputes the digest itself and refuses a mismatch.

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
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "spec"))
import jcs as _jcs  # noqa: E402  (the reference action-digest implementation)
import evidence_chain as _chain  # noqa: E402  (evidence-log hash chain)
import render as _render  # noqa: E402  (authority-side approval-material renderer)

KNOWN_CHOICES = {"once", "session", "always", "deny"}
PERSISTENT_CHOICES = {"session", "always"}
DIGEST_RE = re.compile(r"[0-9a-f]{64}")
REQUEST_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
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
                              "allow_persistent_choices",
                              "require_bound_action",
                              "surface", "evidence_path"}
        if unknown:
            raise ConfigError(f"unknown config keys: {sorted(unknown)}")
        self.listen = raw.get("listen", "127.0.0.1")
        if not isinstance(self.listen, str) or not self.listen:
            raise ConfigError("listen must be a non-empty string")
        self.port = raw.get("port", 8931)
        if (isinstance(self.port, bool) or not isinstance(self.port, int)
                or not (0 <= self.port <= 65535)):
            raise ConfigError("port must be an integer in 0..65535 "
                              "(0 = ephemeral, for tests)")
        self.allow_unauthenticated = raw.get("allow_unauthenticated", False)
        if not isinstance(self.allow_unauthenticated, bool):
            raise ConfigError("allow_unauthenticated must be a boolean")
        # Persistent grants (session/always) hand a stored decision to
        # the client, which can then re-use it without the authority
        # being asked again (PROTOCOL.md §4, THREAT-MODEL.md §9). They
        # are refused at intake unless the deployment explicitly opts
        # in here; the default is off.
        self.allow_persistent_choices = raw.get(
            "allow_persistent_choices", False)
        if not isinstance(self.allow_persistent_choices, bool):
            raise ConfigError("allow_persistent_choices must be a boolean")
        # A deployment may require the bound shape: free-form
        # (host-bound) requests, whose digest this service cannot
        # recompute, are then refused at intake (PROTOCOL.md §2/§7).
        # Default off — the free-form shape is a documented part of
        # the HTTP binding (§5), and refusing it is a deployment's
        # choice, not the protocol's default.
        self.require_bound_action = raw.get("require_bound_action", False)
        if not isinstance(self.require_bound_action, bool):
            raise ConfigError("require_bound_action must be a boolean")

        def token_from(env_key):
            # An absent key means "not configured". A key that is
            # present names a credential the deployment intends to use:
            # if that variable is unset or empty, the credential cannot
            # be obtained, which is a configuration error — never a
            # silent downgrade to unauthenticated operation
            # (PROTOCOL.md §6).
            if env_key not in raw:
                return ""
            env_name = raw.get(env_key)
            if not isinstance(env_name, str) or not env_name:
                raise ConfigError(f"{env_key} must name an environment variable")
            value = os.environ.get(env_name, "").strip()
            if not value:
                raise ConfigError(
                    f"{env_key} names environment variable {env_name}, "
                    "which is unset or empty: a configured credential "
                    "that cannot be obtained is a configuration error")
            return value

        self.agent_token = token_from("agent_token_env")
        self.operator_token = token_from("operator_token_env")
        if self.agent_token and self.agent_token == self.operator_token:
            raise ConfigError(
                "agent and operator tokens are identical: an agent that "
                "can ask must never be able to answer itself")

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
            host = (urllib.parse.urlparse(base).hostname or "").lower()
            if not base.startswith("https://") and host not in (
                    "127.0.0.1", "::1", "localhost"):
                raise ConfigError(
                    "surface http-queue base_url must be https outside "
                    "loopback (the queue key travels with the requests)")
            if "key_env" in surface and (
                    not isinstance(surface["key_env"], str)
                    or not surface["key_env"]):
                raise ConfigError(
                    "surface http-queue key_env must name an environment variable")
            extra = set(surface) - {"kind", "base_url", "key_env", "tool"}
            if extra:
                raise ConfigError(f"unknown http-queue surface keys: {sorted(extra)}")
        elif kind in ("local", "none"):
            extra = set(surface) - {"kind"}
            if extra:
                raise ConfigError(f"unknown {kind} surface keys: {sorted(extra)}")
        else:
            raise ConfigError(f"unknown surface kind: {kind!r}")

        if "evidence_path" in raw and (
                not isinstance(raw["evidence_path"], str)
                or not raw["evidence_path"]):
            raise ConfigError(
                "evidence_path must be a non-empty string: evidence "
                "cannot be silently disabled by configuration")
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
        self._seen = 0.0  # high-water mark: a backward clock step must
        # never lengthen a deadline, so all comparisons use _tick()
        self._lock = threading.Lock()
        self._requests: dict[str, dict] = {}
        self._evidence_path = Path(evidence_path) if evidence_path else None
        # Hash-chain state for the evidence log (spec/evidence_chain.py).
        # An existing log is verified in full before anything is
        # appended to it: a service that cannot trust its own trail
        # must not extend it. A broken or unchained log raises
        # ChainError here, which build_server turns into a startup
        # refusal — rotate the log instead.
        self._evidence_lock = threading.Lock()
        self._chain_seq = 0
        self._chain_head = _chain.GENESIS
        if self._evidence_path and self._evidence_path.is_file():
            entries = []
            text = self._evidence_path.read_text(encoding="utf-8")
            for lineno, raw in enumerate(text.splitlines(), 1):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    entries.append(json.loads(raw))
                except json.JSONDecodeError:
                    raise _chain.ChainError(
                        f"{self._evidence_path}:{lineno}: not valid JSON")
            self._chain_head = _chain.verify_entries(
                entries, source=str(self._evidence_path))
            self._chain_seq = len(entries)

    def _tick(self) -> float:
        t = self._now()
        if t > self._seen:
            self._seen = t
        return self._seen

    # -- evidence ------------------------------------------------------
    def _evidence(self, event: str, rec: dict, **extra) -> None:
        if not self._evidence_path:
            return
        entry = {
            "ts": datetime.fromtimestamp(self._now(), timezone.utc).isoformat(),
            "event": event,
            "request_id": rec.get("request_id"),
            "action_digest": rec.get("action_digest"),
        }
        entry.update(extra)
        # The chain link is computed and the head advanced only after
        # the line is durably written; a failed write leaves both the
        # store and the chain untouched. The dedicated lock keeps
        # seq/head consistent for callers that write evidence outside
        # the store lock (surface attach failures).
        with self._evidence_lock:
            line = _chain.chain_line(entry, self._chain_seq,
                                     self._chain_head)
            try:
                with open(self._evidence_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(line, ensure_ascii=False) + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
            except OSError:
                # Evidence write failure must not turn into an approval.
                # Callers write evidence BEFORE mutating state, so a
                # failure here leaves the store unchanged and surfaces as
                # a fail-closed StoreError (PROTOCOL.md §6: ledger write
                # failure -> no execution).
                raise StoreError(500, "evidence write failed")
            self._chain_seq += 1
            self._chain_head = line["chain"]

    # -- helpers -------------------------------------------------------
    def _expire_if_due(self, rec: dict) -> None:
        if (not rec.get("decision") and not rec.get("expired")
                and self._tick() > rec["deadline"]):
            self._evidence("expired", rec)
            rec["expired"] = True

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
                try:
                    self._expire_if_due(rec)
                except StoreError:
                    pass  # a read must not fail because the expiry
                    # evidence write did; the next decide/consume hits
                    # the same write and fails closed there
            return rec

    def pending(self):
        with self._lock:
            out = []
            for rec in self._requests.values():
                try:
                    self._expire_if_due(rec)
                except StoreError:
                    pass  # as in get(): reads degrade, writes fail closed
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
            now = self._tick()
            # Evict long-dead undecided records so the in-memory store
            # does not grow without bound. Decided records are kept:
            # their state is the audit trail for status reads.
            stale = [rid for rid, r in self._requests.items()
                     if not r.get("decision") and r.get("expired")
                     and now > r["deadline"] + 3600]
            for rid in stale:
                del self._requests[rid]
            existing = self._requests.get(fields["request_id"])
            if existing is not None:
                if existing["action_digest"] != fields["action_digest"]:
                    raise StoreError(409, "request id bound to another digest")
                if (existing["allowed_choices"] != fields["allowed_choices"]
                        or existing["timeout_seconds"]
                        != fields["timeout_seconds"]):
                    raise StoreError(
                        409, "request id reused with different parameters")
                return existing, False
            rec = dict(fields)
            rec.update({"created_at": now,
                        "deadline": now + fields["timeout_seconds"],
                        "decision": None, "expired": False, "consumed": False,
                        "surface_ref": None})
            # The frozen action rides on the `requested` evidence line
            # (action-bound requests only). The evidence trail is the
            # authority's own record of what was frozen; carrying the
            # action there is what lets the evidence bridge
            # (bridge/bridge.py) derive gate records from consumed
            # approvals without trusting any agent-side claim. The
            # bridge re-verifies the action against the recorded
            # digest before deriving anything from it.
            if isinstance(rec.get("action"), dict):
                self._evidence("requested", rec, action=rec["action"])
            else:
                self._evidence("requested", rec)
            self._requests[rec["request_id"]] = rec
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
            # The keeper can always deny. `allowed_choices` is chosen
            # by the agent; a request that omits "deny" must not be
            # able to take refusal off the table.
            if choice not in rec["allowed_choices"] and choice != "deny":
                raise StoreError(400, "choice not in allowed_choices")
            decision = {
                "choice": choice,
                "decided_by": _clean_decided_by(decided_by),
                "decided_at": datetime.fromtimestamp(
                    self._now(), timezone.utc).isoformat(),
            }
            self._evidence("decided", rec, choice=choice,
                           decided_by=decision["decided_by"])
            rec["decision"] = decision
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
            if rec["decision"]["choice"] == "deny":
                raise StoreError(
                    409, "decision is a denial; there is no approval "
                         "to consume")
            if self._tick() > rec["deadline"]:
                raise StoreError(
                    409, "approval expired before consumption "
                         "(PROTOCOL.md §3: consume requires a decided "
                         "and unexpired approval)")
            self._evidence("consumed", rec, choice=rec["decision"]["choice"])
            rec["consumed"] = True
            return rec

    def mark_expired(self, rec: dict, reason: str) -> None:
        with self._lock:
            if not rec.get("decision") and not rec.get("expired"):
                self._evidence("expired", rec, reason=reason)
                rec["expired"] = True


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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: the configured queue origin is the only
    trusted one, and the queue key must never be carried to a redirect
    target (PROTOCOL.md §5's client-hardening rules, applied to this
    client too)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# No environment proxies either: a queue call must go to the
# configured origin directly, loopback or not.
_QUEUE_OPENER = urllib.request.build_opener(
    urllib.request.ProxyHandler({}), _NoRedirect())
_MAX_QUEUE_RESPONSE = 65536
_QUEUE_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")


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

        def _parse(raw):
            if len(raw) > _MAX_QUEUE_RESPONSE:
                return {}
            try:
                parsed = json.loads(raw.decode() or "{}")
            except (ValueError, UnicodeDecodeError):
                return {}
            return parsed if isinstance(parsed, dict) else {}

        try:
            with _QUEUE_OPENER.open(req, timeout=5) as resp:
                return resp.status, _parse(resp.read(_MAX_QUEUE_RESPONSE + 1))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, _parse(exc.read(_MAX_QUEUE_RESPONSE + 1))
            except Exception:
                return exc.code, {}
        except (urllib.error.URLError, OSError, TimeoutError):
            return 0, {}

    def attach(self, store: ApprovalStore, rec: dict) -> None:
        # The approval material is rendered by the authority side
        # from the verified action (render.py), never from the
        # agent's free text as-is. For the free-form shape
        # (PROTOCOL.md §7) the full text IS the material — rendered
        # (and escaped) by the same renderer and labelled
        # agent-authored (PROTOCOL.md §8): no decision rule may
        # consume it as fact.
        rendered = _render.render_material(rec)
        summary = rendered["summary"]
        if rendered["kind"] == "free-form":
            display = rec.get("display") or {}
            headline = (display.get("description")
                        or display.get("command") or "approval request")
            summary = (f"[agent-authored] "
                       f"{_render.escape_text(str(headline))} "
                       f"digest {rec['action_digest'][:16]}…")
        detail = json.dumps(rendered, ensure_ascii=False,
                            indent=2, sort_keys=True)
        if len(detail) > 2000 or len(summary) > 300:
            # The queue's field limits are part of its API, but the
            # approval material is not negotiable: a keeper must never
            # be shown a truncated version of what they are approving
            # (PROTOCOL.md §8). Refuse to attach; the request stays
            # undecided and expires, which is fail-closed.
            store._evidence("surface_attach_failed", rec,
                            reason="approval_material_too_large")
            return
        ttl = int(max(30, min(rec["timeout_seconds"], 900)))
        status, payload = self._call("POST", "/approvals", {
            "tool": self.tool, "summary": summary,
            "detail": detail, "ttl": ttl,
        })
        qid = payload.get("id")
        if status == 200 and isinstance(qid, str) and _QUEUE_ID_RE.fullmatch(qid):
            rec["surface_ref"] = qid
            store._evidence("surface_attached", rec, surface_ref=qid)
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
                choice = "deny"  # refusal is always recordable (decide())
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
        if not key:
            raise ConfigError(
                f"surface key_env names environment variable {key_env}, "
                "which is unset or empty: a configured credential that "
                "cannot be obtained is a configuration error")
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
  if(!Array.isArray(items)){el.textContent='Could not load the queue — check the operator token.';return;}
  if(!items.length){el.textContent='No pending requests.';return;}
  for(const it of items){
    const d=document.createElement('div');
    d.style.border='1px solid #888'; d.style.margin='8px'; d.style.padding='8px';
    const h=document.createElement('p');
    if(it.action){
      h.textContent='Frozen action — the service recomputed and verified its digest.';
    } else {
      h.textContent='Free-form request — the digest is the host\\'s own and cannot be verified by this service.';
    }
    d.appendChild(h);
    d.innerHTML+='<pre></pre>';
    if(it.rendered && Array.isArray(it.rendered.fields)){
      d.querySelector('pre').textContent=it.rendered.fields.map(
        f=>f.label+': '+(typeof f.value==='string'?f.value:JSON.stringify(f.value))
      ).join('\\n');
    } else {
      d.querySelector('pre').textContent=JSON.stringify(it.action||it,null,2);
    }
    if(it.display && Object.keys(it.display).length){
      const p=document.createElement('p');
      p.textContent='Agent-authored text — evidence only, not verified, never approval input:';
      const pre=document.createElement('pre');
      pre.textContent=JSON.stringify(it.display,null,2);
      d.appendChild(p); d.appendChild(pre);
    }
    const choices=it.allowed_choices.includes('deny')
      ? it.allowed_choices : [...it.allowed_choices,'deny'];
    for(const choice of choices){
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

        def setup(self):
            super().setup()
            # A stalled body read must not pin a handler thread
            # forever; a timeout drops the connection, fail-closed.
            self.connection.settimeout(30)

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
            # Compare as bytes: a non-ASCII Authorization header must
            # be a clean mismatch (401), not a TypeError that drops
            # the connection without any response.
            return hmac.compare_digest(header.encode("utf-8", "replace"),
                                       f"Bearer {token}".encode("utf-8"))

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

        def _unauthorized(self):
            # The request body was not read; do not let a following
            # request on this keep-alive connection be parsed out of
            # its remains.
            self.close_connection = True
            return self._send(401, {"error": "unauthorized"})

        def _host_ok(self):
            # In tokenless mode the only thing standing between the
            # service and the keeper's own browser is the shape of the
            # request: require a loopback Host literal so a page the
            # keeper visits cannot address the service under a
            # rebound DNS name. (Still not authentication — see the
            # module docstring.)
            host = (self.headers.get("Host") or "").strip()
            if host.startswith("["):
                host = host[1:].split("]", 1)[0]
            else:
                host = host.split(":", 1)[0]
            return host.lower() in ("127.0.0.1", "::1", "localhost")

        def _post_guards(self):
            """Checks that run before any POST route. Returns an error
            response tuple or None."""
            if config.allow_unauthenticated and not self._host_ok():
                return 403, {"error": "tokenless mode requires a loopback Host"}
            ctype = (self.headers.get("Content-Type") or "")
            if ctype.split(";")[0].strip().lower() != "application/json":
                # Requiring the JSON content type also means a web
                # page cannot reach the service with a CORS-"simple"
                # cross-origin POST (text/plain, no preflight).
                return 400, {"error": "Content-Type must be application/json"}
            return None

        def _read_body(self):
            data = self._read_json()
            if data is None:
                return None, (400, {"error": "bad json"})
            if not isinstance(data, dict):
                return None, (400, {"error": "request body must be a JSON object"})
            return data, None

        # -- agent-facing ----------------------------------------------
        def do_POST(self):
            guard = self._post_guards()
            if guard is not None:
                return self._send(*guard)
            if self.path == "/v1/approval-requests":
                if not self._agent_ok():
                    return self._unauthorized()
                data, err = self._read_body()
                if err is not None:
                    return self._send(*err)
                return self._create(data)
            prefix = "/v1/approval-requests/"
            if self.path.startswith(prefix):
                rest = self.path[len(prefix):]
                parts = rest.split("/")
                if len(parts) == 2 and parts[1] == "decision":
                    if not self._operator_ok():
                        return self._unauthorized()
                    data, err = self._read_body()
                    if err is not None:
                        return self._send(*err)
                    return self._decide(parts[0], data)
                if len(parts) == 2 and parts[1] == "consume":
                    if not self._agent_ok():
                        return self._unauthorized()
                    data, err = self._read_body()
                    if err is not None:
                        return self._send(*err)
                    return self._consume(parts[0], data)
            return self._send(404, {"error": "not found"})

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, {"ok": True, "service": "sekisho-approval-service"})
            if config.allow_unauthenticated and not self._host_ok():
                # The tokenless Host guard covers reads too: a
                # DNS-rebinding page in the keeper's browser must not
                # be able to read the queue or a request's status.
                return self._send(
                    403, {"error": "tokenless mode requires a loopback Host"})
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
                    # The display text is written by the agent. It is
                    # labelled so no surface presents it as verified
                    # approval material (PROTOCOL.md §8).
                    "display_origin": "agent-authored"
                    if r.get("display") else None,
                    "binding": r.get("binding"),
                    # Approval material rendered by the authority
                    # side from the verified action (render.py),
                    # with the escapable character classes escaped
                    # (PROTOCOL.md §8).
                    "rendered": _render.render_material(r),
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
        # The closed request field set (PROTOCOL.md §4): the sekisho
        # fields, plus the free-form fields of the HTTP binding (§5).
        _REQUEST_FIELDS = {"schema_version", "request_id", "action_id",
                           "action_digest", "request_digest", "action",
                           "display", "allowed_choices", "timeout_seconds",
                           "surface", "command", "description",
                           "pattern_key", "pattern_keys"}

        def _create(self, data):
            unknown = set(data) - self._REQUEST_FIELDS
            if unknown:
                return self._send(
                    400, {"error": f"unknown request fields: {sorted(unknown)}"})
            digest = data.get("action_digest") or data.get("request_digest") or ""
            request_id = data.get("request_id")
            if not isinstance(request_id, str):
                request_id = ""
            choices = data.get("allowed_choices") or []
            raw_timeout = data.get("timeout_seconds")
            # Strictly an integer: "30" and 5.9 are not deadlines.
            timeout = raw_timeout if type(raw_timeout) is int else 0
            schema_version = data.get("schema_version")
            if (type(schema_version) is not int or schema_version != 1
                    or not REQUEST_ID_RE.fullmatch(request_id)
                    or not DIGEST_RE.fullmatch(str(digest))
                    or not isinstance(choices, list) or not choices
                    or any(not isinstance(c, str) or c not in KNOWN_CHOICES
                           for c in choices)
                    or not (5 <= timeout <= 3600)):
                return self._send(400, {"error": "invalid approval request"})
            if (not config.allow_persistent_choices
                    and PERSISTENT_CHOICES & set(choices)):
                # A session/always decision is a stored grant the
                # client re-uses without asking the authority again
                # (PROTOCOL.md §4). Refused unless the deployment
                # opted in via allow_persistent_choices.
                return self._send(
                    400, {"error": "persistent choices (session/always) "
                                   "require the allow_persistent_choices "
                                   "config opt-in"})

            # Two request shapes share this endpoint (PROTOCOL.md §2
            # and §7):
            #  - bindable: the request carries the frozen `action`;
            #    the digest MUST be the §2 digest of that action,
            #    recomputed here. An approval is only ever issued
            #    against a digest this service has itself verified
            #    against the action the keeper is shown.
            #  - free-form (the Hermes binding, §5): no action object;
            #    the digest is the host's own binding over its
            #    request, which this service cannot recompute. The
            #    full text is the approval material, as evidence —
            #    never presented as a digest-bound action (§7). The
            #    record is marked binding="host" so consumers can
            #    tell the two apart.
            action = data.get("action")
            display = data.get("display")
            if not isinstance(display, dict):
                display = {}
            existing = store.get(request_id)
            if action is not None or "action_digest" in data:
                binding = "action"
                if existing is None or existing["action_digest"] == str(digest):
                    if not isinstance(action, dict):
                        return self._send(
                            400, {"error": "a bindable request must carry "
                                            "the frozen action object"})
                    try:
                        computed = _jcs.action_digest(action)
                    except ValueError as e:
                        return self._send(400, {"error": f"invalid action: {e}"})
                    if computed != digest:
                        return self._send(
                            400, {"error": "action_digest does not match "
                                            "the action"})
            else:
                binding = "host"
                action = None
                for key in ("command", "description",
                            "pattern_key", "pattern_keys"):
                    if data.get(key) is not None:
                        display[key] = data[key]
            if binding == "host" and config.require_bound_action:
                # This deployment accepts only approvals it can
                # verify against the frozen action itself.
                return self._send(
                    400, {"error": "free-form requests are refused by "
                                   "this deployment "
                                   "(require_bound_action): submit the "
                                   "bound action shape"})
            fields = {
                "request_id": request_id,
                "action_id": str(data.get("action_id") or ""),
                "action_digest": str(digest),
                "action": action,
                "display": display,
                "binding": binding,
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
                # Unknown (or evicted) id: PROTOCOL.md §5's echo rule
                # is met as far as it can be — the id is echoed; the
                # digest is not known here and cannot be echoed.
                return self._send(200, {"request_id": request_id,
                                        "status": "expired"})
            try:
                surface.poll(store, rec)
            except Exception:
                pass  # a broken surface degrades to expiry, never approval
            rec = store.get(request_id)
            return self._status_response(rec, created=False)

        def _status_response(self, rec, created):
            base = {"request_id": rec["request_id"],
                    "request_digest": rec["action_digest"],
                    "action_digest": rec["action_digest"],
                    "binding": rec.get("binding")}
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
            if config.surface["kind"] != "local":
                # The configured surface is the decision source. Under
                # http-queue, decisions arrive by folding the queue's
                # answers; under none, there is no source at all and
                # every request expires undecided. The operator API
                # must not become a side door around the surface.
                return self._send(
                    409, {"error": "decisions are recorded by the "
                                   "configured decision surface, not "
                                   "the operator API"})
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
    if config.evidence_path:
        # Fail at startup, not at the first decision, if the evidence
        # log cannot be written: a gate that cannot record must not
        # run (PROTOCOL.md §6).
        try:
            with open(config.evidence_path, "a", encoding="utf-8") as fh:
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as e:
            raise ConfigError(
                f"evidence path is not writable: {config.evidence_path}: {e}")
    try:
        store = ApprovalStore(evidence_path=config.evidence_path,
                              now_fn=now_fn)
    except _chain.ChainError as e:
        # The existing evidence log does not verify (edited, broken,
        # or written before chaining existed). Refuse to start:
        # extending an untrusted trail would launder it.
        raise ConfigError(f"evidence log does not verify: {e}")
    surface = build_surface(config)
    handler = make_handler(config, store, surface)
    if ":" in config.listen:
        class _Server6(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        server = _Server6((config.listen, config.port), handler)
    else:
        server = ThreadingHTTPServer((config.listen, config.port), handler)
    server.store = store  # for tests/diagnostics
    return server


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="sekisho reference approval service")
    ap.add_argument("--config", required=True, help="path to config JSON")
    args = ap.parse_args(argv)
    try:
        config = load_config(args.config)
        server = build_server(config)
    except ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"cannot bind {config.listen}:{config.port}: {e}",
              file=sys.stderr)
        return 2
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
