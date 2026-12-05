# Reference approval service

The server side of the [sekisho protocol](../spec/PROTOCOL.md),
generalized from a production deployment. Python stdlib only; no
dependencies.

It holds pending approval requests, routes them to a pluggable
decision surface, and enforces the protocol's binding rules:

- a decision is bound to `(request_id, action_digest)` and can be
  recorded **exactly once**;
- an approval can be **consumed exactly once**, before the effect;
- no decision by the deadline → **expired** → the effect does not run;
- every state change is appended to an evidence JSONL;
- configuration errors are fatal — the service refuses to start
  rather than run degraded.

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
*and* answer, so it is for local evaluation only.

## Decision surfaces

| `surface.kind` | Behaviour |
| --- | --- |
| `local` | Decisions via this service's operator API / web queue (bundled default). |
| `http-queue` | Requests are enqueued on an external queue API (`POST/GET {base_url}/approvals[/{id}]`, optional key from `key_env`); its `allow` folds to the single-use choice `once`, `deny` to `deny`. A queue failure degrades to expiry, never to an approval. Point this at a chat, watch, or phone approval queue you already run. |
| `none` | No surface: every request expires undecided. Demonstrates fail-closed. |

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

## Tests

```bash
python3 -m unittest discover -s service/tests -v
```

19 tests: happy paths (approve/deny/idempotent retry), the fail-closed
set (expiry, digest mismatch, double decision, double consume,
consume-before-decision, decision without the operator credential,
choice outside the allowed set), configuration errors refusing to
start, and the http-queue surface folding an external `allow` to
`once` (and degrading to expiry when the queue is unreachable).
