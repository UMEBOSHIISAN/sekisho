# sekisho

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-dark.svg">
    <img src="docs/assets/logo.svg" alt="sekisho" width="308">
  </picture>
</p>

**A checkpoint for AI agents.** Every *gated* exit stops, shows its
papers, and waits for the keeper.

An agent's exits — the pushes, merges, deletions, and sends that
change the outside world — are frozen into a canonical action,
digested, and held at a gate. Nothing on the gated path passes until
an approval authority that lives **outside the agent's trust domain**
has approved that exact digest, exactly once. Whatever slips past
anyway is caught after the fact by an independent reconciler
comparing the gate's records against the world's actual state.

The claim is **detectability, not prevention** — and the threat model
is part of the product.

<p align="center">
  <img src="docs/assets/diagram.svg" alt="The traveler (the agent) freezes an action at the gate; the keeper decides from outside the agent's trust domain; the reconciler compares the gate's records against the world's actual state." width="900">
</p>

## Concepts in 60 seconds

- **Traveler** — the agent. Untrusted: it may be compromised,
  prompt-injected, or simply wrong. It holds no approval keys.
- **Gate** — the mechanism at the exit. It does not judge; it makes
  judgment unavoidable by stopping the action and asking.
- **Keeper** — the human (or an authority the human configured) who
  decides. The only role that can say "pass" or "stop".

The lifecycle is one line:

```
freeze → decision → consume → effect → receipt → verification
```

The agent's adapter **freezes** the exact action it is about to
perform (repository, branch, head SHA, …) and digests it — SHA-256
over RFC 8785 canonical JSON. The keeper's **decision** is bound to
that digest and recorded exactly once. The executor **consumes** the
approval exactly once, *before* the effect runs (intent before
effect), and records a **receipt**. An independent **verification**
(read-back against the world, and the reconciler) is the only thing
that completes the lifecycle — a receipt alone never does.
(Exactly-once is scoped precisely in PROTOCOL.md §3: within the
approval service's process lifetime, for clients that call consume;
§12's restore rule is what keeps a restart from reviving a spent
approval in a full deployment.)

Hardness is stated, not implied (see `docs/HARDNESS.md`): **Level 1**
is measurement and evidence — a bypass is possible, and shows up in
reconciliation; it is never called enforcement. **Level 2** is a
privilege-separated executor that holds the credentials so the agent
cannot perform the effect itself. The guarantee extends **only to
traffic that passes through the gate** (`docs/COVERAGE.md`).

## Quickstart

Prerequisites: `git`, `bash`, `curl`, and Python 3 (3.9 or newer;
CI runs 3.12). Everything in this repo is Python standard library
only — there is nothing to install. (The one external tool is the
`gh` CLI, and only for *live* reconciliation against GitHub; the
demo and the tests do not need it. "Run it for real" below also
uses `openssl` to mint the two tokens — any token source works.)

```bash
git clone https://github.com/UMEBOSHIISAN/sekisho.git
cd sekisho
bash examples/run_demo.sh
```

Success looks like one line at the end:

```
DEMO PASS: freeze -> approve -> execute -> reconcile, and the planted bypass was caught
```

What just happened, in a temp sandbox on loopback (nothing leaves
your machine, and the sandbox is deleted afterwards): the reference
approval service starts, a demo agent freezes a push and waits, the
keeper approves through the operator API, the agent consumes the
approval and lands the effect — then the reconciler verifies the
record against the world, twice: clean, and with a deliberate
unrecorded merge added, which it must (and does) catch.

## Run it for real

### 1. Start the approval service

```bash
cd service
export SEKISHO_AGENT_TOKEN="$(openssl rand -hex 32)"
export SEKISHO_OPERATOR_TOKEN="$(openssl rand -hex 32)"
cp config.example.json config.json
python3 server.py --config config.json
```

The service runs in the foreground (Ctrl-C stops it). Open
`http://127.0.0.1:8931/ui` for the bundled local decision queue, or
decide from the shell with the operator token:

```bash
curl -s -X POST http://127.0.0.1:8931/v1/approval-requests/<id>/decision \
  -H "Authorization: Bearer $SEKISHO_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"action_digest": "<digest>", "choice": "once", "decided_by": "keeper"}'
```

Two credentials, deliberately separate (PROTOCOL.md §6): the **agent
token** may create, poll, and consume requests; the **operator
token** may view the queue and record decisions. An agent that can
ask must never be able to answer itself. The config names the
*environment variables* that hold the tokens — the tokens themselves
never live in the config file.

Tokenless operation exists for local evaluation only: set
`"allow_unauthenticated": true`, remove both token settings, and keep
the loopback bind. The service refuses any other combination (see
Troubleshooting). Loopback reachability is not caller
authentication: in tokenless mode anyone on the host can ask *and*
answer. (Two guards narrow the browser angle in this mode — POSTs
must carry the JSON content type, which a web page's cross-origin
"simple" request cannot, and the `Host` header must be a loopback
literal, which a DNS-rebinding name is not — but that is exposure
reduction, not authentication.)

### 2. Configuration reference

Config is a single JSON file (`--config`). The key set is **closed**:
an unknown key, a malformed file, or an invalid combination is a
configuration error, and the service **refuses to start** rather than
run degraded. That is a feature (PROTOCOL.md §6), not a bug.

| Key | Default | Meaning |
| --- | --- | --- |
| `listen` | `"127.0.0.1"` | Bind address. Anything non-loopback requires both tokens. |
| `port` | `8931` | TCP port (0 = ephemeral, for tests). |
| `agent_token_env` | — | *Name* of the env var holding the agent token. |
| `operator_token_env` | — | *Name* of the env var holding the operator token. Required unless `allow_unauthenticated`. |
| `allow_unauthenticated` | `false` | Tokenless mode. Loopback bind only, and conflicts with configured tokens — both are startup errors. |
| `surface` | `{"kind": "local"}` | Where decisions come from; see below. |
| `evidence_path` | `"evidence.jsonl"` | Evidence log (append-mode; not tamper-evident — see `service/README.md`), relative to the service's working directory. Must be a non-empty string and writable at startup, or the service refuses to start. |

Decision surfaces (`surface.kind`):

| Kind | Extra keys | Behaviour |
| --- | --- | --- |
| `local` | — | Decisions via this service's operator API / web queue (bundled default). |
| `http-queue` | `base_url` (required; https outside loopback), `key_env` (env var holding the queue API key, optional), `tool` (label attached to enqueued requests, default `"sekisho"`) | Requests are enqueued on an external queue API (`POST/GET {base_url}/approvals[/{id}]`); its `allow` folds to the single-use choice `once`, `deny` to `deny`. A queue failure degrades to expiry, never to an approval. Point this at a chat, watch, or phone approval queue you already run. |
| `none` | — | No surface: every request expires undecided, and the operator API refuses decisions. Demonstrates fail-closed. |

Pending state is in memory: restarting the service drops pending
requests and the gated actions are denied (PROTOCOL.md §12). The
evidence JSONL survives. The built-in store is a *minimal* ledger;
the canonical authority ledger is
[mothership](https://github.com/UMEBOSHIISAN/mothership), replaceable
behind the same protocol.

### 3. Reconcile your own repository

The reconciler compares **gate records** against GitHub's actual
state and reports both directions of mismatch. It is read-only and
never writes to GitHub. Live mode needs the `gh` CLI installed and
authenticated (`gh auth status` should pass):

```bash
python3 reconciler/reconcile.py \
  --repo your-org/your-repo \
  --records gate-records.jsonl
```

Exit codes: **0** = everything matches, **2** = mismatches found
(this is the alarm), **1** = the reconciliation itself failed (gh
error, bad input, missing file). Results are JSON on stdout; a human
summary goes to stderr.

Gate records are one JSON object per line — `operation`
(`push` / `create_pr` / `merge_pr`), `repository`, `branch`,
`head_sha`, `pr_number` (nullable), `ts` — written
*intent-before-effect* by whatever executes through your gate (your
adapter/executor; the demo agent writes sample records you can
inspect — in the demo a single process plays both the agent and the
recorder to keep the loop readable, while in a deployment the record
belongs on the authority side, where the agent cannot forge or
rewrite it; see `reconciler/README.md`). If nothing in your
deployment writes records yet, run the
reconciler's offline fixture mode first to see the output shape
(`reconciler/README.md`), and run `./reconciler/run_selftest.sh` to
watch a deliberate bypass get caught. Run the reconciler on a
schedule, outside both the agent's and the gate's environment, with
its own read-only credentials — its independence is the point.

## Why this exists

The pieces exist separately — in-process approval pauses are a
commodity, policy gateways allow or deny, one IETF draft
(`draft-lee-wimse-local-tool-call-proof-01`) specifies an external
call authority with a digest-bound single-use proof. What did not
exist as a shipped kit, as far as two independent landscape surveys
conducted for this project could find, is the combination:

1. approval authority **outside** the agent's trust domain (separate
   host / OS identity / credentials);
2. approvals **bound to a frozen action's digest** (SHA-256 over
   RFC 8785 canonical JSON) and **consumed exactly once**;
3. **fail-closed everywhere** — timeout, unreachable authority,
   malformed responses, digest mismatches, and *configuration
   errors* all end in refusal;
4. **deliberately dumb adapters** — protocol conversion, privilege
   narrowing, output normalization; no policy, no state;
5. an **independent reconciler** — the ledger is a claim, the world
   is the truth, and the difference is the alarm.

## What's in the box

| Path | What |
| --- | --- |
| `spec/PROTOCOL.md` | The protocol, frozen at v1: lifecycle (freeze → decision → consume → receipt → independent verification), digest rules with conformance vectors (`digest-vectors.json`, `jcs.py`), fail-closed rules, the restore rule, and the correspondence table with the WIMSE tool-call-proof draft. |
| `service/` | Reference approval service (Python stdlib): pending store, pluggable decision surfaces (bundled local queue; a generic http-queue surface for the chat/watch/phone queue you already run), separate ask/answer credentials, append-mode evidence log. |
| `reconciler/` | Read-only reconciler: gate records vs. the git host's actual state, both directions of mismatch, exit codes 0/2/1, config-driven multi-target runs, pagination. Ships with a self-test whose central case is a **deliberate bypass that must be detected**. |
| `adapters/` | The adapter guide (the thinness rules) and the Hermes adapter conformance notes — the reference implementation lives upstream as NousResearch/hermes-agent PRs [#164488](https://github.com/NousResearch/hermes-agent/pull/164488) / [#164489](https://github.com/NousResearch/hermes-agent/pull/164489), not as a fork here. |
| `docs/THREAT-MODEL.md` | Rubber-stamping, injection through the approval screen, normalization bugs, ledger rollback, TOCTOU, persistence-grant leaks — and what the design does and does not do about each. |
| `docs/HARDNESS.md` | Level 1 is measurement and evidence, and may not be called enforcement. Level 2 is a privilege-separated executor. Platform rulesets are a backstop on a separate axis. |
| `docs/COVERAGE.md` | The guarantee extends only to traffic that passes through the gate. A template for stating coverage per agent and per exit — including the paths that are *not* covered. |
| `examples/` | The demo loop above. |

## What this is not

- **Not the authority ledger itself.** The canonical ledger — with
  the full lifecycle and restore semantics — is
  [mothership](https://github.com/UMEBOSHIISAN/mothership). sekisho
  depends on the protocol; the ledger implementation is replaceable,
  and the reference service carries only a minimal built-in store.
- **Not an agent framework.** sekisho does not run agents; it gates
  the exits of agents that already run.
- **Not a sandbox.** At Level 1 the agent's own user can remove the
  wrapper. What they cannot do — provided the evidence log and the
  gate records live outside the agent's reach — is remove the
  evidence: the change lands in the world, the record does not
  exist, and reconciliation says so.
- **Not applicable to other people's agents.** A gate can only be
  hung on exits in environments the keeper controls.

## Troubleshooting

**The service refuses to start and mentions a credential.**
You configured no way to answer — or a way that cannot be read.
Either export the env var your `operator_token_env` names
(`SEKISHO_OPERATOR_TOKEN` in the example) in the *same shell* that
starts the service, or — loopback only — set
`"allow_unauthenticated": true` and remove both token settings.
Naming an env var that is unset or empty is a startup error, never
a silent downgrade to unauthenticated operation; the same rule
applies to the agent token, the http-queue `key_env`, and to an
`evidence_path` that is empty or unwritable.

**"…is only permitted on a loopback bind" / "conflicts with
configured tokens".** Tokenless mode is deliberately narrow:
loopback bind, no tokens configured. Fix the config to match; the
service will not negotiate.

**"unknown config keys" / "is not valid JSON".** The config key set
is closed (see the reference above). A typo is a startup refusal by
design — a gate that cannot read its own configuration must not run
degraded.

**"Address already in use".** Something already holds the port
(default 8931 for the service; the demo uses 18931). Pick another
`port` in the config, or stop the other process. In the demo this
surfaces as "service did not start".

**The demo fails at "service did not start" or "no pending request
appeared".** The demo agent could not reach the service — almost
always the port collision above. A missing `curl` lands here too:
the demo's health check polls with `curl`, so without it a healthy
service looks dead. (`curl` and `python3` are both prerequisites.)

**The reconciler exits 1 with "gh CLI not found on PATH".** Live
mode reads GitHub through the `gh` CLI. Install it and run
`gh auth login`, or use `--fixture <dir>` offline mode.

**The reconciler exits 2.** That is the tool working: something in
the world is not explained by your records (or a record never
landed). Exit 2 is the keeper's alarm, not a crash. Exit 1, by
contrast, means the reconciler itself is broken — treat the two
separately.

**A request expired even though the keeper meant to approve it.**
Expiry is fail-closed by design: no decision by the deadline means
the gate withholds approval and a cooperating client does not run
the effect. The same applies to an approval that *was* decided in
time but never consumed — consume after the deadline is refused.
An expired approval cannot be revived; freeze a fresh request.

## Standards posture

The digest construction is aligned with the WIMSE tool-call-proof
draft's Action Digest so the two can converge if the draft
progresses; conformance is not claimed. The vocabulary of CSA's AARM
category is referenced in positioning only. See `spec/PROTOCOL.md`
§9.

## Tests

```bash
python3 spec/check_vectors.py                    # digest conformance
python3 -m unittest discover -s service/tests    # 47 tests
bash reconciler/run_selftest.sh                  # incl. bypass detection
bash examples/run_demo.sh                        # the full loop
```

Expected: the vector check prints its OK line, the unit tests report
`OK` (47 tests), the self-test ends with `SELFTEST PASS`, and the
demo ends with `DEMO PASS`. These are exactly the four commands CI
runs.

## License

MIT — see `LICENSE`.
