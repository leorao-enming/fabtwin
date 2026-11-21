"""Run the SECOM methodology audit: python scripts/secom_audit.py --data-dir <path>.

Writes evidence/secom-audit.json and prints a short markdown table. With no data present it
prints the download instructions and exits with code 2. The real SECOM data is NOT downloaded
by this project; see docs/secom-protocol.md.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from fabtwin.external import secom  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--data-dir", required=True, help="directory with secom.data and secom_labels.data"
    )
    ap.add_argument("--out", default=str(ROOT / "evidence" / "secom-audit.json"))
    args = ap.parse_args(argv)
    try:
        X, y, _ = secom.load_secom(args.data_dir)
    except FileNotFoundError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        result = secom.run_audit(X, y, progress=lambda s: print(s, file=sys.stderr))
    except secom.ProtocolHashError as exc:
        print(f"REFUSING TO RUN: {exc}", file=sys.stderr)
        return 3
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2))
    print(secom.format_markdown(result))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
