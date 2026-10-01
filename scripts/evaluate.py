from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.evaluation import evaluate_sync


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Text2SQL offline evaluation suite.")
    parser.add_argument(
        "--mode",
        choices=("mock", "live"),
        default="mock",
        help="Use fixture SQL (mock) or call the configured model (live). Default: mock.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        help="Optional path for the JSON report. The report is always printed to stdout.",
    )
    args = parser.parse_args()

    report = evaluate_sync(args.mode)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
