"""Cross-system fingerprint: a fresh run must match the stored golden baseline.

Floats compare at rel/abs 1e-9; alarm indices, counts and flags must be exactly equal.
Raw data hashes are not compared (NumPy random streams are not guaranteed across versions).
A failure means numbers moved: investigate (dependency drift? model change?) and, only if
intended, regenerate with `python scripts/fingerprint.py --write` and log it in CHANGELOG.md.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
GOLDEN = Path(__file__).parent / "golden" / "fingerprint.json"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_fingerprint_matches_golden() -> None:
    fp = _load("fingerprint")
    cmp = _load("compare_fingerprints")
    fresh = json.loads(json.dumps(fp.build_fingerprint()))
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    problems = cmp.diff(golden, fresh)
    assert not problems, "fingerprint drifted:\n" + "\n".join(problems[:30])


def test_golden_has_alarms_and_exact_fields() -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    for key, chart in golden["charts"].items():
        assert chart["n_alarms"] == len(chart["alarm_indices"]), key
    # the drifting chamber must be detected, the sibling must not be credited
    assert golden["charts"]["imr/A"]["detection"]["event_detected"] is True
