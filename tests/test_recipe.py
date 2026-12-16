from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from helpers import (
    fresh_extension_model,
    write_baseline,
    write_source,
)

from sdk_model_inventory.canonical import sha256_file
from sdk_model_inventory.cli import main
from sdk_model_inventory.errors import RecipeError
from sdk_model_inventory.recipe import generate_from_recipe, load_recipe
from sdk_model_inventory.sources.resolver import parse_source_descriptor

ROOT = Path(__file__).resolve().parents[1]


def test_ibm_cos_recipe_and_source_pin_are_valid() -> None:
    recipe = load_recipe(ROOT / "configs" / "ibm-cos.json")
    assert recipe["vendor"] == "ibm-cos"
    assert recipe["source"] == "sources/ibm-cos.json"
    assert (recipe["baseDir"] / recipe["source"]).is_file()
    assert recipe["baseline"] == {
        "repo": "https://github.com/aws/api-models-aws",
        "ref": "b31319e3813d8737c5930cb477e9edc0857d2df2",
        "file": "models/s3/service/2006-03-01/s3-2006-03-01.json",
        "sha256": "1e10ed99d1ae61dac51ba16cb1159b94284aa20d2ff6783a53bc49e74cb2bfb5",
    }
    assert recipe["outputs"] == {
        "snapshot": "snapshots/ibm-cos.json",
        "diffReport": "reports/ibm-cos-vs-aws-s3.json",
        "proposal": "proposals/ibm-cos.draft.yaml",
        "proposalReport": "reports/ibm-cos-proposal.json",
    }
    assert recipe["existingOverlay"] is None

    descriptor = parse_source_descriptor(
        json.loads(
            (ROOT / "sources" / "ibm-cos.json").read_text(encoding="utf-8")
        )
    )
    assert descriptor.vendor == "ibm-cos"
    assert descriptor.repo == "https://github.com/IBM/ibm-cos-sdk-python-core"
    assert descriptor.ref == "2.16.2"
    assert descriptor.vendor_namespace == "com.ibm.cos"
    assert descriptor.baseline_namespace == "com.amazonaws.s3"
    model_spec = next(spec for spec in descriptor.files if spec.role == "model")
    assert model_spec.path == "ibm_botocore/data/s3/2006-03-01/service-2.json"
    assert model_spec.expected_sha256 == (
        "520dcebe82165b3a19be5011632a666affc0c65f618d9815c622459167ab00cc"
    )
    assert len(descriptor.files) == 4


def _fixture_recipe(
    tmp_path: Path,
    *,
    existing_overlay: str | None = None,
    suffix: str = ".json",
) -> tuple[Path, Path, Path, Path]:
    descriptor, cache, _ = write_source(
        tmp_path, model=fresh_extension_model(), wrap_lock=True
    )
    baseline_path = write_baseline(tmp_path)
    recipe = {
        "schemaVersion": 1,
        "vendor": "fixture-cos",
        "baseDir": ".",
        "source": descriptor.name,
        "baseline": {
            "repo": "https://github.com/aws/api-models-aws",
            "ref": "fixture-ref",
            "file": "models/s3/service/2006-03-01/s3-2006-03-01.json",
            "sha256": sha256_file(baseline_path),
        },
        "outputs": {
            "snapshot": "snapshots/out.json",
            "diffReport": "reports/diff.json",
            "proposal": "proposals/draft.yaml",
            "proposalReport": "reports/proposal.json",
        },
        "existingOverlay": existing_overlay,
    }
    recipe_path = tmp_path / f"recipe{suffix}"
    if suffix in (".yaml", ".yml"):
        recipe_path.write_text(yaml.safe_dump(recipe), encoding="utf-8")
    else:
        recipe_path.write_text(json.dumps(recipe, indent=2), encoding="utf-8")
    return recipe_path, cache, baseline_path, descriptor


def test_generate_command_produces_all_reference_outputs(tmp_path: Path) -> None:
    recipe_path, cache, baseline_path, _ = _fixture_recipe(tmp_path)
    output_root = tmp_path / "generated"
    assert (
        main(
            [
                "generate",
                "--config",
                str(recipe_path),
                "--source-dir",
                str(cache),
                "--baseline-file",
                str(baseline_path),
                "--output-root",
                str(output_root),
            ]
        )
        == 0
    )
    snapshot_path = output_root / "snapshots" / "out.json"
    diff_path = output_root / "reports" / "diff.json"
    proposal_path = output_root / "proposals" / "draft.yaml"
    report_path = output_root / "reports" / "proposal.json"
    assert all(
        path.is_file()
        for path in (snapshot_path, diff_path, proposal_path, report_path)
    )

    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert snapshot["vendor"] == "fixture-cos"
    assert sorted(snapshot["extensions"]) == ["AddLegalHold"]
    assert len(snapshot["operations"]) == 3
    assert snapshot["baseline"]["sha256"] == sha256_file(baseline_path)

    diff_report = json.loads(diff_path.read_text(encoding="utf-8"))
    assert diff_report["summary"]["totalChanges"] == 0
    assert diff_report["baselineComparison"]["summary"] == {
        "matched": 3,
        "vendorExtensions": 1,
        "notDeclaredBySdk": 1,
    }

    proposal = yaml.safe_load(proposal_path.read_text(encoding="utf-8"))
    assert len(proposal["operations"]["supported"]) == 3
    assert len(proposal["extensions"]) == 1
    assert all(
        entry["verified"] is False for entry in proposal["operations"]["supported"]
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["conflicts"] == 0
    assert report["summary"]["proposedSupported"] == 3
    assert report["summary"]["proposedExtensions"] == 1


def test_generate_supports_yaml_recipe_and_preserves_existing_overlay(
    tmp_path: Path,
) -> None:
    overlay_path = tmp_path / "overlay.yaml"
    overlay_text = (
        "schemaVersion: 1\n"
        "vendor: fixture-cos\n"
        "operations:\n"
        "  supported:\n"
        "    - id: com.amazonaws.s3#PutObject\n"
        "      evidence: verified\n"
        "      verified: true\n"
    )
    overlay_path.write_text(overlay_text, encoding="utf-8")
    original = overlay_path.read_bytes()
    recipe_path, cache, baseline_path, _ = _fixture_recipe(
        tmp_path, existing_overlay="overlay.yaml", suffix=".yaml"
    )
    recipe = load_recipe(recipe_path)
    assert recipe["existingOverlay"] == "overlay.yaml"

    summary = generate_from_recipe(
        recipe_path,
        source_dir=cache,
        baseline_file=baseline_path,
    )
    assert overlay_path.read_bytes() == original
    output_root = tmp_path
    report = json.loads(
        (output_root / "reports" / "proposal.json").read_text(encoding="utf-8")
    )
    assert report["summary"]["preservedVerifiedOperations"] == 1
    assert report["summary"]["proposedSupported"] == 2
    proposed = yaml.safe_load(
        (output_root / "proposals" / "draft.yaml").read_text(encoding="utf-8")
    )
    proposed_ids = [
        entry["id"] for entry in proposed["operations"]["supported"]
    ]
    assert "com.amazonaws.s3#PutObject" not in proposed_ids
    assert report["existingOverlay"]["present"] is True
    assert report["existingOverlay"]["sha256"]
    assert summary["vendor"] == "fixture-cos"


def test_generate_rejects_bad_recipes_and_baseline_mismatch(
    tmp_path: Path,
) -> None:
    recipe_path, cache, baseline_path, _ = _fixture_recipe(tmp_path)
    raw = json.loads(recipe_path.read_text(encoding="utf-8"))
    raw["unexpected"] = True
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(RecipeError, match="unknown recipe fields"):
        load_recipe(bad)

    raw = json.loads(recipe_path.read_text(encoding="utf-8"))
    raw["baseline"]["sha256"] = "0" * 64
    mismatch = tmp_path / "mismatch.json"
    mismatch.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(RecipeError, match="baseline sha256 mismatch"):
        generate_from_recipe(
            mismatch,
            source_dir=cache,
            baseline_file=baseline_path,
        )

    output_escape = json.loads(recipe_path.read_text(encoding="utf-8"))
    output_escape["outputs"]["snapshot"] = "../escape.json"
    escape_path = tmp_path / "escape.json"
    escape_path.write_text(json.dumps(output_escape), encoding="utf-8")
    with pytest.raises(RecipeError, match="escapes --output-root"):
        generate_from_recipe(
            escape_path,
            source_dir=cache,
            baseline_file=baseline_path,
            output_root=tmp_path / "out",
        )


def test_generate_refuses_to_overwrite_existing_overlay(tmp_path: Path) -> None:
    overlay_path = tmp_path / "overlay.yaml"
    overlay_path.write_text(
        "schemaVersion: 1\nvendor: fixture-cos\n", encoding="utf-8"
    )
    original = overlay_path.read_bytes()
    recipe_path, cache, baseline_path, _ = _fixture_recipe(tmp_path)
    recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
    recipe["existingOverlay"] = "overlay.yaml"
    recipe["outputs"]["proposal"] = "overlay.yaml"
    recipe_path.write_text(json.dumps(recipe), encoding="utf-8")
    with pytest.raises(Exception, match="refusing to overwrite existing overlay"):
        generate_from_recipe(
            recipe_path,
            source_dir=cache,
            baseline_file=baseline_path,
        )
    assert overlay_path.read_bytes() == original
