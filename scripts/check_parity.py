#!/usr/bin/env python3
"""Repository consistency checks (B23).

Three mechanical checks, all offline and stdlib-only:

1. EN/JA heading parity — every translated document pair must have
   the same sequence of heading levels, so a section added to one
   language cannot silently go missing in the other.
2. Test-count claims — the counts the READMEs state ("58 tests",
   "58 件") must match the suites' real counts, so the numbers
   cannot go stale the way they did before.
3. Python 3.9 support — the README claims Python 3.9 or newer.
   Every source file must parse under the 3.9 grammar, and any file
   using `X | Y` annotations must defer them with
   `from __future__ import annotations` (on 3.9 they are otherwise
   evaluated at definition time and raise).

Run:  python3 scripts/check_parity.py
Exit: 0 when all checks pass, 1 otherwise.
"""
import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PAIRS = [
    ("README.md", "README.ja.md"),
    ("spec/PROTOCOL.md", "spec/PROTOCOL.ja.md"),
    ("docs/THREAT-MODEL.md", "docs/THREAT-MODEL.ja.md"),
    ("docs/HARDNESS.md", "docs/HARDNESS.ja.md"),
    ("docs/COVERAGE.md", "docs/COVERAGE.ja.md"),
    ("docs/CLAIMS.md", "docs/CLAIMS.ja.md"),
    ("docs/POSITIONING.md", "docs/POSITIONING.ja.md"),
    ("adapters/ADAPTER-GUIDE.md", "adapters/ADAPTER-GUIDE.ja.md"),
    ("bridge/README.md", "bridge/README.ja.md"),
    ("conformance/README.md", "conformance/README.ja.md"),
    ("executor/README.md", "executor/README.ja.md"),
    ("adapters/webhook/README.md", "adapters/webhook/README.ja.md"),
    ("adapters/PATTERNS.md", "adapters/PATTERNS.ja.md"),
    ("examples/scheduled-reconcile.md",
     "examples/scheduled-reconcile.ja.md"),
]

SUITES = {
    "service": ROOT / "service" / "tests",
    "client": ROOT / "client" / "tests",
    "bridge": ROOT / "bridge" / "tests",
    "examples": ROOT / "examples" / "tests",
    "executor": ROOT / "executor" / "tests",
    "adapters": ROOT / "adapters" / "webhook" / "tests",
}

COUNT_FILES = ["README.md", "README.ja.md", "service/README.md"]

UNION_ANNOTATION = re.compile(r"(->|:)\s*[\w\.\[\], ]*\|")


def heading_levels(path):
    levels = []
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,6})\s", line)
        if m:
            levels.append(len(m.group(1)))
    return levels


def suite_count(path):
    loader = unittest.TestLoader()
    suite = loader.discover(str(path), top_level_dir=str(path))
    return suite.countTestCases()


def main():
    failures = []

    for en, ja in PAIRS:
        en_levels = heading_levels(ROOT / en)
        ja_levels = heading_levels(ROOT / ja)
        if en_levels != ja_levels:
            failures.append(
                f"heading parity: {en} has {len(en_levels)} headings "
                f"{en_levels}, {ja} has {len(ja_levels)} {ja_levels}")

    counts = {name: suite_count(path) for name, path in SUITES.items()}
    known = set(counts.values())
    for rel in COUNT_FILES:
        text = (ROOT / rel).read_text(encoding="utf-8")
        for m in re.finditer(r"(\d+)\s+tests", text):
            if int(m.group(1)) not in known:
                failures.append(
                    f"test count: {rel} claims {m.group(1)} tests; "
                    f"suites are {counts}")
        for m in re.finditer(r"`OK`（(\d+)\s*件）", text):
            if int(m.group(1)) not in known:
                failures.append(
                    f"test count: {rel} claims {m.group(1)} 件; "
                    f"suites are {counts}")

    py_files = sorted(p for p in ROOT.rglob("*.py")
                      if ".git" not in p.parts)
    for path in py_files:
        source = path.read_text(encoding="utf-8")
        try:
            ast.parse(source, filename=str(path),
                      feature_version=(3, 9))
        except SyntaxError as exc:
            failures.append(
                f"python 3.9 grammar: {path.relative_to(ROOT)}: {exc}")
            continue
        if ("from __future__ import annotations" not in source
                and any(UNION_ANNOTATION.search(line)
                        for line in source.splitlines()
                        if line.strip().startswith(("def ", "    def ")) or " -> " in line)):
            failures.append(
                f"python 3.9 annotations: {path.relative_to(ROOT)} uses "
                f"`X | Y` annotations without the future import")

    if failures:
        for failure in failures:
            print("FAIL:", failure)
        return 1
    print(f"parity ok: {len(PAIRS)} EN/JA pairs, test counts {counts}, "
          f"{len(py_files)} files parse as Python 3.9")
    return 0


if __name__ == "__main__":
    sys.exit(main())
