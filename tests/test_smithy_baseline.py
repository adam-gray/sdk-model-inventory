from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import base_baseline, build_fixture_snapshot, write_baseline

from sdk_model_inventory.errors import BaselineError
from sdk_model_inventory.smithy_baseline import (
    baseline_operation_names,
    baseline_shape_names,
    load_baseline,
)


def test_loads_smithy_baseline(tmp_path: Path) -> None:
    baseline = load_baseline(write_baseline(tmp_path))
    assert baseline["format"] == "smithy"
    assert baseline["namespace"] == "com.amazonaws.s3"
    assert baseline_operation_names(baseline) == {
        "PutObject",
        "GetObject",
        "ListObjectsV2",
        "SelectObjectContent",
    }
    assert "ObjectKey" in baseline_shape_names(baseline)
    put = baseline["operations"]["com.amazonaws.s3#PutObject"]
    assert put["http"] == {
        "method": "PUT",
        "requestUri": "/{Bucket}/{Key+}?x-id=PutObject",
    }
    assert put["inputShape"] == "com.amazonaws.s3#PutObjectRequest"
    assert put["required"] == ["Bucket", "Key"]
    assert put["errors"] == ["com.amazonaws.s3#InvalidRequest"]
    put_request = baseline["shapes"]["com.amazonaws.s3#PutObjectRequest"]
    assert put_request["required"] == ["Bucket", "Key"]
    assert put_request["members"]["Bucket"] == {
        "location": "uri",
        "shape": "com.amazonaws.s3#BucketName",
        "type": "string",
    }
    acl = baseline["shapes"]["com.amazonaws.s3#ObjectCannedACL"]
    assert acl["type"] == "string"
    assert acl["constraints"]["enum"] == [
        "authenticated-read",
        "private",
        "public-read",
    ]
    key = baseline["shapes"]["com.amazonaws.s3#ObjectKey"]
    assert key["constraints"] == {"minLength": 1}
    assert baseline["metadata"]["apiVersion"] == "2006-03-01"
    assert baseline["metadata"]["service"]["sdkId"] == "S3"
    assert baseline["sha256"]


def test_loads_normalized_snapshot_as_baseline(tmp_path: Path) -> None:
    snapshot = build_fixture_snapshot(tmp_path)
    path = tmp_path / "baseline-snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    baseline = load_baseline(path)
    assert baseline["format"] == "snapshot"
    assert baseline["namespace"] == "com.amazonaws.s3"
    assert "com.amazonaws.s3#PutObject" in baseline["operations"]
    assert "com.amazonaws.s3#ObjectKey" in baseline["shapes"]


def test_malformed_baseline_fails(tmp_path: Path) -> None:
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{nope", encoding="utf-8")
    with pytest.raises(BaselineError, match="invalid baseline"):
        load_baseline(bad_json)

    wrong = tmp_path / "wrong.json"
    wrong.write_text(json.dumps({"hello": "world"}), encoding="utf-8")
    with pytest.raises(BaselineError, match="unrecognized baseline format"):
        load_baseline(wrong)

    baseline = base_baseline()
    baseline["shapes"]["com.amazonaws.s3#PutObject"]["input"]["target"] = (
        "com.amazonaws.s3#Missing"
    )
    missing = tmp_path / "missing.json"
    missing.write_text(json.dumps(baseline), encoding="utf-8")
    with pytest.raises(BaselineError, match="references unknown shape"):
        load_baseline(missing)

    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text(
        '{"smithy":"2.0","shapes":{},"shapes":{}}', encoding="utf-8"
    )
    with pytest.raises(BaselineError, match="duplicate JSON key"):
        load_baseline(duplicate)
