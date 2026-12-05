#!/usr/bin/env python3
"""Verify an implementation against the sekisho digest test vectors.

Recomputes the canonical form and SHA-256 digest of every positive
vector in digest-vectors.json using the reference implementation in
jcs.py and fails (exit 1) on any mismatch. The file's
``negative_vectors`` are actions the digest profile refuses (floats,
out-of-range integers, lone surrogates, a wrong key set): each must
raise instead of producing a digest. Independent implementations
should run the same vectors through their own canonicalizer instead.

This checks conformance to the sekisho digest profile (PROTOCOL.md
§2), not to RFC 8785 in general.

Usage: python3 check_vectors.py [path-to-digest-vectors.json]
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jcs import action_digest, canonicalize  # noqa: E402


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("digest-vectors.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    failures = 0
    for i, v in enumerate(data["vectors"], 1):
        canon = canonicalize(v["action"])
        digest = action_digest(v["action"])
        ok = canon == v["canonical"] and digest == v["sha256"]
        print(f"vector {i}: {'ok' if ok else 'MISMATCH'} — {v['description']}")
        if not ok:
            failures += 1
            print(f"  expected canonical: {v['canonical']}")
            print(f"  actual   canonical: {canon}")
            print(f"  expected sha256: {v['sha256']}")
            print(f"  actual   sha256: {digest}")
        # Distinctness: no two vectors may share a digest.
    digests = [v["sha256"] for v in data["vectors"]]
    if len(set(digests)) != len(digests):
        print("MISMATCH: duplicate digests across vectors")
        failures += 1
    negatives = data.get("negative_vectors", [])
    for i, v in enumerate(negatives, 1):
        try:
            action_digest(v["action"])
        except ValueError:
            print(f"negative vector {i}: ok (refused) — {v['description']}")
        else:
            failures += 1
            print(f"negative vector {i}: MISMATCH — action was accepted "
                  f"but must be refused: {v['description']}")
    total = len(digests) + len(negatives)
    print(f"{total - failures}/{total} vectors ok" if failures == 0
          else f"FAILURES: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
