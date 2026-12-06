# Changelog

All notable changes to this project are recorded here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.2.0] - 2026-12-06

Second tagged release: the Level 2 reference executor, the
generic webhook adapter, adapter patterns for other stacks,
and packaging metadata, on top of the 0.1.0 tree — with every
test suite in the repository now wired into CI. Source-only
release, as before.

### Added

- Level 2 reference executor (`executor/`): holds the service
  credential, and performs consume + effect as one step. It
  validates jobs against a narrow dispatch table (`git`/`push`,
  `process`/`exec`), recomputes the digest and refuses a
  mismatched job before asking, refuses replays of its own
  executed request IDs, executes only on a consumed approval —
  argv arrays, no shell anywhere — and appends every outcome to
  its own hash-chained execution log, whose records carry the
  approval's `request_id` and `action_digest` and so join back
  to the service's evidence chain. Its README carries a threat
  model stating what it does and does not defend: the code is a
  reference inside this repository, wired to no production
  system, and the privilege separation that makes a deployment
  Level 2 (a separate OS identity, revocation and reissue of
  the agent's credential copies, removal of ambient privilege)
  remains an operator act.
- Generic HTTP tool-call adapter (`adapters/webhook/`): any
  stack that can POST can gate a tool call — the call is frozen
  as an action, approved, and consumed before the registered
  handler runs. Tested end to end against the reference service
  over real HTTP (approval executes once; denial, unknown tools,
  and wrong caller credentials are refused; a dead service is a
  transport failure).
- Adapter patterns for other stacks (`adapters/PATTERNS.md`):
  the shape for Claude Code pre-tool hooks, the OpenAI Agents
  SDK, and LangGraph, each with the fail-open modes a coverage
  statement must name. Labelled, in both languages, as patterns
  — not tested integrations, and not adapters.
- Packaging metadata (`pyproject.toml`, `MANIFEST.in`): the
  tree builds as a Python sdist and wheel, offline, with no
  runtime dependencies, and the wheel's modules import from an
  installed layout. Nothing is published to any index; the
  source tree remains the supported layout, and the
  distribution packages the tree's modules under their directory
  names for pinning and inspection.

### Changed

- CI now also runs the executor and webhook-adapter suites
  (eleven test steps in all), and the README's Tests section
  lists exactly what CI runs.

## [0.1.0] - 2026-12-06

First tagged release: the protocol, the reference service, the
client, the evidence bridge, the reconciler, and the conformance
kit, as a source-only release (no binaries — there is nothing to
compile).

### Added

- Hash-chained evidence log: every evidence line carries the
  previous line's chain hash (`spec/evidence_chain.py`). The
  service verifies an existing log in full at startup and refuses
  to extend a broken or unchained one; the bridge and the
  reconciler's evidence join verify the chain before trusting the
  log. Detects edits, deletions, insertions, and reordering; tail
  truncation and wholesale re-chaining remain out of scope and are
  documented as such.
- Authority-side renderer (`service/render.py`): approval material
  rendered from the verified action, escaping C0/C1 controls,
  bidirectional controls, and zero-width characters to literal
  `\uXXXX` spellings (homoglyph detection explicitly not claimed),
  never truncating. `/queue` carries the rendered material; the
  bundled UI and the http-queue surface consume it.
- Service config `require_bound_action` (default `false`): when
  `true`, free-form (host-bound) requests are refused at intake —
  only approvals the service can verify against the frozen action
  are issued.
- Conformance kit (`conformance/`): a black-box runner that checks
  a third-party approval service against the protocol's wire
  contract (digest binding, strict shape, idempotent create,
  decision authority, single-use consume, fail-closed ordering,
  expiry). Passes the reference service; fails the bundled
  deliberately-broken fixture on 11 cases.
- Reconciler ancestry awareness: a record whose head is an
  ancestor of a current state SHA is classified *superseded*
  (informational, never a mismatch) instead of staying unlanded
  forever. Ancestry comes from the GitHub compare API live, or an
  offline `commits.json` graph in fixture dirs. Unknown ancestry
  never classifies as superseded — a force-pushed-away record
  stays unlanded, and unmatched detection is unchanged.
- Reconciler `--provider ls-remote`: ground truth via
  `git ls-remote`, same report format. Merge detection is
  unavailable in that mode, and merge-commit heads read as
  unmatched branch heads; both limits are documented.
- `examples/sekisho_run.py`: wrap an arbitrary shell command as a
  gated action — the command line is frozen as the action, and
  exactly the frozen text runs, only after approval + consume.
  With a runnable demo (`run_shell_demo.sh`) and its own tests.
- `examples/scheduled-reconcile.md`: systemd + cron template for
  scheduled reconciliation, with the exit-2 / exit-1 alerting
  split.
- `docs/POSITIONING.md`: an honest comparison with the closest
  existing work, every row as documented by its makers, including
  where sekisho is weaker.
- Hardened reference client (`client/`): the adapter guide's
  checklist as runnable code, with `run_gated` wrapping one call in
  the full freeze → ask → consume → effect loop, and its own test
  suite (10 tests).
- Generic tool-call wrapper example (`examples/wrap_tool_call.py`):
  the second worked adapter shape after Hermes.
- Digest conformance vectors extended: 8 positive (UTF-16 key
  order, ±(2^53−1) boundaries, control-character escapes) and 6
  negative vectors (floats, out-of-range integers, lone surrogates,
  missing/extra keys) — 14/14 checked by `spec/check_vectors.py`.
- Reconciler self-test covers the bypass shapes directly: a
  direct push with no PR, a swapped branch head, a record naming
  the wrong branch, superseded pushes, a recorded merge, and a
  closed-unmerged PR.
- `scripts/check_parity.py`: EN/JA heading parity, README
  test-count freshness, and Python 3.9 grammar/annotation checks.
- Claims register (`docs/CLAIMS.md`), `SECURITY.md`,
  `CONTRIBUTING.md`, issue templates, CI/license badges, and a full
  demo transcript in the README.
- Service config `allow_persistent_choices` (default `false`).
- Evidence bridge (`bridge/`): derives gate records from the
  approval service's evidence log — one record per consumed
  approval, the frozen action re-verified against the recorded
  digest, all-or-nothing fail-closed export — with its own test
  suite and an end-to-end run against the real service. Records no
  longer have to be written by the agent side (or by a demo playing
  both roles) for reconciliation to have something to check.
- Reconciler `--evidence` join: records carrying
  (`request_id`, `action_digest`) are checked against the evidence
  log's consumptions; a record claiming an approval that was never
  spent is reported as a mismatch.

### Changed

- PROTOCOL.md §8's rendering rule is scoped to what rendering can
  honestly promise: the control-character classes must be escaped;
  confusable-letter (homoglyph) detection is a stronger property
  that a renderer must not claim when it does not perform it.
- The approval service's `requested` evidence line now carries the
  frozen action for action-bound requests (host-bound requests
  carry none). This is the durable-format change the evidence
  bridge builds on; the bridge re-verifies the action against the
  recorded digest before deriving anything from it.
- The http-queue surface no longer truncates approval material to
  fit the queue's fields: oversized material refuses to attach and
  the request expires undecided (fail-closed).
- `deny` is always recordable by the keeper, even when the agent
  did not offer it; requests offering `session`/`always` are
  refused at intake unless the deployment opts in.
- Queue items label agent-authored display text
  (`display_origin: "agent-authored"`), and the local queue UI
  separates verified action fields from free-form text.
- The demo agent is built on the reference client.
- README claims scoped to their evidence: the reconciler "can
  detect, within its coverage"; "never fails open" is stated of the
  service and reference client on the paths they cover; the demo's
  self-written gate record is called out as showing the loop's
  shape, not its trust placement.
- Repository metadata aligned down to the docs: the description is
  scoped to "on the gated path", and the `egress-gateway` and
  `guardrails` topics were removed.

### Fixed

- Strict request validation: digests and request IDs are matched
  in full (a trailing newline or a slash no longer slips through),
  and `timeout_seconds` must be a real integer.
- The tokenless-mode Host guard now covers GET routes as well as
  POST.
