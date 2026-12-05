# Security policy

## Reporting a vulnerability

Please report suspected vulnerabilities privately through GitHub's
private vulnerability reporting (the repository's **Security** tab
→ **Report a vulnerability**). Do not open a public issue for
anything that would let an agent act without a valid, unconsumed,
in-deadline approval.

## What counts as a vulnerability here

sekisho's security claim is narrow and specific, so reports are
judged against it:

- A way for an action to take effect **without** a decision bound
  to its exact digest, or with an approval consumed twice, after
  its deadline, or recorded by someone without the operator
  credential — in the reference service or the reference client.
- A way for approval material shown to the keeper to differ from
  the action that gets approved (a binding or rendering break).
- A fail-open path: any error, timeout, or malformed input that
  ends in an approval instead of a refusal.

## What is not a vulnerability

- **A bypass the docs already describe.** Level 1 is measurement
  and evidence, not enforcement (`docs/HARDNESS.md`): an agent
  that can reach the world without going through the gate is
  *detected* by the reconciler, not prevented. That is the design,
  stated as such.
- **The reference store's append-mode evidence log.** It is
  explicitly not tamper-evident; the canonical ledger with the
  full lifecycle lives in mothership (PROTOCOL.md §11).
- **A document claiming more than the evidence supports.** That is
  a bug, and a serious one for this project — please file it with
  the "Documentation overclaim" issue template so it can be fixed
  in public.
