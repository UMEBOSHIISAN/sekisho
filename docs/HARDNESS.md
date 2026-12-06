English | [日本語](HARDNESS.ja.md)

# Hardness levels

sekisho deployments are not equally strong, and the vocabulary
matters: calling a measurement setup a "gate" is how approval systems
get oversold. State your level when you describe a deployment.

| Level | What it is | What you may claim |
| --- | --- | --- |
| **1 — instrumented** | Adapters/wrappers route exits through the approval service; decisions, consumptions, and receipts are recorded; a reconciler compares records against the world's state. | **Measurement and evidence.** A bypass is possible — the agent's own user can remove the wrapper or use another path — but a landed bypass shows up in reconciliation. Never claim "enforcement" or "prevention" at this level. |
| **2 — privilege-separated executor** | A separate OS identity (or host) holds the credentials and performs consume + effect as one step; the agent's environment holds no usable credentials for the gated exits; the agent can only *ask*. A reference implementation of the executor half ships in `executor/`; the separation and revocation halves are deployment acts no code performs. | **Substantive blocking of the gated paths**: the agent cannot perform the effect itself, so on those paths there is no bypass *available to the agent*. Claims extend exactly as far as the credential separation actually reaches — an ungated credential left in the agent's environment voids the level for that exit. |
| **Backstop (separate axis)** | Platform-side rules the agent cannot change: git-host rulesets / branch protection, required checks, scoped tokens issued by the platform. | **Targeted enforcement** for the operations the platform mediates (e.g. merges to a protected branch). A backstop composes with either level; it is not a level of its own and does not cover exits the platform does not mediate (pushes to unprotected branches, shell commands, sends). |

## Rules that apply at every level

- **Fail-closed is not a level.** Expiry, unreachable authority,
  malformed responses, digest mismatches, and configuration errors
  end in refusal at every level (PROTOCOL.md §6).
- **Revocation is part of Level 2.** Moving a credential is not
  separation if the old credential still works: previously exposed
  credentials must be revoked and reissued, and ambient privilege
  (e.g. passwordless sudo from the agent's user to the executor's
  user) voids the separation and must be removed or the level is not
  claimed.
- **The reconciler runs at every level.** Level 2 shrinks what a
  bypass could do; it does not make detection unnecessary — records
  and world can still diverge (record-path failures, platform-side
  changes by other actors), and the divergence is the signal.
- **Level claims are per exit.** A deployment can be Level 2 for
  merges, Level 1 for pushes, and ungated for shell. `COVERAGE.md`
  is where that is written down.
