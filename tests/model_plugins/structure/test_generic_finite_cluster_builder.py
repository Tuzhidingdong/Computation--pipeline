from __future__ import annotations

from copy import deepcopy
import hashlib
from pathlib import Path

import pytest
from ase.cluster import Decahedron
from ase.io import read

from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.structure_validators import (
    validate_finite_cluster_build_readback,
)


PROJECT_ID = "SYNTHETIC_GENERIC_CLUSTER_PROJECT"
RUN_ID = "SYNTHETIC_GENERIC_CLUSTER_RUN"
TARGET_ID = "SYNTHETIC_GENERIC_CLUSTER_TARGET"


def _decision(subject: str, value, suffix: str) -> dict:
    return {
        "decision_id": f"SYNTHETIC_OWNER_DECISION_{suffix}",
        "subject": subject,
        "status": "APPROVED_BY_USER",
        "selected_value": deepcopy(value),
        "project_id": PROJECT_ID,
        "project_run_id": RUN_ID,
        "target_id": TARGET_ID,
        "owner_identity": "SYNTHETIC_PROJECT_OWNER",
        "owner_authority": "PROJECT_OWNER",
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": f"SYNTHETIC_OWNER_DECISION_{suffix}",
            "schema_version": "1.0.0",
            "sha256": hashlib.sha256(f"{subject}|{suffix}".encode("utf-8")).hexdigest(),
        },
    }


def _envelope(parameters: dict) -> dict:
    decisions = [
        _decision(
            "model_recipe.construction_mode",
            "OWNER_APPROVED_BUILDER_GENERATION",
            "mode",
        )
    ]
    sources = []
    for index, (name, value) in enumerate(parameters.items(), start=1):
        record = _decision(
            f"model_recipe.construction_steps.parameters.{name}",
            value,
            f"param{index}",
        )
        decisions.append(record)
        approval_ref = record["approval_ref"]
        sources.append({
            "parameter_path": name,
            "source_kind": "APPROVED_DECISION",
            "decision_id": record["decision_id"],
            "decision_subject": record["subject"],
            "value_sha256": canonical_sha256(value),
            "decision_record_sha256": approval_ref["sha256"],
            "decision_record_ref": deepcopy(approval_ref),
        })
    construction = decisions[0]
    approval_ref = construction["approval_ref"]
    owner_receipt = {
        "decision_id": construction["decision_id"],
        "subject": construction["subject"],
        "selected_value": construction["selected_value"],
        "project_id": construction["project_id"],
        "project_run_id": construction["project_run_id"],
        "target_id": construction["target_id"],
        "owner_identity": construction["owner_identity"],
        "owner_authority": construction["owner_authority"],
        "requires_user_approval": False,
        "decision_sha256": approval_ref["sha256"],
        "approval_ref": deepcopy(approval_ref),
    }
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "SYNTHETIC_GENERIC_FINITE_CLUSTER_RECIPE",
        "model_type": "FINITE_CLUSTER",
        "project_id": PROJECT_ID,
        "project_run_id": RUN_ID,
        "target_id": TARGET_ID,
        "composition": deepcopy(parameters["composition"]),
        "decision_records": decisions,
    }
    return {
        **recipe,
        "model_recipe": recipe,
        "construction_parameters": deepcopy(parameters),
        "construction_parameter_sources": sources,
        "construction_step_id": "construct-model-001",
        "model_recipe_sha256": canonical_sha256(recipe),
        "construction_parameters_sha256": canonical_sha256(parameters),
        "construction_parameter_sources_sha256": canonical_sha256(sources),
        "owner_construction_decision": owner_receipt,
    }


def _build_and_validate(tmp_path: Path, parameters: dict) -> tuple[dict, dict]:
    envelope = _envelope(parameters)
    output_path = tmp_path / "generic-finite-cluster.extxyz"
    built = build_finite_metal_cluster(envelope, output_path=output_path)
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    output = built["output_record"]
    assert Path(output["path"]).resolve() == output_path.resolve()
    assert hashlib.sha256(output_path.read_bytes()).hexdigest() == output["sha256"]
    assert output["format_id"] == "extxyz"
    report = validate_finite_cluster_build_readback(
        {
            "model_recipe": envelope["model_recipe"],
            "model_recipe_sha256": envelope["model_recipe_sha256"],
            "construction_parameters": envelope["construction_parameters"],
            "construction_parameter_sources": envelope["construction_parameter_sources"],
            "shape": parameters["shape"],
            "project_id": PROJECT_ID,
            "project_run_id": RUN_ID,
            "target_id": TARGET_ID,
            "expected_composition": parameters["composition"],
            "output_record": output,
        },
        output_dir=tmp_path / "validator",
    )
    assert report["status"] == "PASS", report
    return built, report


def test_generic_ase_icosahedron_supports_non_copper_element_and_independent_validation(tmp_path: Path):
    parameters = {
        "shape": "icosahedron",
        "composition": {"Pt": 13},
        "number_of_shells": 2,
        "lattice_constant_angstrom": 3.92,
        "vacuum_padding_per_side_angstrom": 8.0,
    }
    built, report = _build_and_validate(tmp_path, parameters)
    atoms = read(built["output_record"]["path"], format="extxyz")
    assert len(atoms) == 13
    assert atoms.get_chemical_symbols() == ["Pt"] * 13
    assert atoms.pbc.tolist() == [False, False, False]
    assert report["provenance"]["owner_construction_decision"]["decision_id"].endswith("mode")


def test_generic_ase_octahedron_supports_explicit_gold_platinum_alloy_ordering(tmp_path: Path):
    parameters = {
        "shape": "octahedron",
        # ASE Octahedron(length=3, cutoff=0) has exactly 19 sites. The explicit
        # alloy ordering must cover every one of them; no atom count is inferred.
        "composition": {"Au": 10, "Pt": 9},
        "length": 3,
        "cutoff": 0,
        "lattice_constant_angstrom": 4.08,
        "vacuum_padding_per_side_angstrom": 7.5,
        "alloy_site_ordering": [
            "Au" if index % 2 == 0 else "Pt" for index in range(19)
        ],
    }
    built, report = _build_and_validate(tmp_path, parameters)
    atoms = read(built["output_record"]["path"], format="extxyz")
    assert len(atoms) == sum(parameters["composition"].values())
    assert {symbol: atoms.get_chemical_symbols().count(symbol) for symbol in ("Au", "Pt")} == parameters["composition"]
    assert report["provenance"]["expected_composition"] == parameters["composition"]


def test_generic_ase_decahedron_has_no_fixed_atom_count_cap(tmp_path: Path):
    seed = Decahedron("Pd", p=3, q=3, r=0, latticeconstant=3.89)
    parameters = {
        "shape": "decahedron",
        "composition": {"Pd": len(seed)},
        "p": 3,
        "q": 3,
        "r": 0,
        "lattice_constant_angstrom": 3.89,
        "vacuum_padding_per_side_angstrom": 8.0,
    }
    built, report = _build_and_validate(tmp_path, parameters)
    atoms = read(built["output_record"]["path"], format="extxyz")
    assert len(atoms) == len(seed)
    assert report["status"] == "PASS"


def test_generic_ase_builder_blocks_missing_owner_construction_receipt(tmp_path: Path):
    parameters = {
        "shape": "icosahedron",
        "composition": {"Pt": 13},
        "number_of_shells": 2,
        "lattice_constant_angstrom": 3.92,
        "vacuum_padding_per_side_angstrom": 8.0,
    }
    envelope = _envelope(parameters)
    envelope.pop("owner_construction_decision")
    output_path = tmp_path / "blocked.extxyz"
    result = build_finite_metal_cluster(envelope, output_path=output_path)
    assert result["status"] != "STRUCTURE_BUILT_FOR_REVIEW"
    assert not output_path.exists()


def test_generic_ase_builder_blocks_ambiguous_alloy_occupancy(tmp_path: Path):
    parameters = {
        "shape": "octahedron",
        "composition": {"Au": 4, "Pt": 3},
        "length": 3,
        "cutoff": 0,
        "lattice_constant_angstrom": 4.08,
        "vacuum_padding_per_side_angstrom": 7.5,
    }
    envelope = _envelope(parameters)
    output_path = tmp_path / "alloy-without-ordering.extxyz"
    result = build_finite_metal_cluster(envelope, output_path=output_path)
    assert result["status"] != "STRUCTURE_BUILT_FOR_REVIEW"
    assert not output_path.exists()


def test_independent_validator_rejects_parameter_value_changed_after_owner_decision(tmp_path: Path):
    parameters = {
        "shape": "icosahedron",
        "composition": {"Pt": 13},
        "number_of_shells": 2,
        "lattice_constant_angstrom": 3.92,
        "vacuum_padding_per_side_angstrom": 8.0,
    }
    envelope = _envelope(parameters)
    output = tmp_path / "tampered-parameters.extxyz"
    built = build_finite_metal_cluster(envelope, output_path=output)
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    changed = deepcopy(parameters)
    changed["number_of_shells"] = 3
    report = validate_finite_cluster_build_readback(
        {
            "model_recipe": envelope["model_recipe"],
            "model_recipe_sha256": envelope["model_recipe_sha256"],
            "construction_parameters": changed,
            "construction_parameter_sources": envelope["construction_parameter_sources"],
            "shape": parameters["shape"],
            "project_id": PROJECT_ID,
            "project_run_id": RUN_ID,
            "target_id": TARGET_ID,
            "expected_composition": parameters["composition"],
            "output_record": built["output_record"],
        },
        output_dir=tmp_path / "tamper-validator",
    )
    assert report["status"] != "PASS"
