English | [日本語](THREAT-MODEL.ja.md)

# Threat model

This document is the part of sekisho that will be judged, so it is
written first and kept honest. sekisho's claim is **detectability**,
not prevention: a gate at Level 1 (see `HARDNESS.md`) can be
bypassed, and the design's answer is that the bypass leaves evidence
an independent reconciler will surface. Where the design does not
hold, this document says so.

## Adversaries and assumptions

- The **agent** may be compromised, prompt-injected, or simply wrong.
  It is treated as untrusted: it holds no approval keys, cannot write
  decisions, and its free text is never approval input.
- The **adapter** runs inside the agent's trust domain. A compromised
  agent can bypass or disable its own adapter (Level 1). The adapter
  is therefore designed to hold no policy and no state worth stealing.
- The **keeper** is trusted but fallible and busy: rubber-stamping is
  a design constraint, not a user error (§1).
- The **approval service and ledger** sit outside the agent's trust
  domain. Their own compromise is the operator's deployment problem
  in v1 (§7).

## 1. Rubber-stamping

Published measurements (Anthropic's own approval UX research) report
that ~97% of approval prompts are approved, and that humans caught
only a minority of planted dangerous commands. A digest on a screen
does not fix this; nobody reads SHA-256 hex. Countermeasures are
structural:

- Approval material is rendered by the **authority side** from the
  frozen action's structured fields — SHAs, file lists, diff
  statistics, recipient, amounts — re-fetched or verified against a
  ground truth where one exists.
- Agent-authored free text (a PR body, "this is safe because…") is
  **never approval input**. It may be displayed, labelled as
  agent-authored; no decision rule consumes it.
- Merges are human-only. Delegation is explicit, default-off,
  scope-limited, and never covers merges.
- There is no auto-approval, and no LLM-issued approval: a classifier
  may route a request, it may never decide one. (A deployment whose
  "smart" layer can approve on the agent's own side has a
  self-approval hole; routing a class to an external authority must
  remove that class from the local approver's jurisdiction.)

## 2. The approval screen is an injection surface

The keeper reads a *rendering*. If the rendering is built from
agent-controlled bytes, the agent can lie to the keeper's eyes:
homoglyphs, bidirectional text controls, truncated paths. Hence
PROTOCOL.md §8: rendering is authority-side, from canonical fields,
with confusables escaped. A request whose display text cannot be
rendered safely is refused, not shown raw. These are requirements on
the authority's rendering layer: the reference approval service
performs no confusable-escaping of its own — it verifies the digest
of the action it is given and serves the record as data — so a
deployment's decision surface is where the rule binds.

## 3. Normalization bugs are approval bugs

A digest binds an approval to an action only if canonicalization is
exact. A separator-based HMAC over newline-joined fields has already
collided in production elsewhere (two different argument sets, one
valid signature). sekisho therefore digests **RFC 8785 (JCS)
canonical JSON**, restricts numbers in actions to integers within
±(2^53−1) — the range every implementation serializes identically —
and ships conformance vectors (`spec/digest-vectors.json`) that implementations
must pass: same action → same digest, different action → different
digest.

## 4. Ledger rollback resurrects spent approvals

If the ledger is restored from backup, consumed approvals must not
come back to life. PROTOCOL.md §11: on restore, all pre-restore
approvals are void; consume is a compare-and-swap against the
append-only ledger; the hash-chain anchor lives outside the ledger so
a rolled-back ledger is detectable. That is the rule for the
canonical ledger (mothership). The reference service's built-in store
is weaker and says so: an in-memory compare-and-swap plus an
append-mode evidence log that is hash-chained — edits, deletions,
insertions, and reordering are detectable by the store at startup
and by any verifier — but has no external anchor, so a shortened log
or a wholesale re-chained one still verifies: evidence with tamper
detection for in-place edits, not the canonical ledger's tamper
evidence.

## 5. Detection is bounded by coverage

"No unmatched changes" means "no unexplained difference in the state
the reconciler looks at" — nothing more. The reconciler is
state-based (intermediate states overwritten since are invisible),
sees only configured targets, and detects after the fact: there is a
detection window. `COVERAGE.md` exists to make each deployment state,
per exit, what is gated, what is merely recorded, and what is out of
scope entirely. A path not in the table is not covered, however the
demo went.

The records the reconciler trusts are claims too. A record is only
as good as its writer: records must be written on the authority side
(intent-before-effect), because whoever can write the records file
can also forge a record that "explains" a bypass. Records that carry
the approval's `request_id` and `action_digest` can be joined back
against the evidence log; a record with no corresponding approval is
itself a finding a deployment should look for.

## 6. Level 1 is bypassable — by design, and said out loud

A wrapper the agent's own user can remove is not enforcement.
`HARDNESS.md` separates the levels: Level 1 is measurement and
evidence; enforcement starts at platform backstops (e.g. git-host
rulesets) or a privilege-separated executor (Level 2). Any sekisho
material that calls Level 1 "enforcement" or "prevention" is a bug in
the documentation.

The reference executor in `executor/` is the Level 2 shape as code —
it holds the credential and performs consume + effect as one step —
and its README carries its own threat model, including what it does
not defend. The code alone does not create the level: run as the
agent's own user it is Level 1 with extra steps, because the
separation, the revocation of the agent's credential copies, and the
removal of ambient privilege are deployment acts, not code.

## 7. The authority is a single point of failure

In v1 the authority typically lives on the keeper's own host, with
keys the agent never holds. Quorum approvals and hardware keys are
future work, named here so v1 is not mistaken as having solved them.
What v1 does require: agent-side environments hold no approval keys,
decision credentials are separate from request credentials, and the
reconciler's credentials are read-only and separate from both.

## 8. TOCTOU: freezing an action does not freeze the world

A branch base can move between freeze and execution. The binding
therefore works ultimately as **denial of completion**: the executor
refuses pre-consume where it can detect the move, and independent
verification (PROTOCOL.md §3 step 7) refuses to confirm a merge whose
first parent is not the frozen expected base SHA. A crash-window or
ambiguous outcome is UNKNOWN and is never re-executed until an
independent read-back confirms non-application.

## 9. Persistence grants leak jurisdiction

If a transport lets a decision of "session" or "always" be stored by
the agent's host and re-used later, the external authority is
silently bypassed for every later matching action. Under external
jurisdiction, offered choices should be restricted to `once` / `deny`
(PROTOCOL.md §4), or the persistence semantics must be documented and
tested as part of the deployment — not discovered later.
