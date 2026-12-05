# Reconciler

The ledger is a claim; the world is the truth. A gate that can be
bypassed is only as honest as the check that notices. This read-only
tool compares **gate records** against **GitHub's actual state**
(current branch heads + merged PRs) and reports both directions of
mismatch. It never writes to GitHub.

## Usage

```bash
# Live (via the gh CLI, read-only GET endpoints, paginated)
python3 reconcile.py \
  --repo example-org/example-repo \
  --records gate-records.jsonl

# Multiple targets from a config file
python3 reconcile.py --config targets.json
# targets.json: [{"repo": "example-org/example-repo",
#                 "records": "gate-records.jsonl"}, ...]

# Offline (canned gh responses; used by the self-test)
python3 reconcile.py \
  --repo example-org/example-repo \
  --records fixtures/gate-records.jsonl \
  --fixture fixtures

# With the evidence join: also check each record's named approval
# against the approval service's evidence log
python3 reconcile.py \
  --repo example-org/example-repo \
  --records gate-records.jsonl \
  --evidence evidence.jsonl

./run_selftest.sh
```

Exit codes: **0** = everything matches, **2** = mismatches found,
**1** = the reconciliation itself failed (gh error, bad input,
missing file, malformed config). Results are JSON on stdout; a human
summary goes to stderr.

## Input: gate records (JSONL)

One JSON object per line: `operation` (`push` / `create_pr` /
`merge_pr`), `repository`, `branch`, `head_sha`, `pr_number`
(nullable), `ts` (ISO 8601). Records for other repositories are
ignored and counted in the output. Records are expected to be written
*intent-before-effect*: recorded on the authority side before the
gated operation runs, so a broken record path shows up as unmatched
changes rather than silence.

Records are claims, not truth: whoever can write the records file
can forge a record that "explains" a bypass, so the file belongs on
the authority side, outside the agent's reach. A record may also
carry the approval's `request_id` and `action_digest`; when it does,
the record can be joined back against the approval service's
evidence log, and a record with no corresponding approval is itself
worth investigating. (The demo agent's records carry both fields;
the reconciler's matching itself uses the fields listed above.)

The records do not have to be written by whatever executes through
the gate: the [evidence bridge](../bridge/README.md) derives them
on the authority side from the approval service's evidence log —
one record per consumed approval, the frozen action re-verified
against its recorded digest. With `--evidence <evidence.jsonl>`
(or an `"evidence"` key per `--config` target) the join above stops
being a manual possibility: every record carrying both binding ids
is checked against the log's `consumed` events, and a record whose
approval was never spent is reported as a mismatch
(`records_without_consumed_approval`). Records without both ids
cannot be joined and are only counted
(`records_without_binding_ids`) — carrying the ids is optional, so
their absence is not an accusation.

## What counts as a mismatch

Ground truth is exactly two things: the **current branch heads** and
the **merged PRs** (number, head SHA, merge commit SHA, merge time).

- **unmatched_github_changes** — landed, but no record explains it:
  a merged PR with no corresponding `merge_pr` record (same PR number
  and head SHA, or a record carrying its merge commit SHA), or a
  branch head explained by no record and no recorded merge. *This is
  the bypass detector.*
- **unlanded_gate_records** — recorded, but the record's `head_sha`
  appears nowhere in the current state: recorded-but-never-landed,
  or landed-and-since-overwritten/deleted. This tool cannot
  distinguish the two, and says so.
- **records_without_consumed_approval** — only with `--evidence`:
  a record naming an approval (`request_id` + `action_digest`) that
  the evidence log never shows as consumed. The record claims an
  approval that was never spent.

## What a result proves — and what it does not

- Proves: at check time, there is (or is not) an unexplained
  difference between the records and GitHub's current state.
- Does **not** prove: who made a change, when exactly, by what path,
  or with what intent. And **zero mismatches is not a proof that no
  bypass occurred** — see the coverage limits. The claim of this tool
  is *detection*, never *prevention*.

## Coverage limits (read this before trusting a green run)

- **State-based, not an event audit log.** Only the *current* branch
  head is visible. A push that was later overwritten by a force push
  or a subsequent commit can be invisible. Merged PRs persist, so
  merge-path changes are captured; direct-push history is not once
  the head moves.
- A deleted branch turns its push records "unlanded" in normal
  operation. Unlanded means "needs a look", not "wrongdoing".
- **Superseded pushes stay "unlanded" too.** A branch that is pushed
  through the gate twice leaves two records; only the second head is
  current state, so the first record reports unlanded forever. On a
  busy branch this is expected noise, not an alarm — but it does
  mean exit 2 alone does not tell you whether you are looking at a
  bypass or at bookkeeping. Read the classification, not just the
  code. (The self-test's `fixtures-bypass/` case pins this behaviour;
  ancestry-aware reconciliation that could retire superseded records
  is a known extension, not implemented here.)
- Merge-commit/head-SHA correspondence depends on the host's
  responses; with squash merges the head SHA may not survive in
  history, and the PR-number + head-SHA record match is the fallback.
- The reconciler sees only the repositories it is configured for.
  Coverage is a property of the deployment's target list — see
  `../docs/COVERAGE.md`.

## Deployment shape

- Run it **outside** the agent's environment (and outside the gate's),
  with its own **read-only** credentials: the reconciler's
  independence is the point.
- Run it on a schedule (e.g. daily, and on merge events). Exit 2 is
  the keeper's alarm; exit 0 is silence; exit 1 is a broken
  reconciler and is reported separately.
- Responding to a mismatch (revoking credentials, freezing a lane) is
  an operations procedure, not part of this tool.
