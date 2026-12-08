"""Generic synthetic regressions for verified upstream pipeline fixes.

Every fixture in this module is synthetic. No real project/run/job identifier,
chemistry conclusion or source-backed claim is represented here.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms
from ase.io import read as ase_read, write as ase_write

from pipeline_contracts import project_pipeline as pipeline_module
from pipeline_contracts.input_generation_tiers import apply_cp2k_optimization_parameters
from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster
from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning import planning_orchestrator
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.manifest_adapter import (
    adapt_manifest_for_scientific_planning,
)
from pipeline_contracts.scientific_planning.runtime_target_readiness import (
    evaluate_target_runtime_readiness,
)

MANIFEST_SHA = "a" * 64
SOURCE_SHA = "b" * 64
RUN_ID = "SYNTHETIC_TEST_RUN"
PROJECT_ID = "SYNTHETIC_TEST_PROJECT"
TARGET_ID = "SYNTHETIC_TEST_TARGET"
FIELD_PATH = "SYNTHETIC_TEST.field"
EVIDENCE_ID = "SYNTHETIC_TEST_EVIDENCE"


# ---------------------------------------------------------------------------
# 1. Owner approval by field path + selected value
# ---------------------------------------------------------------------------


class _ApprovalStub:
    """Minimal collaborator surface used by approve_evidence_review_owner."""

    def __init__(self, review: dict, stage: dict):
        self._review = review
        self._stage = stage
        self.lifecycle = self
        self.transitions: list[tuple] = []
        self.review_calls = 0

    def build_manifest_evidence_review(self, run_id: str) -> dict:
        self.review_calls += 1
        return self._review

    def stage(self, run_id: str, stage_name: str) -> dict:
        return self._stage

    def transition(self, run_id: str, stage_name: str, status: str, **kwargs) -> None:
        self.transitions.append((stage_name, status, kwargs))


def _owner_item(raw_value, *, evidence_id: str = EVIDENCE_ID) -> dict:
    return {
        "field_path": FIELD_PATH,
        "category": "OWNER_CONFIRMATION_REQUIRED",
        "blocks_evidence_review": True,
        "raw_value": raw_value,
    }


def _approval_review(*items: dict) -> dict:
    return {
        "status": "EVIDENCE_REVIEW_BLOCKED",
        "package": {
            "review_items": list(items),
            "evidence_refs": [{"evidence_id": item["field_path"] + "-ref"} for item in items],
            "source_lineage": {
                "manifest_sha256": MANIFEST_SHA,
                "source_sha256": SOURCE_SHA,
                "source_type": "document",
            },
        },
    }


def _approve(stub: _ApprovalStub, selected_value, *, evidence_id: str = EVIDENCE_ID) -> dict:
    return ProjectPipeline.approve_evidence_review_owner(
        stub,
        RUN_ID,
        field_path=FIELD_PATH,
        selected_value=selected_value,
        approved_by="SYNTHETIC_TEST_OWNER",
        rationale="Synthetic owner confirmation for the pinned value.",
        evidence_ids=[evidence_id],
    )


@pytest.mark.parametrize("pick_profile", [True, False])
def test_owner_approval_accepts_either_mapping_or_profile_value(pick_profile: bool):
    raw = {"profile_value": "SYNTHETIC_TEST_PROFILE", "raw_text": "SYNTHETIC_TEST_RAW"}
    review = _approval_review(_owner_item(raw))
    stage = {"status": "BLOCKED", "inputs": {}, "outputs": {}}
    stub = _ApprovalStub(review, stage)
    evidence_id = FIELD_PATH + "-ref"
    selected = raw["profile_value"] if pick_profile else raw

    result = _approve(stub, selected, evidence_id=evidence_id)

    assert result is review
    assert len(stub.transitions) == 1
    stage_name, status, kwargs = stub.transitions[0]
    assert (stage_name, status) == ("EVIDENCE_REVIEW", "BLOCKED")
    approval = kwargs["outputs"]["owner_approvals"][0]
    assert approval["field_path"] == FIELD_PATH
    assert approval["selected_value"] == selected
    assert approval["status"] == "OWNER_APPROVED"
    assert approval["approved_by"] == "SYNTHETIC_TEST_OWNER"
    assert approval["evidence_ids"] == [evidence_id]
    assert approval["manifest_sha256"] == MANIFEST_SHA


def test_owner_approval_rejects_a_different_selected_value():
    raw = {"profile_value": "SYNTHETIC_TEST_PROFILE", "raw_text": "SYNTHETIC_TEST_RAW"}
    stub = _ApprovalStub(_approval_review(_owner_item(raw)), {"status": "RUNNING", "outputs": {}})
    evidence_id = FIELD_PATH + "-ref"

    with pytest.raises(ValueError, match="resolve exactly one blocking"):
        _approve(stub, "SYNTHETIC_TEST_OTHER_VALUE", evidence_id=evidence_id)
    assert stub.transitions == []


def test_owner_approval_resolves_exactly_one_item_via_selected_value():
    first = _owner_item({"profile_value": "SYNTHETIC_TEST_FIRST"})
    second = _owner_item({"profile_value": "SYNTHETIC_TEST_SECOND"})
    review = _approval_review(first, second)
    stub = _ApprovalStub(review, {"status": "BLOCKED", "outputs": {}})
    evidence_id = FIELD_PATH + "-ref"

    result = _approve(stub, "SYNTHETIC_TEST_SECOND", evidence_id=evidence_id)

    assert result is review
    approval = stub.transitions[0][2]["outputs"]["owner_approvals"][0]
    assert approval["selected_value"] == "SYNTHETIC_TEST_SECOND"


# ---------------------------------------------------------------------------
# 2. Manifest adapter preserves evidence-bearing sections and claims
# ---------------------------------------------------------------------------


def _synthetic_manifest() -> dict:
    return {
        "schema_version": "1.0.0",
        "project": {"project_id": PROJECT_ID, "source_format": "docx"},
        "source_document": {
            "file_name": "SYNTHETIC_TEST_SOURCE.docx",
            "sha256": SOURCE_SHA,
            "parser": "SYNTHETIC_TEST_PARSER",
        },
        "evidence": [
            {
                "evidence_id": EVIDENCE_ID,
                "source": {"part": "word/document.xml", "paragraph": 4},
                "block_kind": "paragraph",
                "text": "SYNTHETIC_TEST source text",
            }
        ],
    }


def _adapt(manifest: dict) -> dict:
    return adapt_manifest_for_scientific_planning(
        manifest,
        project_id=PROJECT_ID,
        project_run_id=RUN_ID,
        manifest_sha256=MANIFEST_SHA,
    )


@pytest.mark.parametrize("section_key", ["input_outputs", "dependencies", "resources"])
def test_evidence_bearing_sections_are_preserved_as_source_context(section_key: str):
    manifest = _synthetic_manifest()
    section = {
        "entries": [
            {
                "description": "SYNTHETIC_TEST entry",
                "evidence_ids": [EVIDENCE_ID],
            }
        ]
    }
    manifest[section_key] = section

    result = _adapt(manifest)

    context = [
        item for item in result["source_context"]
        if item["source_manifest_path"] == section_key
    ]
    assert len(context) == 1
    assert context[0]["record_kind"] == "source_section"
    assert context[0]["raw_value"] == section
    assert context[0]["evidence_ids"] == [EVIDENCE_ID]
    assert [row["evidence_id"] for row in context[0]["docx_locators"]] == [EVIDENCE_ID]
    assert not any(
        item["source_manifest_path"] == section_key
        for item in result["unresolved_or_unmapped"]
    )


def test_list_shaped_dependency_section_with_evidence_is_preserved():
    manifest = _synthetic_manifest()
    manifest["dependencies"] = [
        {"label": "SYNTHETIC_TEST dependency", "evidence_id": EVIDENCE_ID},
    ]

    result = _adapt(manifest)

    context = [
        item for item in result["source_context"]
        if item["source_manifest_path"] == "dependencies"
    ]
    assert len(context) == 1
    assert context[0]["evidence_ids"] == [EVIDENCE_ID]
    assert context[0]["raw_value"] == manifest["dependencies"]
    assert not any(
        item["source_manifest_path"] == "dependencies"
        for item in result["unresolved_or_unmapped"]
    )


@pytest.mark.parametrize("section_key", ["input_outputs", "dependencies", "resources"])
def test_sections_without_recognized_evidence_stay_unresolved(section_key: str):
    manifest = _synthetic_manifest()
    manifest[section_key] = {"entries": [{"description": "SYNTHETIC_TEST opaque entry"}]}

    result = _adapt(manifest)

    assert not any(
        item["source_manifest_path"] == section_key
        for item in result["source_context"]
    )
    unresolved = [
        item for item in result["unresolved_or_unmapped"]
        if item["source_manifest_path"] == section_key
    ]
    assert len(unresolved) == 1
    assert unresolved[0]["evidence_ids"] == []
    assert "downstream mapping" in unresolved[0]["reason"]


def test_unrecognized_evidence_id_does_not_turn_section_into_source_context():
    manifest = _synthetic_manifest()
    manifest["input_outputs"] = {
        "entries": [{"evidence_ids": ["SYNTHETIC_TEST_UNDECLARED_EVIDENCE"]}]
    }

    result = _adapt(manifest)

    assert not any(
        item["source_manifest_path"] == "input_outputs"
        for item in result["source_context"]
    )
    assert any(
        item["source_manifest_path"] == "input_outputs"
        for item in result["unresolved_or_unmapped"]
    )


def test_evidence_backed_claims_are_retained_when_no_goal_is_produced():
    manifest = _synthetic_manifest()
    manifest["claims"] = [
        {
            "claim_id": "SYNTHETIC_TEST_CLAIM",
            "field": "composition",
            "label": "Synthetic composition",
            "value": "SYNTHETIC_TEST value",
            "status": "requires_confirmation",
            "evidence_ids": [EVIDENCE_ID],
        }
    ]

    result = _adapt(manifest)

    assert result["scientific_goals"] == []
    context = [
        item for item in result["source_context"]
        if item["source_manifest_path"].startswith("claims.source_context[")
    ]
    assert len(context) == 1
    assert context[0]["claim_id"] == "SYNTHETIC_TEST_CLAIM"
    assert context[0]["record_kind"] == "source_context"
    assert context[0]["evidence_ids"] == [EVIDENCE_ID]
    assert context[0]["raw_value"]["status"] == "requires_confirmation"
    assert context[0]["docx_locators"][0]["evidence_id"] == EVIDENCE_ID
    assert not any(
        item["source_manifest_path"] == "claims"
        for item in result["unresolved_or_unmapped"]
    )


def test_evidence_less_claims_still_yield_unresolved_claims_record():
    manifest = _synthetic_manifest()
    manifest["claims"] = [
        {
            "claim_id": "SYNTHETIC_TEST_CLAIM_WITHOUT_EVIDENCE",
            "field": "unmapped_synthetic_field",
            "label": "Synthetic opaque claim",
            "value": "SYNTHETIC_TEST opaque value",
            "status": "mention_only",
            "evidence_ids": [],
        }
    ]

    result = _adapt(manifest)

    assert result["scientific_goals"] == []
    assert not any(
        item["source_manifest_path"].startswith("claims.source_context[")
        for item in result["source_context"]
    )
    unresolved = [
        item for item in result["unresolved_or_unmapped"]
        if item["source_manifest_path"] == "claims"
    ]
    assert len(unresolved) == 1
    assert unresolved[0]["evidence_ids"] == []
    assert "goals were not inferred" in unresolved[0]["reason"]


# ---------------------------------------------------------------------------
# 3. Finite-cluster ModelRecipe without an explicit topology
# ---------------------------------------------------------------------------


class _FlowLifecycle:
    def __init__(self, manifest: dict):
        self._manifest = manifest

    def manifest(self, run_id: str) -> dict:
        return self._manifest

    def stage(self, run_id: str, stage_name: str) -> dict:
        return {"status": "RUNNING", "outputs": {}}


class _FlowStore:
    def __init__(self):
        self.events: list[tuple] = []

    def event(self, run_id, stage_id, event_type, payload):
        self.events.append((run_id, stage_id, event_type, payload))


class _ResolvingDataAnalysisApi:
    def __init__(self, parent_path: Path):
        self.parent_path = parent_path

    def register_inputs(self, *args, **kwargs):
        raise AssertionError("this synthetic flow must not register a new source artifact")

    def read_artifact_record(self, *args, **kwargs):
        raise AssertionError("this synthetic flow must not read a second artifact store")

    def resolve_artifact_path(self, project_root, artifact_id):
        return str(self.parent_path)


class _FlowStub:
    def __init__(self, run_root: Path, lifecycle: _FlowLifecycle):
        self.lifecycle = lifecycle
        self.store = _FlowStore()
        self._run_root_value = run_root

    def _run_root(self, run_id: str) -> Path:
        return self._run_root_value

    def build_manifest_evidence_review(self, run_id: str) -> dict:
        return {"status": "EVIDENCE_REVIEW_READY"}

    def validate_structure_selection(self, run_id: str) -> dict:
        return {"selection": {"selected_target_ids": []}}

    def _single_target_structure_selection_gate(self, run_id: str, **kwargs) -> dict:
        return {
            "status": "READY",
            "scope": {"target_id": TARGET_ID},
            "target": {"target_id": TARGET_ID},
        }

    def _project_adapter_for_run(self, run_id: str, **kwargs) -> object:
        return object()


def _recipe_bytes_sha(recipe: dict) -> str:
    return hashlib.sha256(
        json.dumps(recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    ).hexdigest()


def _install_topology_flow(monkeypatch, tmp_path: Path, model_type: str, recipe_sha: str):
    artifact_root = tmp_path / "data-analysis"
    artifact_root.mkdir(parents=True, exist_ok=True)
    parent_file = artifact_root / "SYNTHETIC_TEST_PARENT.bin"
    parent_file.write_bytes(b"synthetic parent artifact bytes")
    parent_sha = hashlib.sha256(parent_file.read_bytes()).hexdigest()

    run_root = tmp_path / "run"
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "SYNTHETIC_TEST_RECIPE",
        "project_id": PROJECT_ID,
        "project_run_id": RUN_ID,
        "target_id": TARGET_ID,
        "status": "READY_FOR_REVIEW",
        "model_type": model_type,
        "plugin_id": "SYNTHETIC_TEST_BUILDER_PLUGIN",
        "plugin_version": "1.0.0",
        "input_artifact_refs": [
            {"object_type": "DataAnalysisArtifact", "object_id": "SYNTHETIC_TEST_PARENT",
             "schema_version": "1.0.0", "sha256": parent_sha}
        ],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "synthetic generic candidate",
            "model_origin": "GENERATED",
        },
        "composition": {"Pd": 3},
        "topology": None,
        "electronic_state": {
            "charge": 0, "multiplicity": None, "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [{
            "step_id": "SYNTHETIC_TEST_STEP",
            "operation_id": "SYNTHETIC_TEST_OP",
            "inputs": [],
            "parameters": {},
            "expected_artifacts": ["candidate_structure"],
        }],
        "constraints": [],
        "validation_contract": {"data_classification": "SYNTHETIC"},
        "source_evidence_refs": [],
        "decision_records": [],
        "evidence_gaps": [],
        "provenance": {
            "generated_by": {"component_id": "SYNTHETIC_TEST_PLANNER", "version": "1.0.0"},
            "transform_sha256": "c" * 64,
        },
    }
    execution_sha = _recipe_bytes_sha(recipe)
    planning_flow = {
        "status": "READY",
        "planning": {},
        "planning_input": {},
        "model_recipe": recipe,
        "model_recipe_sha256": recipe_sha,
    }
    monkeypatch.setattr(planning_orchestrator, "prepare_manifest_model_planning",
                        lambda *args, **kwargs: planning_flow)
    monkeypatch.setattr(pipeline_module, "_legacy_docx_review_is_complete",
                        lambda *args, **kwargs: True)

    structure_root = run_root / "structures" / ("recipe-" + recipe_sha[:16])
    output_dir = structure_root / "builder-output"
    output_dir.mkdir(parents=True, exist_ok=True)
    candidate_id = "SYNTHETIC_TEST_CANDIDATE"
    structure_file = output_dir / "SYNTHETIC_TEST_STRUCTURE.extxyz"
    atoms = Atoms("Pd3", positions=[[0.0, 0.0, 0.0], [2.7, 0.0, 0.0], [0.0, 2.7, 0.0]])
    atoms.set_array("atom_id", np.asarray(["atom:000001", "atom:000002", "atom:000003"], dtype=str))
    ase_write(structure_file, atoms, format="extxyz")
    structure_sha = hashlib.sha256(structure_file.read_bytes()).hexdigest()
    builder_result = {
        "status": "STRUCTURES_BUILT",
        "provenance": {"task4_recipe_sha256": execution_sha},
        "candidate_structures": [{
            "candidate_id": candidate_id,
            "path": str(structure_file),
            "sha256": structure_sha,
            "format_id": "extxyz",
            "builder_id": "SYNTHETIC_TEST_BUILDER",
            "builder_version": "1.0.0",
            "parameters": {},
            "source_artifacts": ["SYNTHETIC_TEST_PARENT"],
            "validation": {"status": "PASS"},
            "atom_count": 3,
            "composition": {"Pd": 3},
        }],
    }
    (structure_root / "task3_builder_result.json").write_text(
        json.dumps(builder_result, ensure_ascii=False), encoding="utf-8"
    )

    lifecycle = _FlowLifecycle({"project": {"project_id": PROJECT_ID}, "project_run_id": RUN_ID})
    stub = _FlowStub(run_root, lifecycle)
    data_analysis_api = _ResolvingDataAnalysisApi(parent_file)
    return stub, output_dir / candidate_id / "topology.json", data_analysis_api


def _run_topology_flow(monkeypatch, tmp_path: Path, model_type: str):
    recipe_sha = "d" * 64
    stub, topology_path, data_analysis_api = _install_topology_flow(
        monkeypatch, tmp_path, model_type, recipe_sha
    )
    result = ProjectPipeline._generate_models_from_manifest_planning(
        stub,
        RUN_ID,
        model_config={},
        data_analysis_api=data_analysis_api,
        preview_renderer=object(),
        data_analysis_project_root=str(tmp_path / "data-analysis"),
    )
    return result, topology_path


def test_finite_cluster_without_topology_records_honest_empty_topology(monkeypatch, tmp_path):
    result, topology_path = _run_topology_flow(monkeypatch, tmp_path, "FINITE_CLUSTER")

    # Read-back passed; the synthetic candidate then fails closed at the
    # canonical artifact handoff because no DataAnalysisArtifact ObjectRef was
    # declared. A topology failure would instead report STRUCTURE_READBACK.
    assert result["status"] == "ARTIFACT_HANDOFF_FAILED", result.get("diagnostics")
    assert result["stage"] == "DATA_ANALYSIS_REGISTRATION"
    assert topology_path.is_file()
    topology = json.loads(topology_path.read_text(encoding="utf-8"))
    assert topology == {
        "schema_version": "1.0.0",
        "bonds": [],
        "declaration": "NO_EXPLICIT_BONDS_FROM_REGISTERED_BUILDER",
    }


def test_non_finite_cluster_without_topology_still_fails_closed(monkeypatch, tmp_path):
    result, topology_path = _run_topology_flow(monkeypatch, tmp_path, "MOLECULE")

    assert result["status"] == "FAILED_VALIDATION"
    assert result["stage"] == "STRUCTURE_READBACK"
    diagnostics = result["diagnostics"]
    assert any("no explicit topology for review" in str(item.get("message")) for item in diagnostics)
    assert not topology_path.exists()


# ---------------------------------------------------------------------------
# 4. CP2K optimization trajectory print
# ---------------------------------------------------------------------------

OPTIMIZATION_PARAMETERS = {"max_opt_steps": 250, "max_force_hartree_per_bohr": 3.0e-4}


def _geo_opt_deck(*, motion: bool = True, trajectory: str = "") -> str:
    if not motion:
        return (
            "&GLOBAL\n"
            "  RUN_TYPE GEO_OPT\n"
            "&END GLOBAL\n"
            "&FORCE_EVAL\n"
            "  &DFT\n"
            "  &END DFT\n"
            "&END FORCE_EVAL\n"
            "&MOTION_UNRELATED_PLACEHOLDER\n"
            "  &GEO_OPT\n"
            "    OPTIMIZER BFGS\n"
            "  &END GEO_OPT\n"
            "&END MOTION_UNRELATED_PLACEHOLDER\n"
        )
    return (
        "&GLOBAL\n"
        "  RUN_TYPE GEO_OPT\n"
        "&END GLOBAL\n"
        "&MOTION\n"
        "  &GEO_OPT\n"
        "    OPTIMIZER BFGS\n"
        "  &END GEO_OPT\n"
        f"{trajectory}"
        "&END MOTION\n"
    )


def test_geo_opt_deck_without_trajectory_gets_xyz_print_block():
    patched = apply_cp2k_optimization_parameters(_geo_opt_deck(), OPTIMIZATION_PARAMETERS)

    assert "MAX_ITER 250" in patched
    assert "MAX_FORCE 0.0003" in patched
    assert re.search(r"(?im)^\s*&TRAJECTORY\s*$", patched)
    assert "FORMAT XYZ" in patched
    assert "FILENAME optimized_structure.xyz" in patched
    each = re.search(r"(?im)^\s*&EACH\s*\n\s*GEO_OPT 1\s*\n\s*&END EACH\s*$", patched)
    assert each is not None
    assert patched.index("&TRAJECTORY") < patched.index("&END MOTION")
    assert patched.count("&END TRAJECTORY") == 1


def test_trajectory_is_injected_even_without_explicit_overrides():
    patched = apply_cp2k_optimization_parameters(_geo_opt_deck(), {})

    assert "FORMAT XYZ" in patched
    assert "FILENAME optimized_structure.xyz" in patched
    assert "GEO_OPT 1" in patched
    assert len(re.findall(r"(?im)^\s*&TRAJECTORY\b", patched)) == 1


def test_existing_print_section_is_reused_instead_of_duplicated():
    existing_print = (
        "  &PRINT\n"
        "    &RESTART\n"
        "      BACKUP_COPIES 1\n"
        "    &END RESTART\n"
        "  &END PRINT\n"
    )
    patched = apply_cp2k_optimization_parameters(
        _geo_opt_deck(trajectory=existing_print), {}
    )

    assert len(re.findall(r"(?im)^\s*&PRINT\b", patched)) == 1
    assert len(re.findall(r"(?im)^\s*&TRAJECTORY\b", patched)) == 1
    assert patched.index("&PRINT") < patched.index("&TRAJECTORY") < patched.index("&END PRINT")
    assert "BACKUP_COPIES 1" in patched
    assert "GEO_OPT 1" in patched


def test_existing_trajectory_is_not_duplicated():
    existing = (
        "  &PRINT\n"
        "    &TRAJECTORY\n"
        "      FORMAT XYZ\n"
        "      FILENAME SYNTHETIC_TEST_EXISTING.xyz\n"
        "    &END TRAJECTORY\n"
        "  &END PRINT\n"
    )
    patched = apply_cp2k_optimization_parameters(
        _geo_opt_deck(trajectory=existing), OPTIMIZATION_PARAMETERS
    )

    assert len(re.findall(r"(?im)^\s*&TRAJECTORY\b", patched)) == 1
    assert "SYNTHETIC_TEST_EXISTING.xyz" in patched
    assert "optimized_structure.xyz" not in patched


def test_deck_without_motion_section_fails_closed():
    with pytest.raises(ValueError, match=r"no &MOTION section"):
        apply_cp2k_optimization_parameters(_geo_opt_deck(motion=False), OPTIMIZATION_PARAMETERS)


# ---------------------------------------------------------------------------
# 5. Runtime target readiness label alias
# ---------------------------------------------------------------------------


def _readiness_recipe(*, with_shape: bool) -> dict:
    parameters = {
        "composition": {"Pd": 3},
        "vacuum_padding_per_side_angstrom": 8.0,
    }
    if with_shape:
        parameters["shape"] = "icosahedron"
    evidence = {
        "evidence_id": EVIDENCE_ID,
        "source_type": "document",
        "source_uri": "synthetic://SYNTHETIC_TEST/readiness",
        "source_sha256": SOURCE_SHA,
        "locator": {"kind": "fixture", "value": "SYNTHETIC_TEST_READINESS"},
    }
    return {
        "schema_version": "1.0.0",
        "recipe_id": "SYNTHETIC_TEST_READINESS_RECIPE",
        "project_id": PROJECT_ID,
        "project_run_id": RUN_ID,
        "target_id": TARGET_ID,
        "status": "READY_FOR_REVIEW",
        "model_type": "FINITE_CLUSTER",
        "plugin_id": "SYNTHETIC_TEST_BUILDER_PLUGIN",
        "plugin_version": "1.0.0",
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_definition": {
            "scientific_role": "synthetic generic candidate",
            "model_origin": "GENERATED",
        },
        "composition": {"Pd": 3},
        "topology": None,
        "electronic_state": {
            "charge": 0, "multiplicity": None, "spin_label": None,
            "source_evidence_refs": [],
        },
        "construction_steps": [{
            "step_id": "SYNTHETIC_TEST_STEP",
            "operation_id": "SYNTHETIC_TEST_OP",
            "inputs": [],
            "parameters": parameters,
            "parameter_sources": [
                {
                    "parameter_path": name,
                    "source_kind": "MANIFEST_EVIDENCE",
                    "evidence_ids": [EVIDENCE_ID],
                    "value_sha256": canonical_sha256(value),
                }
                for name, value in parameters.items()
            ],
            "expected_artifacts": ["candidate_structure"],
        }],
        "constraints": [],
        "validation_contract": {"data_classification": "SYNTHETIC"},
        "source_evidence_refs": [evidence],
        "decision_records": [],
        "evidence_gaps": [],
        "provenance": {
            "source_evidence_refs": [evidence],
            "generated_by": {"component_id": "SYNTHETIC_TEST_PLANNER", "version": "1.0.0"},
            "transform_sha256": "c" * 64,
        },
    }


def _readiness_inventory() -> dict:
    return {
        "target_id": TARGET_ID,
        "model_family": "FINITE_CLUSTER",
        "status": "MISSING_PARAMETERS",
        "blocking_reasons": ["REQUIRED_BUILDER_PARAMETERS_MISSING"],
        "parameter_completeness": {"missing": ["shape-specific geometry"]},
        "composition": {"Pd": 3},
        "atom_count": 3,
        "parameters": {},
    }


def test_shape_specific_geometry_label_is_satisfied_by_recipe_shape():
    result = evaluate_target_runtime_readiness(
        _readiness_inventory(), _readiness_recipe(with_shape=True),
        inventory_sha256="e" * 64,
    )

    assert result["status"] == "READY", result.get("diagnostics")
    assert result["target"]["parameters"]["shape"] == "icosahedron"
    assert "shape-specific geometry" not in str(result.get("diagnostics"))


def test_shape_specific_geometry_label_remains_unresolved_without_shape():
    result = evaluate_target_runtime_readiness(
        _readiness_inventory(), _readiness_recipe(with_shape=False),
        inventory_sha256="e" * 64,
    )

    assert result["status"] == "BLOCKED"
    assert result["diagnostics"][0]["code"] == "TARGET_READINESS_PARAMETERS_INCOMPLETE"
    assert "shape-specific geometry" in result["diagnostics"][0]["unresolved_inventory_fields"]


# ---------------------------------------------------------------------------
# 6. Stable atom_id array on generated finite clusters
# ---------------------------------------------------------------------------


def _cluster_recipe() -> dict:
    project_id = "SYNTHETIC_TEST_CLUSTER_PROJECT"
    run_id = "SYNTHETIC_TEST_CLUSTER_RUN"
    target_id = "SYNTHETIC_TEST_CLUSTER_TARGET"
    decision_id = "SYNTHETIC_TEST_CLUSTER_DECISION"
    evidence_id = "SYNTHETIC_TEST_CLUSTER_EVIDENCE"
    approval_ref = {
        "object_type": "LifecycleOwnerDecisionRecord",
        "object_id": decision_id,
        "schema_version": "1.0.0",
        "sha256": "a" * 64,
    }
    owner_decision = {
        "decision_id": decision_id,
        "subject": "model_recipe.construction_mode",
        "status": "APPROVED_BY_USER",
        "selected_value": "OWNER_APPROVED_BUILDER_GENERATION",
        "project_id": project_id,
        "project_run_id": run_id,
        "target_id": target_id,
        "owner_identity": "SYNTHETIC_TEST_OWNER",
        "owner_authority": "PROJECT_OWNER",
        "requires_user_approval": False,
        "applicable_scope": target_id,
        "decision_sha256": "a" * 64,
        "approval_ref": approval_ref,
    }
    params = {
        "shape": "icosahedron",
        "composition": {"Pd": 13},
        "lattice_constant_angstrom": 3.0,
        "vacuum_padding_per_side_angstrom": 8.0,
        "number_of_shells": 2,
    }
    evidence = {
        "evidence_id": evidence_id,
        "source_type": "document",
        "source_uri": "synthetic://SYNTHETIC_TEST/cluster",
        "source_sha256": "b" * 64,
        "locator": {"kind": "fixture", "value": "SYNTHETIC_TEST_CLUSTER"},
    }
    recipe = {
        "model_type": "FINITE_CLUSTER",
        "project_id": project_id,
        "project_run_id": run_id,
        "target_id": target_id,
        "composition": {"Pd": 13},
        "decision_records": [owner_decision],
        "source_evidence_refs": [evidence],
    }
    sources = [
        {
            "parameter_path": name,
            "source_kind": "MANIFEST_EVIDENCE",
            "evidence_ids": [evidence_id],
            "value_sha256": canonical_sha256(value),
        }
        for name, value in params.items()
    ]
    return {
        **params,
        "project_id": project_id,
        "project_run_id": run_id,
        "target_id": target_id,
        "owner_construction_decision": owner_decision,
        "model_recipe": recipe,
        "model_recipe_sha256": canonical_sha256(recipe),
        "construction_parameters": params,
        "construction_parameters_sha256": canonical_sha256(params),
        "construction_parameter_sources": sources,
        "construction_parameter_sources_sha256": canonical_sha256(sources),
    }


def test_generated_finite_cluster_carries_unique_stable_atom_ids(tmp_path):
    output_path = tmp_path / "SYNTHETIC_TEST_CLUSTER.extxyz"
    result = build_finite_metal_cluster(_cluster_recipe(), output_path=output_path)

    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result.get("errors")
    atoms = ase_read(output_path, format="extxyz")
    atom_ids = [str(value) for value in atoms.arrays["atom_id"].tolist()]
    assert len(atom_ids) == len(atoms)
    assert len(set(atom_ids)) == len(atom_ids)
    assert atom_ids == [f"atom:{index + 1:06d}" for index in range(len(atoms))]
    assert len(atoms) == 13
