"""Convert the LAM 9600 metal-etch .mat file to one tidy CSV per experiment.

The .mat file must be obtained by the project owner (see scripts/lam9600_compare.py for
where); this repository never downloads it. The exact variable names in the real file are
not known to this code: the layout is introspected and, if it does not match the documented
assumption, the error lists the variables found. Override with dotted paths if needed.

Usage:
  python scripts/lam9600_convert.py --mat MACHINE_Data.mat --out data/lam9600
  python scripts/lam9600_convert.py --mat f.mat --out d --wafers LAMDATA.calibration,LAMDATA.test \
      --labels ... --experiments ...
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from fabtwin.external.lam9600 import Lam9600LayoutError, convert_mat


def _split(v: str | None) -> list[str] | None:
    return [x for x in v.split(",") if x] if v else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--mat", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--wafers", help="comma-separated dotted paths of wafer cell arrays")
    ap.add_argument("--labels", help="comma-separated dotted paths of label vectors")
    ap.add_argument("--experiments", help="comma-separated dotted paths of experiment vectors")
    a = ap.parse_args()
    if not a.mat.is_file():
        print(f"error: {a.mat} not found", file=sys.stderr)
        return 2
    try:
        written = convert_mat(
            a.mat,
            a.out,
            wafers=_split(a.wafers),
            labels=_split(a.labels),
            experiments=_split(a.experiments),
        )
    except Lam9600LayoutError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for e, p in written.items():
        print(f"experiment {e}: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
