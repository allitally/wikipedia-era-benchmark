from __future__ import annotations

import argparse
import json
from pathlib import Path

from .core import (
    ERAS,
    baseline,
    create_review_batches,
    download_dump,
    extract_candidates,
    generate_questions,
    load_candidates,
    merge_reviews,
    quality_report,
    read_jsonl,
    validate_records,
)


def _json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wiki-era", description="Build fixed-cutoff jawiki benchmarks")
    sub = parser.add_subparsers(dest="command", required=True)

    command = sub.add_parser("download", help="download a jawiki dump and create manifest.json")
    command.add_argument("--dump-date", required=True, help="Wikimedia dump snapshot, YYYYMMDD")
    command.add_argument("--output-dir", type=Path, required=True)
    command.add_argument("--url", help="override dump URL (file:// is supported for tests)")
    command.add_argument("--sha256", help="expected SHA256")

    command = sub.add_parser("extract", help="extract and score question candidates")
    command.add_argument("--dump", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--limit", type=int)

    command = sub.add_parser("generate", help="generate short-answer and four-choice questions")
    command.add_argument("--candidates", type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    command.add_argument("--per-era", type=int, default=100)
    command.add_argument("--seed", type=int, default=20261202)
    for era, default in ERAS.items():
        command.add_argument(f"--{era}-target-date", default=default, metavar="YYYY-MM-DD")

    command = sub.add_parser("validate", help="check schema invariants, leaks, and duplicates")
    command.add_argument("--dataset", type=Path, required=True)
    command.add_argument("--require-reviews", action="store_true")

    command = sub.add_parser("metrics", help="calculate quality indicators")
    command.add_argument("--dataset", type=Path, required=True)
    command.add_argument("--output", type=Path)

    command = sub.add_parser("baseline", help="evaluate deterministic trivial baselines")
    command.add_argument("--dataset", type=Path, required=True)
    command.add_argument("--seed", type=int, default=0)
    command.add_argument("--output", type=Path)

    command = sub.add_parser("review-create", help="create independent review sheets")
    command.add_argument("--dataset", type=Path, required=True)
    command.add_argument("--output-dir", type=Path, required=True)
    command.add_argument("--reviewers", nargs=2, required=True, metavar=("REVIEWER_1", "REVIEWER_2"))

    command = sub.add_parser("review-merge", help="merge two completed review sheets")
    command.add_argument("--dataset", type=Path, required=True)
    command.add_argument("--reviews", nargs=2, type=Path, required=True)
    command.add_argument("--output", type=Path, required=True)
    return parser


def _write_optional(result: dict, output: Path | None) -> None:
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _json(result)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "download":
        path = download_dump(
            args.dump_date, args.output_dir, url=args.url, expected_sha256=args.sha256
        )
        _json({"dump": str(path), "manifest": str(args.output_dir / "manifest.json")})
    elif args.command == "extract":
        count = extract_candidates(args.dump, args.output, limit=args.limit)
        _json({"candidates": count, "output": str(args.output)})
    elif args.command == "generate":
        targets = {era: getattr(args, f"{era}_target_date") for era in ERAS}
        records = generate_questions(
            load_candidates(args.candidates),
            args.output,
            per_era=args.per_era,
            seed=args.seed,
            targets=targets,
        )
        _json({"questions": len(records), "output": str(args.output), "target_dates": targets})
    elif args.command == "validate":
        records = read_jsonl(args.dataset)
        errors = validate_records(records, require_reviews=args.require_reviews)
        _json({"valid": not errors, "questions": len(records), "errors": errors})
        return 1 if errors else 0
    elif args.command == "metrics":
        _write_optional(quality_report(read_jsonl(args.dataset)), args.output)
    elif args.command == "baseline":
        _write_optional(baseline(read_jsonl(args.dataset), seed=args.seed), args.output)
    elif args.command == "review-create":
        paths = create_review_batches(read_jsonl(args.dataset), args.output_dir, args.reviewers)
        _json({"review_files": [str(path) for path in paths]})
    elif args.command == "review-merge":
        records = merge_reviews(args.dataset, args.reviews, args.output)
        _json({"questions": len(records), "output": str(args.output)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
