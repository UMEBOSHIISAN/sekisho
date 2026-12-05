# Reference approval service

The server side of the [sekisho protocol](../spec/PROTOCOL.md),
generalized from a production deployment. Python stdlib only; no
dependencies.

It holds pending approval requests, routes them to a pluggable
decision surface, and enforces the protocol's binding rules:

- for a request that carries the frozen action, the service
  **recomputes the digest itself** (spec/jcs.py) and refuses a
  mismatch — an approval is only ever issued against a digest this
  service verified against the action the keeper is shown. A
  free-form request (no action object; the Hermes binding shape) is
  accepted as *evidence-grade* instead: its digest is the host's own
  and cannot be recomputed here, so the record is marked
  `binding: "host"` and the full text is the approval material
  (PROTOCOL.md §7);
- a decision is bound to `(request_id, action_digest)` and can be
  recorded **exactly once**;
- the keeper can always record `deny` — `allowed_choices` is chosen
  by the agent and must not be able to take refusal off the table —
  while the persistent choices `session`/`always` are refused at
  intake unless the deployment opts in
  (`"allow_persistent_choices": true`): a stored grant re-used
  later bypasses the authority (PROTOCOL.md §4);
- a deployment may refuse the free-form shape entirely
  (`"require_bound_action": true`): only approvals the service can
  verify against the frozen action itself are then issued;
- an approval can be **consumed exactly once**, before the effect
  and before the deadline; a denial cannot be consumed at all;
- no decision by the deadline → **expired** → the gate withholds
  approval (a cooperating client does not run the effect);
- every state change is written to the evidence JSONL *before* the
  state change takes effect, flushed and fsynced — if the write
  fails, the change does not happen;
- configuration errors are fatal — the service refuses to start
  rather than run degraded. That includes a credential the config
  names but the environment cannot supply (unset or empty): a named
  credential is never a silent downgrade to unauthenticated.

## Run

```bash
export SEKISHO_AGENT_TOKEN="$(openssl rand -hex 32)"
export SEKISHO_OPERATOR_TOKEN="$(openssl rand -hex 32)"
cp config.example.json config.json
python3 server.py --config config.json
```

Open `http://127.0.0.1:8931/ui` for the bundled local decision queue,
or decide from the shell:

```bash
curl -s -X POST http://127.0.0.1:8931/v1/approval-requests/<id>/decision \
  -H "Authorization: Bearer $SEKISHO_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"action_digest": "<digest>", "choice": "once", "decided_by": "keeper"}'
```

## Credentials: asking ≠ answering

Two separate credentials (PROTOCOL.md §6): the **agent token** may
create, poll, and consume requests; the **operator token** may view
the queue and record decisions. An agent that can ask must never be
able to answer itself.

Tokenless operation is an explicit opt-in (`"allow_unauthenticated":
true`) and is accepted only on a loopback bind. Loopback reachability
is not caller authentication: in that mode anyone on the host can ask
*and* answer, so it is for local evaluation only. Two guards reduce
the browser exposure in this mode — POSTs must carry the JSON
content type (a web page's cross-origin "simple" request cannot),
and the `Host` header must be a loopback literal (a DNS-rebinding
name cannot) — but they are exposure reduction, not authentication.

## Decision surfaces

| `surface.kind` | Behaviour |
| --- | --- |
| `local` | Decisions via this service's operator API / web queue (bundled default). |
| `http-queue` | Requests are enqueued on an external queue API (`POST/GET {base_url}/approvals[/{id}]`, optional key from `key_env`); its `allow` folds to the single-use choice `once`, `deny` to `deny`. A queue failure degrades to expiry, never to an approval. Approval material that does not fit the queue's fields (summary 300 / detail 2000 characters) is never truncated to fit: the surface refuses to attach and the request expires undecided. Point this at a chat, watch, or phone approval queue you already run. The client is hardened like the protocol asks of any client: `https` is required outside loopback, redirects and environment proxies are refused (the key never travels to a redirect target), responses are size-capped, and a `key_env` that cannot be resolved is a startup error. Decisions arrive only by folding the queue's answers — the operator API refuses decisions in this mode. |
| `none` | No surface: every request expires undecided, and the operator API refuses decisions. Demonstrates fail-closed. |

To plug in another surface, implement the two-method interface
(`attach` / `poll`) in `server.py` — see `HttpQueueSurface` for the
folding pattern, including the unmappable-decision → expired rule.

## Scope and limits (honest list)

- Pending state is in memory: a restart drops pending requests and
  the gated actions are denied (PROTOCOL.md §12). The evidence JSONL
  survives.
- The built-in store is a *minimal* ledger. The canonical authority
  ledger — with the full freeze → decision → consume → receipt →
  verification lifecycle and the restore rule of PROTOCOL.md §11 — is
  [mothership](https://github.com/UMEBOSHIISAN/mothership); this
  service's store is replaceable behind the same protocol.
- The service does not authenticate *who* the operator is beyond
  possession of the operator token; `decided_by` is a self-declared
  string, logged with control characters stripped and length capped.
- The evidence log is append-mode and **hash-chained**: every line
  carries the previous line's chain hash, the service verifies the
  whole log at startup and refuses to start over a broken or
  unchained one, and the bridge and reconciler verify the chain
  before trusting the log. The chain detects edits, deletions,
  insertions, and reordering; it does not detect tail truncation
  or a wholesale re-chaining rewrite — deployment-grade tamper
  evidence (an external anchor for the chain head) is the
  canonical ledger's job (mothership). For action-bound requests
  the `requested` line also carries the frozen action — that is
  what the [evidence bridge](../bridge/README.md) re-verifies
  against the recorded digest and turns into gate records for the
  reconciler.
- Approval material is rendered on the authority side
  (`render.py`) from the verified action: C0/C1 control
  characters, bidirectional controls, and zero-width characters
  are escaped to their literal `\uXXXX` spellings, and the
  renderer never truncates. Confusable *letters* (homoglyphs) are
  not detected and not claimed (PROTOCOL.md §8). `/queue` carries
  the rendered material; the bundled UI and the http-queue surface
  consume it.

## Tests

```bash
python3 -m unittest discover -s service/tests -v
```

79 tests: happy paths (approve/deny/idempotent retry), the
fail-closed set (expiry, digest mismatch — including a submitted
digest that does not match the submitted action — double decision,
double consume, consume-before-decision, consume-after-deadline,
consume of a denial, decision without the operator credential,
choice outside the allowed set, idempotent retry with different
parameters), the choice rules (persistent choices refused without
the opt-in, `deny` recordable even when not offered, the queue item
labelling agent-authored display text), strict request fields
(a digest with a trailing newline, a request ID with a slash, a
string or float `timeout_seconds` are all refused), malformed
requests answered with 400/401 rather than a dropped connection,
the `none` surface refusing operator decisions, tokenless mode and
its browser guards (POST and GET), configuration errors refusing
to start (including named-but-unresolvable credentials, identical
agent/operator tokens, and an unwritable evidence path), the
free-form (host-bound) request shape, and the http-queue surface
folding an external `allow` to `once` and a `deny` to `deny`,
degrading to expiry when the queue is unreachable, and refusing to
attach approval material too large for the queue's fields rather
than truncating it. The evidence-trail tests pin what each evidence
line carries — in particular that the `requested` line of an
action-bound request carries the frozen action verbatim, and a
host-bound request's line carries none. The chain tests pin the
hash chain itself: written lines verify, a restart continues the
chain, and an edited or unchained legacy log refuses to start. The
renderer tests pin the escaping scope (control classes escaped,
confusable letters explicitly not), and the `require_bound_action`
tests pin the free-form refusal at intake when a deployment
requires the bound shape.
