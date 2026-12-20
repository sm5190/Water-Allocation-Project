"""`walloc` command line.

Exit codes: 0 success, 1 validation failed or export blocked, 2 usage/input error.
`walloc db load` also uses 1 for a rejected snapshot and 3 for an unknown commit outcome.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from water_alloc.canonical import pretty_json
from water_alloc.contracts.model import Kind
from water_alloc.db.limits import DEFAULT_LOCK_TIMEOUT_MS, MAX_LOCK_TIMEOUT_MS, check_lock_timeout
from water_alloc.export.csv_writer import (
    AbsentDatasetError,
    ExportBlockedError,
    KindMismatchError,
    UnknownSheetError,
    export_selection,
    select_for_export,
    write_export,
)
from water_alloc.export.publish import publish_files
from water_alloc.legacy_import.pipeline import (
    PipelineError,
    run_import,
    validate_file,
    verify_staging,
)
from water_alloc.legacy_import.reader import EncodingRejectedError, normalize_encoding_name
from water_alloc.legacy_import.reconcile import reconcile
from water_alloc.legacy_import.stager import InputSpec

KINDS = [kind.value for kind in Kind]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="walloc", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    imp = sub.add_parser("import", help="stage legacy workbook CSV exports (offline)")
    imp.add_argument(
        "--input",
        nargs=3,
        action="append",
        required=True,
        metavar=("KIND", "SHEET", "PATH"),
        help=f"KIND is one of {KINDS}; SHEET is the workbook sheet name; repeatable",
    )
    imp.add_argument(
        "--encoding",
        nargs=2,
        action="append",
        default=[],
        metavar=("SHEET", "ENCODING"),
        help="per-sheet encoding: auto (default: BOM or strict UTF-8), utf-8, utf-8-sig, cp1252",
    )
    imp.add_argument(
        "--date-format",
        metavar="FORMAT",
        help="declared legacy date format for every input, e.g. %%m/%%d/%%Y (default: ISO only)",
    )
    imp.add_argument(
        "--sheet-date-format",
        nargs=2,
        action="append",
        default=[],
        metavar=("SHEET", "FORMAT"),
        help="per-sheet legacy date format; overrides --date-format",
    )
    imp.add_argument("--out", required=True, type=Path, help="output directory")
    imp.add_argument("--overwrite", action="store_true", help="replace a different batch in --out")

    val = sub.add_parser("validate", help="strict validation of a newly generated export")
    val.add_argument("--kind", required=True, choices=KINDS)
    val.add_argument("--encoding", default="auto")
    val.add_argument("path", type=Path)

    exp = sub.add_parser("export", help="deterministic CSV export from a staging directory")
    exp.add_argument("--staging", required=True, type=Path)
    exp.add_argument("--kind", required=True, choices=KINDS)
    exp.add_argument("--sheet", help="export one sheet only")
    exp.add_argument("--out", required=True, type=Path)
    exp.add_argument(
        "--legacy-snapshot",
        action="store_true",
        help="export staged legacy rows as-is without the strict gate (report still written)",
    )
    exp.add_argument("--bom", action="store_true", help="prefix a UTF-8 byte order mark")

    rec = sub.add_parser("reconcile", help="propose matches between two import outputs")
    rec.add_argument("--old", required=True, type=Path)
    rec.add_argument("--new", required=True, type=Path)
    rec.add_argument("--out", required=True, type=Path)

    _add_db_parser(sub)
    return parser


def _lock_timeout(text: str) -> int:
    try:
        return check_lock_timeout(int(text))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _add_db_parser(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],  # pyright: ignore[reportPrivateUsage]
) -> None:
    """`walloc db ...` (M1a). Needs the optional db extra; parsing it imports nothing."""
    db = sub.add_parser(
        "db",
        help="PostgreSQL storage (M1a; needs the db extra)",
        description="Database URLs are read from environment variables only "
        "(WA_DATABASE_URL for loads, WA_DB_OWNER_URL for migrations); never pass them "
        "as arguments.",
    )
    dbsub = db.add_subparsers(dest="db_command", required=True)
    mig = dbsub.add_parser("migrate", help="apply or inspect schema migrations (owner role)")
    mig.add_argument("--url-env", default="WA_DB_OWNER_URL", help="variable holding the URL")
    group = mig.add_mutually_exclusive_group()
    group.add_argument("--upgrade", metavar="REV", default=None, help="upgrade to REV (head)")
    group.add_argument("--downgrade", metavar="REV", help="downgrade to REV (disposable DBs)")
    group.add_argument("--check", action="store_true", help="fail if the schema has drifted")
    group.add_argument("--current", action="store_true", help="print the current revision")
    mig.add_argument(
        "--allow-data-loss",
        action="store_true",
        help="let a downgrade drop tables that hold rows (disposable databases only)",
    )
    load = dbsub.add_parser("load", help="load a verified M0 staging directory")
    load.add_argument("--staging", required=True, type=Path)
    load.add_argument(
        "--actor",
        required=True,
        help="self-declared actor label (stored as unauthenticated; never inferred)",
    )
    load.add_argument("--label", help="optional source label stored with the attempt")
    load.add_argument("--url-env", default="WA_DATABASE_URL")
    load.add_argument(
        "--lock-timeout-ms",
        type=_lock_timeout,
        default=DEFAULT_LOCK_TIMEOUT_MS,
        help=f"bounded wait for the batch lock, 1..{MAX_LOCK_TIMEOUT_MS} ms (default %(default)s)",
    )
    show = dbsub.add_parser("show", help="summarize a loaded batch")
    show.add_argument("batch_id")
    show.add_argument("--url-env", default="WA_DATABASE_URL")
    attempt = dbsub.add_parser("attempt", help="look up one load attempt (recovery)")
    attempt.add_argument("attempt_id")
    attempt.add_argument("--url-env", default="WA_DATABASE_URL")


def _emit(value: object) -> None:
    """Write JSON as UTF-8 bytes regardless of the console code page."""
    sys.stdout.flush()
    sys.stdout.buffer.write(pretty_json(value).encode("utf-8"))
    sys.stdout.buffer.flush()


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    raw_argv = list(sys.argv if argv is None else ["walloc", *argv])
    if args.command == "db":
        try:
            from water_alloc.db.cli import run
        except ImportError as exc:
            print(
                f"walloc: error: the db extra is not installed ({exc.name}); "
                "install water-allocation-project[db]",
                file=sys.stderr,
            )
            return 2
        return run(args, _emit)
    try:
        if args.command == "import":
            encodings = {sheet: normalize_encoding_name(enc) for sheet, enc in args.encoding}
            date_formats: dict[str, str] = dict(args.sheet_date_format)
            specs: list[InputSpec] = []
            for kind, sheet, path in args.input:
                if kind not in KINDS:
                    raise PipelineError(f"unknown kind {kind!r}; use one of {KINDS}")
                specs.append(
                    InputSpec(
                        Kind(kind),
                        sheet,
                        Path(path),
                        encodings.get(sheet, "auto"),
                        date_formats.get(sheet, args.date_format),
                    )
                )
            sheets = {spec.sheet for spec in specs}
            for option, named in (("--encoding", encodings), ("--sheet-date-format", date_formats)):
                unknown = sorted(set(named) - sheets)
                if unknown:
                    raise PipelineError(f"{option} names unknown sheets: {unknown}")
            outcome = run_import(specs, args.out, raw_argv, overwrite=args.overwrite)
            _emit(
                {
                    "import_batch_id": outcome.batch_id,
                    "status": outcome.status,
                    "out": str(outcome.out_dir),
                    "counts": outcome.counts,
                    "rejected_inputs": outcome.rejected_inputs,
                }
            )
            return 0
        if args.command == "validate":
            report = validate_file(Kind(args.kind), args.path, args.encoding)
            _emit(report)
            return 0 if report["valid"] else 1
        if args.command == "export":
            snapshot = verify_staging(args.staging)
            selection = select_for_export(
                snapshot.staged, snapshot.quarantined, Kind(args.kind), args.sheet, snapshot.sheets
            )
            try:
                data, report = export_selection(
                    selection, legacy_snapshot=args.legacy_snapshot, bom=args.bom
                )
            except ExportBlockedError as exc:
                _emit({"error": str(exc), **exc.report})
                return 1
            if args.sheet is not None:
                report["sheet"] = args.sheet
            report_path = write_export(args.out, data, report)
            _emit({**report, "out": str(args.out), "report": str(report_path)})
            return 0
        if args.command == "reconcile":
            old = verify_staging(args.old)
            new = verify_staging(args.new)
            result = reconcile(
                old.staged + old.quarantined,
                new.staged + new.quarantined,
                old.batch_id,
                new.batch_id,
            )
            args.out.parent.mkdir(parents=True, exist_ok=True)
            publish_files([(args.out, pretty_json(result).encode("utf-8"))])
            _emit({"out": str(args.out), "summary": result["summary"]})
            return 0
    except (
        PipelineError,
        EncodingRejectedError,
        KindMismatchError,
        UnknownSheetError,
        AbsentDatasetError,
        OSError,  # includes PublicationError and RollbackError
    ) as exc:
        print(f"walloc: error: {exc}", file=sys.stderr)
        return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
