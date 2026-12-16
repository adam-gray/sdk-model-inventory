"""Load the pinned AWS S3 Smithy model as a normalized baseline."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .canonical import read_json_strict, sha256_bytes
from .errors import BaselineError

_IGNORED_TRAITS = {
    "aws.api#service",
    "aws.auth#sigv4",
    "aws.auth#unsignedPayload",
    "aws.customizations#s3UnwrappedXmlOutput",
    "aws.protocols#httpChecksum",
    "aws.protocols#restXml",
    "smithy.api#auth",
    "smithy.api#default",
    "smithy.api#deprecated",
    "smithy.api#documentation",
    "smithy.api#endpoint",
    "smithy.api#enum",
    "smithy.api#enumValue",
    "smithy.api#error",
    "smithy.api#examples",
    "smithy.api#hostLabel",
    "smithy.api#http",
    "smithy.api#httpError",
    "smithy.api#httpHeader",
    "smithy.api#httpLabel",
    "smithy.api#httpPayload",
    "smithy.api#httpPrefixHeaders",
    "smithy.api#httpQuery",
    "smithy.api#idempotencyToken",
    "smithy.api#input",
    "smithy.api#length",
    "smithy.api#output",
    "smithy.api#paginated",
    "smithy.api#pattern",
    "smithy.api#range",
    "smithy.api#readonly",
    "smithy.api#required",
    "smithy.api#sensitive",
    "smithy.api#streaming",
    "smithy.api#suppress",
    "smithy.api#title",
    "smithy.api#xmlAttribute",
    "smithy.api#xmlFlattened",
    "smithy.api#xmlNamespace",
    "smithy.api#xmlName",
    "smithy.rules#clientContextParams",
    "smithy.rules#contextParam",
    "smithy.rules#endpointBdd",
    "smithy.rules#endpointRuleSet",
    "smithy.rules#endpointTests",
    "smithy.rules#staticContextParams",
    "smithy.waiters#waitable",
}


def _require_dict(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise BaselineError(f"{label} must be a JSON object")
    return value


def _smithy_constraints(
    shape_type: str, traits: dict[str, Any]
) -> dict[str, Any]:
    constraints: dict[str, Any] = {}

    length = traits.get("smithy.api#length")
    if length is not None:
        if not isinstance(length, dict):
            raise BaselineError("smithy.api#length trait must be an object")
        if "min" in length:
            key = "minLength" if shape_type in ("string", "blob", "list", "map") else "min"
            constraints[key] = length["min"]
        if "max" in length:
            key = "maxLength" if shape_type in ("string", "blob", "list", "map") else "max"
            constraints[key] = length["max"]

    value_range = traits.get("smithy.api#range")
    if value_range is not None:
        if not isinstance(value_range, dict):
            raise BaselineError("smithy.api#range trait must be an object")
        for key in ("min", "max"):
            if key in value_range:
                constraints[key] = value_range[key]

    pattern = traits.get("smithy.api#pattern")
    if pattern is not None:
        if not isinstance(pattern, str):
            raise BaselineError("smithy.api#pattern trait must be a string")
        constraints["pattern"] = pattern

    legacy_enum = traits.get("smithy.api#enum")
    if legacy_enum is not None:
        if not isinstance(legacy_enum, list):
            raise BaselineError("smithy.api#enum trait must be a list")
        values: list[str] = []
        for item in legacy_enum:
            if isinstance(item, str):
                values.append(item)
            elif isinstance(item, dict) and isinstance(item.get("value"), str):
                values.append(item["value"])
            else:
                raise BaselineError("smithy.api#enum entries must expose string values")
        if values:
            constraints["enum"] = sorted(set(values))

    return {key: constraints[key] for key in sorted(constraints)}


def _member_traits_binding(traits: dict[str, Any]) -> dict[str, Any]:
    binding: dict[str, Any] = {}
    if "smithy.api#httpHeader" in traits:
        binding["location"] = "header"
        binding["locationName"] = traits["smithy.api#httpHeader"]
    elif "smithy.api#httpQuery" in traits:
        binding["location"] = "querystring"
        binding["locationName"] = traits["smithy.api#httpQuery"]
    elif "smithy.api#httpLabel" in traits:
        binding["location"] = "uri"
    elif "smithy.api#httpPayload" in traits:
        binding["location"] = "payload"
    elif "smithy.api#httpPrefixHeaders" in traits:
        binding["location"] = "headers"
        binding["locationName"] = traits["smithy.api#httpPrefixHeaders"]
    elif "smithy.api#xmlAttribute" in traits:
        binding["xmlAttribute"] = True
    if "smithy.api#xmlFlattened" in traits:
        binding["flattened"] = True
    return binding


def _normalize_smithy_shapes(
    shapes: dict[str, Any], *, namespace: str
) -> dict[str, Any]:
    # Determine normalized target types first, including enum -> string.
    shape_types: dict[str, str] = {}
    for shape_id, shape in shapes.items():
        shape = _require_dict(shape, label=f"baseline shape {shape_id!r}")
        if shape_id.startswith(("smithy.api#", "smithy.waiters#")):
            continue
        shape_type = shape.get("type")
        if not isinstance(shape_type, str):
            raise BaselineError(f"baseline shape {shape_id!r} has no type")
        if shape_type in ("operation", "service", "resource"):
            continue
        shape_types[shape_id] = "string" if shape_type == "enum" else shape_type

    normalized: dict[str, Any] = {}
    for shape_id, raw_shape in shapes.items():
        if shape_id not in shape_types:
            continue
        shape_type = raw_shape["type"]
        normalized_type = shape_types[shape_id]
        traits = raw_shape.get("traits")
        if traits is None:
            traits = {}
        if not isinstance(traits, dict):
            raise BaselineError(f"baseline shape {shape_id!r} traits must be an object")
        entry: dict[str, Any] = {"type": normalized_type}

        if shape_type == "enum":
            values: list[str] = []
            members = _require_dict(
                raw_shape.get("members"), label=f"baseline enum {shape_id!r}.members"
            )
            for member_name, member in members.items():
                member = _require_dict(
                    member, label=f"baseline enum {shape_id!r}.members.{member_name}"
                )
                member_traits = member.get("traits") or {}
                value = member_traits.get("smithy.api#enumValue", member_name)
                if not isinstance(value, str):
                    raise BaselineError(
                        f"baseline enum {shape_id!r} member {member_name!r} "
                        "must have a string enumValue"
                    )
                values.append(value)
            constraints = _smithy_constraints(shape_type, traits)
            constraints["enum"] = sorted(set(values))
            entry["constraints"] = {
                key: constraints[key] for key in sorted(constraints)
            }

        if shape_type in ("structure", "union") and isinstance(
            raw_shape.get("members"), dict
        ):
            members = raw_shape["members"]
            normalized_members: dict[str, Any] = {}
            required: list[str] = []
            payload_member: str | None = None
            for member_name in sorted(members):
                member = _require_dict(
                    members[member_name],
                    label=f"baseline shape {shape_id!r}.members.{member_name}",
                )
                target = member.get("target")
                if not isinstance(target, str):
                    raise BaselineError(
                        f"baseline shape {shape_id!r} member {member_name!r} "
                        "has no target"
                    )
                if target not in shape_types:
                    raise BaselineError(
                        f"baseline shape {shape_id!r} member {member_name!r} "
                        f"references unknown shape {target!r}"
                    )
                member_traits = member.get("traits")
                if member_traits is None:
                    member_traits = {}
                if not isinstance(member_traits, dict):
                    raise BaselineError(
                        f"baseline shape {shape_id!r} member {member_name!r} "
                        "traits must be an object"
                    )
                if "smithy.api#required" in member_traits:
                    required.append(member_name)
                member_entry: dict[str, Any] = {
                    "shape": target,
                    "type": shape_types[target],
                }
                member_entry.update(_member_traits_binding(member_traits))
                normalized_members[member_name] = {
                    key: member_entry[key] for key in sorted(member_entry)
                }
                if "smithy.api#httpPayload" in member_traits:
                    payload_member = member_name
            entry["members"] = normalized_members
            entry["required"] = sorted(required)
            if payload_member is not None:
                entry["payload"] = payload_member

        if shape_type == "list":
            member = _require_dict(
                raw_shape.get("member"), label=f"baseline shape {shape_id!r}.member"
            )
            target = member.get("target")
            if not isinstance(target, str) or target not in shape_types:
                raise BaselineError(
                    f"baseline list {shape_id!r} references unknown member {target!r}"
                )
            member_entry: dict[str, Any] = {
                "shape": target,
                "type": shape_types[target],
            }
            member_entry.update(
                _member_traits_binding(member.get("traits") or {})
            )
            entry["member"] = {
                key: member_entry[key] for key in sorted(member_entry)
            }
            if "smithy.api#xmlFlattened" in traits:
                entry["flattened"] = True
        elif shape_type == "map":
            for role in ("key", "value"):
                member = _require_dict(
                    raw_shape.get(role), label=f"baseline shape {shape_id!r}.{role}"
                )
                target = member.get("target")
                if not isinstance(target, str) or target not in shape_types:
                    raise BaselineError(
                        f"baseline map {shape_id!r} {role} references unknown "
                        f"shape {target!r}"
                    )
                member_entry = {"shape": target, "type": shape_types[target]}
                entry[role] = {
                    key: member_entry[key] for key in sorted(member_entry)
                }
            if "smithy.api#xmlFlattened" in traits:
                entry["flattened"] = True

        if shape_type != "enum":
            constraints = _smithy_constraints(shape_type, traits)
            if constraints:
                entry["constraints"] = constraints

        if "smithy.api#streaming" in traits:
            entry["streaming"] = True

        normalized[shape_id] = {key: entry[key] for key in sorted(entry)}
    return normalized


def _operation_target(
    shapes: dict[str, Any],
    op_id: str,
    op_shape: dict[str, Any],
    role: str,
) -> str | None:
    holder = op_shape.get(role)
    if holder is None:
        return None
    if not isinstance(holder, dict) or not isinstance(holder.get("target"), str):
        raise BaselineError(
            f"Smithy operation {op_id!r} {role} has no valid target"
        )
    target = holder["target"]
    if target == "smithy.api#Unit":
        return None
    if target not in shapes:
        raise BaselineError(
            f"Smithy operation {op_id!r} {role} references unknown shape "
            f"{target!r}"
        )
    return target


def normalize_smithy_model(
    document: dict[str, Any], *, sha256: str
) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise BaselineError("Smithy model must be a JSON object")
    shapes = _require_dict(document.get("shapes"), label="Smithy model shapes")
    if not shapes:
        raise BaselineError("Smithy model shapes must not be empty")
    smithy_version = document.get("smithy")
    if smithy_version is not None and not isinstance(smithy_version, str):
        raise BaselineError("Smithy model 'smithy' version must be a string")

    service_ids = [
        shape_id
        for shape_id, shape in shapes.items()
        if isinstance(shape, dict) and shape.get("type") == "service"
    ]
    operation_ids = [
        shape_id
        for shape_id, shape in shapes.items()
        if isinstance(shape, dict) and shape.get("type") == "operation"
    ]
    if not operation_ids:
        raise BaselineError("Smithy model has no operation shapes")

    namespace = None
    if service_ids:
        namespace = service_ids[0].split("#", 1)[0]
    elif "#" in operation_ids[0]:
        namespace = operation_ids[0].split("#", 1)[0]
    if not namespace:
        raise BaselineError("cannot determine Smithy baseline namespace")

    operations: dict[str, Any] = {}
    for op_id in sorted(operation_ids):
        op_shape = shapes[op_id]
        op_name = op_id.split("#", 1)[-1]
        op_traits = op_shape.get("traits") or {}
        if not isinstance(op_traits, dict):
            raise BaselineError(f"Smithy operation {op_id!r} traits must be an object")
        http = {}
        raw_http = op_traits.get("smithy.api#http")
        if isinstance(raw_http, dict):
            if isinstance(raw_http.get("method"), str):
                http["method"] = raw_http["method"].upper()
            if isinstance(raw_http.get("uri"), str):
                http["requestUri"] = raw_http["uri"]

        input_shape = _operation_target(shapes, op_id, op_shape, "input")
        output_shape = _operation_target(shapes, op_id, op_shape, "output")
        errors: list[str] = []
        raw_errors = op_shape.get("errors")
        if raw_errors is not None:
            if not isinstance(raw_errors, list):
                raise BaselineError(f"Smithy operation {op_id!r} errors must be a list")
            for error in raw_errors:
                if not isinstance(error, dict) or not isinstance(error.get("target"), str):
                    raise BaselineError(
                        f"Smithy operation {op_id!r} has an invalid error target"
                    )
                target = error["target"]
                if target == "smithy.api#Unit":
                    continue
                if target not in shapes:
                    raise BaselineError(
                        f"Smithy operation {op_id!r} references unknown error shape "
                        f"{target!r}"
                    )
                errors.append(target)

        required: list[str] = []
        if input_shape is not None:
            input_shape_obj = shapes[input_shape]
            members = input_shape_obj.get("members")
            if isinstance(members, dict):
                for member_name, member in members.items():
                    if not isinstance(member, dict):
                        continue
                    member_traits = member.get("traits") or {}
                    if "smithy.api#required" in member_traits:
                        required.append(member_name)

        constraints: dict[str, Any] = {}
        for role, target in (("input", input_shape), ("output", output_shape)):
            if target is not None:
                shape_obj = shapes[target]
                traits = shape_obj.get("traits") or {}
                shape_type = shape_obj.get("type")
                if isinstance(shape_type, str) and isinstance(traits, dict):
                    extracted = _smithy_constraints(shape_type, traits)
                    if extracted:
                        constraints[role] = extracted

        operations[op_id] = {
            "sourceOperation": op_name,
            "http": http,
            "inputShape": input_shape,
            "outputShape": output_shape,
            "errors": sorted(set(errors)),
            "required": sorted(set(required)),
            "constraints": constraints,
        }

    normalized_shapes = _normalize_smithy_shapes(shapes, namespace=namespace)
    metadata: dict[str, Any] = {}
    if smithy_version is not None:
        metadata["smithy"] = smithy_version
    if service_ids:
        service_shape = shapes[service_ids[0]]
        if isinstance(service_shape.get("version"), str):
            metadata["apiVersion"] = service_shape["version"]
        service_traits = service_shape.get("traits") or {}
        if isinstance(service_traits, dict):
            aws_service = service_traits.get("aws.api#service")
            if isinstance(aws_service, dict):
                metadata["service"] = _strip_unknown_docs(aws_service)
            protocol_traits = sorted(
                trait
                for trait in service_traits
                if trait.startswith("aws.protocols#")
            )
            if protocol_traits:
                metadata["protocolTraits"] = protocol_traits
            auth_traits = sorted(
                trait for trait in service_traits if trait.startswith("aws.auth#")
            )
            if auth_traits:
                metadata["authTraits"] = auth_traits

    return {
        "format": "smithy",
        "namespace": namespace,
        "sha256": sha256,
        "metadata": metadata,
        "operations": {
            op_id: {key: operations[op_id][key] for key in sorted(operations[op_id])}
            for op_id in sorted(operations)
        },
        "shapes": normalized_shapes,
    }


def _strip_unknown_docs(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_unknown_docs(item)
            for key, item in value.items()
            if "documentation" not in key.lower()
        }
    if isinstance(value, list):
        return [_strip_unknown_docs(item) for item in value]
    return value


def _normalize_snapshot_baseline(
    document: dict[str, Any], *, sha256: str
) -> dict[str, Any]:
    if document.get("schemaVersion") != 1:
        raise BaselineError("baseline snapshot schemaVersion must be 1")
    operations = _require_dict(
        document.get("operations"), label="baseline snapshot operations"
    )
    shapes = _require_dict(document.get("shapes"), label="baseline snapshot shapes")
    namespace = document.get("baselineNamespace")
    if not isinstance(namespace, str) or not namespace:
        first = next(iter(operations), None)
        if not isinstance(first, str) or "#" not in first:
            raise BaselineError(
                "baseline snapshot must declare baselineNamespace or namespaced operations"
            )
        namespace = first.split("#", 1)[0]
    return {
        "format": "snapshot",
        "namespace": namespace,
        "sha256": sha256,
        "metadata": document.get("metadata") or {},
        "operations": operations,
        "shapes": shapes,
        "source": document.get("source"),
    }


def load_baseline_bytes(
    data: bytes, *, label: str, sha256: str | None = None
) -> dict[str, Any]:
    """Load a Smithy model or normalized baseline snapshot from bytes."""
    try:
        document = read_json_strict(data, label=label)
    except ValueError as exc:
        raise BaselineError(f"invalid baseline: {exc}") from exc
    digest = sha256 if sha256 is not None else sha256_bytes(data)
    if not isinstance(document, dict):
        raise BaselineError("baseline model must be a JSON object")
    if "shapes" in document and (
        "smithy" in document or any(
            isinstance(shape, dict) and shape.get("type") == "service"
            for shape in (document.get("shapes") or {}).values()
        )
    ):
        return normalize_smithy_model(document, sha256=digest)
    if document.get("schemaVersion") == 1 and "operations" in document and "shapes" in document:
        return _normalize_snapshot_baseline(document, sha256=digest)
    raise BaselineError(
        "unrecognized baseline format; expected a Smithy model JSON or a "
        "normalized snapshot"
    )


def load_baseline(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load either a raw Smithy JSON model or a normalized baseline snapshot."""
    baseline_path = Path(path)
    try:
        data = baseline_path.read_bytes()
    except OSError as exc:
        raise BaselineError(f"cannot read baseline {baseline_path}: {exc}") from exc
    return load_baseline_bytes(data, label=str(baseline_path))


def baseline_provenance(baseline: dict[str, Any]) -> dict[str, Any]:
    info: dict[str, Any] = {
        "format": baseline["format"],
        "namespace": baseline["namespace"],
        "sha256": baseline["sha256"],
        "operationCount": len(baseline["operations"]),
    }
    if baseline.get("source"):
        info["source"] = baseline["source"]
    return info


def baseline_operation_names(baseline: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for op_id, operation in baseline["operations"].items():
        name = operation.get("sourceOperation") if isinstance(operation, dict) else None
        if not isinstance(name, str):
            name = op_id.split("#", 1)[-1]
        names.add(name)
    return names


def baseline_shape_names(baseline: dict[str, Any]) -> set[str]:
    return {shape_id.split("#", 1)[-1] for shape_id in baseline["shapes"]}
