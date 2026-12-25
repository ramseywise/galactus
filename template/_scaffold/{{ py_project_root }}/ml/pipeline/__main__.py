"""`python -m ml.pipeline run|backfill`: what `make` and cron call.

Exit codes: 0 ok or ok_with_skips; 2 usage or config (model load, missing input template,
bad date); 3 one or more partitions failed; 4 a partition is locked. A process killed from
outside (137, -9) leaves `runs/<partition>/_run.json` at `running`: check it.

The partition always comes from `--date`, `--start`/`--end` or `--dates-file`. The CLI never
reads the host clock, so which day counts as "yesterday" is the caller's decision (and its
timezone's).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from ml.pipeline.core import PartitionLockedError
from ml.pipeline.runner import RunRecord, backfill, refused, run_partition
from ml.pipeline.standard import PipelineConfig, csv_loader, standard_steps

EXIT_OK, EXIT_USAGE, EXIT_FAILED, EXIT_LOCKED = 0, 2, 3, 4


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m ml.pipeline", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--model", required=True, help="model artifact path")
        p.add_argument("--input", required=True, help="CSV template, e.g. 'data/{partition}.csv'")
        p.add_argument("--out", required=True, help="output directory")
        p.add_argument("--id-column", default=None)
        p.add_argument("--passthrough", action="append", default=[])
        p.add_argument("--min-rows", type=int, required=True, help="partition row floor")
        p.add_argument("--min-drift-rows", type=int, default=200)
        p.add_argument("--ready-marker", default=None, help="e.g. 'data/{partition}._SUCCESS'")
        group = p.add_mutually_exclusive_group(required=True)
        group.add_argument("--reference", default=None, help="reference sample CSV for drift")
        group.add_argument(
            "--no-reference",
            action="store_true",
            help="explicitly skip drift (recorded as skipped)",
        )

    run = sub.add_parser("run", help="run one partition")
    common(run)
    run.add_argument("--date", required=True)
    back = sub.add_parser("backfill", help="run an inclusive date range, or --dates-file")
    common(back)
    back.add_argument("--start")
    back.add_argument("--end")
    back.add_argument("--dates-file", help="one date per line, e.g. a runs/_backfill/*.failed file")
    return parser


def _line(record: RunRecord) -> str:
    detail = " | ".join(f"{s['step']} {s['status']}" for s in record.steps)
    tail = f" | skipped steps: {record.skipped_steps}" if record.skipped_steps else ""
    err = f" | {record.error}" if record.error else ""
    return f"{record.partition} {record.status} | {detail}{tail}{err}"


def _exit_code(records: Sequence[RunRecord]) -> int:
    if any(r.status == "locked" for r in records):
        return EXIT_LOCKED
    return EXIT_FAILED if refused(records) else EXIT_OK


def _build(args: argparse.Namespace):
    from ml.api.predict import ScoringService

    if "{partition}" not in args.input:
        raise ValueError("--input must contain {partition}")
    service = ScoringService.from_artifact(args.model)
    config = PipelineConfig(
        service=service,
        input_loader=csv_loader(args.input, args.id_column),
        id_column=args.id_column,
        passthrough=args.passthrough,
        min_partition_rows=args.min_rows,
        reference_path=None if args.no_reference else Path(args.reference),
        min_drift_rows=args.min_drift_rows,
        ready_marker=args.ready_marker,
    )
    return standard_steps(config)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE
    try:
        dates: list[str] | None = None
        if args.command == "backfill":
            if args.dates_file:
                dates = [
                    ln.strip()
                    for ln in Path(args.dates_file).read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ]
            elif not (args.start and args.end):
                raise ValueError("backfill needs --start and --end, or --dates-file")
        steps = _build(args)
        if args.command == "run":
            records = [run_partition(steps, args.date, out_dir=args.out)]
        else:
            records = backfill(
                steps, args.start or "", args.end or "", out_dir=args.out, dates=dates
            )
    except PartitionLockedError as exc:
        print(f"locked: {exc}", file=sys.stderr)
        return EXIT_LOCKED
    except Exception as exc:  # noqa: BLE001 - every failure becomes a code, never a traceback
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_USAGE
    for record in records:
        print(_line(record))
    return _exit_code(records)


if __name__ == "__main__":
    raise SystemExit(main())
