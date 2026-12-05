# Hermes adapter

The reference adapter: an approval transport for the
[Hermes](https://github.com/NousResearch/hermes-agent) agent
framework, which routes Hermes' approval prompts to a sekisho
approval service.

**The implementation lives upstream, not in this repo.** This page is
the conformance note and the map; the code is in two pull requests
against `NousResearch/hermes-agent`, so the adapter is maintained
where its host is:

| Part | Where |
| --- | --- |
| Bundled plugin `external-approval` — the generic `external-http` transport (protocol conversion, binding enforcement, client hardening) | [PR #164489](https://github.com/NousResearch/hermes-agent/pull/164489) |
| Core companion — transport jurisdiction (`transport_patterns`), `transport_timeout`, decider vocabulary (`decided_by: transport:<name>`), presentation-worker context propagation | [PR #164488](https://github.com/NousResearch/hermes-agent/pull/164488) |

If the PRs merge, upstream becomes the canonical copy and this page
remains as the sekisho-side conformance record. If they do not, the
branches stay public on the author's fork as the reference
implementation. This repo deliberately carries no fork of the plugin:
two maintained copies of an approval path is a divergence waiting to
happen.

## How it maps to the spec

- The plugin speaks the HTTP binding v1 (PROTOCOL.md §5) unchanged:
  `POST /v1/approval-requests` → bound pending body, long-poll `GET`,
  decisions accepted only on exact ID + digest echo and a choice in
  `allowed_choices`.
- The plugin is policy-free per the adapter guide: detection,
  allowed scopes, persistence, and timeout policy stay host-owned.
  Coverage (which tool classes are routed) is host configuration —
  the core PR's `transport_patterns` — not plugin configuration.
- Jurisdiction: with a non-builtin transport selected and a finding's
  pattern listed, a smart-approver APPROVE is downgraded to escalate
  so the request reaches the transport; smart DENY is unchanged.
  Empty pattern list = stock behaviour.
- Fail-closed throughout: transport errors, mismatches, and deadline
  overruns are recorded as transport failures and the command is
  denied; a failure is never rewritten as a human "deny".

## Production evidence (for the shape, not the numbers)

This adapter runs in production in the deployment the kit was
extracted from: the primary profile's deletion-class terminal
commands are routed to a local approval service whose decision
surface is the keeper's pre-existing approval queue. Acceptance was
run through the real profile path: no decision → the full timeout
elapsed and the host denied the command, the target untouched;
deny → the host denied the command, the target untouched;
approve → executed; the local smart approver was not the final
approver in any of the three. (The service withholds approval; the
host is the cooperating client that does not run the command
without it — that distinction is the Level 1 claim, stated in
`docs/HARDNESS.md`.)

## Known limits (disclosed, not discovered later)

- **Secret scope on worker threads.** In stock Hermes, the approval
  gate can present on a worker thread where no profile secret scope
  is bound, so a token-configured transport cannot read its token
  there. The core PR fixes this host-side (the presentation worker
  runs under the caller's context). Without the core PR, a
  token-configured deployment on a multiplexed gateway fails every
  request closed — safe, but non-functional. Tokenless loopback
  operation (explicit opt-in) works with the plugin alone.
- **Paths that never reach the gate are not covered**: one-shot runs
  (`hermes -z`), `--yolo`, and `approvals.mode: off` bypass approvals
  entirely, with or without a transport. See `../../docs/COVERAGE.md`.
- **Pending is not durable**: a pending request dies with the
  process and the command is denied (PROTOCOL.md §12).
