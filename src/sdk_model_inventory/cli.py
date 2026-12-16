"""Command-line interface for sdk-model-inventory."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .canonical import (
    canonical_json,
    read_json_strict,
    write_json_atomic,
    write_text_atomic,
)
from .diff import diff_snapshots
from .errors import InventoryError, ProposalError
from .propose_overlay import (
    load_overlay_file,
    load_snapshot_json,
    propose_overlay,
    render_proposal_yaml,
)
from .recipe import generate_from_recipe
from .smithy_baseline import load_baseline
from .snapshot import build_snapshot, write_snapshot


def _load_json_file(path: str, *, label: str) -> Any:
    file_path = Path(path)
    try:
        data = file_path.read_bytes()
    except OSError as exc:
        raise InventoryError(f"cannot read {label} {file_path}: {exc}") from exc
    try:
        return read_json_strict(data, label=str(file_path))
    except ValueError as exc:
        raise InventoryError(f"invalid {label}: {exc}") from exc


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sdk-model-inventory",
        description=(
            "Normalize vendor S3 SDK models, diff snapshots, and propose "
            "reviewable overlay fragments."
        ),
    )
    parser.add_argument("--version", action="version", version=__version__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    snapshot_parser = subparsers.add_parser(
        "snapshot", help="extract a deterministic normalized SDK snapshot"
    )
    snapshot_parser.add_argument(
        "--source",
        required=True,
        help="path to a pinned source descriptor (lock entry JSON)",
    )
    snapshot_parser.add_argument(
        "--out", required=True, help="path to write the normalized snapshot JSON"
    )
    snapshot_parser.add_argument(
        "--source-dir",
        default=None,
        help="optional local checkout/cache root mirroring repository paths",
    )
    snapshot_parser.add_argument(
        "--baseline",
        default=None,
        help="optional pinned S3 Smithy model (or baseline snapshot) used to split extensions",
    )
    snapshot_parser.set_defaults(handler=_handle_snapshot)

    diff_parser = subparsers.add_parser(
        "diff", help="diff two normalized snapshots"
    )
    diff_parser.add_argument("--old", required=True, help="old snapshot JSON")
    diff_parser.add_argument("--new", required=True, help="new snapshot JSON")
    diff_parser.add_argument("--out", required=True, help="diff report JSON output")
    diff_parser.add_argument(
        "--baseline",
        default=None,
        help="optional pinned S3 Smithy model (or baseline snapshot) for classification",
    )
    diff_parser.set_defaults(handler=_handle_diff)

    propose_parser = subparsers.add_parser(
        "propose", help="propose an unverified overlay fragment"
    )
    propose_parser.add_argument(
        "--snapshot", required=True, help="normalized vendor snapshot JSON"
    )
    propose_parser.add_argument(
        "--baseline",
        required=True,
        help="pinned S3 Smithy model (or baseline snapshot)",
    )
    propose_parser.add_argument(
        "--overlay",
        default=None,
        help=(
            "existing overlay YAML; read-only, used to preserve verified entries "
            "and report conflicts. A missing file is treated as an empty overlay."
        ),
    )
    propose_parser.add_argument(
        "--out",
        default=None,
        help="write the proposed YAML fragment here instead of stdout",
    )
    propose_parser.add_argument(
        "--report",
        default=None,
        help="optional path to write the JSON proposal/conflict report",
    )
    propose_parser.set_defaults(handler=_handle_propose)

    generate_parser = subparsers.add_parser(
        "generate",
        help="generate snapshot, diff report, and overlay proposal from a recipe",
    )
    generate_parser.add_argument(
        "--config",
        required=True,
        help="path to a JSON/YAML generation recipe",
    )
    generate_parser.add_argument(
        "--source-dir",
        default=None,
        help="optional local checkout/cache root for pinned source artifacts",
    )
    generate_parser.add_argument(
        "--baseline-file",
        default=None,
        help="optional local pinned S3 Smithy baseline file (verifies its sha256)",
    )
    generate_parser.add_argument(
        "--output-root",
        default=None,
        help="optional directory to relocate recipe outputs under",
    )
    generate_parser.add_argument(
        "--overlay",
        default=None,
        help="optional existing overlay YAML to preserve/report against",
    )
    generate_parser.set_defaults(handler=_handle_generate)
    return parser


def _handle_snapshot(args: argparse.Namespace) -> int:
    snapshot = build_snapshot(
        args.source,
        source_dir=args.source_dir,
        baseline_path=args.baseline,
    )
    write_snapshot(snapshot, args.out)
    return 0


def _handle_diff(args: argparse.Namespace) -> int:
    old_snapshot = _load_json_file(args.old, label="old snapshot")
    new_snapshot = _load_json_file(args.new, label="new snapshot")
    if not isinstance(old_snapshot, dict) or not isinstance(new_snapshot, dict):
        raise InventoryError("snapshot files must contain JSON objects")
    baseline = load_baseline(args.baseline) if args.baseline else None
    report = diff_snapshots(old_snapshot, new_snapshot, baseline=baseline)
    write_json_atomic(args.out, report)
    return 0


def _handle_propose(args: argparse.Namespace) -> int:
    snapshot = load_snapshot_json(args.snapshot)
    baseline = load_baseline(args.baseline)

    existing_overlay = None
    existing_sha = None
    overlay_path = Path(args.overlay) if args.overlay else None
    if overlay_path is not None and overlay_path.exists():
        existing_overlay, existing_sha = load_overlay_file(overlay_path)

    report = propose_overlay(
        snapshot,
        baseline,
        existing_overlay=existing_overlay,
        existing_overlay_sha256=existing_sha,
    )
    proposal_yaml = render_proposal_yaml(report)

    out_path = Path(args.out) if args.out else None
    report_path = Path(args.report) if args.report else None
    if overlay_path is not None and overlay_path.exists():
        overlay_resolved = overlay_path.resolve()
        if out_path is not None and out_path.resolve() == overlay_resolved:
            raise ProposalError(
                "refusing to overwrite the existing overlay file; "
                "write the proposal to a separate path"
            )
        if report_path is not None and report_path.resolve() == overlay_resolved:
            raise ProposalError(
                "refusing to overwrite the existing overlay file with a report"
            )
    if (
        out_path is not None
        and report_path is not None
        and out_path.resolve() == report_path.resolve()
    ):
        raise ProposalError("--out and --report must be different paths")

    if out_path is not None:
        write_text_atomic(out_path, proposal_yaml)
    else:
        sys.stdout.write(proposal_yaml)

    if report_path is not None:
        write_json_atomic(report_path, report)
    elif report["conflicts"]:
        sys.stderr.write(
            "conflict report (human review required):\n"
            + canonical_json(
                {"conflicts": report["conflicts"], "summary": report["summary"]},
                pretty=True,
            )
        )
    return 0


def _handle_generate(args: argparse.Namespace) -> int:
    generate_from_recipe(
        args.config,
        source_dir=args.source_dir,
        baseline_file=args.baseline_file,
        output_root=args.output_root,
        overlay_path=args.overlay,
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except InventoryError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    except OSError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
