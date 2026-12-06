English | [日本語](COVERAGE.ja.md)

# Coverage

A sekisho deployment's guarantee extends **only to the traffic that
actually passes through the gate**. Every serious approval system has
this property (hosted policy gateways say the same of themselves:
what does not route through the gateway is not governed). The
discipline is to write the boundary down, per agent and per exit,
before claiming anything.

Use this table as the template for a deployment's coverage statement.
A path not in the table is not covered.

## Template

| Agent / exit | Gated path | Level | Not covered / notes |
| --- | --- | --- | --- |
| *agent* — merges to `main` | approval service + platform ruleset backstop | 1 + backstop | direct pushes to unprotected branches |
| *agent* — shell deletions | host approval gate routed to the external transport | 1 | invocations that never reach the host's gate (one-shot modes, approval-off modes) |
| *agent* — arbitrary shell commands run through `examples/sekisho_run.py` | approval service via the wrapper | 1 (recorded) | **Recorded, not reconcilable**: the approval and its consumption are in the evidence log, but a shell command's effects have no external ground truth to reconcile against. Commands run without the wrapper are not covered at all — the wrapper gates only what is actually run through it. |
| *agent* — git pushes executed by the reference executor | approval service + `executor/` (consume + push as one step; the executor holds the credential) | 2 — only when deployed under a separate OS identity with the agent's copies revoked (see `executor/README.md`) | pushes made through any other path or credential; the executor code run as the agent's own user is Level 1, however it is described |
| *agent* — tool calls POSTed to the webhook adapter | approval service via `adapters/webhook/` | 1 | tool invocations that do not pass through the endpoint; stacks wired per `adapters/PATTERNS.md` are patterns, not coverage, until tested against a real host |
| *agent* — sends | — | — | not wired yet; sends are ungated |

## The reference deployment this kit was extracted from

Stated generically, as an example of how to fill the table honestly:

| Agent / exit | State | Notes |
| --- | --- | --- |
| A host agent framework (Hermes) — dangerous terminal commands on the primary profile | **Gated, in production (Level 1)** via the `external-http` transport to a local approval service; decisions on the keeper's existing approval queue | One-shot invocations that never reach the approval gate are **not covered** (measured, and disclosed in the adapter notes). Other profiles and tool classes are not wired. |
| A coding bot in an isolated VM (the design's origin case) — git push / PR creation / merges | **Level 1 wired and acceptance-tested**: git/gh shims route push and PR creation through a thin relay to the approval service on the host side (records written intent-before-effect); PR merge is refused by the shim and stays on the human-only ceremony path; the git host's ruleset backstop is active on the target repository; the reconciler runs on an interval against a recorded baseline | Acceptance covered the three Level 1 claims: a gated push landed with head equal to the frozen SHA and reconciled clean; a deliberate bypass via the real git binary was detected as a baseline diff; a push with no decision expired and never landed. **Level 2 (privilege separation: credential revocation/reissue, executor isolation, sudo removal) is not done** — bypass remains possible and detectable, not prevented. |
| The operator's own assistant — git merges | **Gated by operating procedure (Level 1, procedural)**: merges pass through the authority's ceremony and approval boundary | Only operations that go through the boundary are covered; the assistant's other tool calls are not claimed. |
| A model API reached through the operator's own connector | **Gatable, not yet gated**: every call passes through the operator's connector code, so a gate can be inserted in that pipe | The same model reached through a subscription web UI is **not covered** — there is no pipe to hold. |
| Agents under someone else's management | **Out of scope, by design** | There is no hook in the other party's environment, and sekisho does not claim one. A gate can only be hung on exits in environments the keeper controls. The contact surface with such agents (e.g. a mailbox) is a place for *records*, not enforcement. |

## Keeping the table true

- When a new exit appears (a new tool, a new profile, a new
  credential in the agent's environment), the table is updated
  *before* the exit is used, or the exit is treated as ungated.
- When reconciliation reports an unmatched change, the first question
  is which row of this table the change belongs to — and if it
  belongs to none, the table was wrong, which is itself a finding.
