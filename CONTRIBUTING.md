# Contributing

Contributions are welcome. This project has one unusual rule that
shapes everything else:

## Claims never exceed evidence

Every public claim in this repo — README, docs, spec — must be
backed by a command a reader can run, and scoped to what that
command actually proves. The register is `docs/CLAIMS.md`; if your
change adds or alters a claim, update the register in the same
pull request. If you find a claim that outruns its evidence, that
is a bug: file it with the "Documentation overclaim" template.

Practical consequences:

- **EN/JA parity.** `README.md`, `spec/PROTOCOL.md`, the `docs/`
  files, and the adapter guide exist in English and Japanese.
  Any text change lands in both. `python3 scripts/check_parity.py`
  checks heading parity, test-count freshness, and the Python 3.9
  floor.
- **Tests stay green, and new behaviour ships with tests.** The
  four CI commands are listed in the README's Tests section; the
  client suite and the parity script are run locally until they
  are wired into CI.
- **Standard library only.** No new runtime dependencies.

## Refused by design

Pull requests in these directions will be declined, however well
implemented, because they weaken the approval model itself:

- auto-approval of any class of action, risk-based or otherwise;
- sticky, standing, or pre-emptive approvals as a default
  (persistent choices exist in the protocol only as an explicit
  deployment opt-in, off by default);
- loosening the binding (approving a class, a pattern, or a
  description other than the exact frozen action);
- making any failure mode end in an approval.

If you need one of those, you need a different tool — the threat
model (`docs/THREAT-MODEL.md`) explains why they are out.
