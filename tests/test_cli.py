from __future__ import annotations

import json
from pathlib import Path

import yaml
from helpers import (
    build_fixture_snapshot,
    fresh_extension_model,
    write_baseline,
    write_source,
)

from sdk_model_inventory.cli import main


def test_cli_end_to_end_snapshot_diff_propose(tmp_path: Path, capsys) -> None:
    descriptor, cache, _ = write_source(
        tmp_path, model=fresh_extension_model(), wrap_lock=True
    )
    baseline_path = write_baseline(tmp_path)
    snapshot_path = tmp_path / "snapshot.json"
    assert (
        main(
            [
                "snapshot",
                "--source",
                str(descriptor),
                "--source-dir",
                str(cache),
                "--baseline",
                str(baseline_path),
                "--out",
                str(snapshot_path),
            ]
        )
        == 0
    )
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert snapshot["schemaVersion"] == 1
    assert sorted(snapshot["extensions"]) == ["AddLegalHold"]

    report_path = tmp_path / "diff.json"
    assert (
        main(
            [
                "diff",
                "--old",
                str(snapshot_path),
                "--new",
                str(snapshot_path),
                "--baseline",
                str(baseline_path),
                "--out",
                str(report_path),
            ]
        )
        == 0
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["totalChanges"] == 0
    assert report["baselineComparison"]["summary"] == {
        "matched": 3,
        "vendorExtensions": 1,
        "notDeclaredBySdk": 1,
    }

    proposal_path = tmp_path / "proposal.yaml"
    proposal_report_path = tmp_path / "proposal-report.json"
    assert (
        main(
            [
                "propose",
                "--snapshot",
                str(snapshot_path),
                "--baseline",
                str(baseline_path),
                "--out",
                str(proposal_path),
                "--report",
                str(proposal_report_path),
            ]
        )
        == 0
    )
    proposal = yaml.safe_load(proposal_path.read_text(encoding="utf-8"))
    assert proposal["vendor"] == "fixture-cos"
    assert len(proposal["operations"]["supported"]) == 3
    assert len(proposal["extensions"]) == 1
    assert all(
        entry["verified"] is False
        for entry in proposal["operations"]["supported"]
    )
    assert all(entry["verified"] is False for entry in proposal["extensions"])
    proposal_report = json.loads(
        proposal_report_path.read_text(encoding="utf-8")
    )
    assert proposal_report["summary"]["conflicts"] == 0
    assert proposal_report["existingOverlay"] == {
        "present": False,
        "sha256": None,
    }
    capsys.readouterr()


def test_cli_propose_preserves_existing_overlay_file_and_reports_conflicts(
    tmp_path: Path, capsys
) -> None:
    snapshot = build_fixture_snapshot(
        tmp_path, model=fresh_extension_model(), baseline=True
    )
    snapshot_path = tmp_path / "snapshot.json"
    snapshot_path.write_text(json.dumps(snapshot), encoding="utf-8")
    baseline_path = tmp_path / "aws-s3-smithy.json"

    overlay_path = tmp_path / "overlay.yaml"
    overlay_text = (
        "schemaVersion: 1\n"
        "vendor: fixture-cos\n"
        "operations:\n"
        "  unsupported:\n"
        "    - id: com.amazonaws.s3#GetObject\n"
        "      evidence: verified\n"
        "      verified: true\n"
    )
    overlay_path.write_text(overlay_text, encoding="utf-8")
    original_bytes = overlay_path.read_bytes()

    out_path = tmp_path / "proposal.yaml"
    report_path = tmp_path / "proposal-report.json"
    assert (
        main(
            [
                "propose",
                "--snapshot",
                str(snapshot_path),
                "--baseline",
                str(baseline_path),
                "--overlay",
                str(overlay_path),
                "--out",
                str(out_path),
                "--report",
                str(report_path),
            ]
        )
        == 0
    )
    assert overlay_path.read_bytes() == original_bytes
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["conflicts"][0]["id"] == "com.amazonaws.s3#GetObject"
    assert report["summary"]["preservedVerifiedOperations"] == 1
    proposal = yaml.safe_load(out_path.read_text(encoding="utf-8"))
    assert "com.amazonaws.s3#GetObject" not in [
        item["id"] for item in proposal["operations"]["supported"]
    ]
    capsys.readouterr()

    # Refuse to overwrite the existing overlay path directly.
    assert (
        main(
            [
                "propose",
                "--snapshot",
                str(snapshot_path),
                "--baseline",
                str(baseline_path),
                "--overlay",
                str(overlay_path),
                "--out",
                str(overlay_path),
            ]
        )
        == 2
    )
    assert overlay_path.read_bytes() == original_bytes
    assert "refusing to overwrite" in capsys.readouterr().err

    # Conflicts without --report are emitted to stderr, YAML goes to stdout.
    assert (
        main(
            [
                "propose",
                "--snapshot",
                str(snapshot_path),
                "--baseline",
                str(baseline_path),
                "--overlay",
                str(overlay_path),
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert yaml.safe_load(captured.out)["operations"]["supported"]
    assert "verified-operation-status-conflict" in captured.err


def test_cli_errors_are_actionable(tmp_path: Path, capsys) -> None:
    assert (
        main(
            [
                "snapshot",
                "--source",
                str(tmp_path / "missing.json"),
                "--out",
                str(tmp_path / "out.json"),
            ]
        )
        == 2
    )
    assert "cannot read source descriptor" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert (
        main(
            [
                "diff",
                "--old",
                str(bad),
                "--new",
                str(bad),
                "--out",
                str(tmp_path / "report.json"),
            ]
        )
        == 2
    )
    assert "invalid old snapshot" in capsys.readouterr().err
