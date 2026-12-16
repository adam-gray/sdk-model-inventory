"""Normalize vendor SDK model data into a deterministic, diff-friendly snapshot."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .canonical import canonical_json
from .errors import ModelValidationError

_AUTH_KEYS = {
    "auth",
    "authType",
    "authtype",
    "signatureVersion",
    "signingName",
    "signingRegion",
}
_ENDPOINT_KEYS = {
    "endpoint",
    "endpointDiscoveryRequired",
    "endpointPrefix",
    "globalEndpoint",
    "hostPrefix",
}
_IGNORED_METADATA_KEYS = {
    "clientContextParams",
    "clientSideValidation",
    "documentation",
    "documentationUrl",
    "examples",
    "maxRetries",
    "retry",
    "retryMode",
    "validation",
}
_MEMBER_BINDING_KEYS = ("location", "locationName", "streaming", "flattened", "xmlAttribute")
_IGNORED_DOC_KEYS = {"documentation", "documentationUrl", "description"}


def _strip_docs(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_docs(item)
            for key, item in value.items()
            if key not in _IGNORED_DOC_KEYS
        }
    if isinstance(value, list):
        return [_strip_docs(item) for item in value]
    return value


def _partition_service_metadata(
    metadata: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    service: dict[str, Any] = {}
    auth: dict[str, Any] = {}
    endpoint: dict[str, Any] = {}

    for key in sorted(metadata):
        lowered = key.lower()
        if key in _IGNORED_METADATA_KEYS or any(
            marker in lowered for marker in ("documentation", "retry", "validation")
        ):
            continue
        value = metadata[key]
        if key in _AUTH_KEYS or any(
            marker in lowered for marker in ("signature", "auth", "credential")
        ):
            auth[key] = _strip_docs(value)
        elif key in _ENDPOINT_KEYS or "endpoint" in lowered:
            endpoint[key] = _strip_docs(value)
        else:
            service[key] = _strip_docs(value)
    return service, auth, endpoint


def extract_constraints(shape: dict[str, Any], shape_type: str) -> dict[str, Any]:
    """Extract normalized constraints from a botocore shape or member."""
    constraints: dict[str, Any] = {}
    enum = shape.get("enum")
    if enum is not None:
        if not isinstance(enum, list) or not all(isinstance(item, str) for item in enum):
            raise ModelValidationError("enum constraints must be lists of strings")
        if enum:
            constraints["enum"] = sorted(set(enum))
    pattern = shape.get("pattern")
    if pattern is not None:
        if not isinstance(pattern, str):
            raise ModelValidationError("pattern constraints must be strings")
        constraints["pattern"] = pattern

    for key in ("minLength", "maxLength"):
        if key in shape and shape[key] is not None:
            value = shape[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ModelValidationError(f"{key} constraints must be numbers")
            constraints[key] = value

    if shape_type in ("string", "blob"):
        if "min" in shape and shape["min"] is not None and "minLength" not in constraints:
            value = shape["min"]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ModelValidationError("min length constraints must be numbers")
            constraints["minLength"] = value
        if "max" in shape and shape["max"] is not None and "maxLength" not in constraints:
            value = shape["max"]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ModelValidationError("max length constraints must be numbers")
            constraints["maxLength"] = value
    else:
        for key in ("min", "max"):
            if key in shape and shape[key] is not None:
                value = shape[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ModelValidationError(f"{key} constraints must be numbers")
                constraints[key] = value

    return {key: constraints[key] for key in sorted(constraints)}


def _normalize_member(
    member: dict[str, Any],
    shapes: dict[str, Any],
    shape_id: dict[str, str],
) -> dict[str, Any]:
    target_name = member["shape"]
    target = shapes[target_name]
    target_type = target.get("type")
    if not isinstance(target_type, str):
        raise ModelValidationError(f"shape {target_name!r} has no type")
    normalized: dict[str, Any] = {
        "shape": shape_id[target_name],
        "type": target_type,
    }
    for key in _MEMBER_BINDING_KEYS:
        if key in member:
            normalized[key] = member[key]
    constraints = extract_constraints(member, target_type)
    if constraints:
        normalized["constraints"] = constraints
    return {key: normalized[key] for key in sorted(normalized)}


def _collect_refs(shapes: dict[str, Any]) -> dict[str, set[str]]:
    refs: dict[str, set[str]] = {}
    for shape_name, shape in shapes.items():
        found: set[str] = set()
        members = shape.get("members")
        if isinstance(members, dict):
            for member in members.values():
                if isinstance(member, dict) and isinstance(member.get("shape"), str):
                    found.add(member["shape"])
        if isinstance(shape.get("member"), dict) and isinstance(
            shape["member"].get("shape"), str
        ):
            found.add(shape["member"]["shape"])
        for key in ("key", "value"):
            holder = shape.get(key)
            if isinstance(holder, dict) and isinstance(holder.get("shape"), str):
                found.add(holder["shape"])
        refs[shape_name] = found
    return refs


def _reachable(start: Iterable[str], refs: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(start)
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        seen.add(name)
        stack.extend(refs.get(name, ()))
    return seen


def _operation_shape_refs(operation: dict[str, Any]) -> set[str]:
    refs: set[str] = set()
    for role in ("input", "output"):
        holder = operation.get(role)
        if isinstance(holder, dict) and isinstance(holder.get("shape"), str):
            refs.add(holder["shape"])
    errors = operation.get("errors")
    if isinstance(errors, list):
        for error in errors:
            if isinstance(error, dict) and isinstance(error.get("shape"), str):
                refs.add(error["shape"])
    return refs


def _shape_id_map(
    shapes: dict[str, Any],
    *,
    operations: dict[str, Any],
    extension_operation_names: set[str],
    baseline_namespace: str,
    vendor_namespace: str,
    baseline_shape_names: set[str] | None,
) -> dict[str, str]:
    if baseline_shape_names is None:
        return {
            name: f"{baseline_namespace}#{name}" for name in shapes
        }

    refs = _collect_refs(shapes)
    base_start: set[str] = set()
    ext_start: set[str] = set()
    for op_name, operation in operations.items():
        target = ext_start if op_name in extension_operation_names else base_start
        target.update(_operation_shape_refs(operation))
    base_reachable = _reachable(base_start, refs)
    ext_reachable = _reachable(ext_start, refs)

    mapping: dict[str, str] = {}
    for name in shapes:
        if name in baseline_shape_names:
            namespace = baseline_namespace
        elif name in ext_reachable and name not in base_reachable:
            namespace = vendor_namespace
        else:
            namespace = baseline_namespace
        mapping[name] = f"{namespace}#{name}"
    return mapping


def _normalize_operation(
    op_name: str,
    operation: dict[str, Any],
    shapes: dict[str, Any],
    shape_id: dict[str, str],
    *,
    extension_namespace: str | None = None,
) -> dict[str, Any]:
    http: dict[str, Any] = {}
    raw_http = operation.get("http")
    if isinstance(raw_http, dict):
        if isinstance(raw_http.get("method"), str):
            http["method"] = raw_http["method"].upper()
        if isinstance(raw_http.get("requestUri"), str):
            http["requestUri"] = raw_http["requestUri"]
    if not http:
        http = {}

    input_ref = operation.get("input")
    input_shape_raw = (
        input_ref.get("shape") if isinstance(input_ref, dict) else None
    )
    output_ref = operation.get("output")
    output_shape_raw = (
        output_ref.get("shape") if isinstance(output_ref, dict) else None
    )

    input_shape_id = shape_id[input_shape_raw] if isinstance(input_shape_raw, str) else None
    output_shape_id = (
        shape_id[output_shape_raw] if isinstance(output_shape_raw, str) else None
    )
    errors: list[str] = []
    raw_errors = operation.get("errors")
    if isinstance(raw_errors, list):
        for error in raw_errors:
            if isinstance(error, dict) and isinstance(error.get("shape"), str):
                errors.append(shape_id[error["shape"]])
    errors = sorted(set(errors))

    required: list[str] = []
    if isinstance(input_shape_raw, str):
        raw_input_shape = shapes[input_shape_raw]
        raw_required = raw_input_shape.get("required")
        if isinstance(raw_required, list):
            required = sorted(set(raw_required))

    constraints: dict[str, Any] = {}
    for role, raw_shape_name in (("input", input_shape_raw), ("output", output_shape_raw)):
        if isinstance(raw_shape_name, str):
            raw_shape = shapes[raw_shape_name]
            shape_type = raw_shape.get("type")
            if isinstance(shape_type, str):
                extracted = extract_constraints(raw_shape, shape_type)
                if extracted:
                    constraints[role] = extracted

    normalized: dict[str, Any] = {
        "sourceOperation": op_name,
        "http": http,
        "inputShape": input_shape_id,
        "outputShape": output_shape_id,
        "errors": errors,
        "required": required,
        "constraints": constraints,
    }
    if extension_namespace is not None:
        normalized["id"] = f"{extension_namespace}#{op_name}"
        normalized["namespace"] = extension_namespace
    return {key: normalized[key] for key in sorted(normalized)}


def normalize_botocore_model(
    model: dict[str, Any],
    *,
    vendor: str,
    vendor_namespace: str,
    baseline_namespace: str,
    source: dict[str, Any],
    paginators: dict[str, Any] | None = None,
    waiters: dict[str, Any] | None = None,
    baseline_operation_names: set[str] | None = None,
    baseline_shape_names: set[str] | None = None,
) -> dict[str, Any]:
    """Build the normalized snapshot from validated botocore data."""
    metadata = model["metadata"]
    operations = model["operations"]
    shapes = model["shapes"]

    service_metadata, auth_metadata, endpoint_metadata = _partition_service_metadata(
        metadata
    )

    baseline_short_ops: set[str] | None = None
    if baseline_operation_names is not None:
        baseline_short_ops = {
            name.split("#", 1)[-1] for name in baseline_operation_names
        }
    extension_operation_names = (
        set(operations) - baseline_short_ops if baseline_short_ops is not None else set()
    )

    shape_id = _shape_id_map(
        shapes,
        operations=operations,
        extension_operation_names=extension_operation_names,
        baseline_namespace=baseline_namespace,
        vendor_namespace=vendor_namespace,
        baseline_shape_names=baseline_shape_names,
    )

    normalized_shapes: dict[str, Any] = {}
    for shape_name in sorted(shapes):
        raw_shape = shapes[shape_name]
        shape_type = raw_shape["type"]
        entry: dict[str, Any] = {"type": shape_type}
        members = raw_shape.get("members")
        if isinstance(members, dict):
            normalized_members = {
                member_name: _normalize_member(
                    members[member_name], shapes, shape_id
                )
                for member_name in sorted(members)
            }
            entry["members"] = normalized_members
            required = raw_shape.get("required")
            if isinstance(required, list):
                entry["required"] = sorted(set(required))
            else:
                entry["required"] = []
            if isinstance(raw_shape.get("payload"), str):
                entry["payload"] = raw_shape["payload"]
        if shape_type == "list":
            entry["member"] = _normalize_member(raw_shape["member"], shapes, shape_id)
        elif shape_type == "map":
            entry["key"] = _normalize_member(raw_shape["key"], shapes, shape_id)
            entry["value"] = _normalize_member(raw_shape["value"], shapes, shape_id)
        if raw_shape.get("flattened") is True:
            entry["flattened"] = True
        if raw_shape.get("exception") is True:
            entry["exception"] = True
        raw_error = raw_shape.get("error")
        if isinstance(raw_error, dict):
            normalized_error: dict[str, Any] = {}
            for key in ("code", "httpStatusCode", "senderFault"):
                if key in raw_error:
                    normalized_error[key] = raw_error[key]
            if normalized_error:
                entry["error"] = {
                    key: normalized_error[key] for key in sorted(normalized_error)
                }
        constraints = extract_constraints(raw_shape, shape_type)
        if constraints:
            entry["constraints"] = constraints
        normalized_shapes[shape_id[shape_name]] = {
            key: entry[key] for key in sorted(entry)
        }
    normalized_shapes = {
        shape_id_value: normalized_shapes[shape_id_value]
        for shape_id_value in sorted(normalized_shapes)
    }

    normalized_operations: dict[str, Any] = {}
    normalized_extensions: dict[str, Any] = {}
    for op_name in sorted(operations):
        raw_operation = operations[op_name]
        if op_name in extension_operation_names:
            ext = _normalize_operation(
                op_name,
                raw_operation,
                shapes,
                shape_id,
                extension_namespace=vendor_namespace,
            )
            normalized_extensions[op_name] = ext
        else:
            normalized_operations[f"{baseline_namespace}#{op_name}"] = (
                _normalize_operation(op_name, raw_operation, shapes, shape_id)
            )

    operation_names = set(operations)
    normalized_paginators: dict[str, Any] = {}
    if paginators is not None:
        unknown = sorted(set(paginators) - operation_names)
        if unknown:
            raise ModelValidationError(
                "paginators reference unknown operations: " + ", ".join(unknown)
            )
        normalized_paginators = {
            op_name: _strip_docs(paginators[op_name]) for op_name in sorted(paginators)
        }

    normalized_waiters: dict[str, Any] = {}
    if waiters is not None:
        for waiter_name, config in waiters.items():
            operation_name = config.get("operation")
            if operation_name not in operation_names:
                raise ModelValidationError(
                    f"waiter {waiter_name!r} references unknown operation "
                    f"{operation_name!r}"
                )
        normalized_waiters = {
            name: _strip_docs(waiters[name]) for name in sorted(waiters)
        }

    snapshot: dict[str, Any] = {
        "schemaVersion": 1,
        "vendor": vendor,
        "baselineNamespace": baseline_namespace,
        "vendorNamespace": vendor_namespace,
        "source": source,
        "metadata": service_metadata,
        "auth": auth_metadata,
        "endpoint": endpoint_metadata,
        "paginators": normalized_paginators,
        "waiters": normalized_waiters,
        "operations": normalized_operations,
        "extensions": normalized_extensions,
        "shapes": normalized_shapes,
    }
    # Validate sort/determinism early; canonical_json is also what writers use.
    canonical_json(snapshot)
    return snapshot
