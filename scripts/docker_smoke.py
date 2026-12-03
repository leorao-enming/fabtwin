"""Docker smoke test: run one small case for 2 seeds and validate its manifest.

This is the container's default command. "The container starts" proves little; this
proves the installed package can actually run a case end to end and produce evidence that
conforms to evidence/case-manifest.schema.json. Two seeds make the summary deliberately
non-citable (the run says so in its warnings); this is a plumbing check, not a result.

Usage: python scripts/docker_smoke.py [case-name]   (default: tool-chamber-comparison)
Exit code 0 = pass, 1 = failure (printed to stderr).
"""

from __future__ import annotations

import json
import sys

import jsonschema

from fabtwin.cases import REPO_ROOT, run_case

SCHEMA = REPO_ROOT / "evidence" / "case-manifest.schema.json"
SEEDS = [2000, 2001]
DEFAULT_CASE = "tool-chamber-comparison"


def main(argv: list[str]) -> int:
    case = argv[1] if len(argv) > 1 else DEFAULT_CASE
    try:
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        result = run_case(case, seeds=SEEDS, include_canonical=False)
        jsonschema.validate(instance=result.manifest, schema=schema)
        if not result.rows:
            raise RuntimeError("case produced no result rows")
        if result.manifest["case_name"] != result.name:
            raise RuntimeError("manifest case_name does not match the case that was run")
    except Exception as exc:  # any failure must make the container exit non-zero
        print(f"docker smoke FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(
        f"docker smoke OK: case={result.name} seeds={SEEDS} rows={len(result.rows)} "
        f"manifest valid (run_id={result.manifest['run_id']})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
