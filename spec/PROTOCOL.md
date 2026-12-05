English | [日本語](PROTOCOL.ja.md)

# sekisho protocol — specification v1 (frozen 2026-12-05)

sekisho is a checkpoint for AI agents: an agent's *exits* — the tool
calls that change the outside world (pushes, merges, deletions, sends)
— stop at a gate, present a frozen description of exactly what they
are about to do, and wait for a decision from an approval authority
that lives **outside the agent's trust domain**. This document is the
protocol. It is written so that an independent implementation can be
built from this document alone.

Normative language: MUST / MUST NOT / SHOULD are used as in RFC 2119.

---

## 1. Roles

| Role | What it is | Trust position |
| --- | --- | --- |
| **Agent** | The bot whose exits are gated. Runs adapters that freeze actions and ask for approval. | Untrusted. Holds no approval authority and no decision credentials. |
| **Adapter** | Thin shim inside the agent's environment: protocol conversion, privilege narrowing, output normalization. | Inside the agent's trust domain. Holds **no policy and no state** of its own (see `../adapters/ADAPTER-GUIDE.md`). |
| **Approval service** | Holds pending requests, routes them to a decision surface, folds decisions back, enforces binding, single use, and expiry. | Outside the agent's trust domain (different host, OS identity, or credentials — see `../docs/HARDNESS.md` for what each placement can claim). |
| **Decision surface** | Where the keeper (a human, or an authority the keeper configured) sees approval material and decides. | Authority side. The agent MUST NOT be able to write decisions. |
| **Authority ledger** | The canonical record of freezes, decisions, consumptions, and receipts. In a full deployment this is [mothership](https://github.com/UMEBOSHIISAN/mothership); the reference service in this repo carries a minimal built-in ledger and treats the ledger implementation as replaceable. | Authority side, append-only. |
| **Reconciler** | Independently compares the ledger against the outside world's actual state and reports changes no record explains. | Read-only, separate credentials from both the agent and the gate. |

## 2. The frozen action and its digest

An **action** is a JSON object with exactly three keys:

```json
{"method": "git", "name": "push", "arguments": { "...": "..." }}
```

- `method` — the exit family (`git`, `shell`, `message`, `fs`, …).
- `name` — the operation within the family (`push`, `merge_pr`, `execute`, `send`, …).
- `arguments` — every parameter that determines the effect: repository,
  branch, head SHA, base SHA, recipient, body hash, target paths, force
  flags. If a parameter can change what happens in the world, it MUST
  be inside `arguments`. A command string carried inside `arguments`
  (digest vector 2) is bound **as text**: the digest proves exactly
  which text was approved. It does not freeze the command's *effect*,
  which depends on state the digest does not capture — so for the
  claim that follows from an approval, a free-form command remains
  **evidence, not a binding** (see §7).

The **action digest** is:

```
action_digest = SHA-256( JCS( {"method": ..., "name": ..., "arguments": ...} ) )
```

where JCS is the JSON Canonicalization Scheme, RFC 8785. This is the
*Action Digest* construction of the IETF WIMSE tool-call proof draft
(`draft-lee-wimse-local-tool-call-proof-01`), restricted to a profile:
the fixed three-key action object and the number rules below. §9
gives the field correspondence.

Rules that exist because **a normalization bug is an approval bug**:

- `method` and `name` MUST be strings and `arguments` MUST be an
  object; anything else is not an action and has no digest.
- Numbers inside actions MUST be integers within ±(2^53−1).
  Non-integer quantities, and integers outside that range, MUST be
  encoded as strings. (RFC 8785 number serialization follows
  ECMAScript rules that implementations get subtly wrong; integers
  within ±(2^53−1) are exactly the range every implementation
  serializes identically, so the profile removes the divergence
  surface instead of trusting each serializer.)
- Implementations MUST pass the conformance vectors in
  `digest-vectors.json` (same action → same digest; different action →
  different digest). `jcs.py` beside this document is the reference
  implementation; `check_vectors.py` verifies it.
- An approval is valid only for the exact digest it was issued
  against. Recomputing a digest over a changed action produces a
  *different* action, never a re-validated approval.

## 3. Lifecycle

```
freeze → request → pending → decision → consume → effect → receipt → verification
```

1. **Freeze.** The adapter constructs the action object from the
   operation the agent is about to perform, computes `action_digest`,
   and assigns a fresh `action_id` and a fresh `request_id`. A freeze
   also fixes `expires_at`: approvals have a TTL, carried by the
   request's `timeout_seconds` (§4) and fixed at freeze, that a
   review step MUST NOT extend. (10 minutes is a common choice; the
   reference service imposes no default of its own.)
2. **Request.** The adapter submits the request (§4) to the approval
   service. The service stores it as **pending** and appends a
   `requested` event to the ledger.
3. **Decision.** The keeper decides on a decision surface, from
   approval material rendered by the authority side from the frozen
   action (§8). The decision is one of the request's `allowed_choices`
   and is bound to `(request_id, action_digest)`. A decision can be
   recorded **exactly once**; a second decision attempt MUST be
   rejected.
4. **Consume.** Before the effect, the executor presents
   `(request_id, action_digest)` and consumes the approval. Consume is
   a compare-and-swap against the append-only ledger: it succeeds at
   most once, only for a decided-and-unexpired approval, and the
   consumption MUST be durable (written and flushed) **before** the
   effect runs — intent before effect.
5. **Effect.** The gated operation executes, exactly as frozen. If the
   world has moved (e.g. a branch base no longer matches the frozen
   base SHA), the executor MUST refuse before consuming where it can
   detect the move; where it cannot, step 7 is the backstop.
6. **Receipt.** The executor records the outcome (success / failure /
   unknown) bound to the same `action_id` and digest.
7. **Verification.** An independent read-back compares the receipt
   against the world's actual state (e.g. for a merge: the merge
   commit's first parent equals the frozen `expected_base_sha`).
   Outcomes are `CONFIRMED`, `MISMATCH`, or `UNKNOWN`. Only an
   independent `CONFIRMED` completes the lifecycle; a receipt alone
   never does.

### Result vocabulary

- **UNKNOWN** is a first-class terminal state, not an error to retry
  away: if an effect's outcome cannot be determined (timeout after
  send, receipt write failure, ambiguous read-back), the action is
  UNKNOWN and MUST NOT be re-executed — not even under a fresh
  approval — until an independent read-back confirms the effect did
  not happen.
- Changes made by other actors, or other operations, never count as
  this action's success.

## 4. The approval request

Fields (closed set; unknown fields MUST be rejected):

| Field | Meaning |
| --- | --- |
| `schema_version` | `1` for this version of the protocol. |
| `request_id` | Fresh correlation ID chosen by the requester. |
| `action_id` | Fresh ID of the frozen action. |
| `action_digest` | §2 digest of the frozen action. |
| `action` | The frozen action object itself (display and audit; the digest is what binds). |
| `display` | Authority-renderable summary material (e.g. redacted command text, detector pattern keys). Display text is **not** approval input beyond what the authority re-derives from `action` (§8). |
| `allowed_choices` | Non-empty subset of `{"once", "session", "always", "deny"}` offered for this request. Under an external authority's jurisdiction, `session`/`always` SHOULD NOT be offered: a stored grant re-used later bypasses the authority (see `../docs/THREAT-MODEL.md`). |
| `timeout_seconds` | Decision deadline, 5–3600. Expiry is fail-closed (§6). |
| `surface` | Where the request originated (e.g. `cli`, `gateway`). Informational. |

A second submission with the same `request_id` and the same digest is
an idempotent retry and returns the existing state. The same
`request_id` with a **different** digest is a conflict and MUST be
rejected: a request ID is bound to exactly one digest for its life.
A retry that changes the request's parameters (choices, deadline)
under the same ID and digest is likewise a conflict.

The HTTP binding (§5) additionally carries the free-form fields of
§7 hosts — `request_digest` (the binding's name for the digest),
`command`, `description`, `pattern_key`, `pattern_keys`. Those belong
to the binding's closed set; they are not extensions of the action,
and a request carrying them carries no `action` and is marked
`binding: "host"` by the service (its digest is the host's own and
cannot be recomputed service-side).

A decision response carries: `request_id`, `action_digest`, `status`
(`pending` / `decided` / `expired`), and when decided, `choice` and
`decided_by` (the authority-side identity string; self-declared, not
an authenticated identity — services MUST log it with control
characters stripped and length capped).

## 5. HTTP binding v1

The reference binding is the one the Hermes adapter speaks (it is the
protocol of the `external-http` approval transport in
NousResearch/hermes-agent PRs #164488 / #164489):

```
POST {endpoint}/v1/approval-requests
Authorization: Bearer <agent token>
{ ...request fields as in §4 (the Hermes binding names the binding
  digest field `request_digest`)... }
→ 202 Accepted with a bound pending body
  ({"request_id": ..., "request_digest": ..., "status": "pending"}),
  or 200 with an immediate decision body. The pairing is contractual:
  a 202 carrying a decided body, or a 200 carrying a pending or empty
  body, is a protocol violation and the client MUST fail the transport.

GET {endpoint}/v1/approval-requests/{request_id}
→ {"request_id": ..., "request_digest": ...,
   "status": "pending" | "decided" | "expired",
   "choice": ..., "decided_by": ...}        // choice/decided_by when decided
```

Binding rules the client enforces before answering its host: every
response body — including a `pending` one — MUST echo the request's
`request_id` and digest exactly; a decision is accepted only when
`choice` ∈ the request's `allowed_choices`. Any mismatch, malformed
body, unexpected status, expiry, or deadline overrun is a transport
failure, and the host denies. A transport failure is never rewritten
into a fabricated human "deny": the audit trail keeps service failure
and human refusal distinct.

Client hardening: the configured origin is the only trusted one —
redirects are refused, a loopback endpoint is never routed through an
environment proxy, response bodies are capped (64 KiB in the reference
client), and the endpoint MUST be https except http on loopback.

Two sekisho lifecycle steps extend the Hermes binding in the reference
service (same base path, authority-side credentials for decisions):

```
POST {endpoint}/v1/approval-requests/{request_id}/decision   (operator credential)
{"action_digest": ..., "choice": ..., "decided_by": ...}
POST {endpoint}/v1/approval-requests/{request_id}/consume    (agent credential)
{"action_digest": ...}
```

Reference-service notes (how the implementation in `service/` meets
the rules above):

- For a request carrying the frozen `action`, the service recomputes
  the §2 digest itself and refuses a mismatch; approval material for
  an external queue is rendered from that verified action, not from
  agent free text.
- The decision route exists only under the `local` decision surface.
  Under `http-queue`, decisions arrive by folding the queue's
  answers; under `none` there is no decision source. The operator API
  is never a side door around the configured surface.
- Consume is an in-process compare-and-swap under a lock, and each
  state change is written to the evidence log (flushed and fsynced)
  *before* it takes effect, so a write failure leaves the state
  unchanged and fails closed. The durable-ledger form of the rule is
  §11, implemented by the canonical ledger (mothership). The
  reference store's evidence log is append-mode and
  **hash-chained**: each line carries the previous line's chain
  hash, so an edited, deleted, inserted, or reordered line is
  detectable by any verifier that checks the chain — the reference
  store itself refuses to start over a log whose chain does not
  verify. The chain does not detect tail truncation (a shortened
  log is still a valid chain prefix) or a wholesale rewrite by
  someone who can re-chain the whole file; an external anchor for
  the chain head (§11) is what covers those.
- A status body for a consumed request still reports the decision,
  with `consumed: true`: the approval is spent, and a client MUST
  NOT treat that body as a live approval.
- `allowed_choices` is chosen by the agent, so two rules protect the
  keeper's side of the table: the reference service refuses
  `session`/`always` at intake unless the deployment opts in
  (`allow_persistent_choices`), and a `deny` decision is recordable
  whether or not the agent offered it — a request must not be able
  to take refusal off the table.
- Approval material that does not fit the http-queue surface's
  fields is never truncated to fit: the surface refuses to attach
  and the request expires undecided (§8).

## 6. Fail-closed rules

Everything below ends in refusal, never in a degraded approval:

- **No decision by the deadline** → expired → the gate withholds
  approval; a conforming client does not run the effect. The same
  holds for an approval decided in time but consumed late: consume
  requires a decided *and unexpired* approval (§3 step 4).
- **Service unreachable, malformed responses, digest or ID mismatch**
  → transport failure → the client fails closed and does not run
  the effect.
- **Configuration errors are not "unset".** If gate configuration
  (jurisdiction patterns, transport selection, credentials) cannot be
  read or is malformed, the gate MUST refuse the action *before* any
  fallback surface or local judgment sees it. A deployment that routes
  judgment to an external authority MUST NOT silently fall back to
  local judgment because its configuration broke. A service that
  cannot load a valid configuration MUST refuse to start.
- **Credential failures are explicit.** If a credential is configured
  but cannot be obtained in the execution context, the transport fails
  with an explicit error. It MUST NOT silently downgrade to an
  unauthenticated call. Unauthenticated operation is permitted only as
  an explicit opt-in **and** only on a loopback binding — and loopback
  reachability is not caller authentication; the service decides for
  itself who may ask and who may answer, with separate credentials for
  asking (agent) and answering (operator).
- **Ledger write failure** → no execution. If the consumption cannot
  be recorded durably, the effect MUST NOT run.

## 7. What can be bound, and what cannot

- **Bindable operations** have structured, freezable parameters:
  `github.merge_pr` (repository, PR number, head SHA, expected base
  SHA), `github.push` (repository, branch, base branch, head SHA,
  explicit force boolean), `github.create_pr` (repository, head/base
  branches, head SHA, hash of title+body — never the raw text), a
  deletion over a fixed path set, a send with a fixed recipient and a
  body hash. In the §2 action object these are (method, name) pairs —
  `git`/`merge_pr`, `git`/`push`, `git`/`create_pr` — and the vectors
  and the reference implementations use that vocabulary; the dotted
  names above are the same operations in the ledger's naming, not a
  second set of operations.
- **Free-form operations** (an arbitrary shell command, an arbitrary
  message body) cannot be frozen in this sense. A shell command
  carried as a structured action (`shell`/`execute`, digest vector 2)
  is digest-bound *as text* — the approval provably names the exact
  string — but its effect depends on the working directory, the
  environment, and the shell's interpretation, none of which the
  digest captures, so the approval is evidence-grade. Free-form
  operations are routed for a human decision with the full text
  shown, and recorded as evidence; the record MUST NOT be presented
  as an "approved action" in the digest-binding sense.

## 8. Approval material and the rubber-stamp problem

Humans approve what is put in front of them; measurements published by
Anthropic report ~97% of approval prompts are approved and only a
minority of planted dangerous commands are caught. The protocol's
answer is to constrain what a decision is made *from*:

- Approval material MUST be rendered by the authority side from the
  frozen action's structured fields (SHAs, file lists, diff
  statistics, recipient, amounts) — machine-readable facts the
  authority re-fetches or verifies itself where the operation has a
  ground truth.
- Agent-authored free text (a PR body, a commit message, "this is
  safe because…") MUST NOT be approval input. It may be displayed,
  clearly marked as agent-authored, but no decision rule may consume
  it.
- Rendering MUST escape the characters that make a display lie
  about its own content: bidirectional text controls, zero-width
  characters, and C0/C1 control characters MUST be replaced by
  visible literal spellings — the approval screen is an injection
  surface (cf. OWASP ASI09). Confusable *letters* (homoglyphs) are
  a stronger property: a renderer that does not detect them MUST
  NOT claim to. The reference approval service renders approval
  material itself (`service/render.py`) with exactly the
  control-class escaping above and no homoglyph detection, and its
  surfaces consume that rendered material; a deployment surface
  that renders on its own inherits the same requirement and the
  same honesty rule.
- Merges are human-only. Delegation, where it exists at all, is
  explicit, default-off, scope-limited, and never covers merges.
- There is no auto-approval option and no LLM-issued approval: a
  classifier may route, it may never decide.

## 9. Correspondence with the WIMSE tool-call proof draft

| sekisho | WIMSE `draft-lee-wimse-local-tool-call-proof-01` |
| --- | --- |
| Action (`method` / `name` / `arguments`) | Tool call (`method` / `name` / `arguments`) |
| `action_digest` (§2) | Action Digest (SHA-256 over RFC 8785 JCS) |
| Approval service + ledger | Call Authority (MUST run outside the agent process and hold the keys) |
| Consume (single-use, §3 step 4) | Proof verification consumes the proof; replay is rejected as `replayed` |
| Fail-closed on unreachable authority (§6) | Tool server MUST reject calls when proof is missing/invalid or the authority is unreachable |
| Decision bound to the digest (§3 step 3) | Authority MUST NOT issue until the designated approver approved the specific Action Digest |

Differences: the draft is MCP-local-tool scoped and has no
reconciliation or independent verification step; sekisho covers
multiple exit families and adds §3 steps 6–7 plus the reconciler
(§10). sekisho does not claim conformance to the draft; the digest
construction is aligned so the two can converge if the draft
progresses.

## 10. Reconciliation

The ledger is a claim; the world is the truth. A reconciler running
outside both the agent and the gate, with read-only credentials of its
own, periodically compares:

- every landed change in the ground truth (e.g. current branch heads
  and merged PRs on the git host) against the ledger's records —
  a landed change no record explains is an **unmatched change**: a
  bypass (or a broken record path), surfaced to the keeper;
- every ledger record against the ground truth — a record whose
  effect appears nowhere is **unlanded**: recorded-but-never-happened,
  or happened-and-was-overwritten; state-based comparison cannot
  distinguish these, and the reconciler MUST say so.

Exit/warning contract of the reference reconciler: `0` = all matched,
`2` = mismatches exist, `1` = the reconciliation itself failed.
"No unmatched changes" is **not** a proof that no bypass occurred: it
is bounded by the reconciler's coverage (§3 of `../docs/COVERAGE.md`)
and by its state-based view (intermediate states overwritten since
are invisible). Detection, not prevention, is the claim — see
`../docs/HARDNESS.md`.

## 11. Ledger restore rule

A backup restore MUST NOT resurrect spent authority:

- On restore, every approval issued before the restore point is void.
- Consume is a compare-and-swap against the append-only ledger; a
  restored ledger accepts no consumption for pre-restore approvals.
- The ledger's hash-chain anchor is kept **outside** the ledger, so a
  rolled-back ledger is detectable against its anchor.

## 12. Out of scope for v1

- Durable pending across service restarts (a pending request dies with
  the process and the action is denied; parked pending is a
  turn-lifecycle feature of hosts that offer it, not of this
  protocol).
- Quorum approvals and hardware keys (the authority's own protection
  is the operator's deployment concern in v1; the spec requires only
  that agent-side environments hold no approval keys).
- Applying gates to agents under someone else's management: sekisho
  gates exits in environments the keeper controls. There is no
  mechanism — and by design no claim — for gating a third party's
  agent.
