"""Synthetic-only tests for Manifest-driven structure inventory and user scope selection.

These fixtures validate data contracts and fail-closed boundaries. They are not
real CORR Project Run inputs and do not establish a real structure build.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline, _write_json
from pipeline_contracts.scientific_planning.structure_inventory import (
    build_structure_inventory,
    canonical_sha256,
    create_selection_record,
    render_structure_inventory_markdown,
    validate_selection_record,
    validate_structure_inventory,
    _formula_composition,
)

SYNTHETIC_TEST = "SYNTHETIC_TEST"
MANIFEST_SHA = "a" * 64
DOCX_SHA = "b" * 64
PROFILE_SHA = "c" * 64
PROJECT_ID = "synthetic-project"
RUN_ID = "synthetic-run-001"
BUILDER_ROUTES = {
    "finite metal cluster": {
        "status": "SUPPORTED",
        "provider": "SYNTHETIC_TEST",
        "entrypoint": "build_finite_metal_cluster",
    }
}


def _target(target_id: str, name: str, element: str, evidence_id: str) -> dict:
    return {
        "target_id": target_id,
        "name": name,
        "role": "isolated_fragment",
        "model_type": "FINITE_CLUSTER",
        "composition": {element: 13},
        "atom_count": 13,
        "parameters": {
            "shape": "icosahedron",
            "number_of_shells": 2,
            "lattice_constant_angstrom": 3.615,
            "vacuum_angstrom": 8.0,
        },
        "evidence_ids": [evidence_id],
    }


def _inputs(manifest: dict | None = None, profile: dict | None = None):
    manifest = manifest if manifest is not None else {
        "project": {"project_id": PROJECT_ID},
        "source_document": {"sha256": DOCX_SHA, "file_name": "SYNTHETIC_TEST.docx"},
        "evidence": [
            {"evidence_id": "ev-cu", "source": {"paragraph": 2}},
            {"evidence_id": "ev-sn", "source": {"paragraph": 3}},
        ],
        "systems": [
            _target("target-cu", "Cu isolated fragment", "Cu", "ev-cu"),
            _target("target-sn", "Sn isolated fragment", "Sn", "ev-sn"),
        ],
    }
    profile = profile if profile is not None else {"project_id": PROJECT_ID, "systems": {}}
    task1 = {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": PROJECT_ID, "project_run_id": RUN_ID},
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "frozen_docx_sha256": DOCX_SHA,
        },
        "evidence_refs": [
            {
                "evidence_id": "ev-cu", "source_type": "document",
                "source_sha256": DOCX_SHA,
                "locator": {"kind": "paragraph", "value": "paragraph=2"},
            },
            {
                "evidence_id": "ev-sn", "source_type": "document",
                "source_sha256": DOCX_SHA,
                "locator": {"kind": "paragraph", "value": "paragraph=3"},
            },
        ],
        "systems": [
            {"source_manifest_path": "systems[0]", "evidence_ids": ["ev-cu"]},
            {"source_manifest_path": "systems[1]", "evidence_ids": ["ev-sn"]},
        ],
        "model_requirements": [],
    }
    return manifest, profile, task1


def _inventory(manifest=None, profile=None, task1=None):
    if task1 is None:
        manifest, profile, task1 = _inputs(manifest, profile)
    return build_structure_inventory(
        manifest, profile, task1,
        project_id=PROJECT_ID, project_run_id=RUN_ID,
        manifest_sha256=MANIFEST_SHA, frozen_docx_sha256=DOCX_SHA,
        profile_sha256=PROFILE_SHA, builder_routes=BUILDER_ROUTES,
    )


def _cu13_candidate_set_for_target(target: dict) -> dict:
    """Build one deterministic synthetic Cu13 CandidateSet from target evidence."""
    from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
        DEFAULT_LIMITS, _build_candidate_record, _candidate_set_result,
    )

    composition = dict(target["composition"])
    assert composition == {"Cu": 13}
    formula_ref = copy.deepcopy(target["source_evidence_refs"][0])
    composition_record = {
        "status": "PARSED", "scope": "cluster", "raw_formula": "Cu13",
        "normalized_formula": "Cu13", "normalized_composition": composition,
        "total_atom_count": 13, "element": "Cu", "ordered_elements": ["Cu"],
        "is_alloy": False, "source_evidence_ref": formula_ref,
        "source_sha256": formula_ref["source_sha256"],
        "source_location": formula_ref["locator"],
        "parser": {
            "name": "pymatgen.core.Composition",
            "element_validator": "pymatgen.core.Element",
            "version": "SYNTHETIC_TEST", "strict": True,
        },
    }
    candidate = _build_candidate_record(
        constructor="ase.cluster.Icosahedron", ase_version="3.30.0",
        constructor_shape="icosahedron", parameters={"number_of_shells": 2},
        geometry_family="icosahedron", formula="Cu13", composition=composition,
        target_atom_count=13, actual_atom_count=13,
        source_sha256=formula_ref["source_sha256"], evidence_id=formula_ref["evidence_id"],
        count_probe={
            "lattice_constant_angstrom": 1.0,
            "meaning": "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
            "coordinates_exported": False,
            "lattice_reference_evidence_id": None,
            "lattice_reference_source_sha256": None,
        },
    )
    return _candidate_set_result(
        status="CANDIDATES_READY_SHAPE_UNRESOLVED",
        composition_record=composition_record, ase_version="3.30.0",
        shape=None, shape_evidence=None, limits=DEFAULT_LIMITS,
        candidates=[candidate], rejected=[], constructor_calls=1,
        truncated=False,
        unresolved=[{
            "field_path": "shape", "status": "MISSING",
            "reason": "SYNTHETIC_TEST: geometry shape remains unresolved",
            "evidence_ids": [], "required_to_proceed": True,
        }],
    )


def test_independent_system_targets_keep_distinct_identity_and_unary_compositions():
    inventory = _inventory()
    assert inventory["target_count"] == 2
    assert {tuple(sorted(item["composition"].items())) for item in inventory["targets"]} == {
        (("Cu", 13),), (("Sn", 13),),
    }
    assert all(item["status"] == "READY" for item in inventory["targets"])
    assert all(item["evidence_status"] == "VERIFIED" for item in inventory["targets"])
    assert len({item["target_id"] for item in inventory["targets"]}) == 2
    assert all(not item["conflicts"] for item in inventory["targets"])
    validate_structure_inventory(inventory)


def test_human_inventory_markdown_is_multiline_and_lists_every_target_and_blocker():
    inventory = _inventory()
    rendered = render_structure_inventory_markdown(inventory)
    assert "\\n" not in rendered
    rows = rendered.splitlines()
    assert len(rows) > inventory["target_count"] + 12
    for target in inventory["targets"]:
        assert target["target_id"] in rendered
        assert target["name"] in rendered
        assert target["status"] in rendered
    assert "Evidence IDs:" in rendered
    assert "EvidenceRef" in rendered
    assert "locator=" in rendered
    assert "Builder" in rendered
    assert "Missing:" in rendered
    assert "Blockers:" in rendered


def test_missing_or_wrong_docx_sha_marks_only_the_cited_target_not_verified():
    manifest, profile, task1 = _inputs()
    task1["evidence_refs"][0]["source_sha256"] = "d" * 64
    inventory = _inventory(manifest, profile, task1)
    by_name = {item["name"]: item for item in inventory["targets"]}
    assert by_name["Cu isolated fragment"]["status"] == "MISSING_SOURCE_EVIDENCE"
    assert by_name["Cu isolated fragment"]["evidence_status"] == "NOT_VERIFIED"
    assert by_name["Cu isolated fragment"]["source_evidence_refs"] == []
    assert by_name["Sn isolated fragment"]["status"] == "READY"
    assert by_name["Sn isolated fragment"]["evidence_status"] == "VERIFIED"


def test_task1_projection_evidence_refs_attach_to_exact_manifest_target_path():
    manifest, profile, task1 = _inputs()
    for target in manifest["systems"]:
        target.pop("evidence_ids", None)
    inventory = _inventory(manifest, profile, task1)
    by_name = {item["name"]: item for item in inventory["targets"]}
    cu = by_name["Cu isolated fragment"]
    sn = by_name["Sn isolated fragment"]
    assert cu["source_evidence_ids"] == ["ev-cu"]
    assert sn["source_evidence_ids"] == ["ev-sn"]
    assert cu["source_evidence_refs"][0]["locator"]["value"] == "paragraph=2"
    assert sn["source_evidence_refs"][0]["locator"]["value"] == "paragraph=3"
    assert all(item["evidence_status"] == "VERIFIED" for item in inventory["targets"])


def test_repeated_same_name_nested_clusters_remain_distinct_without_explicit_ids():
    manifest = {
        "project": {"project_id": PROJECT_ID},
        "source_document": {"sha256": DOCX_SHA},
        "evidence": [],
        "systems": [
            {
                "name": "Cu system",
                "clusters": [{"name": "cluster", "formula": "Cu13", "atom_count": 13}],
            },
            {
                "name": "Sn system",
                "clusters": [{"name": "cluster", "formula": "Sn13", "atom_count": 13}],
            },
        ],
    }
    profile = {"project_id": PROJECT_ID, "systems": {}}
    _, _, task1 = _inputs(manifest, profile)
    task1["evidence_refs"] = []
    inventory = _inventory(manifest, profile, task1)
    clusters = [x for x in inventory["targets"] if x["role"] == "isolated_fragment"]
    assert len(clusters) == 2
    assert {tuple(sorted(x["composition"].items())) for x in clusters} == {
        (("Cu", 13),), (("Sn", 13),),
    }
    assert len({x["target_id"] for x in clusters}) == 2


def test_corr_support_formula_with_charge_parses_exact_element_counts():
    assert _formula_composition("[CuSn(C7H5O5)2(C7H4O5)2(H2O)]^0") == {
        "C": 28, "Cu": 1, "H": 20, "O": 21, "Sn": 1,
    }
    assert _formula_composition("[Cu2(C7H5O5)4]^0") == {
        "C": 28, "Cu": 2, "H": 20, "O": 20,
    }
    assert sum(_formula_composition("Cu15C28H20O20").values()) == 83


def test_complete_catalyst_cluster_and_support_are_distinct_roles():
    manifest = {
        "project": {"project_id": PROJECT_ID},
        "source_document": {"sha256": DOCX_SHA},
        "evidence": [],
        "systems": [],
    }
    profile = {
        "project_id": PROJECT_ID,
        "systems": {
            "Cu-20": {
                "complete_formula": "Cu15C28H20O20",
                "complete_atom_count": 83,
                "cluster": {
                    "formula": "Cu13", "atom_count": 13,
                    "multiplicities": [2, 4, 6],
                },
                "support_motif": "[Cu2(C7H5O5)4]^0",
                "support_atom_count": 70,
                "support_multiplicities": [1, 3],
            },
        },
    }
    _, _, task1 = _inputs(manifest, profile)
    task1["evidence_refs"] = []
    inventory = _inventory(manifest, profile, task1)
    by_role = {item["role"]: item for item in inventory["targets"]}
    assert set(by_role) == {
        "complete_supported_model", "isolated_fragment", "support_fragment",
    }
    assert by_role["complete_supported_model"]["composition"] == {
        "C": 28, "Cu": 15, "H": 20, "O": 20,
    }
    assert by_role["complete_supported_model"]["atom_count"] == 83
    assert by_role["isolated_fragment"]["composition"] == {"Cu": 13}
    assert by_role["isolated_fragment"]["spin_candidates"] == [2, 4, 6]
    # The complete supported model has no explicit spin declaration in this
    # fixture; never infer it from either the isolated cluster or support fragment.
    assert by_role["complete_supported_model"]["spin_candidates"] is None
    assert by_role["support_fragment"]["composition"] == {
        "C": 28, "Cu": 2, "H": 20, "O": 20,
    }
    assert by_role["support_fragment"]["spin_candidates"] == [1, 3]
    # Profile facts without a DOCX-backed EvidenceRef must never become READY.
    assert all(item["evidence_status"] == "NOT_VERIFIED" for item in inventory["targets"])
    assert all(item["status"] != "READY" for item in inventory["targets"])


def test_conflicting_same_target_is_isolated_from_an_independent_ready_target():
    manifest, profile, task1 = _inputs()
    profile["systems"] = [{
        "target_id": "target-cu",
        "name": "Cu isolated fragment",
        "role": "isolated_fragment",
        "model_type": "FINITE_CLUSTER",
        "composition": {"Cu": 14},
        "atom_count": 14,
    }]
    inventory = _inventory(manifest, profile, task1)
    by_name = {item["name"]: item for item in inventory["targets"]}
    assert by_name["Cu isolated fragment"]["status"] == "NEEDS_SCIENTIFIC_DECISION"
    assert "COMPOSITION_CONFLICT" in by_name["Cu isolated fragment"]["blocking_reasons"]
    assert by_name["Sn isolated fragment"]["status"] == "READY"


def test_profile_only_targets_are_visible_but_not_misrepresented_as_verified():
    manifest = {
        "project": {"project_id": PROJECT_ID},
        "source_document": {"sha256": DOCX_SHA},
        "evidence": [],
        "systems": [],
    }
    profile = {
        "project_id": PROJECT_ID,
        "systems": [{
            "target_id": "profile-target", "name": "Profile-only Cu13",
            "role": "isolated_fragment", "model_type": "FINITE_CLUSTER",
            "composition": {"Cu": 13}, "atom_count": 13,
            "parameters": {
                "shape": "icosahedron", "number_of_shells": 2,
                "lattice_constant_angstrom": 3.615, "vacuum_angstrom": 8.0,
            },
        }],
    }
    task1 = {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": PROJECT_ID, "project_run_id": RUN_ID},
        "provenance": {"manifest_sha256": MANIFEST_SHA, "frozen_docx_sha256": DOCX_SHA},
        "evidence_refs": [], "systems": [], "model_requirements": [],
    }
    inventory = _inventory(manifest, profile, task1)
    target = inventory["targets"][0]
    assert target["status"] == "MISSING_SOURCE_EVIDENCE"
    assert target["evidence_status"] == "NOT_VERIFIED"
    assert "SOURCE_EVIDENCE_NOT_VERIFIABLE" in target["blocking_reasons"]


def test_legacy_target_only_selection_remains_readable_without_fabricated_candidate_identity():
    inventory = _inventory()
    selection = create_selection_record(
        inventory, mode="ALL", selected_by="SYNTHETIC_TEST user",
        rationale="SYNTHETIC_TEST legacy compatibility fixture",
        selection_revision=1,
    )
    # Simulate an immutable historical record created before official object IDs
    # and candidate-bound Selection fields existed.
    for key in (
        "selection_id", "manifest_id", "inventory_id", "selected_target_id",
        "candidate_selection_status",
    ):
        selection.pop(key, None)
    selection["selection_sha256"] = canonical_sha256({
        key: value for key, value in selection.items() if key != "selection_sha256"
    })
    validate_selection_record(
        selection, inventory, current_manifest_sha256=MANIFEST_SHA,
    )
    assert "selected_candidate_id" not in selection
    assert "candidate_set_id" not in selection


def test_selection_supports_all_or_explicit_subset_and_never_scientifically_approves():
    inventory = _inventory()
    target_ids = [item["target_id"] for item in inventory["targets"]]
    selected = create_selection_record(
        inventory, mode="SPECIFIED", target_ids=[target_ids[0]],
        selected_by="SYNTHETIC_TEST user",
        rationale="SYNTHETIC_TEST chooses one target for a future run",
        selection_revision=1,
    )
    validate_selection_record(selected, inventory, current_manifest_sha256=MANIFEST_SHA)
    assert selected["selected_target_ids"] == [target_ids[0]]
    assert selected["excluded_target_ids"] == [target_ids[1]]
    assert selected["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"

    all_selection = create_selection_record(
        inventory, mode="ALL", selected_by="SYNTHETIC_TEST user",
        rationale="SYNTHETIC_TEST requests all listed targets",
        selection_revision=2,
    )
    assert set(all_selection["selected_target_ids"]) == set(target_ids)
    assert all_selection["excluded_target_ids"] == []


@pytest.mark.parametrize("kwargs", [
    {"mode": "SPECIFIED", "target_ids": []},
    {"mode": "SPECIFIED", "target_ids": ["unknown-target"]},
    {"mode": "SPECIFIED", "target_ids": ["target-cu", "target-cu"]},
    {"mode": "ALL", "target_ids": ["target-cu"]},
    {"mode": "UNSAFE", "target_ids": []},
])
def test_invalid_selection_shapes_are_rejected(kwargs):
    inventory = _inventory()
    with pytest.raises(ValueError):
        create_selection_record(
            inventory, **kwargs, selected_by="SYNTHETIC_TEST",
            rationale="SYNTHETIC_TEST rejection case", selection_revision=1,
        )


def test_selection_rejects_stale_manifest_and_tampered_inventory_or_selection():
    inventory = _inventory()
    selection = create_selection_record(
        inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
        rationale="SYNTHETIC_TEST", selection_revision=1,
    )
    with pytest.raises(ValueError, match="Manifest SHA"):
        validate_selection_record(selection, inventory, current_manifest_sha256="d" * 64)

    changed_inventory = copy.deepcopy(inventory)
    changed_inventory["targets"][0]["name"] += " TAMPERED"
    with pytest.raises(ValueError, match="Inventory SHA"):
        validate_structure_inventory(changed_inventory)

    changed_selection = copy.deepcopy(selection)
    changed_selection["selected_target_ids"] = changed_selection["selected_target_ids"][:-1]
    with pytest.raises(ValueError, match="Selection Record SHA"):
        validate_selection_record(changed_selection, inventory, current_manifest_sha256=MANIFEST_SHA)


def test_project_run_inventory_and_user_selection_are_persisted_without_builder_side_effects(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        input_root = tmp_path / "inputs"
        input_root.mkdir()
        source_docx = input_root / "SYNTHETIC_TEST.docx"
        docx_bytes = b"SYNTHETIC_TEST frozen document bytes"
        source_docx.write_bytes(docx_bytes)
        docx_sha = hashlib.sha256(docx_bytes).hexdigest()

        profile = {
            "project_id": PROJECT_ID,
            "systems": {},
        }
        source_profile = input_root / "project_profile.json"
        source_profile.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
        profile_sha = hashlib.sha256(source_profile.read_bytes()).hexdigest()

        manifest = {
            "project": {"project_id": PROJECT_ID},
            "source_document": {
                "file_name": source_docx.name, "sha256": docx_sha,
                "size_bytes": len(docx_bytes),
            },
            "evidence": [
                {"evidence_id": "ev-cu", "source": {"paragraph": 2}},
                {"evidence_id": "ev-sn", "source": {"paragraph": 3}},
            ],
            "systems": [
                _target("target-cu", "Cu isolated fragment", "Cu", "ev-cu"),
                _target("target-sn", "Sn isolated fragment", "Sn", "ev-sn"),
            ],
        }
        run_id = "project-1111111111111111"
        manifest_id = "MAN-1111111111111111"
        manifest["manifest_id"] = manifest_id
        manifest["project_run_id"] = run_id
        run_id = pipeline.lifecycle.create(PROJECT_ID, manifest, project_run_id=run_id)
        run_root = pipeline.output_root / run_id
        source_root = run_root / "source"
        source_root.mkdir(parents=True)
        docx_path = source_root / source_docx.name
        profile_path = source_root / "project_profile.json"
        docx_path.write_bytes(source_docx.read_bytes())
        profile_path.write_bytes(source_profile.read_bytes())
        manifest_path = _write_json(run_root / "manifest.json", manifest)
        pipeline.lifecycle.transition(
            run_id, "DOCX_INGEST", "COMPLETED",
            outputs={
                "source_docx": str(docx_path), "source_sha256": docx_sha,
                "project_profile_path": str(profile_path),
                "project_profile_sha256": profile_sha,
            },
        )
        pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED",
                                      outputs={"manifest_path": str(manifest_path)})
        pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING",
                                      outputs={"review_required": True})

        generated = pipeline.build_structure_inventory(run_id)
        inventory = generated["inventory"]
        assert generated["manifest_id"] == manifest_id
        assert isinstance(generated["inventory_id"], str) and generated["inventory_id"].startswith("INV-")
        assert inventory["target_count"] == 2
        assert generated["inventory_path"] == str(run_root / "structure_inventory.json")
        assert generated["human_summary_path"] == str(run_root / "structure_inventory.md")
        assert generated["human_summary_revision_path"].endswith("inventory_revision_0001.md")
        assert Path(generated["human_summary_path"]).is_file()
        assert len(Path(generated["human_summary_path"]).read_text(encoding="utf-8").splitlines()) > 12
        assert Path(generated["task1_planning_input_path"]).is_file()
        assert not (run_root / "structures").exists()
        assert pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"] == "PENDING"
        assert pipeline._single_target_structure_selection_gate(run_id)["diagnostics"][0]["code"] == "STRUCTURE_SELECTION_REQUIRED_OR_STALE"

        by_element = {next(iter(item["composition"])): item for item in inventory["targets"]}
        cu_target, sn_target = by_element["Cu"], by_element["Sn"]
        candidate_set = _cu13_candidate_set_for_target(cu_target)
        candidate = candidate_set["geometry_candidates"][0]
        candidate_path = run_root / "structure_candidate_sets" / f'{candidate_set["candidate_set_id"]}.json'

        with self.assertRaisesRegex(ValueError, "CandidateSet composition"):
            pipeline.select_structure_targets(
                run_id, mode="SPECIFIED", target_ids=[sn_target["target_id"]],
                selected_target_id=sn_target["target_id"], candidate_set=candidate_set,
                selected_candidate_id=candidate["candidate_id"],
                expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
                selected_by="SYNTHETIC_TEST owner", rationale="Reject a candidate assigned to another target",
                expected_inventory_sha256=generated["inventory_sha256"],
            )
        with self.assertRaisesRegex(ValueError, "exactly one candidate"):
            pipeline.select_structure_targets(
                run_id, mode="SPECIFIED", target_ids=[cu_target["target_id"]],
                selected_target_id=cu_target["target_id"], candidate_set=candidate_set,
                selected_candidate_id="finite-cluster-" + "f" * 20,
                expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
                selected_by="SYNTHETIC_TEST owner", rationale="Reject an unknown candidate",
                expected_inventory_sha256=generated["inventory_sha256"],
            )
        duplicate_set = copy.deepcopy(candidate_set)
        duplicate_set["geometry_candidates"].append(copy.deepcopy(candidate))
        duplicate_set["generation"]["candidate_count"] = 2
        duplicate_body = {key: value for key, value in duplicate_set.items()
                          if key not in {"candidate_set_id", "candidate_set_sha256"}}
        duplicate_set["candidate_set_sha256"] = canonical_sha256(duplicate_body)
        duplicate_set["candidate_set_id"] = "finite-cluster-set-" + duplicate_set["candidate_set_sha256"][:20]
        with self.assertRaisesRegex(ValueError, "duplicate candidate IDs"):
            pipeline.select_structure_targets(
                run_id, mode="SPECIFIED", target_ids=[cu_target["target_id"]],
                selected_target_id=cu_target["target_id"], candidate_set=duplicate_set,
                selected_candidate_id=candidate["candidate_id"],
                expected_candidate_set_sha256=duplicate_set["candidate_set_sha256"],
                selected_by="SYNTHETIC_TEST owner", rationale="Reject duplicate candidate IDs",
                expected_inventory_sha256=generated["inventory_sha256"],
            )
        with self.assertRaisesRegex(ValueError, "CandidateSet SHA"):
            pipeline.select_structure_targets(
                run_id, mode="SPECIFIED", target_ids=[cu_target["target_id"]],
                selected_target_id=cu_target["target_id"], candidate_set=candidate_set,
                selected_candidate_id=candidate["candidate_id"],
                expected_candidate_set_sha256="0" * 64,
                selected_by="SYNTHETIC_TEST owner", rationale="Reject a wrong CandidateSet digest",
                expected_inventory_sha256=generated["inventory_sha256"],
            )
        assert not candidate_path.exists(), "Rejected selections must not persist orphan CandidateSets"

        selected = pipeline.select_structure_targets(
            run_id, mode="SPECIFIED", target_ids=[cu_target["target_id"]],
            selected_target_id=cu_target["target_id"], candidate_set=candidate_set,
            selected_candidate_id=candidate["candidate_id"],
            expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
            selected_by="SYNTHETIC_TEST owner",
            rationale="SYNTHETIC_TEST binds one exact Cu13 candidate for future preparation",
            expected_inventory_sha256=generated["inventory_sha256"],
        )
        validated = pipeline.validate_structure_selection(run_id)
        assert candidate_path.is_file()
        assert validated["candidate_set"] == candidate_set
        assert validated["selection"]["candidate_selection_status"] == "SELECTED"
        assert validated["selection"]["selected_target_id"] == cu_target["target_id"]
        assert validated["selection"]["candidate_set_id"] == candidate_set["candidate_set_id"]
        assert validated["selection"]["candidate_set_sha256"] == candidate_set["candidate_set_sha256"]
        assert validated["selection"]["selected_candidate_id"] == candidate["candidate_id"]
        assert validated["selection"]["selected_candidate_sha256"] == candidate["candidate_sha256"]
        assert selected["selection_id"] == validated["selection"]["selection_id"]
        binding = selected["project_run_binding"]
        assert binding["project_run_id"] == run_id
        assert binding["manifest"] == {
            "manifest_id": manifest_id,
            "sha256": inventory["provenance"]["manifest_sha256"],
            "project_run_id": run_id,
        }
        assert binding["inventory"]["inventory_id"] == generated["inventory_id"]
        assert binding["inventory"]["sha256"] == generated["inventory_sha256"]
        assert binding["selection"]["selection_id"] == selected["selection_id"]
        assert binding["selection"]["selected_candidate_id"] == candidate["candidate_id"]
        assert selected["selection"]["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"
        assert validated["selection"]["selection_sha256"] == selected["selection"]["selection_sha256"]
        assert selected["builder_invoked"] is False
        assert selected["artifact_registered"] is False
        assert validated["selection"]["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"
        assert len(list((run_root / "structure_selections").glob("selection_revision_*.json"))) == 1
        assert pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"] == "PENDING"
        assert pipeline.store._db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0
        assert pipeline._single_target_structure_selection_gate(run_id)["diagnostics"][0]["code"] == "TARGET_SCOPED_EXECUTOR_NOT_IMPLEMENTED"

        original_selection = copy.deepcopy(validated["selection"])
        selection_revision_path = Path(selected["revision_path"])
        selection_latest_path = Path(selected["selection_path"])
        def persist_selection(record):
            _write_json(selection_revision_path, record)
            _write_json(selection_latest_path, record)

        tampered = copy.deepcopy(original_selection)
        tampered["selected_candidate_sha256"] = "0" * 64
        tampered["selection_sha256"] = canonical_sha256({
            key: value for key, value in tampered.items() if key != "selection_sha256"
        })
        persist_selection(tampered)
        with self.assertRaisesRegex(ValueError, "selected candidate ID/SHA"):
            pipeline.validate_structure_selection(run_id)
        persist_selection(original_selection)

        tampered = copy.deepcopy(original_selection)
        tampered["selected_target_id"] = sn_target["target_id"]
        tampered["selected_target_ids"] = [sn_target["target_id"]]
        tampered["excluded_target_ids"] = [cu_target["target_id"]]
        tampered["selection_sha256"] = canonical_sha256({
            key: value for key, value in tampered.items() if key != "selection_sha256"
        })
        persist_selection(tampered)
        with self.assertRaisesRegex(ValueError, "CandidateSet composition"):
            pipeline.validate_structure_selection(run_id)
        persist_selection(original_selection)

        tampered = copy.deepcopy(original_selection)
        tampered["project_run_id"] = "project-0000000000000000"
        tampered["selection_sha256"] = canonical_sha256({
            key: value for key, value in tampered.items() if key != "selection_sha256"
        })
        persist_selection(tampered)
        with self.assertRaisesRegex(ValueError, "Project/Run identity"):
            pipeline.validate_structure_selection(run_id)
        persist_selection(original_selection)

        original_candidate_bytes = candidate_path.read_bytes()
        tampered_set = copy.deepcopy(candidate_set)
        tampered_set["generation"]["generator_version"] = "SYNTHETIC_TEST_TAMPERED"
        set_body = {key: value for key, value in tampered_set.items()
                    if key not in {"candidate_set_id", "candidate_set_sha256"}}
        tampered_set["candidate_set_sha256"] = canonical_sha256(set_body)
        tampered_set["candidate_set_id"] = "finite-cluster-set-" + tampered_set["candidate_set_sha256"][:20]
        _write_json(candidate_path, tampered_set)
        with self.assertRaisesRegex(ValueError, "CandidateSet ID/SHA"):
            pipeline.validate_structure_selection(run_id)
        candidate_path.write_bytes(original_candidate_bytes)
        pipeline.validate_structure_selection(run_id)

        # A changed retained Profile invalidates the Selection until the exact source is restored.
        retained_profile_bytes = profile_path.read_bytes()
        profile_path.write_text(json.dumps({**profile, "description": "SYNTHETIC_TEST changed"}),
                                encoding="utf-8")
        with pytest.raises(ValueError, match="Project Profile SHA changed"):
            pipeline.validate_structure_selection(run_id)
        profile_path.write_bytes(retained_profile_bytes)
        pipeline.validate_structure_selection(run_id)

        # A later legitimate Manifest revision invalidates the old scope choice.
        revised = copy.deepcopy(manifest)
        revised["claims"] = [{"claim_id": "new-source-claim", "status": "mention_only"}]
        pipeline.lifecycle.update_manifest(run_id, revised)
        _write_json(manifest_path, revised)
        with pytest.raises(ValueError, match="stale|does not match"):
            pipeline.validate_structure_selection(run_id)
    finally:
        pipeline.close()
