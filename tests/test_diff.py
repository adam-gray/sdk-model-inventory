from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from helpers import (
    base_baseline,
    build_fixture_snapshot,
    fresh_extension_model,
    fresh_model,
    write_baseline,
)

from sdk_model_inventory.canonical import canonical_json
from sdk_model_inventory.diff import compare_to_baseline, diff_snapshots
from sdk_model_inventory.smithy_baseline import load_baseline


def _pair(
    tmp_path: Path,
    old_model: dict[str, Any],
    new_model: dict[str, Any],
    *,
    with_baseline: bool = True,
    **source_kwargs: Any,
) -> tuple[dict[str, Any], dict[str, Any]]:
    old_dir = tmp_path / "old"
    new_dir = tmp_path / "new"
    old = build_fixture_snapshot(
        old_dir, model=old_model, baseline=with_baseline, **source_kwargs
    )
    new = build_fixture_snapshot(
        new_dir, model=new_model, baseline=with_baseline, **source_kwargs
    )
    return old, new


def _categories(report: dict[str, Any]) -> list[str]:
    return [change["category"] for change in report["changes"]]


def test_operation_added_removed_and_renamed(tmp_path: Path) -> None:
    old_model = fresh_model()
    new_model = fresh_model()
    removed = new_model["operations"].pop("ListObjectsV2")
    assert removed
    renamed = new_model["operations"].pop("GetObject")
    renamed["name"] = "FetchObject"
    new_model["operations"]["FetchObject"] = renamed
    new_model["operations"]["DeleteObject"] = {
        "name": "DeleteObject",
        "http": {"method": "DELETE", "requestUri": "/{Bucket}/{Key+}"},
        "input": {"shape": "GetObjectRequest"},
    }
    old, new = _pair(
        tmp_path,
        old_model,
        new_model,
        with_baseline=False,
        include_aux=False,
    )
    report = diff_snapshots(old, new)
    changes = report["changes"]

    added = [c for c in changes if c["category"] == "operation-added"]
    removed_changes = [c for c in changes if c["category"] == "operation-removed"]
    renamed_changes = [c for c in changes if c["category"] == "operation-renamed"]
    assert [c["target"] for c in added] == ["com.amazonaws.s3#DeleteObject"]
    assert [c["target"] for c in removed_changes] == [
        "com.amazonaws.s3#ListObjectsV2"
    ]
    assert len(renamed_changes) == 1
    assert renamed_changes[0]["old"] == "com.amazonaws.s3#GetObject"
    assert renamed_changes[0]["new"] == "com.amazonaws.s3#FetchObject"
    assert added[0]["new"]["http"]["method"] == "DELETE"


def test_input_and_output_member_changes(tmp_path: Path) -> None:
    old_model = fresh_model()
    new_model = fresh_model()
    new_model["shapes"]["PutObjectRequest"]["members"]["Tagging"] = {
        "shape": "String",
        "location": "querystring",
        "locationName": "tagging",
    }
    del new_model["shapes"]["PutObjectOutput"]["members"]["ETag"]
    new_model["shapes"]["GetObjectRequest"]["members"]["PartNumber"] = {
        "shape": "PartNumberText",
        "location": "querystring",
    }
    new_model["shapes"]["PartNumberText"] = {"type": "string"}
    new_model["shapes"]["GetObjectOutput"]["members"]["Metadata"] = {
        "shape": "Metadata"
    }
    old, new = _pair(tmp_path, old_model, new_model)
    report = diff_snapshots(old, new)
    by_category = {}
    for change in report["changes"]:
        by_category.setdefault(change["category"], []).append(change)

    assert by_category["input-member-added"][0]["target"] == (
        "com.amazonaws.s3#PutObjectRequest"
    )
    assert by_category["input-member-added"][0]["new"]["shape"] == (
        "com.amazonaws.s3#String"
    )
    assert by_category["output-member-removed"][0]["path"] == (
        "shapes.com.amazonaws.s3#PutObjectOutput.members.ETag"
    )
    assert by_category["input-member-type-changed"][0]["path"] == (
        "shapes.com.amazonaws.s3#GetObjectRequest.members.PartNumber.type"
    )
    assert by_category["input-member-type-changed"][0]["old"] == "integer"
    assert by_category["input-member-type-changed"][0]["new"] == "string"
    assert by_category["output-member-added"][0]["path"] == (
        "shapes.com.amazonaws.s3#GetObjectOutput.members.Metadata"
    )
    assert any(
        c["category"] == "shape-added"
        and c["target"] == "com.amazonaws.s3#PartNumberText"
        for c in report["changes"]
    )


def test_required_field_added_and_removed(tmp_path: Path) -> None:
    old_model = fresh_model()
    new_model = fresh_model()
    new_model["shapes"]["PutObjectRequest"]["required"].append("ACL")
    new_model["shapes"]["GetObjectRequest"]["required"].remove("Key")
    old, new = _pair(tmp_path, old_model, new_model)
    report = diff_snapshots(old, new)
    added = [c for c in report["changes"] if c["category"] == "required-field-added"]
    removed = [c for c in report["changes"] if c["category"] == "required-field-removed"]
    assert [(c["target"], c["new"]) for c in added] == [
        ("com.amazonaws.s3#PutObjectRequest", "ACL")
    ]
    assert [(c["target"], c["old"]) for c in removed] == [
        ("com.amazonaws.s3#GetObjectRequest", "Key")
    ]


def test_enum_and_constraint_changes(tmp_path: Path) -> None:
    old_model = fresh_model()
    new_model = fresh_model()
    new_model["shapes"]["ObjectCannedACL"]["enum"] = [
        "public-read",
        "private",
        "public-read-write",
    ]
    new_model["shapes"]["ObjectKey"]["min"] = 2
    del new_model["shapes"]["ObjectKey"]["max"]
    new_model["shapes"]["PartNumber"]["max"] = 500
    new_model["shapes"]["ETag"]["pattern"] = "^[a-f0-9]+$"
    del new_model["shapes"]["CopySource"]["pattern"]
    old, new = _pair(tmp_path, old_model, new_model)
    report = diff_snapshots(old, new)
    categories = _categories(report)
    assert categories.count("enum-value-added") == 1
    assert categories.count("enum-value-removed") == 1
    enum_added = next(c for c in report["changes"] if c["category"] == "enum-value-added")
    enum_removed = next(
        c for c in report["changes"] if c["category"] == "enum-value-removed"
    )
    assert enum_added["new"] == "public-read-write"
    assert enum_removed["old"] == "authenticated-read"

    tightened = {
        (c["path"], c.get("old"), c.get("new"))
        for c in report["changes"]
        if c["category"] == "constraint-tightened"
    }
    loosened = {
        (c["path"], c.get("old"), c.get("new"))
        for c in report["changes"]
        if c["category"] == "constraint-loosened"
    }
    assert (
        "shapes.com.amazonaws.s3#ObjectKey.constraints.minLength",
        1,
        2,
    ) in tightened
    assert (
        "shapes.com.amazonaws.s3#PartNumber.constraints.max",
        10000,
        500,
    ) in tightened
    assert (
        "shapes.com.amazonaws.s3#ETag.constraints.pattern",
        None,
        "^[a-f0-9]+$",
    ) in tightened
    assert (
        "shapes.com.amazonaws.s3#ObjectKey.constraints.maxLength",
        1024,
        None,
    ) in loosened
    assert (
        "shapes.com.amazonaws.s3#CopySource.constraints.pattern",
        "^\\/.+\\/.+$",
        None,
    ) in loosened


def test_extension_added_changed_and_removed(tmp_path: Path) -> None:
    old_model = fresh_extension_model()
    new_model = fresh_extension_model()
    new_model["operations"]["AddLegalHold"]["http"]["requestUri"] = (
        "/{Bucket}/{Key+}?legalHold&remove"
    )
    new_model["operations"]["DeleteLegalHold"] = {
        "name": "DeleteLegalHold",
        "http": {"method": "DELETE", "requestUri": "/{Bucket}/{Key+}?legalHold"},
        "input": {"shape": "LegalHoldRequest"},
    }
    old, new = _pair(tmp_path, old_model, new_model)
    report = diff_snapshots(old, new)
    assert "extension-added" in _categories(report)
    assert "extension-changed" in _categories(report)
    added = next(c for c in report["changes"] if c["category"] == "extension-added")
    assert added["target"] == "com.fixture.cos#DeleteLegalHold"
    changed = [
        c for c in report["changes"] if c["category"] == "extension-changed"
    ]
    assert changed[0]["path"] == "extensions.AddLegalHold.http"

    removal_old, removal_new = _pair(tmp_path / "removal", old_model, fresh_model())
    removal_report = diff_snapshots(removal_old, removal_new)
    removed = [
        c for c in removal_report["changes"] if c["category"] == "extension-removed"
    ]
    assert len(removed) == 1
    assert removed[0]["target"] == "com.fixture.cos#AddLegalHold"


def test_metadata_auth_endpoint_changes_are_separate(tmp_path: Path) -> None:
    old_model = fresh_model()
    new_model = fresh_model()
    new_model["metadata"]["protocol"] = "rest-json"
    new_model["metadata"]["signatureVersion"] = "v4"
    new_model["metadata"]["globalEndpoint"] = "s3.example.invalid"
    old, new = _pair(tmp_path, old_model, new_model)
    # Also exercise paginator/waiter changes through source overrides.
    old = build_fixture_snapshot(
        tmp_path / "old2",
        model=old_model,
        baseline=False,
    )
    new = build_fixture_snapshot(
        tmp_path / "new2",
        model=new_model,
        baseline=False,
        paginators={
            "pagination": {
                "ListObjectsV2": {
                    "input_token": "StartAfter",
                    "output_token": "NextContinuationToken",
                    "limit_key": "MaxKeys",
                    "result_key": "Contents",
                }
            }
        },
        waiters={
            "version": 2,
            "waiters": {
                "ObjectExists": {
                    "delay": 10,
                    "operation": "GetObject",
                    "maxAttempts": 20,
                    "acceptors": [
                        {"expected": 200, "matcher": "status", "state": "success"}
                    ],
                }
            },
        },
    )
    report = diff_snapshots(old, new)
    assert report["changes"] == []
    assert report["summary"]["totalChanges"] == 0
    sections = {item["section"] for item in report["metadataChanges"]}
    assert sections == {"metadata", "auth", "endpoint", "paginators", "waiters"}
    categories = {item["category"] for item in report["metadataChanges"]}
    assert categories == {
        "metadata-changed",
        "auth-changed",
        "endpoint-changed",
        "paginators-changed",
        "waiters-changed",
    }
    assert report["summary"]["metadataChangeCount"] == len(
        report["metadataChanges"]
    )
    auth_item = next(
        item for item in report["metadataChanges"] if item["section"] == "auth"
    )
    assert auth_item["path"] == "auth.signatureVersion"
    assert auth_item["old"] == "s3v4"
    assert auth_item["new"] == "v4"


def test_documentation_churn_produces_no_diff(tmp_path: Path) -> None:
    old_model = fresh_model()
    new_model = fresh_model()
    new_model["documentation"] = "new top docs"
    new_model["operations"]["PutObject"]["documentation"] = "new docs"
    new_model["shapes"]["PutObjectRequest"]["documentation"] = "new shape docs"
    old, new = _pair(tmp_path, old_model, new_model)
    report = diff_snapshots(old, new)
    assert report["changes"] == []
    assert report["metadataChanges"] == []
    assert report["summary"] == {
        "totalChanges": 0,
        "byCategory": {},
        "metadataChangeCount": 0,
    }


def test_diff_is_deterministic(tmp_path: Path) -> None:
    old_model = fresh_model()
    new_model = fresh_model()
    new_model["shapes"]["PutObjectRequest"]["members"]["Tagging"] = {
        "shape": "String"
    }
    new_model["shapes"]["ObjectCannedACL"]["enum"].append("public-read-write")
    old, new = _pair(tmp_path, old_model, new_model)
    first = diff_snapshots(old, new)
    second = diff_snapshots(old, new)
    assert canonical_json(first, pretty=True) == canonical_json(second, pretty=True)
    paths = [(c["category"], c["target"], c["path"]) for c in first["changes"]]
    assert paths == sorted(paths, key=lambda item: (item[0], item[1], item[2]))


def test_baseline_comparison_marks_extensions_and_unknown(tmp_path: Path) -> None:
    snapshot = build_fixture_snapshot(
        tmp_path, model=fresh_extension_model(), baseline=True
    )
    baseline = load_baseline(tmp_path / "aws-s3-smithy.json")
    comparison = compare_to_baseline(snapshot, baseline)
    assert comparison["summary"] == {
        "matched": 3,
        "vendorExtensions": 1,
        "notDeclaredBySdk": 1,
    }
    assert comparison["matched"] == [
        "com.amazonaws.s3#GetObject",
        "com.amazonaws.s3#ListObjectsV2",
        "com.amazonaws.s3#PutObject",
    ]
    assert comparison["vendorExtensions"] == [
        {"id": "com.fixture.cos#AddLegalHold", "sourceOperation": "AddLegalHold"}
    ]
    assert comparison["notDeclaredBySdk"] == [
        {
            "id": "com.amazonaws.s3#SelectObjectContent",
            "classification": "unknown",
            "status": "unknown",
            "reason": "absent-from-sdk-model",
        }
    ]
    serialized = json.dumps(comparison)
    assert '"unsupported"' not in serialized
    assert '"verified"' not in serialized


def test_baseline_comparison_handles_snapshot_without_baseline(
    tmp_path: Path,
) -> None:
    snapshot = build_fixture_snapshot(
        tmp_path, model=fresh_extension_model(), baseline=False
    )
    baseline = load_baseline(
        write_baseline(tmp_path, base_baseline())
    )
    comparison = compare_to_baseline(snapshot, baseline)
    extension_ids = {item["id"] for item in comparison["vendorExtensions"]}
    assert "com.fixture.cos#AddLegalHold" in extension_ids
    assert comparison["summary"]["notDeclaredBySdk"] == 1
    assert all(
        item["classification"] == "unknown"
        for item in comparison["notDeclaredBySdk"]
    )


def test_diff_against_baseline_includes_classification(tmp_path: Path) -> None:
    old_model = fresh_extension_model()
    new_model = fresh_extension_model()
    new_model["shapes"]["ObjectKey"]["min"] = 2
    old, new = _pair(tmp_path, old_model, new_model)
    baseline = load_baseline(tmp_path / "new" / "aws-s3-smithy.json")
    report = diff_snapshots(old, new, baseline=baseline)
    assert report["baselineComparison"]["summary"] == {
        "matched": 3,
        "vendorExtensions": 1,
        "notDeclaredBySdk": 1,
    }
    assert any(
        change["category"] == "constraint-tightened" for change in report["changes"]
    )
