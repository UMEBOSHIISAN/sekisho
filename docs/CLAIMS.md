# Claims register

[English](CLAIMS.md) | [日本語](CLAIMS.ja.md)

Every public claim this repository makes, the evidence that backs
it, and the scope it holds in. If a claim outruns its evidence,
that is a bug — see `CONTRIBUTING.md`. Claims are re-checked when
the code or the docs change; the commands below are the check.

## Binding and single use

**Claim.** An approval is bound to one exact action (its digest)
and can be consumed exactly once, before the effect and before
the deadline; a denial cannot be consumed at all.

**Evidence.** `python3 -m unittest discover -s service/tests` —
the fail-closed set covers digest mismatch, double decision,
double consume, consume-before-decision, consume-after-deadline,
and consume of a denial.

**Scope.** The reference service, with a client that follows the
protocol. The service cannot control a client that ignores it —
that is what reconciliation is for.

## Fail-closed behaviour

**Claim.** On the paths they cover, the reference service and the
reference client never fail open: no decision in time, a down
authority, a mismatched echo, a broken configuration, or an
unresolvable credential all end in refusal, not approval.

**Evidence.** The service suite above, plus
`python3 -m unittest discover -s client/tests` (broken-stub
binding checks: wrong echoed digest, mismatched bodies, redirect
and oversize refusals).

**Scope.** The components in this repo. An adapter or deployment
can still fail open in its own half; the adapter guide's
checklist exists to prevent exactly that.

## Digest interoperability

**Claim.** The digest profile (RFC 8785 JCS + SHA-256 over a
fixed five-key object) is reproducible by an independent
implementation.

**Evidence.** `python3 spec/check_vectors.py` — 14/14 vectors
(8 positive, 6 negative). The vectors are data
(`spec/digest-vectors.json`), so another implementation can check
itself without running this code.

**Scope.** The digest profile only. Conformance with the WIMSE
tool-call-proof draft is *not* claimed (PROTOCOL.md §9).

## Detection after the fact

**Claim.** The reconciler detects changes that landed without a
matching gate record, and gate records whose effect never landed,
for the shapes its providers can see.

**Evidence.** `bash reconciler/run_selftest.sh` — fixture worlds
covering a clean landing, an unrecorded merge, a direct push, a
swapped branch head, a wrong-branch record, superseded pushes, a
force-pushed-away record that must stay unlanded, a recorded
merge, a closed-unmerged PR, and the ls-remote provider over a
push-gated world.

**Scope.** Detection, not prevention (Level 1,
`docs/HARDNESS.md`). A superseded push is classified as
superseded — not unlanded — when ancestry is known (the live
compare API, or an offline commit graph); where ancestry is
unknown, including the whole `ls-remote` provider, it reads
unlanded, as stated in `reconciler/README.md`. The superseded
classification never weakens the unmatched direction: a landed
change with no record is flagged exactly as before. Shapes
outside the providers' view are outside the claim.

## The demo loop

**Claim.** The full loop — freeze, approve, consume, effect,
reconcile, and detection of a planted bypass — runs end to end.

**Evidence.** `bash examples/run_demo.sh` ends with `DEMO PASS`.

**Scope.** A loopback sandbox. The demo agent writes its own gate
record, so the demo shows the loop's shape, not its trust
placement; in a deployment the record is written on the authority
side.

## Platform floor

**Claim.** Everything runs on Python 3.9 or newer, standard
library only.

**Evidence.** `python3 scripts/check_parity.py` — every source
file parses under the 3.9 grammar and defers `X | Y` annotations;
no third-party imports exist in the tree.

**Scope.** Grammar and import level. CI executes the suites on
Python 3.12; the 3.9 floor is checked mechanically, not by a 3.9
interpreter in CI.

## The gap this fills

**Claim.** As of December 2026, no shipped product was found that
combines an out-of-domain approval authority, a digest-bound
single-use approval, and independent after-the-fact
reconciliation.

**Evidence.** Two independent landscape surveys by the maintainer
(December 2026), each run against the field's shipped products
and drafts.

**Scope.** A negative finding, time-stamped: "none found by these
surveys", not "none exists". The surveys are the maintainer's
research notes and are not part of this repository.

## Records derived from evidence

**Claim.** Gate records can be produced on the authority side from
the approval service's own evidence log: the evidence bridge emits
exactly one record per consumed approval, derived from the frozen
action the service recorded after re-verifying it against the
recorded digest — and refuses, writing nothing, on any
inconsistency in the trail (a tampered action, a duplicate
consumption, a consumed approval with no frozen action).

**Evidence.** `python3 -m unittest discover -s bridge/tests` and
`bash bridge/run_e2e.sh` — a real service run whose records come
only from the bridge reconciles clean, a forged record claiming an
unspent approval is flagged by the reconciler's `--evidence` join,
and a planted unrecorded merge is still detected.

**Scope.** The bridge's output is exactly as trustworthy as the
evidence file's placement outside the agent's reach, plus the
log's hash chain: the bridge verifies the chain before deriving
anything, so an edited, deleted, inserted, or reordered line
stops the export — but a shortened log (still a valid chain
prefix) and a wholesale re-chained replacement remain outside
this claim. Only the git operations with ground truth
(`push` / `create_pr` / `merge_pr`) are derived; a consumed
approval for anything else stops the export rather than being
silently dropped.

## The executor's boundary

**Claim.** The reference executor executes only on a consumed
approval: it validates the action against its dispatch table,
recomputes the digest and refuses a job whose stated digest
disagrees, refuses request IDs it has already executed,
consumes through the reference client, and only then runs the
effect as an argv array with no shell. Every outcome — executed,
execution-failed, or refused with a named reason — is appended
to its own hash-chained execution log carrying the approval's
`request_id` and `action_digest`.

**Evidence.** `python3 -m unittest discover -s executor/tests` —
against the real reference service and real local git
repositories: the approved push lands and its record joins to
the consumed evidence entry; denial, expiry, digest mismatch,
replay, an unknown action, option-like arguments, a failed
consume, and a tampered execution log are each refused, with
the effect demonstrably not run.

**Scope.** The executor component. Level 2 itself is a
deployment property — a separate OS identity holding the
credential, the agent's copies revoked and reissued, no ambient
privilege bridging the two — that this code cannot confer on
itself; `executor/README.md` states what it does and does not
defend, and running it as the agent's own user is Level 1.

## The webhook adapter's boundary

**Claim.** The generic HTTP tool-call adapter runs a tool's
handler only after the call, frozen as an action, was approved
and consumed; a tool with no registered handler is refused
before any request reaches the approval service.

**Evidence.** `python3 -m unittest discover -s
adapters/webhook/tests` — end to end over real HTTP against the
reference service: an approved call executes once, after
consumption; a denied call never executes; unknown tools and
wrong caller credentials are refused; a dead service surfaces
as a transport failure, not an approval.

**Scope.** The adapter with in-process handlers. Wiring a
specific agent stack to call it is deployment code, and the
per-stack shapes in `adapters/PATTERNS.md` are patterns —
explicitly not tested integrations — and claim nothing.

## Packaging

**Claim.** The tree builds as a Python distribution (sdist and
wheel) from `pyproject.toml`, offline, with no runtime
dependencies, and the wheel's modules import from an installed
layout.

**Evidence.** `python3 -c "from setuptools import build_meta;
build_meta.build_sdist('dist'); build_meta.build_wheel('dist')"`
with the environment's setuptools, then `pip install --no-index
--no-deps --target <dir>` of the wheel and imports of
`spec.jcs`, `executor.executor`, and
`adapters.webhook.webhook_adapter` from it.

**Scope.** Build only. Nothing is published to any index, and
the source tree remains the supported layout: the distribution
packages the tree's modules under their directory names so a
deployment can pin and inspect an exact tree.
