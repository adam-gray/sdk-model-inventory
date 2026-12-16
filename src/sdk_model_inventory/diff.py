"""Deterministic model diffing and S3-baseline classification."""

from __future__ import annotations

from collections import Counter
from typing import Any

from .canonical import canonical_json
from .errors import DiffError
from .smithy_baseline import baseline_operation_names

_MISSING = object()
_SENTINEL_SECTIONS = ("metadata", "auth", "endpoint", "paginators", "waiters")


def validate_snapshot(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DiffError(f"{label} must be a JSON object")
    if value.get("schemaVersion") != 1:
        raise DiffError(f"{label} schemaVersion must be 1")
    for key in ("operations", "extensions", "shapes"):
        if not isinstance(value.get(key), dict):
            raise DiffError(f"{label}.{key} must be an object")
    return value


def _change(category: str, target: str, path: str, **fields: Any) -> dict[str, Any]:
    change: dict[str, Any] = {
        "category": category,
        "target": target,
        "path": path,
    }
    for key, value in fields.items():
        if value is not _MISSING:
            change[key] = value
    return change


def _change_sort_key(change: dict[str, Any]) -> tuple[str, ...]:
    return (
        str(change.get("category", "")),
        str(change.get("target", "")),
        str(change.get("path", "")),
        canonical_json(change),
    )


def _direction_for_bound(
    key: str, old_present: bool, new_present: bool, old_value: Any, new_value: Any
) -> str | None:
    if not old_present and not new_present:
        return None
    if key in ("min", "minLength"):
        if not old_present:
            return "constraint-tightened"
        if not new_present:
            return "constraint-loosened"
        try:
            if new_value > old_value:
                return "constraint-tightened"
            if new_value < old_value:
                return "constraint-loosened"
        except TypeError:
            return "constraint-changed"
        return None
    if key in ("max", "maxLength"):
        if not old_present:
            return "constraint-tightened"
        if not new_present:
            return "constraint-loosened"
        try:
            if new_value < old_value:
                return "constraint-tightened"
            if new_value > old_value:
                return "constraint-loosened"
        except TypeError:
            return "constraint-changed"
        return None
    return "constraint-changed"


def _compare_constraints(
    target: str, path: str, old: Any, new: Any
) -> list[dict[str, Any]]:
    old_constraints = old if isinstance(old, dict) else {}
    new_constraints = new if isinstance(new, dict) else {}
    changes: list[dict[str, Any]] = []

    old_enum = set(old_constraints.get("enum") or [])
    new_enum = set(new_constraints.get("enum") or [])
    for value in sorted(new_enum - old_enum):
        changes.append(
            _change("enum-value-added", target, f"{path}.enum", new=value)
        )
    for value in sorted(old_enum - new_enum):
        changes.append(
            _change("enum-value-removed", target, f"{path}.enum", old=value)
        )

    for key in sorted(
        (set(old_constraints) | set(new_constraints)) - {"enum"}
    ):
        old_present = key in old_constraints
        new_present = key in new_constraints
        old_value = old_constraints.get(key)
        new_value = new_constraints.get(key)
        if old_present and new_present and old_value == new_value:
            continue
        if key == "pattern":
            if not old_present:
                category = "constraint-tightened"
            elif not new_present:
                category = "constraint-loosened"
            else:
                category = "constraint-changed"
        elif key in ("min", "minLength", "max", "maxLength"):
            category = _direction_for_bound(
                key, old_present, new_present, old_value, new_value
            )
            if category is None:
                continue
        else:
            category = "constraint-changed"
        changes.append(
            _change(
                category,
                target,
                f"{path}.{key}",
                old=old_value if old_present else _MISSING,
                new=new_value if new_present else _MISSING,
            )
        )
    return changes


def _member_name_set(snapshot: dict[str, Any], shape_id: Any) -> tuple[str, ...]:
    if not isinstance(shape_id, str):
        return ()
    shape = snapshot.get("shapes", {}).get(shape_id)
    if not isinstance(shape, dict):
        return ()
    members = shape.get("members")
    if not isinstance(members, dict):
        return ()
    return tuple(sorted(members))


def _operation_rename_signature(
    operation: dict[str, Any], snapshot: dict[str, Any]
) -> str:
    http = operation.get("http")
    if not isinstance(http, dict):
        http = {}
    return canonical_json(
        {
            "method": http.get("method"),
            "requestUri": http.get("requestUri"),
            "inputMembers": _member_name_set(snapshot, operation.get("inputShape")),
            "outputMembers": _member_name_set(snapshot, operation.get("outputShape")),
            "required": operation.get("required") or [],
        }
    )


def _shape_role(
    shape_id: str, input_ids: set[str], output_ids: set[str]
) -> str:
    if shape_id in input_ids:
        return "input"
    if shape_id in output_ids:
        return "output"
    return "shape"


def _compare_bindings(
    category_prefix: str,
    target: str,
    path: str,
    old_member: dict[str, Any],
    new_member: dict[str, Any],
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    keys = set(old_member) | set(new_member)
    handled = {"shape", "type", "constraints"}
    for key in sorted(keys - handled):
        old_value = old_member.get(key, _MISSING)
        new_value = new_member.get(key, _MISSING)
        if old_value == new_value:
            continue
        changes.append(
            _change(
                f"{category_prefix}-member-binding-changed",
                target,
                f"{path}.{key}",
                old=old_value,
                new=new_value,
            )
        )
    old_constraints = old_member.get("constraints", {})
    new_constraints = new_member.get("constraints", {})
    if old_constraints != new_constraints:
        changes.extend(
            _compare_constraints(
                target, f"{path}.constraints", old_constraints, new_constraints
            )
        )
    return changes


def _compare_members(
    shape_id: str,
    role: str,
    old_shape: dict[str, Any],
    new_shape: dict[str, Any],
) -> list[dict[str, Any]]:
    old_members = old_shape.get("members")
    new_members = new_shape.get("members")
    old_members = old_members if isinstance(old_members, dict) else {}
    new_members = new_members if isinstance(new_members, dict) else {}
    category_prefix = role if role in ("input", "output") else "shape"
    changes: list[dict[str, Any]] = []
    for name in sorted(set(old_members) | set(new_members)):
        path = f"shapes.{shape_id}.members.{name}"
        old_member = old_members.get(name, _MISSING)
        new_member = new_members.get(name, _MISSING)
        if old_member is _MISSING:
            changes.append(
                _change(
                    f"{category_prefix}-member-added",
                    shape_id,
                    path,
                    new=new_member,
                )
            )
            continue
        if new_member is _MISSING:
            changes.append(
                _change(
                    f"{category_prefix}-member-removed",
                    shape_id,
                    path,
                    old=old_member,
                )
            )
            continue
        if not isinstance(old_member, dict) or not isinstance(new_member, dict):
            changes.append(
                _change(
                    f"{category_prefix}-member-type-changed",
                    shape_id,
                    path,
                    old=old_member,
                    new=new_member,
                )
            )
            continue
        if old_member.get("type") != new_member.get("type"):
            changes.append(
                _change(
                    f"{category_prefix}-member-type-changed",
                    shape_id,
                    f"{path}.type",
                    old=old_member.get("type"),
                    new=new_member.get("type"),
                )
            )
        elif old_member.get("shape") != new_member.get("shape"):
            changes.append(
                _change(
                    f"{category_prefix}-member-shape-changed",
                    shape_id,
                    f"{path}.shape",
                    old=old_member.get("shape"),
                    new=new_member.get("shape"),
                )
            )
        changes.extend(
            _compare_bindings(category_prefix, shape_id, path, old_member, new_member)
        )
    return changes


def _compare_list_map_member(
    shape_id: str,
    field: str,
    old_holder: Any,
    new_holder: Any,
    path_prefix: str,
) -> list[dict[str, Any]]:
    path = f"{path_prefix}.{field}"
    if old_holder == new_holder:
        return []
    category = "shape-member-type-changed"
    if isinstance(old_holder, dict) and isinstance(new_holder, dict):
        if old_holder.get("type") == new_holder.get("type") and old_holder.get(
            "shape"
        ) != new_holder.get("shape"):
            category = "shape-member-shape-changed"
        changes = [
            _change(
                category,
                shape_id,
                f"{path}.shape" if category == "shape-member-shape-changed" else path,
                old=old_holder.get("shape")
                if category == "shape-member-shape-changed"
                else old_holder,
                new=new_holder.get("shape")
                if category == "shape-member-shape-changed"
                else new_holder,
            )
        ]
        if category != "shape-member-shape-changed":
            changes.extend(
                _compare_bindings(
                    "shape", shape_id, path, old_holder, new_holder
                )
            )
        return changes
    return [_change(category, shape_id, path, old=old_holder, new=new_holder)]


def _compare_shapes(
    old_snap: dict[str, Any],
    new_snap: dict[str, Any],
    input_ids: set[str],
    output_ids: set[str],
) -> list[dict[str, Any]]:
    old_shapes = old_snap.get("shapes", {})
    new_shapes = new_snap.get("shapes", {})
    changes: list[dict[str, Any]] = []
    for shape_id in sorted(set(old_shapes) | set(new_shapes)):
        old_shape = old_shapes.get(shape_id, _MISSING)
        new_shape = new_shapes.get(shape_id, _MISSING)
        path = f"shapes.{shape_id}"
        if old_shape is _MISSING:
            changes.append(
                _change("shape-added", shape_id, path, new=new_shape)
            )
            continue
        if new_shape is _MISSING:
            changes.append(
                _change("shape-removed", shape_id, path, old=old_shape)
            )
            continue
        if not isinstance(old_shape, dict) or not isinstance(new_shape, dict):
            changes.append(
                _change("shape-type-changed", shape_id, path, old=old_shape, new=new_shape)
            )
            continue

        if old_shape.get("type") != new_shape.get("type"):
            changes.append(
                _change(
                    "shape-type-changed",
                    shape_id,
                    f"{path}.type",
                    old=old_shape.get("type"),
                    new=new_shape.get("type"),
                )
            )

        role = _shape_role(shape_id, input_ids, output_ids)

        old_required = set(old_shape.get("required") or [])
        new_required = set(new_shape.get("required") or [])
        for field in sorted(new_required - old_required):
            changes.append(
                _change(
                    "required-field-added",
                    shape_id,
                    f"{path}.required",
                    new=field,
                )
            )
        for field in sorted(old_required - new_required):
            changes.append(
                _change(
                    "required-field-removed",
                    shape_id,
                    f"{path}.required",
                    old=field,
                )
            )

        changes.extend(_compare_members(shape_id, role, old_shape, new_shape))
        for field in ("member", "key", "value"):
            changes.extend(
                _compare_list_map_member(
                    shape_id,
                    field,
                    old_shape.get(field, _MISSING),
                    new_shape.get(field, _MISSING),
                    path,
                )
            )

        for field in ("payload", "flattened", "exception", "error", "streaming"):
            old_value = old_shape.get(field, _MISSING)
            new_value = new_shape.get(field, _MISSING)
            if old_value != new_value:
                changes.append(
                    _change(
                        "shape-attribute-changed",
                        shape_id,
                        f"{path}.{field}",
                        old=old_value,
                        new=new_value,
                    )
                )

        old_constraints = old_shape.get("constraints", {})
        new_constraints = new_shape.get("constraints", {})
        if old_constraints != new_constraints:
            changes.extend(
                _compare_constraints(
                    shape_id, f"{path}.constraints", old_constraints, new_constraints
                )
            )

        handled = {
            "type",
            "required",
            "members",
            "member",
            "key",
            "value",
            "payload",
            "flattened",
            "exception",
            "error",
            "streaming",
            "constraints",
        }
        for field in sorted((set(old_shape) | set(new_shape)) - handled):
            old_value = old_shape.get(field, _MISSING)
            new_value = new_shape.get(field, _MISSING)
            if old_value != new_value:
                changes.append(
                    _change(
                        "shape-attribute-changed",
                        shape_id,
                        f"{path}.{field}",
                        old=old_value,
                        new=new_value,
                    )
                )
    return changes


def _compare_operations(
    old_snap: dict[str, Any], new_snap: dict[str, Any]
) -> list[dict[str, Any]]:
    old_ops = old_snap.get("operations", {})
    new_ops = new_snap.get("operations", {})
    changes: list[dict[str, Any]] = []

    removed = set(old_ops) - set(new_ops)
    added = set(new_ops) - set(old_ops)

    unmatched_added = set(added)
    for old_id in sorted(removed):
        old_op = old_ops[old_id]
        if not isinstance(old_op, dict):
            continue
        signature = _operation_rename_signature(old_op, old_snap)
        match = None
        for new_id in sorted(unmatched_added):
            new_op = new_ops[new_id]
            if not isinstance(new_op, dict):
                continue
            if _operation_rename_signature(new_op, new_snap) == signature:
                match = new_id
                break
        if match is not None:
            unmatched_added.remove(match)
            changes.append(
                _change(
                    "operation-renamed",
                    match,
                    f"operations.{old_id}",
                    old=old_id,
                    new=match,
                )
            )
        else:
            changes.append(
                _change(
                    "operation-removed",
                    old_id,
                    f"operations.{old_id}",
                    old=old_op,
                )
            )
    for new_id in sorted(unmatched_added):
        changes.append(
            _change(
                "operation-added",
                new_id,
                f"operations.{new_id}",
                new=new_ops[new_id],
            )
        )

    for op_id in sorted(set(old_ops) & set(new_ops)):
        old_op = old_ops[op_id]
        new_op = new_ops[op_id]
        if not isinstance(old_op, dict) or not isinstance(new_op, dict):
            changes.append(
                _change(
                    "operation-changed",
                    op_id,
                    f"operations.{op_id}",
                    old=old_op,
                    new=new_op,
                )
            )
            continue
        path = f"operations.{op_id}"
        for field in ("sourceOperation", "inputShape", "outputShape"):
            if old_op.get(field) != new_op.get(field):
                category = {
                    "sourceOperation": "operation-source-name-changed",
                    "inputShape": "operation-input-shape-changed",
                    "outputShape": "operation-output-shape-changed",
                }[field]
                changes.append(
                    _change(
                        category,
                        op_id,
                        f"{path}.{field}",
                        old=old_op.get(field),
                        new=new_op.get(field),
                    )
                )
        if old_op.get("http") != new_op.get("http"):
            changes.append(
                _change(
                    "operation-http-changed",
                    op_id,
                    f"{path}.http",
                    old=old_op.get("http"),
                    new=new_op.get("http"),
                )
            )
        old_errors = set(old_op.get("errors") or [])
        new_errors = set(new_op.get("errors") or [])
        for error in sorted(new_errors - old_errors):
            changes.append(
                _change(
                    "operation-error-added",
                    op_id,
                    f"{path}.errors",
                    new=error,
                )
            )
        for error in sorted(old_errors - new_errors):
            changes.append(
                _change(
                    "operation-error-removed",
                    op_id,
                    f"{path}.errors",
                    old=error,
                )
            )
        if old_op.get("constraints") != new_op.get("constraints"):
            changes.extend(
                _compare_constraints(
                    op_id,
                    f"{path}.constraints",
                    old_op.get("constraints", {}),
                    new_op.get("constraints", {}),
                )
            )
        handled = {
            "sourceOperation",
            "inputShape",
            "outputShape",
            "http",
            "errors",
            "constraints",
            "required",
        }
        for field in sorted((set(old_op) | set(new_op)) - handled):
            old_value = old_op.get(field, _MISSING)
            new_value = new_op.get(field, _MISSING)
            if old_value != new_value:
                changes.append(
                    _change(
                        "operation-attribute-changed",
                        op_id,
                        f"{path}.{field}",
                        old=old_value,
                        new=new_value,
                    )
                )
    return changes


def _compare_extensions(
    old_snap: dict[str, Any], new_snap: dict[str, Any]
) -> list[dict[str, Any]]:
    old_exts = old_snap.get("extensions", {})
    new_exts = new_snap.get("extensions", {})
    changes: list[dict[str, Any]] = []
    for key in sorted(set(old_exts) | set(new_exts)):
        old_ext = old_exts.get(key, _MISSING)
        new_ext = new_exts.get(key, _MISSING)
        target = key
        if isinstance(new_ext, dict) and isinstance(new_ext.get("id"), str):
            target = new_ext["id"]
        elif isinstance(old_ext, dict) and isinstance(old_ext.get("id"), str):
            target = old_ext["id"]
        path = f"extensions.{key}"
        if old_ext is _MISSING:
            changes.append(
                _change("extension-added", target, path, new=new_ext)
            )
            continue
        if new_ext is _MISSING:
            changes.append(
                _change("extension-removed", target, path, old=old_ext)
            )
            continue
        if not isinstance(old_ext, dict) or not isinstance(new_ext, dict):
            changes.append(
                _change("extension-changed", target, path, old=old_ext, new=new_ext)
            )
            continue
        if old_ext.get("constraints") != new_ext.get("constraints"):
            changes.extend(
                _compare_constraints(
                    target,
                    f"{path}.constraints",
                    old_ext.get("constraints", {}),
                    new_ext.get("constraints", {}),
                )
            )
        for field in sorted((set(old_ext) | set(new_ext)) - {"constraints"}):
            old_value = old_ext.get(field, _MISSING)
            new_value = new_ext.get(field, _MISSING)
            if old_value != new_value:
                changes.append(
                    _change(
                        "extension-changed",
                        target,
                        f"{path}.{field}",
                        old=old_value,
                        new=new_value,
                    )
                )
    return changes


def _flatten(value: Any, prefix: str) -> dict[str, Any]:
    if isinstance(value, dict):
        if not value:
            return {prefix: {}}
        flattened: dict[str, Any] = {}
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            flattened.update(_flatten(item, child))
        return flattened
    return {prefix: value}


def _compare_metadata_sections(
    old_snap: dict[str, Any], new_snap: dict[str, Any]
) -> list[dict[str, Any]]:
    changes: list[dict[str, Any]] = []
    for section in _SENTINEL_SECTIONS:
        old_value = old_snap.get(section, {})
        new_value = new_snap.get(section, {})
        old_leaves = _flatten(old_value, "")
        new_leaves = _flatten(new_value, "")
        for path in sorted(set(old_leaves) | set(new_leaves)):
            old_leaf = old_leaves.get(path, _MISSING)
            new_leaf = new_leaves.get(path, _MISSING)
            if old_leaf == new_leaf:
                continue
            full_path = f"{section}.{path}" if path else section
            changes.append(
                {
                    "section": section,
                    "category": f"{section}-changed",
                    "path": full_path,
                    "old": old_leaf,
                    "new": new_leaf,
                }
            )
            if old_leaf is _MISSING:
                changes[-1].pop("old")
            if new_leaf is _MISSING:
                changes[-1].pop("new")
    changes.sort(
        key=lambda item: (
            item["section"],
            item["category"],
            item["path"],
            canonical_json(item),
        )
    )
    return changes


def compare_to_baseline(
    snapshot: dict[str, Any], baseline: dict[str, Any]
) -> dict[str, Any]:
    """Classify snapshot operations against the pinned S3 baseline.

    Operations absent from the SDK are always ``unknown``; absence from a client
    SDK model is not evidence that the service is unsupported.
    """
    baseline_ops = baseline_operation_names(baseline)
    vendor_namespace = snapshot.get("vendorNamespace") or "vendor"
    matched: list[str] = []
    vendor_extensions: list[dict[str, str]] = []
    declared_short_names: set[str] = set()

    for op_id in sorted(snapshot["operations"]):
        operation = snapshot["operations"][op_id]
        if not isinstance(operation, dict):
            operation = {}
        source_name = operation.get("sourceOperation") or op_id.split("#", 1)[-1]
        declared_short_names.add(source_name)
        if source_name in baseline_ops:
            matched.append(op_id)
        else:
            vendor_extensions.append(
                {
                    "id": f"{vendor_namespace}#{source_name}",
                    "sourceOperation": source_name,
                    "declaredAs": "operation",
                }
            )

    for key in sorted(snapshot["extensions"]):
        extension = snapshot["extensions"][key]
        if not isinstance(extension, dict):
            extension = {}
        source_name = extension.get("sourceOperation") or key
        namespace = extension.get("namespace") or vendor_namespace
        declared_short_names.add(source_name)
        vendor_extensions.append(
            {
                "id": extension.get("id") or f"{namespace}#{source_name}",
                "sourceOperation": source_name,
            }
        )

    not_declared: list[dict[str, str]] = []
    for op_id in sorted(baseline["operations"]):
        operation = baseline["operations"][op_id]
        source_name = (
            operation.get("sourceOperation")
            if isinstance(operation, dict)
            else None
        ) or op_id.split("#", 1)[-1]
        if source_name not in declared_short_names:
            not_declared.append(
                {
                    "id": op_id,
                    "classification": "unknown",
                    "status": "unknown",
                    "reason": "absent-from-sdk-model",
                }
            )

    matched = sorted(set(matched))
    vendor_extensions.sort(
        key=lambda item: (item["id"], item["sourceOperation"])
    )
    return {
        "baseline": {
            "namespace": baseline["namespace"],
            "sha256": baseline["sha256"],
        },
        "matched": matched,
        "vendorExtensions": vendor_extensions,
        "notDeclaredBySdk": not_declared,
        "summary": {
            "matched": len(matched),
            "vendorExtensions": len(vendor_extensions),
            "notDeclaredBySdk": len(not_declared),
        },
    }


def diff_snapshots(
    old_snapshot: dict[str, Any],
    new_snapshot: dict[str, Any],
    *,
    baseline: dict[str, Any] | None = None,
) -> dict[str, Any]:
    old_snap = validate_snapshot(old_snapshot, label="old snapshot")
    new_snap = validate_snapshot(new_snapshot, label="new snapshot")

    input_ids: set[str] = set()
    output_ids: set[str] = set()
    for snapshot in (old_snap, new_snap):
        for collection in ("operations", "extensions"):
            for operation in snapshot.get(collection, {}).values():
                if not isinstance(operation, dict):
                    continue
                if isinstance(operation.get("inputShape"), str):
                    input_ids.add(operation["inputShape"])
                if isinstance(operation.get("outputShape"), str):
                    output_ids.add(operation["outputShape"])

    changes: list[dict[str, Any]] = []
    changes.extend(_compare_operations(old_snap, new_snap))
    changes.extend(_compare_shapes(old_snap, new_snap, input_ids, output_ids))
    changes.extend(_compare_extensions(old_snap, new_snap))
    changes.sort(key=_change_sort_key)

    metadata_changes = _compare_metadata_sections(old_snap, new_snap)
    counts = Counter(change["category"] for change in changes)

    report: dict[str, Any] = {
        "schemaVersion": 1,
        "old": {
            "vendor": old_snap.get("vendor"),
            "source": old_snap.get("source"),
        },
        "new": {
            "vendor": new_snap.get("vendor"),
            "source": new_snap.get("source"),
        },
        "summary": {
            "totalChanges": len(changes),
            "byCategory": {key: counts[key] for key in sorted(counts)},
            "metadataChangeCount": len(metadata_changes),
        },
        "changes": changes,
        "metadataChanges": metadata_changes,
    }
    if baseline is not None:
        report["baselineComparison"] = compare_to_baseline(new_snap, baseline)
    return report
