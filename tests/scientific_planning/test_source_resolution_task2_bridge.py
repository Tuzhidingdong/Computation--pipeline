from __future__ import annotations

import pytest

from pipeline_contracts.scientific_planning.planning_orchestrator import (
    _merge_source_resolutions_into_planning_input,
)


def _evidence_ref(evidence_id: str, *, digest: str = "a" * 64) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "literature",
        "source_uri": f"https://sources.example/{evidence_id}",
        "source_sha256": digest,
        "locator": {"kind": "page", "value": "1"},
        "scope": "synthetic coordination model input",
    }


def _planning_input() -> dict:
    return {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": "synthetic-project", "project_run_id": "run-001"},
        "evidence_refs": [],
        "model_requirements": [],
        "task_intents": [],
        "method_requirements": [],
        "scientific_constraints": [],
        "input_artifact_refs": [],
        "source_artifact_refs": [],
        "target_scope": {
            "target_id": "target-001",
            "source_evidence_ids": [
                "evidence-composition",
                "evidence-topology",
                "evidence-task-family",
                "evidence-engine",
                "evidence-task-type",
                "evidence-fragment",
                "evidence-other-target",
            ],
            "evidence_owners": {},
        },
    }


def _resolution(field_path: str, value, ref: dict, *, target_id: str | None = None) -> dict:
    result = {
        "issue_id": "issue-synthetic",
        "field_path": field_path,
        "value": value,
        "source_evidence_refs": [ref],
    }
    if target_id is not None:
        result["target_id"] = target_id
    return result


def test_source_resolutions_are_projected_into_task2_groups_with_exact_refs():
    composition_ref = _evidence_ref("evidence-composition")
    topology_ref = _evidence_ref("evidence-topology")
    task_ref = _evidence_ref("evidence-task-family")
    engine_ref = _evidence_ref("evidence-engine")
    task_type_ref = _evidence_ref("evidence-task-type")
    resolutions = [
        _resolution(
            "model_recipe.composition",
            {"M": 1, "N": 2},
            composition_ref,
            target_id="target-001",
        ),
        _resolution(
            "model_recipe.topology",
            {
                "vertices": [{"id": "metal-1"}, {"id": "donor-1"}],
                "edges": [{"source": "metal-1", "target": "donor-1"}],
            },
            topology_ref,
            target_id="target-001",
        ),
        _resolution(
            "scientific_intent.requested_task_families",
            ["GEOMETRY_OPTIMIZATION"],
            task_ref,
        ),
        _resolution("method_plan.engine", "CP2K", engine_ref),
        _resolution("method_plan.task_type", "GEO_OPT", task_type_ref),
    ]

    merged, projection = _merge_source_resolutions_into_planning_input(
        _planning_input(), resolutions, selected_target_id="target-001",
    )

    assert [row["field_path"] for row in merged["model_requirements"]] == [
        "model_recipe.composition",
        "model_recipe.topology",
    ]
    assert merged["model_requirements"][0]["value"] == {"M": 1, "N": 2}
    assert merged["model_requirements"][1]["value"]["edges"]
    assert merged["task_intents"][0]["field_path"] == "scientific_intent.requested_task_families"
    assert merged["task_intents"][0]["value"] == ["GEOMETRY_OPTIMIZATION"]
    assert {row["field_path"]: row["value"] for row in merged["method_requirements"]} == {
        "method_plan.engine": "CP2K",
        "method_plan.task_type": "GEO_OPT",
    }
    assert len(merged["evidence_refs"]) == 5
    # The frozen target Inventory scope is preserved unchanged: source
    # resolutions may never widen or silently narrow the target EvidenceRef set.
    assert set(merged["target_scope"]["source_evidence_ids"]) == {
        "evidence-composition",
        "evidence-topology",
        "evidence-task-family",
        "evidence-engine",
        "evidence-task-type",
        "evidence-fragment",
        "evidence-other-target",
    }
    assert projection == {}


def test_missing_source_evidence_is_fail_closed():
    resolution = {
        "issue_id": "issue-synthetic",
        "field_path": "model_recipe.composition",
        "value": {"M": 1},
        "source_evidence_refs": [],
        "target_id": "target-001",
    }
    with pytest.raises(ValueError, match="at least one source_evidence_ref"):
        _merge_source_resolutions_into_planning_input(
            _planning_input(), [resolution], selected_target_id="target-001",
        )


def test_malformed_source_evidence_is_fail_closed():
    bad_ref = _evidence_ref("evidence-invalid", digest="not-a-sha")
    with pytest.raises(ValueError, match="SHA-256 or precise locator"):
        _merge_source_resolutions_into_planning_input(
            _planning_input(),
            [_resolution("model_recipe.composition", {"M": 1}, bad_ref, target_id="target-001")],
            selected_target_id="target-001",
        )


def test_target_specific_resolution_cannot_borrow_another_targets_evidence():
    source_ref = _evidence_ref("evidence-other-target")
    planning_input = _planning_input()
    planning_input["target_scope"]["evidence_owners"] = {
        "evidence-other-target": ["target-002"],
    }
    with pytest.raises(ValueError, match="belongs to another target"):
        _merge_source_resolutions_into_planning_input(
            planning_input,
            [_resolution("model_recipe.composition", {"M": 1}, source_ref, target_id="target-001")],
            selected_target_id="target-001",
        )


def test_fragment_records_are_pinned_to_same_run_evidence_and_artifacts():
    fragment_ref = _evidence_ref("evidence-fragment")
    fragment = {
        "schema_version": "fragment_record/1.0.0",
        "fragment_id": "metal-fragment",
        "source": {
            "artifact_id": "artifact-fragment-001",
            "sha256": "b" * 64,
        },
        "evidence_ref": fragment_ref,
        "atom_ids": ["source-metal-atom-1"],
        "atoms": [{
            "source_atom_id": "source-metal-atom-1",
            "element": "M",
        }],
    }
    merged, projection = _merge_source_resolutions_into_planning_input(
        _planning_input(),
        [_resolution(
            "model_recipe.fragment_records",
            [fragment],
            fragment_ref,
            target_id="target-001",
        )],
        selected_target_id="target-001",
    )

    assert projection["fragment_records"] == [fragment]
    assert merged["source_artifact_refs"] == [{
        "object_type": "DataAnalysisArtifact",
        "object_id": "artifact-fragment-001",
        "schema_version": "1.0.0",
        "sha256": "b" * 64,
    }]


def test_fragment_record_rejects_unbound_evidence_or_reordered_atom_ids():
    fragment_ref = _evidence_ref("evidence-fragment")
    other_ref = _evidence_ref("evidence-not-in-input")
    fragment = {
        "schema_version": "fragment_record/1.0.0",
        "fragment_id": "ligand-fragment",
        "source": {
            "artifact_id": "artifact-fragment-002",
            "sha256": "c" * 64,
        },
        "evidence_ref": other_ref,
        "atom_ids": ["atom-a", "atom-b"],
        "atoms": [
            {"source_atom_id": "atom-b", "element": "N"},
            {"source_atom_id": "atom-a", "element": "O"},
        ],
    }
    with pytest.raises(ValueError, match="EvidenceRef is not bound unchanged"):
        _merge_source_resolutions_into_planning_input(
            _planning_input(),
            [_resolution(
                "model_recipe.fragment_records",
                [fragment],
                fragment_ref,
                target_id="target-001",
            )],
            selected_target_id="target-001",
        )

    fragment["evidence_ref"] = fragment_ref
    with pytest.raises(ValueError, match="atom_ids must exactly preserve"):
        _merge_source_resolutions_into_planning_input(
            _planning_input(),
            [_resolution(
                "model_recipe.fragment_records",
                [fragment],
                fragment_ref,
                target_id="target-001",
            )],
            selected_target_id="target-001",
        )
