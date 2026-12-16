"""Reproducible reference-output generation from a JSON/YAML recipe."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from .canonical import (
    read_json_strict,
    sha256_bytes,
    write_json_atomic,
    write_text_atomic,
)
from .diff import diff_snapshots
from .errors import OverlayError, ProposalError, RecipeError
from .propose_overlay import (
    load_overlay_file,
    propose_overlay,
    render_proposal_yaml,
)
from .smithy_baseline import load_baseline_bytes
from .snapshot import build_snapshot
from .sources.resolver import resolve_pinned_file

_RECIPE_KEYS = {
    "schemaVersion",
    "vendor",
    "baseDir",
    "source",
    "baseline",
    "outputs",
    "existingOverlay",
}
_BASELINE_KEYS = {"repo", "ref", "file", "sha256"}
_OUTPUT_KEYS = ("snapshot", "diffReport", "proposal", "proposalReport")


def _load_recipe_document(path: Path) -> Any:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise RecipeError(f"cannot read recipe {path}: {exc}") from exc
    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RecipeError(f"{path}: not valid UTF-8: {exc}") from exc
        try:
            return yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise RecipeError(f"{path}: invalid YAML: {exc}") from exc
    try:
        return read_json_strict(data, label=str(path))
    except ValueError as exc:
        raise RecipeError(f"{path}: invalid recipe JSON: {exc}") from exc


def _require_string(mapping: dict[str, Any], key: str, *, label: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise RecipeError(f"{label} requires a non-empty string {key!r}")
    return value


def _normalize_sha256(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise RecipeError(f"{label} requires a non-empty string")
    digest = value.strip().lower().removeprefix("sha256:")
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise RecipeError(f"{label} is not a valid SHA-256 digest: {value!r}")
    return digest


def load_recipe(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load and validate a generation recipe (JSON or YAML)."""
    recipe_path = Path(path).resolve()
    document = _load_recipe_document(recipe_path)
    if not isinstance(document, dict):
        raise RecipeError("recipe must be a JSON/YAML mapping")
    unknown = sorted(set(document) - _RECIPE_KEYS)
    if unknown:
        raise RecipeError("unknown recipe fields: " + ", ".join(unknown))
    if document.get("schemaVersion") != 1:
        raise RecipeError("recipe schemaVersion must be 1")
    vendor = _require_string(document, "vendor", label="recipe")
    base_dir_raw = document.get("baseDir", ".")
    if not isinstance(base_dir_raw, str) or not base_dir_raw:
        raise RecipeError("recipe baseDir must be a non-empty string")
    base_dir = (recipe_path.parent / base_dir_raw).resolve()
    source = _require_string(document, "source", label="recipe")

    baseline_raw = document.get("baseline")
    if not isinstance(baseline_raw, dict):
        raise RecipeError("recipe requires a baseline object")
    unknown_baseline = sorted(set(baseline_raw) - _BASELINE_KEYS)
    if unknown_baseline:
        raise RecipeError(
            "unknown recipe baseline fields: " + ", ".join(unknown_baseline)
        )
    baseline = {
        "repo": _require_string(baseline_raw, "repo", label="recipe.baseline"),
        "ref": _require_string(baseline_raw, "ref", label="recipe.baseline"),
        "file": _require_string(baseline_raw, "file", label="recipe.baseline"),
        "sha256": _normalize_sha256(
            baseline_raw.get("sha256"), label="recipe.baseline.sha256"
        ),
    }

    outputs_raw = document.get("outputs")
    if not isinstance(outputs_raw, dict):
        raise RecipeError("recipe requires an outputs object")
    allowed_output_keys = set(_OUTPUT_KEYS)
    unknown_outputs = sorted(set(outputs_raw) - allowed_output_keys)
    if unknown_outputs:
        raise RecipeError(
            "unknown recipe outputs fields: " + ", ".join(unknown_outputs)
        )
    outputs = {
        key: _require_string(outputs_raw, key, label="recipe.outputs")
        for key in _OUTPUT_KEYS
    }

    existing_overlay = document.get("existingOverlay")
    if existing_overlay is not None and (
        not isinstance(existing_overlay, str) or not existing_overlay
    ):
        raise RecipeError("recipe existingOverlay must be a path string or null")

    return {
        "recipePath": recipe_path,
        "baseDir": base_dir,
        "vendor": vendor,
        "source": source,
        "baseline": baseline,
        "outputs": outputs,
        "existingOverlay": existing_overlay,
    }


def _resolve_relative(base: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path)


def _resolve_output_path(
    base_dir: Path, relative_path: str, output_root: Path | None
) -> Path:
    path = Path(relative_path)
    if output_root is None:
        return _resolve_relative(base_dir, relative_path).resolve()
    if path.is_absolute():
        raise RecipeError(
            f"output path {relative_path!r} must be relative when --output-root is used"
        )
    destination = (output_root / path).resolve()
    try:
        destination.relative_to(output_root.resolve())
    except ValueError as exc:
        raise RecipeError(
            f"output path {relative_path!r} escapes --output-root"
        ) from exc
    return destination


def generate_from_recipe(
    recipe_path: str | os.PathLike[str],
    *,
    source_dir: str | os.PathLike[str] | None = None,
    baseline_file: str | os.PathLike[str] | None = None,
    output_root: str | os.PathLike[str] | None = None,
    overlay_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Generate snapshot, diff report, proposal, and proposal report from a recipe."""
    recipe = load_recipe(recipe_path)
    base_dir = recipe["baseDir"]
    vendor = recipe["vendor"]

    source_path = _resolve_relative(base_dir, recipe["source"])
    if source_dir is not None:
        resolved_source_dir = Path(source_dir)
    else:
        resolved_source_dir = None

    baseline_spec = recipe["baseline"]
    if baseline_file is not None:
        baseline_path = Path(baseline_file)
        try:
            baseline_data = baseline_path.read_bytes()
        except OSError as exc:
            raise RecipeError(
                f"cannot read baseline file {baseline_path}: {exc}"
            ) from exc
        baseline_label = str(baseline_path)
    else:
        baseline_data, _actual = resolve_pinned_file(
            repo=baseline_spec["repo"],
            ref=baseline_spec["ref"],
            path=baseline_spec["file"],
            expected_sha256=baseline_spec["sha256"],
        )
        baseline_label = baseline_spec["file"]

    actual_baseline_sha = sha256_bytes(baseline_data)
    if actual_baseline_sha != baseline_spec["sha256"]:
        raise RecipeError(
            f"baseline sha256 mismatch: expected {baseline_spec['sha256']}, "
            f"got {actual_baseline_sha}"
        )
    baseline = load_baseline_bytes(
        baseline_data,
        label=baseline_label,
        sha256=actual_baseline_sha,
    )

    snapshot = build_snapshot(
        source_path,
        source_dir=resolved_source_dir,
        baseline_model=baseline,
    )
    if snapshot.get("vendor") != vendor:
        raise RecipeError(
            f"recipe vendor {vendor!r} does not match source descriptor vendor "
            f"{snapshot.get('vendor')!r}"
        )

    diff_report = diff_snapshots(snapshot, snapshot, baseline=baseline)

    if overlay_path is not None:
        effective_overlay = Path(overlay_path)
        overlay_required = True
    elif recipe["existingOverlay"] is not None:
        effective_overlay = _resolve_relative(base_dir, recipe["existingOverlay"])
        overlay_required = True
    else:
        effective_overlay = None
        overlay_required = False

    existing_overlay = None
    existing_sha = None
    if effective_overlay is not None:
        if effective_overlay.exists():
            existing_overlay, existing_sha = load_overlay_file(effective_overlay)
        elif overlay_required:
            raise OverlayError(f"overlay does not exist: {effective_overlay}")

    proposal_report = propose_overlay(
        snapshot,
        baseline,
        existing_overlay=existing_overlay,
        existing_overlay_sha256=existing_sha,
    )
    proposal_yaml = render_proposal_yaml(proposal_report)

    root = Path(output_root).resolve() if output_root is not None else None
    destinations = {
        key: _resolve_output_path(base_dir, path, root)
        for key, path in recipe["outputs"].items()
    }
    if len(set(destinations.values())) != len(destinations):
        raise RecipeError("recipe output paths must be distinct")
    if existing_overlay is not None and effective_overlay is not None:
        overlay_resolved = effective_overlay.resolve()
        for key, destination in destinations.items():
            if destination == overlay_resolved:
                raise ProposalError(
                    f"refusing to overwrite existing overlay with output {key!r}: "
                    f"{overlay_resolved}"
                )

    write_json_atomic(destinations["snapshot"], snapshot)
    write_json_atomic(destinations["diffReport"], diff_report)
    write_text_atomic(destinations["proposal"], proposal_yaml)
    write_json_atomic(destinations["proposalReport"], proposal_report)

    return {
        "vendor": vendor,
        "recipe": str(Path(recipe_path)),
        "source": snapshot["source"],
        "baseline": proposal_report["baseline"],
        "outputs": {key: str(destinations[key]) for key in _OUTPUT_KEYS},
        "proposalSummary": proposal_report["summary"],
    }
