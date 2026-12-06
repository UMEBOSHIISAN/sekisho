[English](README.md) | [日本語](README.ja.md)

# Level 2 reference executor

The executor is the component a Level 2 deployment (see
`../docs/HARDNESS.md`) puts on the far side of the gate. It holds
the agent credential for the approval service, and it is the only
component that turns an approval into an effect: the agent's whole
input is a *job* — a frozen action, optionally with the digest and
request ID it computed — and the executor asks, waits, **consumes**,
and only then executes, as one step. Execution happens only on a
consumed approval, never on a decision alone, and never on a job
that bypasses the gate round-trip: there is no "just run this"
entry point.

```bash
python3 executor.py --endpoint http://127.0.0.1:8931 \
    --log /var/lib/sekisho/execution-log.jsonl job.json
# SEKISHO_EXECUTOR_TOKEN names the env var with the credential
```

## What it does

For each job, in order:

1. **Intake validation.** The action must be one this executor can
   execute (the dispatch table below) with arguments the handler
   accepts. An unexecutable action is refused before the keeper is
   bothered.
2. **Digest check.** The executor recomputes the action digest
   itself; a job whose stated digest disagrees is refused
   (`digest-mismatch`) before anything is asked.
3. **Replay check.** A request ID this executor has already
   executed is refused (`replay`).
4. **Ask, wait, consume.** Through the hardened reference client.
   A denial, an expiry, or any choice other than the single-use
   `once` is a refusal; a failed consume — already spent, past
   the deadline, service gone — is a refusal (`consume-failed`),
   and nothing executes on an unconsumed approval.
5. **Execute exactly the bound action**, through the narrowest
   mechanism each handler has (below).
6. **Record.** The outcome — executed, execution-failed, or
   refused with its named reason — is appended to the executor's
   own hash-chained log (`../spec/evidence_chain.py`). Records
   carry the approval's `request_id` and `action_digest`, the
   join keys the reconciler's `--evidence` check and the evidence
   bridge use, so an execution links back to the service's
   evidence chain. A log whose chain does not verify stops the
   executor at startup (`execution-log-broken`): it will not run
   against a trail it cannot trust.

## The job format

```json
{
  "action": {"method": "git", "name": "push",
             "arguments": {"repository": "/srv/checkouts/repo",
                           "remote": "origin", "branch": "main",
                           "force": false}},
  "action_digest": "…optional; verified against the action…",
  "request_id": "…optional; the executor generates one…",
  "timeout_seconds": 600,
  "wait_seconds": 300,
  "display": {}
}
```

## Handlers

| Action | Effect | Mechanism |
| --- | --- | --- |
| `git` / `push` | `git push <remote> <branch>` in a local working tree (`--force-with-lease` only when the frozen action says `force: true`) | argv array, `shell=False`. `repository` must be an existing git working tree; `remote` and `branch` must be plain names — no leading dash, no `..`, nothing option-like reaches the argv. |
| `process` / `exec` | Run `arguments.argv` directly | argv array, `shell=False`, exactly as frozen. Shell metacharacters in an argument are data, never syntax (a test proves it). |

Anything else is `unknown-action`, refused at intake. Adding a
handler is a deliberate act: it widens what a consumed approval
can do, and it belongs in the deployment's coverage statement
(`../docs/COVERAGE.md`).

## Exit codes

- `0`, or the effect's own exit code when the effect ran (an
  effect that ran and failed is recorded `execution-failed`; the
  refusal codes below are never used for it);
- `3` — refused (denied, expired, replay, mismatch, unknown or
  invalid action, failed consume); nothing executed;
- `2` — approval transport failure before a decision; nothing
  executed;
- `1` — usage errors (unreadable or malformed job).

## Threat model: what this executor does and does not defend

### What it defends

- **Effect without consumption.** Within this process there is no
  path from a job to an effect that skips ask → decide → consume,
  and the service enforces single use independently: even a
  replayed job that somehow passed the executor's own replay
  check dies at the second consume.
- **Action substitution after approval.** The executor digests
  the action it was handed, the service binds the decision to
  that digest, and the executor executes the same object it
  digested. A job whose stated digest disagrees with its action
  is refused before asking.
- **Shell reinterpretation.** Effects are argv arrays with no
  shell anywhere in the path; argument text cannot become
  syntax, and option-like values (`--upload-pack=…` as a branch
  name) are refused at intake.
- **Silent divergence.** Every outcome lands in a hash-chained
  log whose records join to the service's evidence; an edited,
  deleted, inserted, or reordered log line stops the executor.

### What it does not defend

- **It is not a deployment.** This code running as the *agent's
  own user* is Level 1 with extra steps. Level 2 exists only when
  an operator runs the executor as a separate OS identity (or
  host) that holds the credentials, with the agent's copies
  **revoked and reissued** and no ambient privilege (passwordless
  sudo) bridging the two. Revocation and sudo removal are
  operator acts; no code in this repository performs them, and
  `../docs/HARDNESS.md` says the level is void while they are
  undone.
- **A compromised executor host or user** is outside the model:
  whoever owns the executor's identity owns its credential and
  its log. Quorum and hardware keys are future work (PROTOCOL
  §12), not properties of this reference.
- **TOCTOU on the world.** Freezing an action does not freeze its
  target: a branch base can move between approval and push. The
  non-force push then fails and is recorded `execution-failed` —
  denial of completion, not a silent overwrite — and independent
  verification stays the reconciler's job (`../docs/THREAT-MODEL.md`
  §8).
- **The log's own limits.** The execution log is hash-chained
  with the same residual limits as the evidence log: tail
  truncation and wholesale re-chaining are detectable only
  against a head recorded somewhere else.
- **Actions outside the dispatch table** are not "covered" by
  being refused — a deployment that needs another exit needs
  another handler, reviewed like this one, or a different gate.

## Deployment notes

- Run the executor as its own OS user; give that user the service
  agent credential (`--token-env`, default
  `SEKISHO_EXECUTOR_TOKEN`) and write access to the execution log
  and the working trees it pushes from — nothing else.
- The agent side needs no credential for the gated exits at all:
  it can only hand the executor a job. That asymmetry is the
  level.
- Reconcile as usual. Level 2 shrinks what a bypass could do; it
  does not retire the reconciler (`../docs/HARDNESS.md`).
