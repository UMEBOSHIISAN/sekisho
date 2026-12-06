English | [日本語](README.ja.md)

# sekisho

<p align="center">
  <img src="docs/assets/logo-main.webp" alt="sekisho — a checkpoint for AI agents" width="420">
</p>

<p align="center">
  <a href="https://github.com/UMEBOSHIISAN/sekisho/actions/workflows/ci.yml"><img src="https://github.com/UMEBOSHIISAN/sekisho/actions/workflows/ci.yml/badge.svg" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
</p>

**A checkpoint for AI agents.** Before an agent may do anything
that changes the outside world — push code, merge a pull request,
delete files, send a message — it has to stop at a gate, say
exactly what it is about to do, and wait. A human then approves
that exact action — or stops it — before it takes effect on
that path. The agent cannot approve itself.

Nothing on the gated path goes ahead until an **approval
authority** — a service that lives **outside the agent's trust
domain** (a different host, OS identity, or credentials, so the
agent cannot approve its own actions) — has approved one exact
written-down description of the action, called its *digest*,
exactly once. And whatever slips past the gate anyway can be
detected afterwards — within the reconciler's coverage — by an
independent **reconciler**: a separate checker that compares
what the gate recorded against what actually happened in the
world.

The claim is **detectability, not prevention** — and the threat model
is part of the product.

<p align="center">
  <img src="docs/assets/diagram.svg" alt="The traveler (the agent) freezes an action at the gate; the keeper decides from outside the agent's trust domain; the reconciler compares the gate's records against the world's actual state." width="900">
</p>

## Concepts in 60 seconds

**In one sentence:** an agent must stop before it changes the
outside world, show exactly what it is about to do, and wait for
someone outside its control to approve that exact thing — and
afterwards, an independent checker compares what happened against
what was approved.

Three roles, and one helper:

- **Traveler** — the agent. Untrusted: it may be compromised,
  prompt-injected, or simply wrong. It holds no approval keys.
- **Gate** — the checkpoint mechanism at the exit. It does not
  judge; it makes judgment unavoidable by stopping the action and
  asking.
- **Keeper** — the human (or an authority the human configured)
  who decides. The only role that can say "pass" or "stop".
- **Adapter** — the small piece of code inside the agent's world
  that stops at the gate and asks on the agent's behalf. It holds
  no keys and makes no decisions; it only translates.

"Outside the agent's control" has a precise form here: the
**trust domain** is everything the agent itself can reach or
change. The approval authority lives outside it, so the agent
cannot approve itself or rewrite the decision record.

Five words this repo uses precisely:

- **Freeze** — write an action down in full, fixed detail (which
  repository, which branch, which exact commit) *before* doing it,
  so the thing that gets approved is the thing that runs.
- **Digest** — a fingerprint of the frozen action: a SHA-256 hash
  of the action written in a standard form. Change any detail and
  the fingerprint changes, so an approval issued for one digest
  cannot be spent on a different action.
- **Consume** — spend an approval. The moment an action is
  allowed to run, its approval is marked used — before the action
  runs — and it can never be used again.
- **Reconciler** — a separate, read-only checker that later
  compares the gate's records against the world's actual state,
  and reports anything that happened with no matching approval
  (and anything approved that never happened).
- **Fail-closed** — when anything goes wrong (no answer in time,
  the authority is down, the fingerprints don't match, the
  configuration is broken), the answer is "no" and the action does
  not run. The service and the reference client in this repo are
  built to that rule: on the paths they cover, they never fail
  open.

The lifecycle of one gated action is one line:

```
freeze → decision → consume → effect → receipt → verification
```

The adapter **freezes** the action and computes its digest —
SHA-256 over RFC 8785 canonical JSON, a standard way of writing
JSON so that the same action always produces the same bytes. The
keeper's **decision** approves or refuses that digest, and is
recorded exactly once. The executor **consumes** the approval
exactly once, *before* the effect runs (intent before effect), and
records a **receipt** saying what happened. An independent
**verification** — reading the world back, and the reconciler — is
the only thing that completes the lifecycle; a receipt alone never
does. ("Exactly once" is scoped precisely in PROTOCOL.md §3:
within the approval service's process lifetime, for clients that
call consume; the restore rule in §11 is what keeps a restart or
a restored backup from reviving a spent approval in a full
deployment.)

Hardness is stated, not implied (see `docs/HARDNESS.md`): **Level 1**
is measurement and evidence — a bypass is possible, and shows up in
reconciliation; it is never called enforcement. **Level 2** adds a
privilege-separated executor that holds the credentials, so the agent
cannot perform the effect itself. The guarantee extends **only to
traffic that passes through the gate** (`docs/COVERAGE.md`).

## Walkthrough: what happens when an agent tries to push

The demo in the Quickstart below runs exactly this loop. Here it
is slowly, for one `git push`:

1. **The agent reaches the exit.** Its adapter intercepts the
   push: repository `example-org/example-repo`, branch
   `feature/demo`, head commit `abc123…`, not a force push.
2. **Freeze.** The adapter writes those facts down as the action —
   `{"method": "git", "name": "push", "arguments": {…}}` — and
   computes the digest. From here on, *this* push is the only one
   that can be approved; change the branch or the commit and it is
   a different action with a different digest.
3. **Ask.** The adapter sends the frozen action to the approval
   service and waits. Nothing has happened in the world yet — the
   push has not run. The request carries a deadline (120 seconds
   in the demo) and the choices on offer: `once` or `deny`.
4. **Decide.** The request shows up on the keeper's decision
   surface, rendered from the frozen fields — repository, branch,
   head SHA — not from anything the agent wrote about itself. The
   keeper picks `once` (approve this one execution) or `deny`. The
   decision is tied to the request and its digest, and can be
   recorded exactly once.
5. **Consume.** The adapter hears the decision and spends the
   approval. The spending — and the gate record the reconciler
   will later check — is written down *before* the push runs, so a
   crash cannot leave an approval half-spent and reusable. (In a
   real deployment the gate record is written on the authority
   side, where the agent cannot forge or rewrite it.)
6. **Effect.** The push runs, exactly as frozen. The branch lands
   at the frozen head SHA.
7. **Receipt.** The executor records the outcome — success,
   failure, or unknown — tied to the same action and digest.
8. **Verification.** Later, the reconciler compares the record
   against GitHub's actual state. This push is explained, so it
   matches. A push with no record would be flagged as an unmatched
   change: the alarm, working as intended.

Two ways this ends with nothing happening — both are the design
working, not failing:

- **Nobody decides in time.** The request expires at its deadline
  and the push never runs. An expired approval cannot be revived;
  the agent must freeze and ask again.
- **The keeper denies — or the service is unreachable, or the
  digest doesn't match.** The push never runs. A refusal and a
  failure are recorded as different things, because they have
  different fixes.

## Quickstart

Prerequisites: `git`, `bash`, `curl`, and Python 3 (3.9 or newer —
every source file is grammar-checked against Python 3.9 by
`scripts/check_parity.py`; CI runs 3.12). Everything in this repo is Python standard library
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

One honesty note: in the demo a single process plays both the
agent and the recorder — the gate record the reconciler checks was
written by the demo agent itself, so this step shows the *shape*
of the loop, not its trust placement. In a deployment the record
is written on the authority side, where the agent cannot forge or
rewrite it (§4 below, and `reconciler/README.md`).

<details>
<summary>Full demo transcript (captured 2026-12-06)</summary>

```console
$ bash examples/run_demo.sh
--- 1. start the approval service ---
service up on 127.0.0.1:18931
--- 2. the agent freezes a push and asks ---
--- 3. the keeper decides (operator API) ---
pending request demo-78b780e97da3af78 (digest 9e4413cfb58a893a…)
keeper approved this one execution
--- 4. the agent consumes and lands the effect ---
request demo-78b780e97da3af78 submitted, digest 9e4413cfb58a893a…, waiting…
decided: once by demo-keeper
approval consumed (exactly once)
effect landed: feature/demo at 3d1a90d5f89e… (gate record written first)
--- 5. reconcile: the landed push is explained (exit 0) ---
reconcile example-org/example-repo: 1 gate records, 1 branch heads, 0 merged PRs -> 0 unmatched GitHub change(s), 0 unlanded gate record(s)
--- 6. reconcile: an unrecorded merge MUST be detected (exit 2) ---
reconcile example-org/example-repo: 1 gate records, 1 branch heads, 1 merged PRs -> 1 unmatched GitHub change(s), 0 unlanded gate record(s)
  UNMATCHED merged PR #99 (head 999999999999…, merged 2026-01-05T11:00:00Z)
DEMO PASS: freeze -> approve -> execute -> reconcile, and the planted bypass was caught
```

</details>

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

### 2. Your first approval, click by click

Step 1 started the service with the bundled `local` decision
surface. Here is what deciding looks like from the keeper's chair,
using the demo agent as the agent that asks. (This walkthrough
uses the demo's illustrative tokens so both terminals share them;
for anything real, go back to the random tokens in step 1.)

1. In terminal 1, start the service as in step 1, but with the
   demo tokens. (If the service from step 1 is still running, stop
   it first with Ctrl-C — one service per port.)

   ```bash
   cd service
   export SEKISHO_AGENT_TOKEN="demo-agent-token"
   export SEKISHO_OPERATOR_TOKEN="demo-operator-token"
   cp config.example.json config.json
   python3 server.py --config config.json
   ```

   Leave it running in the foreground.

2. Open `http://127.0.0.1:8931/ui` in a browser. The page heading
   reads "sekisho checkpoint", and it asks for an operator token.

3. Type `demo-operator-token` into the **Operator token** field
   and click **Load pending**. The page answers "No pending
   requests." — the gate is up, and nobody is waiting yet.

4. In terminal 2, from the repository root, ask as the agent:

   ```bash
   python3 examples/demo_agent.py run \
     --endpoint http://127.0.0.1:8931 \
     --token "demo-agent-token" \
     --sandbox /tmp/sekisho-sandbox \
     --records /tmp/sekisho-gate-records.jsonl
   ```

   It prints `request demo-… submitted, digest …, waiting…` and
   waits. The push has *not* happened.

5. Back in the browser, click **Load pending** again. The waiting
   request appears as a box showing the frozen action as JSON — a
   `git push` of branch `feature/demo` at a fixed head SHA, with
   `force: false` — its digest, its deadline, and one button per
   choice on offer: **once** and **deny**.

6. Click **once**. The decision is recorded — this exact action,
   one single time — and the box disappears when the list reloads.
   A recorded decision cannot be edited or recorded twice; to
   change the outcome, the action would have to be frozen and
   asked again as a new request. (Clicking **deny** instead
   refuses it, and the agent reports that the push does not
   happen.)

7. Watch terminal 2: the agent sees the decision, consumes the
   approval, writes its gate record, and only then lands the
   effect — it prints `effect landed: feature/demo at …`, and a
   `pushed.txt` file appears in `/tmp/sekisho-sandbox`.

The demo agent waits about 60 seconds for a decision, so have the
page open before step 4. If it gives up first, your click is still
recorded — run the agent again and it picks the decision up, as
long as the request itself (120 seconds) has not expired. And if
nobody clicks at all, the request expires and the agent reports
`no decision arrived: the push does NOT happen (fail-closed)`.

### 3. Configuration reference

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
| `allow_persistent_choices` | `false` | Requests offering the persistent choices `session`/`always` are refused at intake (400) unless this opt-in is set: a stored grant re-used later bypasses the authority (PROTOCOL.md §4). Independently of this setting, the keeper can always record `deny`, even if the agent did not offer it. |
| `require_bound_action` | `false` | When `true`, free-form (host-bound) requests are refused at intake (400): the deployment accepts only approvals the service can verify against the frozen action itself. |
| `surface` | `{"kind": "local"}` | Where decisions come from; see below. |
| `evidence_path` | `"evidence.jsonl"` | Evidence log (append-mode, hash-chained — see `service/README.md`), relative to the service's working directory. Must be a non-empty string and writable at startup, and an existing log's chain must verify, or the service refuses to start. |

Decision surfaces (`surface.kind`):

| Kind | Extra keys | Behaviour |
| --- | --- | --- |
| `local` | — | Decisions via this service's operator API / web queue (bundled default). |
| `http-queue` | `base_url` (required; https outside loopback), `key_env` (env var holding the queue API key, optional), `tool` (label attached to enqueued requests, default `"sekisho"`) | Requests are enqueued on an external queue API (`POST/GET {base_url}/approvals[/{id}]`); its `allow` folds to the single-use choice `once`, `deny` to `deny`. A queue failure degrades to expiry, never to an approval. Approval material that does not fit the queue's fields is never truncated to fit — the request is not enqueued and expires undecided. Point this at a chat, watch, or phone approval queue you already run. |
| `none` | — | No surface: every request expires undecided, and the operator API refuses decisions. Demonstrates fail-closed. |

Pending state is in memory: restarting the service drops pending
requests and the gated actions are denied (PROTOCOL.md §12). The
evidence JSONL survives. The built-in store is a *minimal* ledger;
the canonical authority ledger is
[mothership](https://github.com/UMEBOSHIISAN/mothership), replaceable
behind the same protocol.

### 4. Reconcile your own repository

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

If your gate is the reference approval service, the records do not
have to be written by the executor at all: the **evidence bridge**
(`bridge/`) runs on the authority side and derives them from the
service's own evidence log — one record per consumed approval, the
frozen action re-verified against the recorded digest first (see
`bridge/README.md`).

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
| `service/` | Reference approval service (Python stdlib): pending store, pluggable decision surfaces (bundled local queue; a generic http-queue surface for the chat/watch/phone queue you already run), separate ask/answer credentials, hash-chained evidence log, authority-side rendering of approval material. |
| `client/` | Hardened reference client (Python stdlib): the adapter guide's checklist as runnable code — echo and (status, body) pairing checks, redirect refusal, response caps, explicit credential failure — plus `run_gated`, the whole freeze → ask → consume → effect loop around one call. |
| `bridge/` | Evidence bridge: derives gate records from the approval service's evidence log on the authority side — one record per consumed approval, the frozen action re-verified against its recorded digest, the evidence chain verified before anything is derived, all-or-nothing fail-closed export. |
| `executor/` | Level 2 reference executor: holds the service credential, consumes an approval and executes exactly the bound action as one step (argv-only effects, no shell anywhere), and writes its own hash-chained execution log linked to the evidence by request ID and digest. Its README carries its own threat model — the code is the reference; the privilege separation that makes a deployment Level 2 is an operator act the code cannot perform for itself. |
| `reconciler/` | Read-only reconciler: gate records vs. the git host's actual state, both directions of mismatch, an ancestry-aware superseded classification, `gh` and `git ls-remote` providers, exit codes 0/2/1, config-driven multi-target runs, pagination. Ships with a self-test whose central case is a **deliberate bypass that must be detected**. |
| `conformance/` | Black-box conformance kit: point it at *your* approval service and it checks the protocol's wire contract (digest binding, single-use consume, fail-closed ordering, expiry). Passes the reference service; fails the bundled deliberately-broken fixture. |
| `adapters/` | The adapter guide (the thinness rules), the Hermes adapter conformance notes — the reference implementation lives upstream as NousResearch/hermes-agent PRs [#164488](https://github.com/NousResearch/hermes-agent/pull/164488) / [#164489](https://github.com/NousResearch/hermes-agent/pull/164489), not as a fork here — a generic HTTP tool-call adapter tested end to end against the reference service (`webhook/`), and per-stack shapes for other hosts (`PATTERNS.md`), labelled patterns, not integrations. |
| `docs/THREAT-MODEL.md` | Rubber-stamping, injection through the approval screen, normalization bugs, ledger rollback, TOCTOU, persistence-grant leaks — and what the design does and does not do about each. |
| `docs/HARDNESS.md` | Level 1 is measurement and evidence, and may not be called enforcement. Level 2 is a privilege-separated executor. Platform rulesets are a backstop on a separate axis. |
| `docs/COVERAGE.md` | The guarantee extends only to traffic that passes through the gate. A template for stating coverage per agent and per exit — including the paths that are *not* covered. |
| `docs/CLAIMS.md` | The claims register: every public claim this repo makes, the evidence command that backs it, and the scope it holds in. |
| `docs/POSITIONING.md` | An honest comparison with the closest existing work — every row as documented by its makers, including where sekisho is weaker. |
| `examples/` | The demo loop above, a wrapper that gates an arbitrary shell command (`sekisho_run.py`), and a scheduled-reconciliation template (systemd / cron). |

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

CI runs these:

```bash
python3 spec/check_vectors.py                    # digest-profile conformance
python3 -m unittest discover -s service/tests    # 79 tests
python3 -m unittest discover -s client/tests     # reference client, 10 tests
python3 -m unittest discover -s bridge/tests     # evidence bridge, 30 tests
bash reconciler/run_selftest.sh                  # incl. bypass detection
bash examples/run_demo.sh                        # the full loop
python3 -m unittest discover -s examples/tests   # shell wrapper, 7 tests
bash conformance/run_selftest.sh                 # kit passes reference, fails broken fixture
python3 scripts/check_parity.py                  # EN/JA parity, test counts, Python 3.9 grammar
```

Expected: the vector check ends with `14/14 vectors ok` (8 positive,
6 negative), the unit tests report `OK` (79 tests), the self-test
ends with `SELFTEST PASS`, and the demo ends with `DEMO PASS`.

Two suites are not yet wired into CI:

```bash
python3 -m unittest discover -s executor/tests          # reference executor, 13 tests
python3 -m unittest discover -s adapters/webhook/tests  # webhook adapter, 6 tests
```

## License

MIT — see `LICENSE`.
