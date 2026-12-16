from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from helpers import (
    MODEL_REL,
    base_paginators,
    base_waiters,
    build_fixture_snapshot,
    fresh_extension_model,
    write_baseline,
    write_source,
)

from sdk_model_inventory.canonical import canonical_json
from sdk_model_inventory.errors import ModelValidationError, SourceError
from sdk_model_inventory.snapshot import build_snapshot
from sdk_model_inventory.sources.resolver import parse_source_descriptor


def test_snapshot_is_deterministic(tmp_path: Path) -> None:
    descriptor, cache, _ = write_source(tmp_path)
    baseline = write_baseline(tmp_path)
    first = build_snapshot(descriptor, source_dir=cache, baseline_path=baseline)
    second = build_snapshot(descriptor, source_dir=cache, baseline_path=baseline)
    assert canonical_json(first, pretty=True) == canonical_json(second, pretty=True)


def test_documentation_and_formatting_churn_is_ignored(tmp_path: Path) -> None:
    model = fresh_extension_model()
    first = build_fixture_snapshot(tmp_path / "one", model=copy.deepcopy(model))

    changed = copy.deepcopy(model)
    changed["metadata"]["documentation"] = "completely different service docs"
    changed["operations"]["PutObject"]["documentation"] = "new docs"
    changed["operations"]["PutObject"]["documentationUrl"] = "https://other.invalid"
    changed["shapes"]["PutObjectRequest"]["documentation"] = "new shape docs"
    changed["shapes"]["ObjectKey"]["documentation"] = "new key docs"
    # Reverse declaration order; formatting also changes via indent/separators.
    changed["operations"] = dict(reversed(list(changed["operations"].items())))
    changed["shapes"] = dict(reversed(list(changed["shapes"].items())))
    model_bytes = json.dumps(changed, sort_keys=False, separators=(",", ":")).encode()
    second_dir = tmp_path / "two"
    second_dir.mkdir()
    second_desc, second_cache, _ = write_source(
        second_dir, model_bytes=model_bytes
    )
    second = build_snapshot(
        second_desc,
        source_dir=second_cache,
        baseline_path=write_baseline(second_dir),
    )

    for section in (
        "metadata",
        "auth",
        "endpoint",
        "paginators",
        "waiters",
        "operations",
        "extensions",
        "shapes",
    ):
        assert first[section] == second[section], section
    assert first["source"]["sha256"] != second["source"]["sha256"]


def test_extracts_separated_metadata_and_constraints(tmp_path: Path) -> None:
    snapshot = build_fixture_snapshot(tmp_path)
    assert snapshot["schemaVersion"] == 1
    assert snapshot["vendor"] == "fixture-cos"
    assert snapshot["baselineNamespace"] == "com.amazonaws.s3"
    assert snapshot["vendorNamespace"] == "com.fixture.cos"

    assert snapshot["metadata"]["protocol"] == "rest-xml"
    assert snapshot["metadata"]["apiVersion"] == "2006-03-01"
    assert "signatureVersion" not in snapshot["metadata"]
    assert snapshot["auth"] == {"signatureVersion": "s3v4"}
    assert snapshot["endpoint"]["endpointPrefix"] == "s3"
    assert snapshot["endpoint"]["globalEndpoint"] == "s3.amazonaws.com"
    assert snapshot["endpoint"]["ruleset"]["version"] == "1.0"
    assert "retryMode" not in snapshot["metadata"]
    assert "maxRetries" not in snapshot["metadata"]
    assert "documentation" not in json.dumps(snapshot)

    assert set(snapshot["paginators"]) == {"ListObjectsV2"}
    assert set(snapshot["waiters"]) == {"ObjectExists"}
    assert "documentation" not in snapshot["waiters"]["ObjectExists"]

    key_shape = snapshot["shapes"]["com.amazonaws.s3#ObjectKey"]
    assert key_shape["type"] == "string"
    assert key_shape["constraints"] == {"minLength": 1, "maxLength": 1024}
    part_shape = snapshot["shapes"]["com.amazonaws.s3#PartNumber"]
    assert part_shape["constraints"] == {"min": 1, "max": 10000}
    copy_shape = snapshot["shapes"]["com.amazonaws.s3#CopySource"]
    assert copy_shape["constraints"]["pattern"] == "^\\/.+\\/.+$"
    acl_shape = snapshot["shapes"]["com.amazonaws.s3#ObjectCannedACL"]
    assert acl_shape["constraints"]["enum"] == [
        "authenticated-read",
        "private",
        "public-read",
    ]
    metadata_shape = snapshot["shapes"]["com.amazonaws.s3#Metadata"]
    assert metadata_shape["type"] == "map"
    assert metadata_shape["key"]["type"] == "string"
    assert metadata_shape["value"] == {
        "shape": "com.amazonaws.s3#String",
        "type": "string",
    }
    list_shape = snapshot["shapes"]["com.amazonaws.s3#TagSet"]
    assert list_shape["flattened"] is True
    assert list_shape["member"]["shape"] == "com.amazonaws.s3#String"

    put_request = snapshot["shapes"]["com.amazonaws.s3#PutObjectRequest"]
    assert put_request["required"] == ["Bucket", "Key"]
    assert put_request["members"]["Bucket"]["location"] == "uri"
    assert put_request["members"]["ACL"]["locationName"] == "x-amz-acl"
    put_op = snapshot["operations"]["com.amazonaws.s3#PutObject"]
    assert put_op["http"] == {"method": "PUT", "requestUri": "/{Bucket}/{Key+}"}
    assert put_op["inputShape"] == "com.amazonaws.s3#PutObjectRequest"
    assert put_op["outputShape"] == "com.amazonaws.s3#PutObjectOutput"
    assert put_op["errors"] == ["com.amazonaws.s3#InvalidRequest"]
    assert put_op["required"] == ["Bucket", "Key"]
    assert put_op["constraints"] == {}
    assert snapshot["source"]["file"] == MODEL_REL
    assert len(snapshot["source"]["files"]) == 4


def test_arrays_and_keys_are_normalized(tmp_path: Path) -> None:
    model = fresh_extension_model()
    model["shapes"]["ObjectCannedACL"]["enum"] = [
        "public-read",
        "private",
        "public-read",
        "authenticated-read",
    ]
    model["shapes"]["PutObjectRequest"]["required"] = ["Key", "Bucket"]
    model["operations"]["PutObject"]["errors"] = [
        {"shape": "NoSuchKey"},
        {"shape": "InvalidRequest"},
        {"shape": "InvalidRequest"},
    ]
    snapshot = build_fixture_snapshot(tmp_path, model=model)
    acl = snapshot["shapes"]["com.amazonaws.s3#ObjectCannedACL"]
    assert acl["constraints"]["enum"] == [
        "authenticated-read",
        "private",
        "public-read",
    ]
    assert snapshot["shapes"]["com.amazonaws.s3#PutObjectRequest"]["required"] == [
        "Bucket",
        "Key",
    ]
    assert snapshot["operations"]["com.amazonaws.s3#PutObject"]["errors"] == [
        "com.amazonaws.s3#InvalidRequest",
        "com.amazonaws.s3#NoSuchKey",
    ]
    assert list(snapshot["shapes"]) == sorted(snapshot["shapes"])
    assert list(snapshot["operations"]) == sorted(snapshot["operations"])
    assert list(snapshot["extensions"]) == sorted(snapshot["extensions"])
    assert list(snapshot["shapes"]["com.amazonaws.s3#PutObjectRequest"]["members"]) == sorted(
        snapshot["shapes"]["com.amazonaws.s3#PutObjectRequest"]["members"]
    )


def test_extension_detection_relative_to_baseline(tmp_path: Path) -> None:
    snapshot = build_fixture_snapshot(tmp_path)
    assert sorted(snapshot["extensions"]) == ["AddLegalHold"]
    extension = snapshot["extensions"]["AddLegalHold"]
    assert extension["id"] == "com.fixture.cos#AddLegalHold"
    assert extension["namespace"] == "com.fixture.cos"
    assert extension["sourceOperation"] == "AddLegalHold"
    assert extension["inputShape"] == "com.fixture.cos#LegalHoldRequest"
    assert "com.amazonaws.s3#AddLegalHold" not in snapshot["operations"]
    assert "com.amazonaws.s3#PutObject" in snapshot["operations"]
    assert "com.fixture.cos#LegalHoldRequest" in snapshot["shapes"]
    assert "com.amazonaws.s3#LegalHoldRequest" not in snapshot["shapes"]
    assert snapshot["shapes"]["com.fixture.cos#LegalHoldRequest"]["members"][
        "Bucket"
    ]["shape"] == "com.amazonaws.s3#BucketName"
    assert snapshot["shapes"]["com.amazonaws.s3#ObjectKey"][
        "constraints"
    ]["minLength"] == 1
    assert snapshot["baseline"]["namespace"] == "com.amazonaws.s3"
    assert snapshot["baseline"]["operationCount"] == 4


def test_snapshot_without_baseline_keeps_all_operations(tmp_path: Path) -> None:
    snapshot = build_fixture_snapshot(tmp_path, baseline=False)
    assert "com.amazonaws.s3#AddLegalHold" in snapshot["operations"]
    assert snapshot["extensions"] == {}
    assert "baseline" not in snapshot


def test_lock_wrapper_and_source_parsing() -> None:
    descriptor = parse_source_descriptor(
        {
            "vendorSdk": {
                "vendor": "acme-storage",
                "repo": "https://github.com/acme/sdk",
                "ref": "1.2.3",
                "files": ["sdk/data/service-2.json"],
                "modelSha256": "a" * 64,
            }
        }
    )
    assert descriptor.vendor == "acme-storage"
    assert descriptor.vendor_namespace == "com.acme.storage"
    assert descriptor.files[0].role == "model"
    assert descriptor.files[0].expected_sha256 == "a" * 64


def test_malformed_and_partial_models_fail_clearly(tmp_path: Path) -> None:
    bad_cases = [
        (b"{not json", "invalid JSON"),
        (b'{"metadata":{},"metadata":{},"operations":{},"shapes":{}}', "duplicate JSON key"),
        (
            json.dumps(
                {"metadata": {}, "operations": {}, "shapes": {}}
            ).encode(),
            "metadata must not be empty",
        ),
    ]
    for index, (payload, message) in enumerate(bad_cases):
        case_dir = tmp_path / str(index)
        case_dir.mkdir()
        desc, cache, _ = write_source(
            case_dir, model={}, model_bytes=payload, include_aux=False
        )
        with pytest.raises(ModelValidationError, match=message):
            build_snapshot(desc, source_dir=cache)

    broken = fresh_extension_model()
    broken["operations"]["PutObject"]["input"]["shape"] = "MissingShape"
    with pytest.raises(ModelValidationError, match="unknown shape 'MissingShape'"):
        build_fixture_snapshot(tmp_path / "missing-ref", model=broken)

    broken_required = fresh_extension_model()
    broken_required["shapes"]["PutObjectRequest"]["required"] = ["MissingMember"]
    with pytest.raises(ModelValidationError, match="unknown members: MissingMember"):
        build_fixture_snapshot(tmp_path / "bad-required", model=broken_required)

    broken_enum = fresh_extension_model()
    broken_enum["shapes"]["ObjectCannedACL"]["enum"] = ["ok", 3]
    with pytest.raises(ModelValidationError, match="enum must be a list of strings"):
        build_fixture_snapshot(tmp_path / "bad-enum", model=broken_enum)

    bad_paginator = base_paginators()
    bad_paginator["pagination"]["MissingOperation"] = {"input_token": "X"}
    with pytest.raises(ModelValidationError, match="unknown operation 'MissingOperation'"):
        build_fixture_snapshot(
            tmp_path / "bad-paginator", paginators=bad_paginator
        )

    bad_waiter = base_waiters()
    bad_waiter["waiters"]["ObjectExists"]["operation"] = "MissingOperation"
    with pytest.raises(ModelValidationError, match="unknown operation 'MissingOperation'"):
        build_fixture_snapshot(tmp_path / "bad-waiter", waiters=bad_waiter)


def test_missing_source_and_hash_mismatch(tmp_path: Path) -> None:
    descriptor, cache, _ = write_source(tmp_path)
    (cache / MODEL_REL).unlink()
    with pytest.raises(SourceError, match="not found"):
        build_snapshot(descriptor, source_dir=cache)

    second = tmp_path / "hash"
    second.mkdir()
    descriptor2, cache2, _ = write_source(
        second, expected_hash_override="0" * 64
    )
    with pytest.raises(SourceError, match="sha256 mismatch"):
        build_snapshot(descriptor2, source_dir=cache2)
