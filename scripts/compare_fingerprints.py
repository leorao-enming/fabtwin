"""Compare two fingerprint JSON files (scripts/fingerprint.py output).

Floats must agree to rel/abs 1e-9; everything else (ints, bools, strings, alarm indices,
counts, list lengths, keys) must be exactly equal. Exit code 1 on any difference.

Usage: python scripts/compare_fingerprints.py A.json B.json
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from typing import Any

REL = 1e-9
ABS = 1e-9


def diff(a: Any, b: Any, path: str = "$") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out = (
            [f"{path}: key sets differ {sorted(a.keys() ^ b.keys())}"]
            if a.keys() != b.keys()
            else []
        )
        for k in sorted(a.keys() & b.keys()):
            out += diff(a[k], b[k], f"{path}.{k}")
        return out
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f"{path}: length {len(a)} != {len(b)}"]
        return [
            d for i, (x, y) in enumerate(zip(a, b, strict=True)) for d in diff(x, y, f"{path}[{i}]")
        ]
    if isinstance(a, float) or isinstance(b, float):
        if (
            isinstance(a, (int, float))
            and isinstance(b, (int, float))
            and not isinstance(a, bool)
            and not isinstance(b, bool)
            and math.isclose(a, b, rel_tol=REL, abs_tol=ABS)
        ):
            return []
        return [f"{path}: {a!r} != {b!r}"]
    return [] if a == b and type(a) is type(b) else [f"{path}: {a!r} != {b!r}"]


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    a, b = (json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:])
    problems = diff(a, b)
    for p in problems[:50]:
        print(p)
    print(f"{len(problems)} difference(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
