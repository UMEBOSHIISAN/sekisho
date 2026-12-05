English | [日本語](README.ja.md)

# Conformance kit

A runnable, black-box kit for checking **your** approval service
against the sekisho protocol ([`../spec/PROTOCOL.md`](../spec/PROTOCOL.md)).
Point it at a base URL; it exercises the protocol-visible contract
over HTTP and reports PASS / FAIL / SKIP per case. It knows nothing
about the implementation behind the URL — that is the point.

## Run it

```bash
python3 conformance.py --base-url http://127.0.0.1:8731 \
    --agent-token "$SEKISHO_AGENT_TOKEN" \
    --operator-token "$SEKISHO_OPERATOR_TOKEN"
```

Exit codes: **0** = every case that ran passed, **1** = at least
one case failed, **2** = the service could not be reached at all.

The full case list needs both credentials: the agent credential
creates and consumes, the operator credential decides. Without
`--operator-token`, the decision-path cases are reported **SKIP**,
never PASS — a partial run does not silently become a full one.
`--skip-expiry` skips the one case that waits out a real deadline
(5 seconds).

## What it checks

- a bound create is accepted, echoes the digest, and reads pending;
- a create whose digest does not match its action is refused (400);
- a create with an unknown field is refused (400) — strict shape;
- re-sending the identical create is idempotent; re-using the id
  for a different action conflicts (409);
- a decision without the operator credential is refused (401);
- a decision naming the wrong digest is refused (400);
- consume before any decision conflicts (409);
- the operator's decision is recorded exactly once — a second
  decision conflicts (409);
- consume spends the approval exactly once — a second consume
  conflicts (409);
- a denial can never be consumed (409);
- after the deadline, no decision is accepted and the request
  reads `expired` — expiry is fail-closed.

## Prove the kit itself

```bash
bash run_selftest.sh
```

The self-test runs the kit twice: against this repo's reference
service (it must pass, exit 0) and against `broken_service.py`, a
deliberately non-conformant fixture that skips digest binding,
decision authority, and single-use consume (the kit must fail it,
exit 1 — it fails 11 cases). If the kit ever passes the broken
fixture, the kit is broken.

## What it cannot check

A black-box kit sees wire behaviour only. These protocol
properties are real but invisible from outside, and the kit does
not claim them:

- **Trust-domain placement** — whether the service actually runs
  outside the agent's reach is a deployment fact, not a response
  shape.
- **Durability** — whether evidence writes are flushed/fsynced
  before state changes take effect cannot be observed over HTTP.
- **Configuration fail-closed** — whether a bad config refuses
  startup is a property of the binary, exercised by the reference
  service's own test suite, not by this kit.
- **The evidence chain and reconciliation** — server-side
  properties; the reconciler and bridge verify them in this repo,
  against files, not over this API.

Passing this kit means the service speaks the protocol's wire
contract. It does not mean the deployment is safe; the claims
register ([`../docs/CLAIMS.md`](../docs/CLAIMS.md)) keeps those
two statements separate, and so should you.
