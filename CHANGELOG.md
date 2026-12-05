# Changelog

All notable changes to this project are recorded here. The format
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
There are no tagged releases yet; everything below is on `main`.

## [Unreleased]

### Added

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
- Reconciler self-test now covers the bypass shapes directly: a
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

### Fixed

- Strict request validation: digests and request IDs are matched
  in full (a trailing newline or a slash no longer slips through),
  and `timeout_seconds` must be a real integer.
- The tokenless-mode Host guard now covers GET routes as well as
  POST.
