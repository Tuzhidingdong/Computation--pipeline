from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import pytest

from pipeline_contracts.integrations.data_analysis import EXPECTED_DATA_ANALYSIS_COMMIT
from pipeline_contracts.scientific_planning import structure_generation_adapter as adapter
from pipeline_contracts.scientific_planning.plugin_registry import (
    resolve_data_analysis_artifact_source,
)


RUN_ID = "synthetic-lane-h-run-001"
ARTIFACT_ID = "ART-TEST-SEED-0001"


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _seed_atoms():
    from ase import Atoms

    # Deliberately asymmetric six-site synthetic seed, matching the existing
    # small ACAT integration fixture. No project chemistry is represented.
    return Atoms(
        symbols=["Ni"] * 6,
        positions=[
            [0.0, 0.0, 0.0],
            [2.4, 0.2, 0.1],
            [2.6, 2.5, 0.3],
            [5.0, 2.7, 0.6],
            [5.2, 5.0, 1.0],
            [7.7, 5.3, 1.5],
        ],
        cell=[20.0, 20.0, 20.0],
        pbc=False,
    )


def _recipe(*, seed_template: dict | None = None) -> dict:
    seed_template = seed_template or {
        "step_output_ref": {
            "step_id": "seed-geometry",
            "candidate_id": "seed-geometry-candidate-001",
            "role": "candidate_structure",
            "format_id": "extxyz",
        }
    }
    return {
        "schema_version": "1.0.0",
        "recipe_id": "synthetic-lane-h-seed-to-acat",
        "model_type": "FINITE_CLUSTER",
        "plugin_id": "acat_multi_element_cluster_ordering",
        "plugin_version": "1.0.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "synthetic step-handoff regression only",
            "model_origin": "GENERATED",
        },
        "composition": {"Ni": 3, "Pt": 3},
        "topology": None,
        "electronic_state": {
            "charge": None,
            "multiplicity": None,
            "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [
            {
                "step_id": "seed-geometry",
                "operation_id": "build_finite_metal_cluster",
                "inputs": ["confirmed_seed_geometry_request"],
                "parameters": {
                    "shape": "icosahedron",
                    "element": "Ni",
                    "lattice_constant_angstrom": 3.52,
                    "vacuum_angstrom": 5.0,
                    "number_of_shells": 2,
                    # This is the unary seed count, not the final alloy target.
                    "expected_composition": {"Ni": 6},
                },
                "expected_artifacts": [
                    "candidate_structure",
                    "builder_provenance",
                    "readback_validation",
                ],
            },
            {
                "step_id": "acat-ordering",
                "operation_id": "build_multielement_cluster_orderings",
                "inputs": ["seed-geometry-candidate-001"],
                "parameters": {
                    "seed_template": seed_template,
                    "eligible_site_indices": [0, 1, 2, 3, 4, 5],
                    "symmetry": "planar",
                    "cutoff": 0.05,
                    "run_mode": "systematic",
                    "max_candidates": 4,
                },
                "expected_artifacts": [
                    "candidate_structure",
                    "builder_provenance",
                    "readback_validation",
                ],
            },
        ],
        "constraints": [],
        "validation_contract": {
            "execution_status": "NOT_EXECUTED",
            "geometry_status": "NOT_GENERATED",
            "data_classification": "SYNTHETIC",
            "project_run_id": RUN_ID,
            "required_capabilities": [],
        },
        "source_evidence_refs": [],
        "decision_records": [],
        "evidence_gaps": [],
        "status": "READY_FOR_REVIEW",
        "provenance": {
            "source_evidence_refs": [],
            "generated_by": {
                "component_id": "tests.model_recipe_step_handoff",
                "version": "1.0.0",
            },
            "transform_sha256": "0" * 64,
        },
    }


def _fake_seed_plugin_result() -> dict:
    from pipeline_contracts.model_plugins.structure.core import ase_structure_mapping

    atoms = _seed_atoms()
    return {
        "status": "STRUCTURE_BUILT_FOR_REVIEW",
        "plugin": "synthetic-seed-builder",
        "structure": ase_structure_mapping(
            atoms,
            structure_type="finite_metal_cluster",
            metadata={"synthetic_fixture_only": True},
        ),
        "validation": {"status": "PASS"},
        "provenance": {"builder_api": "synthetic ASE Atoms fixture"},
    }


def _fake_ordering_result(seed_template: dict) -> dict:
    from pipeline_contracts.model_plugins.structure.core import ase_structure_mapping

    atoms = _seed_atoms()
    atoms.set_chemical_symbols(["Ni", "Ni", "Ni", "Pt", "Pt", "Pt"])
    source = {
        "artifact_id": seed_template["artifact_id"],
        "artifact_sha256": seed_template["artifact_sha256"],
        "sha256": seed_template["sha256"],
    }
    return {
        "status": "CANDIDATES_READY_FOR_REVIEW",
        "plugin": "synthetic-acat-result",
        "candidates": [{
            "candidate_id": "synthetic-ordering-candidate-001",
            "structure": ase_structure_mapping(
                atoms,
                structure_type="finite_metal_cluster",
                source=source,
            ),
            "validation": {
                "status": "PASS",
                "input_template_artifact_id": seed_template["artifact_id"],
            },
        }],
        "provenance": {
            "input_template_artifact_id": seed_template["artifact_id"],
            "input_template_path": seed_template["path"],
        },
    }


class _PinnedResolver:
    def __init__(self, resolved_path: Path):
        self.resolved_path = resolved_path
        self.resolved_ids: list[str] = []

    def integration_info(self) -> dict:
        return {"api_commit": EXPECTED_DATA_ANALYSIS_COMMIT}

    def resolve_artifact_path(self, project_root: str, artifact_id: str) -> Path:
        self.resolved_ids.append(artifact_id)
        return self.resolved_path


def _write_registered_seed(project_root: Path) -> tuple[Path, str]:
    from ase.io import write

    seed = project_root / "data" / "derived" / "registered_seed.extxyz"
    seed.parent.mkdir(parents=True)
    write(str(seed), _seed_atoms(), format="extxyz")
    digest = _sha(seed)
    record_dir = project_root / "registry" / "artifacts"
    record_dir.mkdir(parents=True)
    record = {
        "schema_version": "1.0.0",
        "artifact_id": ARTIFACT_ID,
        "relative_path": "data/derived/registered_seed.extxyz",
        "stored_relative_path": "data/derived/registered_seed.extxyz",
        "size_bytes": seed.stat().st_size,
        "sha256": digest,
        "format_id": "extxyz",
        "provenance": {
            "artifact_role": "structure",
            "project_run_id": RUN_ID,
        },
    }
    (record_dir / f"{ARTIFACT_ID}.json").write_text(
        json.dumps(record), encoding="utf-8"
    )
    return seed, digest


def test_one_recipe_persists_seed_output_and_hands_it_to_real_acat(tmp_path, monkeypatch):
    pytest.importorskip("ase")
    pytest.importorskip("acat")

    original_invoke = adapter.MODEL_PLUGIN_REGISTRY.invoke
    calls: list[str] = []

    def invoke(operation: str, arguments: dict, *, output_dir: Path):
        calls.append(operation)
        if operation == "build_finite_metal_cluster":
            # Keep this test focused on orchestration; existing ASE regressions
            # continue to exercise the real unary constructor independently.
            return _fake_seed_plugin_result()
        return original_invoke(operation, arguments, output_dir=output_dir)

    monkeypatch.setattr(adapter.MODEL_PLUGIN_REGISTRY, "invoke", invoke)
    result = adapter.execute_model_recipe(_recipe(), output_dir=tmp_path / "run")

    assert result["status"] == adapter.STRUCTURES_BUILT, result["diagnostics"]
    assert calls == ["build_finite_metal_cluster", "build_multielement_cluster_orderings"]
    manifest_path = Path(result["provenance"]["step_output_manifest_path"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["project_run_id"] == RUN_ID
    seed_entry = next(
        item for item in manifest["outputs"]
        if item["step_id"] == "seed-geometry"
    )
    assert seed_entry["role"] == "candidate_structure"
    assert seed_entry["format_id"] == "extxyz"
    assert seed_entry["project_run_id"] == RUN_ID
    assert seed_entry["relative_path"].startswith("seed-geometry/")
    assert seed_entry["size_bytes"] > 0
    seed_path = tmp_path / "run" / seed_entry["relative_path"]
    assert seed_path.is_file()
    assert seed_path.stat().st_size == seed_entry["size_bytes"]
    assert _sha(seed_path) == seed_entry["sha256"]

    ordering_execution = next(
        item for item in result["provenance"]["builder_executions"]
        if item["step_id"] == "acat-ordering"
    )
    assert ordering_execution["input_step_output"]["sha256"] == seed_entry["sha256"]
    assert ordering_execution["input_step_output"]["project_run_id"] == RUN_ID
    assert result["candidate_structures"][-1]["source_artifacts"] == []
    assert result["candidate_structures"][-1]["input_step_output"]["candidate_id"] == seed_entry["candidate_id"]
    assert all(
        not item["artifact_id"].startswith("PIPELINE-STEP-OUTPUT-")
        for item in result["candidate_structures"][-1]["source_artifacts"]
    )


@pytest.mark.parametrize("validation", [None, {"status": "NOT_RUN"}, {"status": "WARN"}])
def test_seed_without_explicit_passing_builder_validation_never_invokes_acat(
    tmp_path, monkeypatch, validation,
):
    pytest.importorskip("ase")
    pytest.importorskip("acat")

    calls: list[str] = []
    original_order = adapter.MODEL_PLUGIN_REGISTRY.invoke

    def invoke(operation: str, arguments: dict, *, output_dir: Path):
        calls.append(operation)
        if operation == "build_finite_metal_cluster":
            result = _fake_seed_plugin_result()
            if validation is None:
                result.pop("validation", None)
            else:
                result["validation"] = validation
            return result
        return original_order(operation, arguments, output_dir=output_dir)

    monkeypatch.setattr(adapter.MODEL_PLUGIN_REGISTRY, "invoke", invoke)
    result = adapter.execute_model_recipe(_recipe(), output_dir=tmp_path / "run")

    assert result["status"] == adapter.FAILED_VALIDATION
    assert calls == ["build_finite_metal_cluster"]
    assert result["candidate_structures"][0]["validation"]["status"] == "FAIL"
    assert not (tmp_path / "run" / "step_output_manifest.json").exists()


def test_failed_seed_step_never_invokes_acat_or_publishes_step_output(tmp_path, monkeypatch):
    calls: list[str] = []

    def invoke(operation: str, arguments: dict, *, output_dir: Path):
        calls.append(operation)
        return {
            "status": "FAILED",
            "errors": ["synthetic first-step failure"],
            "artifacts": [],
        }

    monkeypatch.setattr(adapter.MODEL_PLUGIN_REGISTRY, "invoke", invoke)
    result = adapter.execute_model_recipe(_recipe(), output_dir=tmp_path / "run")

    assert result["status"] == adapter.FAILED_VALIDATION
    assert calls == ["build_finite_metal_cluster"]
    assert not (tmp_path / "run" / "step_output_manifest.json").exists()
    assert not any(item["step_id"] == "acat-ordering" for item in result["provenance"]["builder_executions"])


def test_tampered_seed_bytes_block_downstream_acat_invocation(tmp_path, monkeypatch):
    original_invoke = adapter.MODEL_PLUGIN_REGISTRY.invoke
    calls: list[str] = []

    def invoke(operation: str, arguments: dict, *, output_dir: Path):
        calls.append(operation)
        if operation == "build_finite_metal_cluster":
            return _fake_seed_plugin_result()
        return original_invoke(operation, arguments, output_dir=output_dir)

    monkeypatch.setattr(adapter.MODEL_PLUGIN_REGISTRY, "invoke", invoke)
    original_resolve = adapter._resolve_step_output_source

    def tamper_then_resolve(root, recipe_sha, project_run_id, binding):
        manifest = json.loads((root / "step_output_manifest.json").read_text(encoding="utf-8"))
        entry = next(item for item in manifest["outputs"] if item["step_id"] == binding["step_id"])
        output_path = root / entry["relative_path"]
        original_bytes = output_path.read_bytes()
        output_path.write_bytes(bytes([original_bytes[0] ^ 0x01]) + original_bytes[1:])
        return original_resolve(root, recipe_sha, project_run_id, binding)

    monkeypatch.setattr(adapter, "_resolve_step_output_source", tamper_then_resolve)
    result = adapter.execute_model_recipe(_recipe(), output_dir=tmp_path / "run")

    assert result["status"] == adapter.FAILED_VALIDATION
    assert calls == ["build_finite_metal_cluster"]
    assert result["diagnostics"][0]["code"] == "STEP_OUTPUT_BINDING_INVALID"
    assert "SHA-256" in result["diagnostics"][0]["message"]


def test_registered_seed_artifact_is_resolved_by_id_not_caller_path(tmp_path, monkeypatch):
    pytest.importorskip("ase")
    from pipeline_contracts.model_plugins.structure.core import ase_structure_mapping

    project_root = tmp_path / "data-analysis"
    project_root.mkdir()
    resolved_seed, digest = _write_registered_seed(project_root)
    caller_decoy = tmp_path / "caller-controlled-seed.extxyz"
    caller_decoy.write_bytes(b"this path must never be opened")
    api = _PinnedResolver(resolved_seed)
    recipe = _recipe(seed_template={
        "path": str(caller_decoy),
        "artifact_id": ARTIFACT_ID,
        "artifact_sha256": digest,
        "sha256": digest,
    })
    recipe["construction_steps"] = [recipe["construction_steps"][1]]

    seen: dict[str, Any] = {}

    def invoke(operation: str, arguments: dict, *, output_dir: Path):
        seen["operation"] = operation
        seen["seed_template"] = dict(arguments["seed_template"])
        atoms = _seed_atoms()
        atoms.set_chemical_symbols(["Ni", "Ni", "Ni", "Pt", "Pt", "Pt"])
        source = arguments["seed_template"]
        return {
            "status": "CANDIDATES_READY_FOR_REVIEW",
            "plugin": "synthetic-acat",
            "candidates": [{
                "candidate_id": "registered-artifact-ordering",
                "structure": ase_structure_mapping(
                    atoms,
                    structure_type="finite_metal_cluster",
                    source={
                        "artifact_id": source["artifact_id"],
                        "artifact_sha256": source["artifact_sha256"],
                        "sha256": source["sha256"],
                    },
                ),
                "validation": {"status": "PASS"},
            }],
            "provenance": {},
        }

    monkeypatch.setattr(adapter.MODEL_PLUGIN_REGISTRY, "invoke", invoke)
    result = adapter.execute_model_recipe(
        recipe,
        output_dir=tmp_path / "pipeline-run",
        data_analysis_api=api,
        data_analysis_project_root=project_root,
    )

    assert result["status"] == adapter.STRUCTURES_BUILT, result["diagnostics"]
    assert api.resolved_ids == [ARTIFACT_ID]
    assert seen["operation"] == "build_multielement_cluster_orderings"
    assert Path(seen["seed_template"]["path"]) == resolved_seed
    assert Path(seen["seed_template"]["path"]) != caller_decoy
    assert seen["seed_template"]["sha256"] == digest
    assert result["candidate_structures"][0]["source_artifacts"][0]["artifact_id"] == ARTIFACT_ID


def test_registered_seed_artifact_with_wrong_run_owner_is_rejected_before_builder(tmp_path, monkeypatch):
    project_root = tmp_path / "data-analysis"
    project_root.mkdir()
    resolved_seed, digest = _write_registered_seed(project_root)
    record_path = project_root / "registry" / "artifacts" / f"{ARTIFACT_ID}.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["provenance"]["project_run_id"] = "another-run"
    record_path.write_text(json.dumps(record), encoding="utf-8")
    api = _PinnedResolver(resolved_seed)
    caller_path = tmp_path / "caller.extxyz"
    caller_path.write_bytes(b"untrusted")
    recipe = _recipe(seed_template={
        "path": str(caller_path),
        "artifact_id": ARTIFACT_ID,
        "artifact_sha256": digest,
        "sha256": digest,
    })
    recipe["construction_steps"] = [recipe["construction_steps"][1]]
    calls: list[str] = []

    def invoke(operation: str, arguments: dict, *, output_dir: Path):
        calls.append(operation)
        return {}

    monkeypatch.setattr(adapter.MODEL_PLUGIN_REGISTRY, "invoke", invoke)
    result = adapter.execute_model_recipe(
        recipe,
        output_dir=tmp_path / "run",
        data_analysis_api=api,
        data_analysis_project_root=project_root,
    )

    assert result["status"] == adapter.FAILED_VALIDATION
    assert calls == []
    assert result["diagnostics"][0]["code"] == "DATA_ANALYSIS_SEED_ARTIFACT_INVALID"
    assert "Project Run owner" in result["diagnostics"][0]["message"]


def test_real_pinned_data_analysis_artifact_resolver_integration(tmp_path):
    source_root = os.environ.get("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT")
    if not source_root:
        pytest.skip("requires the clean pinned Data_analysis PR #11 checkout")
    pytest.importorskip("ase")
    from ase.io import write
    from pipeline_contracts.integrations.data_analysis import build_data_analysis_integration

    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir()
    integration = build_data_analysis_integration(
        project_root,
        tmp_path / "pipeline-run",
        source_root=source_root,
        data_analysis_project_root=project_root,
    )
    api = integration["data_analysis_api"]
    parent_source = tmp_path / "original-seed-source.txt"
    parent_source.write_text("synthetic parent Artifact only", encoding="utf-8")
    parent = api.register_inputs(
        project_root,
        parent_source,
        source_class="other",
        received_from="synthetic Lane H resolver integration fixture",
    )
    derived_path = project_root / "data" / "derived" / "seed.extxyz"
    derived_path.parent.mkdir(parents=True)
    write(str(derived_path), _seed_atoms(), format="extxyz")
    registered = api.register_derived_artifact(
        project_root,
        derived_path,
        source_artifact_ids=parent["artifact_ids"],
        format_id="extxyz",
        source_class="other",
        parser_id="synthetic-seed-writer",
        parser_version="1.0.0",
        provenance={"artifact_role": "structure", "project_run_id": RUN_ID},
        parse_status="parsed",
        parse_assurance="structurally_validated",
    )

    resolved = resolve_data_analysis_artifact_source(
        artifact_id=registered["artifact_id"],
        expected_sha256=registered["sha256"],
        project_root=project_root,
        project_run_id=RUN_ID,
        data_analysis_api=api,
        expected_role="structure",
        expected_format_id="extxyz",
    )
    assert Path(resolved["path"]) == derived_path.resolve()
    assert resolved["sha256"] == registered["sha256"]
    assert resolved["size_bytes"] == derived_path.stat().st_size
    assert resolved["object_type"] == "DataAnalysisArtifact"
