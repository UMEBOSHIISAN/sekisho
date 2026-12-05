# Evidence bridge

[English](README.md) | [日本語](README.ja.md)

The join between the approval service and the reconciler. The
service's **evidence log** is the authority's own trail — what was
requested, decided, and consumed — but the reconciler eats **gate
records** (`operation` / `repository` / `branch` / `head_sha`). The
bridge runs on the authority side, reads the evidence log, and
derives the records from it, so the records' producer is the
authority's own trail rather than the agent that asked.

```bash
python3 bridge.py --evidence evidence.jsonl --out gate-records.jsonl
python3 ../reconciler/reconcile.py --repo owner/name \
    --records gate-records.jsonl --evidence evidence.jsonl
```

(The reconciler's `--evidence` join is the other half of this: it
checks each record's `request_id` / `action_digest` against the
consumptions in the same evidence log, so a record claiming an
approval that was never spent is itself flagged.)

## What it does

- One gate record per **consumed** approval, in consumption order.
  A request that was denied, expired, or decided but never consumed
  produces no record: no approval was spent, so nothing should have
  landed — and if something did land anyway, the reconciler reports
  it as an unmatched change, which is the point.
- The frozen action is taken from the `requested` evidence line,
  where the service recorded it, and is **re-verified against the
  recorded action digest** before anything is derived from it.
- The record carries the approval's `request_id` and
  `action_digest`, so it joins back to the evidence in both
  directions.
- Records are derived only for the git operations the reconciler
  has ground truth for — `git`/`push`, `git`/`create_pr`,
  `git`/`merge_pr` (PROTOCOL.md §7). A `create_pr` record names the
  head branch and no PR number (the PR does not exist at freeze
  time); a `merge_pr` record names the PR number, and the base
  branch only when the frozen action carries one.

## Rules (fail-closed, all-or-nothing)

The export either succeeds completely or writes nothing — a
pre-existing output file is left untouched on failure. The bridge
stops with an error on:

- a malformed evidence line, an unknown event, or lines that
  disagree on a request's digest;
- a consumption the lifecycle cannot explain (no decision, a
  denial, a duplicate consumption, lines out of order);
- a consumed approval with **no frozen action** in the evidence
  (a host-bound request carries none) — its target cannot be
  derived, and silently skipping it would understate what the gate
  let through;
- a consumed approval for a non-git operation — its effect has no
  git-side ground truth, and inventing a record would be
  fabrication;
- a frozen action that does not hash to the recorded digest;
- a broken evidence hash chain — an edited, deleted, inserted, or
  reordered line, or a log with no chain at all (a pre-chain legacy
  log is not silently verifiable; rotate it).

Run the bridge as part of the consume path or on a short schedule.
A record is derived from the consumption event, which precedes the
effect in the protocol (consume is step 4, the effect is step 5);
a crash between the effect and the export leaves a landed change
with no record, which the reconciler reports as unmatched — loudly,
not silently.

## What it does not prove

- The evidence log is **hash-chained**, and the bridge verifies
  the chain before deriving anything: an edited, deleted, inserted,
  or reordered line stops the export. What the chain cannot see is
  a **tail truncation** (a shortened log is still a valid chain
  prefix — detectable only against a chain head recorded outside
  the log) and a **wholesale replacement** by someone who can
  rewrite the entire file and re-chain it. Bridged records are
  exactly as trustworthy as the evidence file's placement outside
  the agent's reach, plus an external anchor for the chain head
  where one is kept (PROTOCOL.md §11); the canonical ledger
  (mothership) remains the deployment-grade form.
- A record says an approval for this exact action was spent. It
  does not say the effect that landed was performed *by* the
  approval's holder — matching records to the world is the
  reconciler's state-based comparison, with its stated limits.

## Tests

```bash
python3 -m unittest discover -s bridge/tests -v
bash run_e2e.sh   # real service -> evidence -> bridge -> reconciler,
                  # incl. a forged record and a planted bypass
```
