# sekisho

**A checkpoint for AI agents.** Every exit stops, shows its papers,
and waits for the keeper.

An agent's exits — the pushes, merges, deletions, and sends that
change the outside world — are frozen into a canonical action,
digested, and held at a gate. Nothing passes until an approval
authority that lives **outside the agent's trust domain** has approved
that exact digest, exactly once. Whatever slips past anyway is caught
after the fact by an independent reconciler comparing the gate's
records against the world's actual state.

The claim is **detectability, not prevention** — and the threat model
is part of the product.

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

## Quickstart

```bash
bash examples/run_demo.sh
```

Runs the full loop in a temp sandbox on loopback: the reference
approval service starts, a demo agent freezes a push and waits, the
keeper approves through the operator API, the agent consumes the
approval and lands the effect — then the reconciler verifies the
record against the world, twice: clean, and with a deliberate
unrecorded merge, which it must (and does) catch.

## What's in the box

| Path | What |
| --- | --- |
| `spec/PROTOCOL.md` | The protocol, frozen at v1: lifecycle (freeze → decision → consume → receipt → independent verification), digest rules with conformance vectors (`digest-vectors.json`, `jcs.py`), fail-closed rules, the restore rule, and the correspondence table with the WIMSE tool-call-proof draft. |
| `service/` | Reference approval service (Python stdlib): pending store, pluggable decision surfaces (bundled local queue; a generic http-queue surface for the chat/watch/phone queue you already run), separate ask/answer credentials, append-only evidence. |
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
  wrapper. What they cannot do is remove the evidence: the change
  lands in the world, the record does not exist, and reconciliation
  says so.
- **Not applicable to other people's agents.** A gate can only be
  hung on exits in environments the keeper controls.

## Standards posture

The digest construction is aligned with the WIMSE tool-call-proof
draft's Action Digest so the two can converge if the draft
progresses; conformance is not claimed. The vocabulary of CSA's AARM
category is referenced in positioning only. See `spec/PROTOCOL.md`
§9.

## Tests

```bash
python3 spec/check_vectors.py                    # digest conformance
python3 -m unittest discover -s service/tests    # 19 tests
bash reconciler/run_selftest.sh                  # incl. bypass detection
bash examples/run_demo.sh                        # the full loop
```

## License

MIT — see `LICENSE`.
