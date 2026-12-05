#!/usr/bin/env python3
"""Hash chain for the sekisho evidence log.

Every evidence line the reference approval service writes carries
three extra fields:

- ``seq``   — the line's index in the file, starting at 0;
- ``prev``  — the ``chain`` value of the previous line (64 zero
  characters for the first line);
- ``chain`` — SHA-256 over the RFC 8785 (JCS) canonical form of
  ``{"seq": n, "prev": prev, "entry": <the line without the three
  chain fields>}``.

Verification replays the file in order and recomputes every link.
That detects, after the fact:

- an edited line (its own link no longer recomputes, and every
  later link disagrees with its recorded ``prev``);
- a deleted or inserted line (the ``seq`` sequence and the
  ``prev`` linkage break);
- a reordering of lines.

It does **not**, by itself, detect:

- **tail truncation** — a shortened log is a valid chain prefix.
  Truncation is detectable only against a chain head (the last
  line's ``seq`` + ``chain``) recorded somewhere outside the log;
  verifiers expose the head for exactly that purpose
  (PROTOCOL.md §11's external anchor);
- **wholesale replacement** — an attacker who can rewrite the
  whole file can also re-chain it. The chain makes tampering
  *detectable against an anchor*, it does not make the file
  tamper-proof; the log's placement outside the agent's reach is
  still the primary protection.

A line without the chain fields is a broken chain for any log this
module verifies: logs written before chaining existed are not
silently accepted as verifiable — rotate them (archive the old
file, start a new one) rather than appending to them.

Stdlib only; canonicalization is `jcs.py` from this directory.
"""

import hashlib

import jcs as _jcs

GENESIS = "0" * 64
_CHAIN_FIELDS = ("seq", "prev", "chain")


class ChainError(Exception):
    """The evidence chain is broken, incomplete, or absent."""


def entry_of(line: dict) -> dict:
    """The line with the chain fields removed — the chained content."""
    return {k: v for k, v in line.items() if k not in _CHAIN_FIELDS}


def chain_value(seq: int, prev: str, entry: dict) -> str:
    payload = {"seq": seq, "prev": prev, "entry": entry}
    canonical = _jcs.canonicalize(payload)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def chain_line(entry: dict, seq: int, prev: str) -> dict:
    """Return a new line dict: the entry plus its chain fields."""
    line = dict(entry)
    line["seq"] = seq
    line["prev"] = prev
    line["chain"] = chain_value(seq, prev, entry_of(line))
    return line


def verify_entries(entries, source: str = "evidence") -> str:
    """Verify a parsed evidence log (a list of line objects, in file
    order). Returns the chain head (the last line's ``chain`` value,
    or GENESIS for an empty log). Raises ChainError naming the first
    broken line."""
    prev = GENESIS
    for i, line in enumerate(entries):
        where = f"{source}:{i + 1}"
        if not isinstance(line, dict):
            raise ChainError(f"{where}: evidence line is not a JSON object")
        seq, recorded_prev, recorded_chain = (
            line.get("seq"), line.get("prev"), line.get("chain"))
        if type(seq) is not int or not isinstance(recorded_prev, str) \
                or not isinstance(recorded_chain, str):
            raise ChainError(
                f"{where}: evidence line carries no hash chain "
                "(seq/prev/chain missing or mistyped) — an unchained "
                "log is not verifiable; rotate it instead of trusting it")
        if seq != i:
            raise ChainError(
                f"{where}: chain sequence is {seq}, expected {i} "
                "(a line was deleted, inserted, or reordered)")
        if recorded_prev != prev:
            raise ChainError(
                f"{where}: chain prev does not match the previous "
                "line's chain (the log was edited or reordered)")
        try:
            computed = chain_value(seq, prev, entry_of(line))
        except ValueError as e:
            raise ChainError(f"{where}: entry cannot be canonicalized: {e}")
        if computed != recorded_chain:
            raise ChainError(
                f"{where}: chain hash mismatch (the line was edited "
                "after it was written)")
        prev = recorded_chain
    return prev
