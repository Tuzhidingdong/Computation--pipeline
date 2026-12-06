from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pipeline_contracts.scientific_planning.structure_generation_adapter import execute_model_recipe
from pipeline_contracts.scientific_planning.molecule_candidate_validation import (
    validate_molecule_candidate,
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _molecule_recipe(smiles: str, target_id: str) -> dict:
    rdkit = pytest.importorskip("rdkit")
    from rdkit import Chem

    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    composition: dict[str, int] = {}
    for atom in molecule.GetAtoms():
        composition[atom.GetSymbol()] = composition.get(atom.GetSymbol(), 0) + 1
    evidence_id = f"source-evidence-{target_id}"
    return {
        "schema_version": "1.0.0",
        "recipe_id": f"recipe-{target_id}",
        "project_id": "project-model-validation-test",
        "project_run_id": "run-model-validation-test",
        "target_id": target_id,
        "status": "READY_FOR_REVIEW",
        "model_type": "MOLECULE",
        "plugin_id": "rdkit_conformer",
        "plugin_version": "1.0.0",
        "target_definition": {
            "scientific_role": "idealized molecular starting conformer for explicit review",
            "model_origin": "GENERATED",
        },
        "composition": composition,
        "topology": None,
        "electronic_state": {
            "charge": 0,
            "multiplicity": None,
            "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [{
            "step_id": "build-molecule-conformer",
            "operation_id": "build_molecule_conformer_from_smiles",
            "inputs": ["source-backed molecular identity"],
            "parameters": {
                "smiles": smiles,
                "random_seed": 314159,
                "optimize": False,
            },
            "parameter_sources": [{
                "parameter_path": "smiles",
                "source_kind": "SOURCE_EVIDENCE",
                "evidence_id": evidence_id,
                "source_sha256": "1" * 64,
            }],
            "expected_artifacts": ["candidate_structure", "builder_provenance", "readback_validation"],
        }],
        "constraints": [],
        "validation_contract": {
            "execution_status": "NOT_EXECUTED",
            "geometry_status": "NOT_GENERATED",
            "data_classification": "SYNTHETIC",
            "required_capabilities": [],
            "min_interatomic_distance_angstrom": 0.70,
        },
        "source_evidence_refs": [{
            "evidence_id": evidence_id,
            "source_sha256": "1" * 64,
            "locator": {"kind": "test_fixture", "value": target_id},
        }],
        "decision_records": [],
        "evidence_gaps": [],
        "provenance": {
            "generated_by": {"component_id": "molecule-candidate-validation-tests", "version": "1.0.0"},
            "transform_sha256": "2" * 64,
        },
    }


@pytest.mark.parametrize(
    ("target_id", "smiles"),
    [
        ("H2", "[H][H]"),
        ("H2CCO", "C=C=O"),
        ("H2CCO_REVERSED_INPUT_ORDER", "O=C=C"),
    ],
)
def test_real_rdkit_builder_to_candidate_definition_and_dual_independent_receipts(
    tmp_path: Path, target_id: str, smiles: str,
):
    pytest.importorskip("rdkit")
    pytest.importorskip("ase")

    recipe = _molecule_recipe(smiles, target_id)
    builder_root = tmp_path / "builder-output"
    built = execute_model_recipe(recipe, output_dir=builder_root)

    assert built["status"] == "STRUCTURES_BUILT", built.get("diagnostics")
    assert len(built["candidate_structures"]) == 1
    generated = built["candidate_structures"][0]
    assert generated["builder_id"] == "rdkit_conformer"
    assert generated["validation"]["readback"] == "PASS"
    assert isinstance(generated.get("builder_request"), dict)
    assert len(generated["builder_request"]["request_id"]) == 64

    source_path = tmp_path / f"{target_id}-retained-source.bin"
    source_path.write_bytes(f"retained source for {target_id}".encode("utf-8"))
    source_ref = {"artifact_id": f"ART-{target_id}-SOURCE", "sha256": _sha(source_path)}
    model_recipe_sha = generated["recipe_sha256"]
    candidate_result = {
        "candidate_id": generated["candidate_id"],
        "structure_path": generated["path"],
        "structure_sha256": generated["sha256"],
        "builder_id": generated["builder_id"],
        "builder_version": generated["builder_version"],
        "model_recipe_sha256": model_recipe_sha,
        "source_artifact_ids": [source_ref["artifact_id"]],
        "source_artifact_refs": [source_ref],
        "builder_request": generated["builder_request"],
    }

    validation_root = tmp_path / "model-validation" / target_id
    validated = validate_molecule_candidate(
        model_recipe=recipe,
        candidate_result=candidate_result,
        source_artifact_refs=[source_ref],
        output_dir=validation_root,
    )

    assert validated["candidate_definition_sha256"] == validated["candidate_sha256"]
    assert len(validated["candidate_definition_sha256"]) == 64
    assert validated["builder_request_id"] == generated["builder_request"]["request_id"]
    definition_path = Path(validated["candidate_definition_path"])
    assert definition_path.is_file()
    definition = json.loads(definition_path.read_text(encoding="utf-8"))
    assert definition["candidate_sha256"] == validated["candidate_definition_sha256"]
    assert definition["builder_request"]["request_id"] == validated["builder_request_id"]

    reports = validated["independent_validation_reports"]
    geometry_report = next(report for report in reports if report["validator_id"] == "validate_candidate_geometry")
    steric_check = next(check for check in geometry_report["checks"] if check["check_id"] == "minimum_interatomic_distance")
    assert steric_check["expected"]["min_interatomic_distance_angstrom"] == pytest.approx(0.70)
    assert {report["validator_id"] for report in reports} == {
        "validate_candidate_geometry",
        "validate_candidate_topology",
    }
    for report in reports:
        assert report["status"] == "PASS"
        assert report["candidate_id"] == generated["candidate_id"]
        assert report["builder_request_id"] == validated["builder_request_id"]
        assert report["input_sha256s"]["candidate"] == validated["candidate_definition_sha256"]
        assert report["output_sha256s"]["builder_structure"] == generated["sha256"]
        report_path = Path(report["report_path"])
        assert report_path.is_file()
        assert _sha(report_path) == report["report_file_sha256"]
        persisted = json.loads(report_path.read_text(encoding="utf-8"))
        assert persisted["report_id"] == report["report_id"]
        assert persisted["output_report_sha256"] == report["output_report_sha256"]
        assert persisted["input_ids"]["source_artifact_ids"] == [source_ref["artifact_id"]]

    assert len(validated["validation_provenance"]["validator_report_paths"]) == 2
    assert all(Path(value).is_file() for value in validated["validation_provenance"]["validator_report_paths"])
