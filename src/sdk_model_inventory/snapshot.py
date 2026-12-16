"""Build deterministic inventory snapshots from pinned vendor SDK sources."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .canonical import write_json_atomic
from .normalize import normalize_botocore_model
from .smithy_baseline import (
    baseline_operation_names,
    baseline_provenance,
    baseline_shape_names,
    load_baseline,
)
from .sources.botocore_json import (
    load_botocore_model,
    load_endpoint_rule_set,
    load_paginators,
    load_waiters,
)
from .sources.resolver import resolve_source


def build_snapshot(
    source_path: str | os.PathLike[str],
    *,
    source_dir: str | os.PathLike[str] | None = None,
    baseline_path: str | os.PathLike[str] | None = None,
    baseline_model: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if baseline_path is not None and baseline_model is not None:
        raise ValueError("pass either baseline_path or baseline_model, not both")
    resolved = resolve_source(source_path, source_dir=source_dir)
    descriptor = resolved.descriptor

    model_artifact = resolved.require_artifact("model")
    model = load_botocore_model(model_artifact.data, label=model_artifact.path)
    operation_names = set(model["operations"])

    paginators_artifact = resolved.artifact("paginators")
    paginators = None
    if paginators_artifact is not None:
        paginators = load_paginators(
            paginators_artifact.data,
            label=paginators_artifact.path,
            operation_names=operation_names,
        )

    waiters_artifact = resolved.artifact("waiters")
    waiters = None
    if waiters_artifact is not None:
        waiters = load_waiters(
            waiters_artifact.data,
            label=waiters_artifact.path,
            operation_names=operation_names,
        )

    endpoint_ruleset: dict[str, Any] | None = None
    ruleset_artifact = resolved.artifact("endpoint-ruleset")
    if ruleset_artifact is not None:
        ruleset_document = load_endpoint_rule_set(
            ruleset_artifact.data, label=ruleset_artifact.path
        )
        endpoint_ruleset = {"sha256": ruleset_artifact.sha256}
        version = ruleset_document.get("version")
        if isinstance(version, str):
            endpoint_ruleset["version"] = version

    baseline_info = None
    baseline_ops = None
    baseline_shapes = None
    baseline = baseline_model
    if baseline_path is not None:
        baseline = load_baseline(baseline_path)
    if baseline is not None:
        baseline_info = baseline_provenance(baseline)
        baseline_ops = baseline_operation_names(baseline)
        baseline_shapes = baseline_shape_names(baseline)

    snapshot = normalize_botocore_model(
        model,
        vendor=descriptor.vendor,
        vendor_namespace=descriptor.vendor_namespace,
        baseline_namespace=descriptor.baseline_namespace,
        source=resolved.provenance(),
        paginators=paginators,
        waiters=waiters,
        baseline_operation_names=baseline_ops,
        baseline_shape_names=baseline_shapes,
    )
    if endpoint_ruleset is not None:
        snapshot["endpoint"]["ruleset"] = {
            key: endpoint_ruleset[key] for key in sorted(endpoint_ruleset)
        }
    if baseline_info is not None:
        snapshot["baseline"] = baseline_info
    return snapshot


def write_snapshot(
    snapshot: dict[str, Any], path: str | os.PathLike[str]
) -> Path:
    destination = Path(path)
    if snapshot.get("schemaVersion") != 1:
        raise ValueError("snapshot schemaVersion must be 1")
    write_json_atomic(destination, snapshot)
    return destination
