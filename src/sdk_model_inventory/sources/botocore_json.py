"""Loader and structural validator for botocore-style ``service-2.json`` models.

The loader extracts facts that describe the wire API. Documentation, examples,
retry configuration, and client-side validation settings are intentionally not
part of the normalized model.
"""

from __future__ import annotations

from typing import Any

from ..canonical import read_json_strict
from ..errors import ModelValidationError


def _parse_json(data: bytes, *, label: str) -> Any:
    try:
        return read_json_strict(data, label=label)
    except ValueError as exc:
        raise ModelValidationError(str(exc)) from exc


def _require_object(value: Any, *, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ModelValidationError(f"{label} must be a JSON object")
    return value


def _require_string(value: Any, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ModelValidationError(f"{label} must be a non-empty string")
    return value


def _validate_shape_reference(
    shapes: dict[str, Any], raw_name: Any, *, label: str
) -> str:
    name = _require_string(raw_name, label=label)
    if name not in shapes:
        raise ModelValidationError(f"{label} references unknown shape {name!r}")
    return name


def _validate_optional_shape_ref(
    shapes: dict[str, Any], holder: dict[str, Any], key: str, *, label: str
) -> None:
    if key not in holder:
        return
    ref = _require_object(holder[key], label=f"{label}.{key}")
    _validate_shape_reference(shapes, ref.get("shape"), label=f"{label}.{key}.shape")


def load_botocore_model(data: bytes, *, label: str = "service-2.json") -> dict[str, Any]:
    """Parse and validate a botocore service model."""
    raw = _parse_json(data, label=label)
    model = _require_object(raw, label=f"{label}: model")
    metadata = _require_object(model.get("metadata"), label=f"{label}: metadata")
    if not metadata:
        raise ModelValidationError(f"{label}: metadata must not be empty")
    operations = _require_object(model.get("operations"), label=f"{label}: operations")
    shapes = _require_object(model.get("shapes"), label=f"{label}: shapes")
    if not operations:
        raise ModelValidationError(f"{label}: operations must not be empty")
    if not shapes:
        raise ModelValidationError(f"{label}: shapes must not be empty")

    for op_name, op in operations.items():
        op_label = f"{label}: operation {op_name!r}"
        op = _require_object(op, label=op_label)
        declared_name = op.get("name")
        if declared_name is not None and declared_name != op_name:
            raise ModelValidationError(
                f"{op_label} declares mismatched name {declared_name!r}"
            )
        _validate_optional_shape_ref(shapes, op, "input", label=op_label)
        _validate_optional_shape_ref(shapes, op, "output", label=op_label)
        if "http" in op:
            http = _require_object(op["http"], label=f"{op_label}.http")
            if "method" in http:
                _require_string(http["method"], label=f"{op_label}.http.method")
            if "requestUri" in http:
                _require_string(
                    http["requestUri"], label=f"{op_label}.http.requestUri"
                )
        errors = op.get("errors")
        if errors is not None:
            if not isinstance(errors, list):
                raise ModelValidationError(f"{op_label}.errors must be a list")
            for index, error in enumerate(errors):
                error_obj = _require_object(
                    error, label=f"{op_label}.errors[{index}]"
                )
                _validate_shape_reference(
                    shapes,
                    error_obj.get("shape"),
                    label=f"{op_label}.errors[{index}].shape",
                )

    for shape_name, shape in shapes.items():
        shape_label = f"{label}: shape {shape_name!r}"
        shape = _require_object(shape, label=shape_label)
        shape_type = _require_string(shape.get("type"), label=f"{shape_label}.type")

        if "members" in shape:
            members = _require_object(shape["members"], label=f"{shape_label}.members")
            for member_name, member in members.items():
                member_label = f"{shape_label}.members.{member_name}"
                member = _require_object(member, label=member_label)
                _validate_shape_reference(
                    shapes, member.get("shape"), label=f"{member_label}.shape"
                )
            required = shape.get("required")
            if required is not None:
                if not isinstance(required, list) or not all(
                    isinstance(name, str) for name in required
                ):
                    raise ModelValidationError(
                        f"{shape_label}.required must be a list of member names"
                    )
                missing = sorted(set(required) - set(members))
                if missing:
                    raise ModelValidationError(
                        f"{shape_label}.required references unknown members: "
                        + ", ".join(missing)
                    )

        if shape_type == "list":
            member = _require_object(shape.get("member"), label=f"{shape_label}.member")
            _validate_shape_reference(
                shapes, member.get("shape"), label=f"{shape_label}.member.shape"
            )
        elif shape_type == "map":
            key = _require_object(shape.get("key"), label=f"{shape_label}.key")
            value = _require_object(shape.get("value"), label=f"{shape_label}.value")
            _validate_shape_reference(
                shapes, key.get("shape"), label=f"{shape_label}.key.shape"
            )
            _validate_shape_reference(
                shapes, value.get("shape"), label=f"{shape_label}.value.shape"
            )

        enum_values = shape.get("enum")
        if enum_values is not None and (
            not isinstance(enum_values, list)
            or not all(isinstance(item, str) for item in enum_values)
        ):
            raise ModelValidationError(
                f"{shape_label}.enum must be a list of strings"
            )
        pattern = shape.get("pattern")
        if pattern is not None and not isinstance(pattern, str):
            raise ModelValidationError(f"{shape_label}.pattern must be a string")
        for numeric_key in ("min", "max", "minLength", "maxLength"):
            numeric = shape.get(numeric_key)
            if numeric is not None and (
                isinstance(numeric, bool) or not isinstance(numeric, (int, float))
            ):
                raise ModelValidationError(
                    f"{shape_label}.{numeric_key} must be a number"
                )

    return model


def load_paginators(
    data: bytes, *, label: str, operation_names: set[str]
) -> dict[str, Any]:
    raw = _parse_json(data, label=label)
    document = _require_object(raw, label=f"{label}: paginators")
    pagination = _require_object(
        document.get("pagination"), label=f"{label}: pagination"
    )
    for op_name, config in pagination.items():
        config_label = f"{label}: paginator {op_name!r}"
        _require_object(config, label=config_label)
        if op_name not in operation_names:
            raise ModelValidationError(
                f"{config_label} references an unknown operation {op_name!r}"
            )
    return pagination


def load_waiters(
    data: bytes, *, label: str, operation_names: set[str]
) -> dict[str, Any]:
    raw = _parse_json(data, label=label)
    document = _require_object(raw, label=f"{label}: waiters")
    waiters = _require_object(document.get("waiters"), label=f"{label}: waiters")
    for waiter_name, config in waiters.items():
        waiter_label = f"{label}: waiter {waiter_name!r}"
        config = _require_object(config, label=waiter_label)
        op_name = _require_string(
            config.get("operation"), label=f"{waiter_label}.operation"
        )
        if op_name not in operation_names:
            raise ModelValidationError(
                f"{waiter_label} references an unknown operation {op_name!r}"
            )
        acceptors = config.get("acceptors")
        if acceptors is not None and not isinstance(acceptors, list):
            raise ModelValidationError(f"{waiter_label}.acceptors must be a list")
    return waiters


def load_endpoint_rule_set(data: bytes, *, label: str) -> dict[str, Any]:
    raw = _parse_json(data, label=label)
    document = _require_object(raw, label=f"{label}: endpoint rule set")
    version = document.get("version")
    if version is not None and not isinstance(version, str):
        raise ModelValidationError(f"{label}: version must be a string")
    return document
