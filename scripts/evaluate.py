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
    parser.add_argument("--cases", type=Path, help="Override the query JSONL dataset.")
    parser.add_argument("--safety-cases", type=Path, help="Override the SQL safety JSONL dataset.")
    parser.add_argument("--category", action="append", help="Select a category; repeat to include more.")
    parser.add_argument("--case-id", action="append", help="Select an exact case ID; repeat as needed.")
    parser.add_argument("--limit", type=int, help="Limit selected query questions; safety cases are unchanged.")
    parser.add_argument("--concurrency", type=int, default=1, help="Concurrent generation calls (1..16; default 1).")
    parser.add_argument("--quiet", action="store_true", help="Suppress per-question progress on stderr.")
    parser.add_argument("--safety-only", action="store_true", help="Evaluate only SQL guard policies, without model calls; mode must be mock.")
    args = parser.parse_args()

    options = {
        "categories": args.category, "case_ids": args.case_id,
        "limit": args.limit, "concurrency": args.concurrency,
        "progress": None if args.quiet else lambda message: print(message, file=sys.stderr, flush=True),
        "safety_only": args.safety_only,
    }
    if args.cases:
        options["cases_path"] = args.cases
    if args.safety_cases:
        options["safety_cases_path"] = args.safety_cases
    try:
        report = evaluate_sync(args.mode, **options)
    except (OSError, TypeError, ValueError) as exc:
        print(f"Evaluation configuration error: {exc}", file=sys.stderr)
        return 2
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
