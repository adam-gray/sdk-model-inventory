"""Propose unverified overlay fragments from a snapshot and preserve verified entries."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from .canonical import read_json_strict, sha256_bytes
from .errors import OverlayError, ProposalError
from .smithy_baseline import baseline_operation_names

_OPERATION_STATUSES = ("supported", "unsupported", "unknown")


def parse_overlay(data: bytes, *, label: str) -> dict[str, Any]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise OverlayError(f"{label}: not valid UTF-8: {exc}") from exc
    try:
        parsed = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise OverlayError(f"{label}: invalid YAML: {exc}") from exc
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        raise OverlayError(f"{label}: overlay must be a YAML mapping")
    return parsed


def load_overlay_file(path: str | os.PathLike[str]) -> tuple[dict[str, Any], str]:
    overlay_path = Path(path)
    try:
        data = overlay_path.read_bytes()
    except OSError as exc:
        raise OverlayError(f"cannot read overlay {overlay_path}: {exc}") from exc
    return parse_overlay(data, label=str(overlay_path)), sha256_bytes(data)


def _is_verified(entry: dict[str, Any]) -> bool:
    return (
        entry.get("verified") is True
        or entry.get("evidence") == "verified"
        or entry.get("source") == "verified"
    )


def _normalize_existing_overlay(overlay: dict[str, Any]) -> tuple[
    dict[str, list[tuple[str, dict[str, Any]]]],
    list[dict[str, Any]],
]:
    operations_raw = overlay.get("operations")
    if operations_raw is None:
        operations_raw = {}
    if not isinstance(operations_raw, dict):
        raise OverlayError("existing overlay operations must be a mapping")
    operations: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for status in _OPERATION_STATUSES:
        entries = operations_raw.get(status)
        if entries is None:
            continue
        if not isinstance(entries, list):
            raise OverlayError(f"existing overlay operations.{status} must be a list")
        for index, entry in enumerate(entries):
            if not isinstance(entry, dict):
                raise OverlayError(
                    f"existing overlay operations.{status}[{index}] must be a mapping"
                )
            op_id = entry.get("id")
            if not isinstance(op_id, str) or not op_id:
                raise OverlayError(
                    f"existing overlay operations.{status}[{index}] requires an id"
                )
            operations.setdefault(op_id, []).append((status, entry))

    extensions_raw = overlay.get("extensions")
    extensions: list[dict[str, Any]] = []
    if extensions_raw is None:
        candidates = []
        default_namespace = None
    elif isinstance(extensions_raw, list):
        candidates = extensions_raw
        default_namespace = None
    elif isinstance(extensions_raw, dict):
        default_namespace = extensions_raw.get("namespace")
        candidates = extensions_raw.get("operations") or []
        if not isinstance(candidates, list):
            raise OverlayError(
                "existing overlay extensions.operations must be a list"
            )
    else:
        raise OverlayError("existing overlay extensions must be a list or mapping")

    for index, raw_entry in enumerate(candidates):
        if not isinstance(raw_entry, dict):
            raise OverlayError(
                f"existing overlay extension entry {index} must be a mapping"
            )
        entry = dict(raw_entry)
        name = entry.get("name")
        if not isinstance(name, str) or not name:
            if isinstance(entry.get("id"), str) and "#" in entry["id"]:
                namespace, name = entry["id"].split("#", 1)
                entry.setdefault("namespace", namespace)
            else:
                raise OverlayError(
                    f"existing overlay extension entry {index} requires a name"
                )
        if "namespace" not in entry and isinstance(default_namespace, str):
            entry["namespace"] = default_namespace
        extensions.append(entry)

    return operations, extensions


def _write_order(value: Any, preferred: list[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    ordered: dict[str, Any] = {}
    for key in preferred:
        if key in value:
            ordered[key] = value[key]
    for key in value:
        if key not in ordered:
            ordered[key] = value[key]
    return ordered


def propose_overlay(
    snapshot: dict[str, Any],
    baseline: dict[str, Any],
    *,
    existing_overlay: dict[str, Any] | None = None,
    existing_overlay_sha256: str | None = None,
) -> dict[str, Any]:
    if not isinstance(snapshot, dict) or snapshot.get("schemaVersion") != 1:
        raise ProposalError("snapshot must be a schemaVersion 1 inventory snapshot")
    for key in ("operations", "extensions", "shapes"):
        if not isinstance(snapshot.get(key), dict):
            raise ProposalError(f"snapshot.{key} must be an object")

    baseline_names = baseline_operation_names(baseline)
    existing_ops: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    existing_extensions: list[dict[str, Any]] = []
    if existing_overlay is not None:
        overlay_vendor = existing_overlay.get("vendor")
        if overlay_vendor is not None and overlay_vendor != snapshot.get("vendor"):
            raise OverlayError(
                f"existing overlay vendor {overlay_vendor!r} does not match "
                f"snapshot vendor {snapshot.get('vendor')!r}"
            )
        existing_ops, existing_extensions = _normalize_existing_overlay(
            existing_overlay
        )

    vendor_namespace = snapshot.get("vendorNamespace") or "vendor"
    inferred_supported: list[tuple[str, dict[str, Any]]] = []
    inferred_extensions: list[dict[str, Any]] = []

    for op_id in sorted(snapshot["operations"]):
        operation = snapshot["operations"][op_id]
        if not isinstance(operation, dict):
            continue
        source_name = operation.get("sourceOperation") or op_id.split("#", 1)[-1]
        if source_name in baseline_names:
            inferred_supported.append((op_id, operation))
        else:
            inferred_extensions.append(
                {
                    "namespace": vendor_namespace,
                    "name": source_name,
                    "source": "sdk-model",
                    "verified": False,
                }
            )

    for key in sorted(snapshot["extensions"]):
        extension = snapshot["extensions"][key]
        if not isinstance(extension, dict):
            extension = {}
        source_name = extension.get("sourceOperation") or key
        namespace = extension.get("namespace") or vendor_namespace
        inferred_extensions.append(
            {
                "namespace": namespace,
                "name": source_name,
                "source": "sdk-model",
                "verified": False,
            }
        )

    # Deduplicate extension proposals deterministically.
    extension_map: dict[tuple[str, str], dict[str, Any]] = {}
    for extension in inferred_extensions:
        extension_map[(extension["namespace"], extension["name"])] = extension
    inferred_extensions = [
        extension_map[key] for key in sorted(extension_map)
    ]

    proposed_supported: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    preserved_operations: list[dict[str, Any]] = []
    preserved_extensions: list[dict[str, Any]] = []

    for op_id, entries in sorted(existing_ops.items()):
        for status, entry in entries:
            if _is_verified(entry):
                preserved_operations.append(
                    {
                        "status": status,
                        "entry": entry,
                    }
                )

    existing_extension_by_pair: dict[tuple[str | None, str], list[dict[str, Any]]] = {}
    existing_extension_by_name: dict[str, list[dict[str, Any]]] = {}
    for extension in existing_extensions:
        pair = (extension.get("namespace"), extension["name"])
        existing_extension_by_pair.setdefault(pair, []).append(extension)
        existing_extension_by_name.setdefault(extension["name"], []).append(extension)
        if _is_verified(extension):
            preserved_extensions.append({"entry": extension})

    for op_id, _operation in inferred_supported:
        proposed_entry = {
            "id": op_id,
            "evidence": "sdk-model",
            "verified": False,
        }
        entries = existing_ops.get(op_id, [])
        verified_other = [
            (status, entry)
            for status, entry in entries
            if status != "supported" and _is_verified(entry)
        ]
        if verified_other:
            for status, entry in verified_other:
                conflicts.append(
                    {
                        "type": "verified-operation-status-conflict",
                        "id": op_id,
                        "existingStatus": status,
                        "existingEntry": entry,
                        "proposedEntry": proposed_entry,
                        "resolution": "manual-review",
                    }
                )
            continue
        if any(status == "supported" for status, _ in entries):
            continue
        other_entries = [
            (status, entry)
            for status, entry in entries
            if status != "supported"
        ]
        if other_entries:
            warnings.append(
                {
                    "type": "unverified-operation-status-differs",
                    "id": op_id,
                    "existingStatuses": sorted(status for status, _ in other_entries),
                    "proposedEntry": proposed_entry,
                }
            )
        proposed_supported.append(
            _write_order(proposed_entry, ["id", "evidence", "verified"])
        )

    proposed_extensions = _build_proposed_extensions(
        inferred_extensions,
        existing_extension_by_pair,
        existing_extension_by_name,
        existing_ops,
        conflicts,
        warnings,
    )

    proposed_supported.sort(key=lambda entry: entry["id"])
    proposed_extensions.sort(key=lambda entry: (entry["namespace"], entry["name"]))
    preserved_operations.sort(
        key=lambda item: (
            item["status"],
            item["entry"].get("id", ""),
        )
    )
    preserved_extensions.sort(
        key=lambda item: (
            str(item["entry"].get("namespace") or ""),
            str(item["entry"].get("name") or ""),
        )
    )
    conflicts.sort(
        key=lambda item: (
            item["type"],
            str(item.get("id") or item.get("name") or ""),
            str(item.get("existingStatus") or item.get("proposedNamespace") or ""),
        )
    )
    warnings.sort(
        key=lambda item: (
            item["type"],
            str(item.get("id") or item.get("name") or ""),
        )
    )

    fragment = {
        "schemaVersion": 1,
        "vendor": snapshot.get("vendor"),
        "baseline": {
            "namespace": baseline["namespace"],
            "digest": f"sha256:{baseline['sha256']}",
        },
        "operations": {
            "supported": proposed_supported,
        },
        "extensions": proposed_extensions,
    }

    return {
        "schemaVersion": 1,
        "vendor": snapshot.get("vendor"),
        "snapshot": {
            "source": snapshot.get("source"),
        },
        "baseline": {
            "namespace": baseline["namespace"],
            "sha256": baseline["sha256"],
        },
        "existingOverlay": {
            "present": existing_overlay is not None,
            "sha256": existing_overlay_sha256,
        },
        "summary": {
            "proposedSupported": len(proposed_supported),
            "proposedExtensions": len(proposed_extensions),
            "preservedVerifiedOperations": len(preserved_operations),
            "preservedVerifiedExtensions": len(preserved_extensions),
            "conflicts": len(conflicts),
            "warnings": len(warnings),
        },
        "proposed": fragment,
        "preservedVerified": {
            "operations": preserved_operations,
            "extensions": preserved_extensions,
        },
        "conflicts": conflicts,
        "warnings": warnings,
    }


def _build_proposed_extensions(
    inferred_extensions: list[dict[str, Any]],
    existing_by_pair: dict[tuple[str | None, str], list[dict[str, Any]]],
    existing_by_name: dict[str, list[dict[str, Any]]],
    existing_ops: dict[str, list[tuple[str, dict[str, Any]]]],
    conflicts: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    proposed: list[dict[str, Any]] = []
    for extension in inferred_extensions:
        namespace = extension["namespace"]
        name = extension["name"]
        proposed_entry = {
            "namespace": namespace,
            "name": name,
            "source": "sdk-model",
            "verified": False,
        }
        if existing_by_pair.get((namespace, name)):
            continue
        same_name = existing_by_name.get(name, [])
        verified_same_name = [entry for entry in same_name if _is_verified(entry)]
        if verified_same_name:
            for entry in verified_same_name:
                conflicts.append(
                    {
                        "type": "verified-extension-namespace-conflict",
                        "name": name,
                        "proposedNamespace": namespace,
                        "existingEntry": entry,
                        "proposedEntry": proposed_entry,
                        "resolution": "manual-review",
                    }
                )
            continue
        vendor_op_id = f"{namespace}#{name}"
        verified_op_conflicts: list[tuple[str, str, dict[str, Any]]] = []
        for existing_id, entries in sorted(existing_ops.items()):
            if existing_id == vendor_op_id or existing_id.split("#", 1)[-1] == name:
                for status, entry in entries:
                    if _is_verified(entry):
                        verified_op_conflicts.append((existing_id, status, entry))
        if verified_op_conflicts:
            for existing_id, status, entry in verified_op_conflicts:
                conflicts.append(
                    {
                        "type": "verified-operation-vs-extension-conflict",
                        "name": name,
                        "existingId": existing_id,
                        "existingStatus": status,
                        "existingEntry": entry,
                        "proposedEntry": proposed_entry,
                        "resolution": "manual-review",
                    }
                )
            continue
        if same_name:
            warnings.append(
                {
                    "type": "unverified-extension-namespace-differs",
                    "name": name,
                    "existingEntries": same_name,
                    "proposedEntry": proposed_entry,
                }
            )
        proposed.append(
            _write_order(
                proposed_entry, ["namespace", "name", "source", "verified"]
            )
        )
    return proposed


def render_proposal_yaml(report: dict[str, Any]) -> str:
    fragment = report.get("proposed")
    if not isinstance(fragment, dict):
        raise ProposalError("proposal report has no proposed fragment")
    return yaml.safe_dump(
        fragment,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        width=1000,
    )


def load_snapshot_json(path: str | os.PathLike[str]) -> dict[str, Any]:
    snapshot_path = Path(path)
    try:
        data = snapshot_path.read_bytes()
    except OSError as exc:
        raise ProposalError(f"cannot read snapshot {snapshot_path}: {exc}") from exc
    try:
        parsed = read_json_strict(data, label=str(snapshot_path))
    except ValueError as exc:
        raise ProposalError(f"invalid snapshot: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ProposalError("snapshot must be a JSON object")
    return parsed
