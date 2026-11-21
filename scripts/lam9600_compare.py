"""Run the per-experiment SPC comparison on converted LAM 9600 data.

Writes evidence/lam9600-comparison.json and evidence/lam9600-comparison.md.
Without data it prints where to get it and exits 2 (nothing is downloaded by this project).

Usage: python scripts/lam9600_compare.py --data-dir data/lam9600 [--config path.toml]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from fabtwin.external.lam9600 import (
    DEFAULT_CONFIG,
    evaluate_all,
    load_config,
    load_data_dir,
    markdown_table,
)

ROOT = Path(__file__).resolve().parent.parent

NO_DATA = """LAM 9600 data not found in {d}.

The LAM 9600 metal etch data (Wise et al., Texas Instruments; the "Metal Etch Data" /
LAM 9600 benchmark used in the Chiang, Russell and Braatz fault-detection textbook) is
distributed by Eigenvector Research on its public datasets page. This project does not
download it: obtain the MATLAB file (commonly MACHINE_Data.mat) yourself, check its terms
of use, then run:
  python scripts/lam9600_convert.py --mat <file.mat> --out {d}
  python scripts/lam9600_compare.py --data-dir {d}
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", required=True, type=Path)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "evidence")
    a = ap.parse_args()
    cfg = load_config(a.config)
    data = load_data_dir(a.data_dir, cfg) if a.data_dir.is_dir() else []
    if not data:
        print(NO_DATA.format(d=a.data_dir), file=sys.stderr)
        return 2
    result = evaluate_all(data, cfg)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "lam9600-comparison.json").write_text(json.dumps(result, indent=2))
    md = markdown_table(result)
    (a.out_dir / "lam9600-comparison.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
