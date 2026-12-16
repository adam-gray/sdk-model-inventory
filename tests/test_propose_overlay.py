from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml
from helpers import build_fixture_snapshot, fresh_extension_model, write_baseline

from sdk_model_inventory.errors import OverlayError, ProposalError
from sdk_model_inventory.propose_overlay import (
    parse_overlay,
    propose_overlay,
    render_proposal_yaml,
)
from sdk_model_inventory.smithy_baseline import load_baseline


def _inputs(tmp_path: Path):
    snapshot = build_fixture_snapshot(
        tmp_path, model=fresh_extension_model(), baseline=True
    )
    baseline = load_baseline(tmp_path / "aws-s3-smithy.json")
    return snapshot, baseline


def test_proposal_contains_only_unverified_sdk_evidence(tmp_path: Path) -> None:
    snapshot, baseline = _inputs(tmp_path)
    report = propose_overlay(snapshot, baseline)
    assert report["summary"] == {
        "proposedSupported": 3,
        "proposedExtensions": 1,
        "preservedVerifiedOperations": 0,
        "preservedVerifiedExtensions": 0,
        "conflicts": 0,
        "warnings": 0,
    }
    proposed = report["proposed"]
    assert proposed["schemaVersion"] == 1
    assert proposed["vendor"] == "fixture-cos"
    assert proposed["baseline"]["namespace"] == "com.amazonaws.s3"
    assert proposed["baseline"]["digest"].startswith("sha256:")
    supported = proposed["operations"]["supported"]
    assert [entry["id"] for entry in supported] == [
        "com.amazonaws.s3#GetObject",
        "com.amazonaws.s3#ListObjectsV2",
        "com.amazonaws.s3#PutObject",
    ]
    for entry in supported:
        assert entry == {
            "id": entry["id"],
            "evidence": "sdk-model",
            "verified": False,
        }
    assert proposed["extensions"] == [
        {
            "namespace": "com.fixture.cos",
            "name": "AddLegalHold",
            "source": "sdk-model",
            "verified": False,
        }
    ]
    rendered = render_proposal_yaml(report)
    parsed = yaml.safe_load(rendered)
    assert parsed == proposed
    assert "verified: true" not in rendered
    assert "evidence: verified" not in rendered
    # Deterministic rendering.
    assert rendered == render_proposal_yaml(report)
    assert rendered.index("operations:") < rendered.index("extensions:")


def test_preserves_existing_verified_entries_without_duplicating(
    tmp_path: Path,
) -> None:
    snapshot, baseline = _inputs(tmp_path)
    existing = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "operations": {
            "supported": [
                {
                    "id": "com.amazonaws.s3#PutObject",
                    "evidence": "verified",
                    "verified": True,
                    "verifiedAgainst": "fixture-1.0",
                }
            ]
        },
    }
    report = propose_overlay(snapshot, baseline, existing_overlay=existing)
    assert report["conflicts"] == []
    proposed_ids = [
        entry["id"] for entry in report["proposed"]["operations"]["supported"]
    ]
    assert "com.amazonaws.s3#PutObject" not in proposed_ids
    assert proposed_ids == [
        "com.amazonaws.s3#GetObject",
        "com.amazonaws.s3#ListObjectsV2",
    ]
    assert report["summary"]["preservedVerifiedOperations"] == 1
    preserved = report["preservedVerified"]["operations"]
    assert preserved[0]["status"] == "supported"
    assert preserved[0]["entry"]["id"] == "com.amazonaws.s3#PutObject"
    assert preserved[0]["entry"]["verified"] is True


def test_conflict_with_verified_unsupported_is_reported_not_applied(
    tmp_path: Path,
) -> None:
    snapshot, baseline = _inputs(tmp_path)
    existing = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "operations": {
            "unsupported": [
                {
                    "id": "com.amazonaws.s3#GetObject",
                    "evidence": "verified",
                    "verified": True,
                    "verifiedAgainst": "fixture-1.0",
                }
            ]
        },
    }
    report = propose_overlay(snapshot, baseline, existing_overlay=existing)
    proposed_ids = [
        entry["id"] for entry in report["proposed"]["operations"]["supported"]
    ]
    assert "com.amazonaws.s3#GetObject" not in proposed_ids
    assert len(report["conflicts"]) == 1
    conflict = report["conflicts"][0]
    assert conflict["type"] == "verified-operation-status-conflict"
    assert conflict["id"] == "com.amazonaws.s3#GetObject"
    assert conflict["existingStatus"] == "unsupported"
    assert conflict["proposedEntry"]["evidence"] == "sdk-model"
    assert conflict["proposedEntry"]["verified"] is False
    assert conflict["resolution"] == "manual-review"
    assert report["summary"]["conflicts"] == 1
    assert report["summary"]["preservedVerifiedOperations"] == 1
    assert report["proposed"]["operations"]["supported"] == [
        {"id": "com.amazonaws.s3#ListObjectsV2", "evidence": "sdk-model", "verified": False},
        {"id": "com.amazonaws.s3#PutObject", "evidence": "sdk-model", "verified": False},
    ]


def test_verified_extension_is_preserved_even_if_absent_from_snapshot(
    tmp_path: Path,
) -> None:
    snapshot, baseline = _inputs(tmp_path)
    existing = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "extensions": {
            "namespace": "com.fixture.cos",
            "operations": [
                {
                    "name": "LegacyExtension",
                    "source": "verified",
                    "verified": True,
                },
                {
                    "name": "AddLegalHold",
                    "source": "verified",
                    "verified": True,
                },
            ],
        },
    }
    report = propose_overlay(snapshot, baseline, existing_overlay=existing)
    assert report["conflicts"] == []
    assert report["proposed"]["extensions"] == []
    assert report["summary"]["preservedVerifiedExtensions"] == 2
    names = sorted(
        item["entry"]["name"]
        for item in report["preservedVerified"]["extensions"]
    )
    assert names == ["AddLegalHold", "LegacyExtension"]


def test_conflict_with_verified_extension_namespace(tmp_path: Path) -> None:
    snapshot, baseline = _inputs(tmp_path)
    existing = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "extensions": [
            {
                "namespace": "com.other.vendor",
                "name": "AddLegalHold",
                "source": "verified",
                "verified": True,
            }
        ],
    }
    report = propose_overlay(snapshot, baseline, existing_overlay=existing)
    assert report["proposed"]["extensions"] == []
    assert len(report["conflicts"]) == 1
    assert report["conflicts"][0]["type"] == "verified-extension-namespace-conflict"
    assert report["conflicts"][0]["name"] == "AddLegalHold"


def test_conflict_between_verified_operation_and_extension(tmp_path: Path) -> None:
    snapshot, baseline = _inputs(tmp_path)
    existing = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "operations": {
            "supported": [
                {
                    "id": "com.amazonaws.s3#AddLegalHold",
                    "evidence": "verified",
                    "verified": True,
                }
            ]
        },
    }
    report = propose_overlay(snapshot, baseline, existing_overlay=existing)
    assert report["proposed"]["extensions"] == []
    assert len(report["conflicts"]) == 1
    assert report["conflicts"][0]["type"] == (
        "verified-operation-vs-extension-conflict"
    )
    assert report["conflicts"][0]["existingId"] == "com.amazonaws.s3#AddLegalHold"


def test_unverified_status_difference_is_a_warning_not_conflict(
    tmp_path: Path,
) -> None:
    snapshot, baseline = _inputs(tmp_path)
    existing = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "operations": {
            "unknown": [
                {
                    "id": "com.amazonaws.s3#GetObject",
                    "evidence": "sdk-model-absent",
                    "verified": False,
                }
            ]
        },
    }
    report = propose_overlay(snapshot, baseline, existing_overlay=existing)
    assert report["conflicts"] == []
    assert len(report["warnings"]) == 1
    assert report["warnings"][0]["type"] == (
        "unverified-operation-status-differs"
    )
    assert report["warnings"][0]["existingStatuses"] == ["unknown"]
    assert any(
        entry["id"] == "com.amazonaws.s3#GetObject"
        for entry in report["proposed"]["operations"]["supported"]
    )


def test_rejects_wrong_vendor_and_bad_shapes(tmp_path: Path) -> None:
    snapshot, baseline = _inputs(tmp_path)
    with pytest.raises(OverlayError, match="does not match snapshot vendor"):
        propose_overlay(
            snapshot,
            baseline,
            existing_overlay={"vendor": "someone-else"},
        )
    with pytest.raises(OverlayError, match="operations must be a mapping"):
        propose_overlay(
            snapshot, baseline, existing_overlay={"operations": []}
        )
    with pytest.raises(ProposalError, match="schemaVersion 1"):
        propose_overlay({"schemaVersion": 2}, baseline)
    with pytest.raises(OverlayError, match="invalid YAML"):
        parse_overlay(b"operations: [", label="bad.yaml")


def test_snapshot_without_baseline_treats_absent_ops_as_extensions(
    tmp_path: Path,
) -> None:
    snapshot = build_fixture_snapshot(
        tmp_path, model=fresh_extension_model(), baseline=False
    )
    baseline = load_baseline(write_baseline(tmp_path))
    report = propose_overlay(snapshot, baseline)
    names = {entry["name"] for entry in report["proposed"]["extensions"]}
    assert "AddLegalHold" in names
    # All fixture operations are in the fixture baseline, so only the real
    # extension is proposed as an extension.
    assert names == {"AddLegalHold"}
    assert len(report["proposed"]["operations"]["supported"]) == 3


def test_does_not_mutate_existing_overlay_dict(tmp_path: Path) -> None:
    snapshot, baseline = _inputs(tmp_path)
    existing = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "operations": {
            "unsupported": [
                {"id": "com.amazonaws.s3#PutObject", "verified": True}
            ]
        },
    }
    original = copy.deepcopy(existing)
    propose_overlay(snapshot, baseline, existing_overlay=existing)
    assert existing == original
