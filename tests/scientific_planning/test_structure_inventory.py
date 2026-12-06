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
            "composition": {element: 13},
            "number_of_shells": 2,
            "lattice_constant_angstrom": 3.615,
            "vacuum_padding_per_side_angstrom": 8.0,
        },
        "evidence_ids": [evidence_id],
    }


def _candidate_set_for_inventory_target(
    target: dict, *, composition_ref: dict | None = None, shape_ref: dict | None = None,
    extra_source_refs: list[dict] | None = None,
) -> dict:
    """Build a valid synthetic CandidateSet from EvidenceRefs retained by one target."""
    from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
        DEFAULT_LIMITS, _build_candidate_record, _candidate_set_result,
    )
    refs = target.get("source_evidence_refs") or []
    assert refs, target
    source_ref = composition_ref or refs[0]
    shape_evidence = shape_ref or source_ref
    composition = dict(target["composition"])
    ordered = list(composition)
    formula = "".join(
        symbol + (str(composition[symbol]) if composition[symbol] != 1 else "")
        for symbol in ordered
    )
    composition_record = {
        "status": "PARSED", "scope": "cluster",
        "raw_formula": formula, "normalized_formula": formula,
        "normalized_composition": composition,
        "total_atom_count": target["atom_count"],
        "element": ordered[0] if len(ordered) == 1 else None,
        "ordered_elements": ordered, "is_alloy": len(ordered) > 1,
        "source_evidence_ref": source_ref,
        "source_sha256": source_ref["source_sha256"],
        "source_location": source_ref["locator"],
        "parser": {
            "name": "pymatgen.core.Composition",
            "element_validator": "pymatgen.core.Element",
            "version": "SYNTHETIC_TEST", "strict": True,
        },
    }
    candidate = _build_candidate_record(
        constructor="ase.cluster.Icosahedron", ase_version="3.30.0",
        constructor_shape="icosahedron", parameters={"number_of_shells": 2},
        geometry_family="icosahedron", formula=formula, composition=composition,
        target_atom_count=target["atom_count"], actual_atom_count=target["atom_count"],
        source_sha256=source_ref["source_sha256"], evidence_id=source_ref["evidence_id"],
        count_probe={
            "lattice_constant_angstrom": 1.0,
            "meaning": "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
            "coordinates_exported": False,
            "lattice_reference_evidence_id": None,
            "lattice_reference_source_sha256": None,
        },
    )
    return _candidate_set_result(
        status="CANDIDATES_READY_SHAPE_CONSTRAINED",
        composition_record=composition_record, ase_version="3.30.0",
        shape="icosahedron", shape_evidence=shape_evidence, limits=DEFAULT_LIMITS,
        candidates=[candidate], rejected=[], constructor_calls=1,
        truncated=False, unresolved=[], extra_source_refs=extra_source_refs,
    )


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




def _mixed_owner_intake_inputs():
    """Build a synthetic Owner Intake Run with two cited sources and one unrelated PDF."""
    manifest = {
        "project": {"project_id": PROJECT_ID},
        "intake_source": {
            "source_type": "owner_intake",
            "file_name": "SYNTHETIC_TEST.toml",
            "sha256": MANIFEST_SHA,
        },
        "source_document": {
            "file_name": "SYNTHETIC_TEST.toml",
            "sha256": MANIFEST_SHA,
        },
        "evidence": [
            {
                "evidence_id": "ev-owner-formula", "source_id": "manifest-primary",
                "source_type": "owner_intake", "source_sha256": MANIFEST_SHA,
                "source_uri": "SYNTHETIC_TEST.toml",
                "field_path": "systems.Cu-20.cluster.formula",
                "source": {"line": 5},
            },
            {
                "evidence_id": "ev-docx-shape", "source_id": "secondary-plan-docx",
                "source_type": "document", "source_sha256": DOCX_SHA,
                "source_uri": "data-analysis://artifact/ART-0123456789ABCDEF",
                "source": {"part": "word/document.xml", "paragraph": 17},
            },
            {
                "evidence_id": "ev-unrelated-pdf", "source_id": "secondary-literature-pdf",
                "source_type": "document", "source_sha256": "d" * 64,
                "source_uri": "data-analysis://artifact/ART-FEDCBA9876543210",
                "source": {"page": 4},
            },
        ],
        "systems": [
            _target(
                "target-cu", "Cu isolated fragment", "Cu", "ev-owner-formula"
            ),
        ],
    }
    manifest["systems"][0]["evidence_ids"].append("ev-docx-shape")
    profile = {"project_id": PROJECT_ID, "systems": {}}
    docx_source = {
        "source_id": "secondary-plan-docx",
        "source_type": "document",
        "source_sha256": DOCX_SHA,
        "source_uri": "data-analysis://artifact/ART-0123456789ABCDEF",
        "artifact_id": "ART-0123456789ABCDEF",
        "file_name": "SYNTHETIC_TEST_plan.docx",
        "size_bytes": 1234,
        "custody_class": "original_as_received",
        "source_class": "literature_document",
        "schema_version": "1.0.0",
        "relative_path": "data/original_received/SYNTHETIC_BATCH/SYNTHETIC_TEST_plan.docx",
        "parse_status": "parsed",
        "quality_status": "not_assessed",
        "analysis_eligibility": "not_assessed",
        "use_status": "undecided",
        "custody": "data_analysis_artifact_registry_record",
    }
    pdf_source = {
        "source_id": "secondary-literature-pdf",
        "source_type": "document",
        "source_sha256": "d" * 64,
        "source_uri": "data-analysis://artifact/ART-FEDCBA9876543210",
        "artifact_id": "ART-FEDCBA9876543210",
        "file_name": "SYNTHETIC_TEST_literature.pdf",
        "size_bytes": 2345,
        "custody_class": "original_as_received",
        "source_class": "literature_document",
        "schema_version": "1.0.0",
        "relative_path": "data/original_received/SYNTHETIC_BATCH/SYNTHETIC_TEST_literature.pdf",
        "parse_status": "parsed",
        "quality_status": "not_assessed",
        "analysis_eligibility": "not_assessed",
        "use_status": "undecided",
        "custody": "data_analysis_artifact_registry_record",
    }
    task1 = {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": PROJECT_ID, "project_run_id": RUN_ID},
        "provenance": {
            "manifest_sha256": MANIFEST_SHA,
            "source_document_sha256": MANIFEST_SHA,
            "source_type": "owner_intake",
            "frozen_docx_sha256": None,
            "evidence_sources": [
                {
                    "source_id": "manifest-primary",
                    "source_type": "owner_intake",
                    "source_sha256": MANIFEST_SHA,
                    "source_uri": "SYNTHETIC_TEST.toml",
                    "file_name": "SYNTHETIC_TEST.toml",
                    "custody": "project_run_primary_source",
                },
                docx_source,
                pdf_source,
            ],
        },
        "evidence_refs": [
            {
                "evidence_id": "ev-owner-formula", "source_id": "manifest-primary",
                "source_type": "owner_intake", "source_sha256": MANIFEST_SHA,
                "source_uri": "SYNTHETIC_TEST.toml",
                "locator": {"kind": "field", "value": "systems.Cu-20.cluster.formula@line=5"},
            },
            {
                "evidence_id": "ev-docx-shape", "source_id": "secondary-plan-docx",
                "source_type": "document", "source_sha256": DOCX_SHA,
                "source_uri": "data-analysis://artifact/ART-0123456789ABCDEF",
                "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=17"},
            },
            {
                "evidence_id": "ev-unrelated-pdf", "source_id": "secondary-literature-pdf",
                "source_type": "document", "source_sha256": "d" * 64,
                "source_uri": "data-analysis://artifact/ART-FEDCBA9876543210",
                "locator": {"kind": "page", "value": "4"},
            },
        ],
        "systems": [
            {
                "source_manifest_path": "systems[0]",
                "evidence_ids": ["ev-owner-formula", "ev-docx-shape"],
            },
        ],
        "model_requirements": [],
    }
    return manifest, profile, task1


def _mixed_owner_intake_inventory(manifest, profile, task1):
    return build_structure_inventory(
        manifest, profile, task1,
        project_id=PROJECT_ID, project_run_id=RUN_ID,
        manifest_sha256=MANIFEST_SHA,
        source_document_sha256=MANIFEST_SHA,
        source_type="owner_intake",
        secondary_evidence_binding_sha256="e" * 64,
        profile_sha256=PROFILE_SHA,
        builder_routes=BUILDER_ROUTES,
    )


def test_owner_intake_inventory_retains_secondary_docx_ref_without_global_pdf_attachment():
    manifest, profile, task1 = _mixed_owner_intake_inputs()
    inventory = _mixed_owner_intake_inventory(manifest, profile, task1)
    target = inventory["targets"][0]
    refs = {item["evidence_id"]: item for item in target["source_evidence_refs"]}

    assert set(target["source_evidence_ids"]) == {"ev-owner-formula", "ev-docx-shape"}
    assert set(refs) == {"ev-owner-formula", "ev-docx-shape"}
    assert refs["ev-owner-formula"]["locator"] == {
        "kind": "field", "value": "systems.Cu-20.cluster.formula@line=5",
    }
    assert refs["ev-docx-shape"]["locator"] == {
        "kind": "paragraph", "value": "word/document.xml#paragraph=17",
    }
    assert refs["ev-owner-formula"]["source_sha256"] == MANIFEST_SHA
    assert refs["ev-docx-shape"]["source_sha256"] == DOCX_SHA
    assert inventory["provenance"]["source_type"] == "owner_intake"
    assert inventory["provenance"]["frozen_docx_sha256"] is None
    assert inventory["provenance"]["secondary_evidence_binding_sha256"] == "e" * 64
    assert all(item["status"] == "READY" for item in inventory["targets"])


def test_mixed_source_candidate_bound_selection_requires_and_accepts_both_exact_refs():
    manifest, profile, task1 = _mixed_owner_intake_inputs()
    inventory = _mixed_owner_intake_inventory(manifest, profile, task1)
    target = inventory["targets"][0]
    refs = {item["evidence_id"]: item for item in target["source_evidence_refs"]}
    candidate_set = _candidate_set_for_inventory_target(
        target,
        composition_ref=refs["ev-owner-formula"],
        shape_ref=refs["ev-docx-shape"],
    )
    candidate_id = candidate_set["geometry_candidates"][0]["candidate_id"]
    selected = create_selection_record(
        inventory, mode="ALL", selected_by="SYNTHETIC_TEST",
        rationale="SYNTHETIC_TEST exact mixed-source EvidenceRefs are retained on the target",
        selection_revision=1, selected_target_id=target["target_id"],
        candidate_set=candidate_set, selected_candidate_id=candidate_id,
        expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
        candidate_set_path=f"structure_candidate_sets/{candidate_set['candidate_set_id']}.json",
    )
    assert selected["candidate_selection_status"] == "SELECTED"
    assert selected["selected_candidate_id"] == candidate_id
    assert {
        item["evidence_id"] for item in candidate_set["source_evidence_refs"]
    } == {"ev-owner-formula", "ev-docx-shape"}


@pytest.mark.parametrize("mutation", ["secondary_sha", "artifact_custody", "artifact_uri"])
def test_owner_intake_inventory_rejects_tampered_secondary_source_identity(mutation):
    manifest, profile, task1 = _mixed_owner_intake_inputs()
    if mutation == "secondary_sha":
        task1["evidence_refs"][1]["source_sha256"] = "f" * 64
    elif mutation == "artifact_custody":
        task1["provenance"]["evidence_sources"][1]["custody_class"] = "derived"
    else:
        task1["evidence_refs"][1]["source_uri"] = "data-analysis://artifact/ART-0000000000000000"
    inventory = _mixed_owner_intake_inventory(manifest, profile, task1)
    target = inventory["targets"][0]
    assert target["status"] == "MISSING_SOURCE_EVIDENCE"
    assert target["evidence_status"] == "NOT_VERIFIED"
    assert "ev-docx-shape" not in {
        item["evidence_id"] for item in target["source_evidence_refs"]
    }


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
                "shape": "icosahedron", "composition": {"Cu": 13},
                "number_of_shells": 2, "lattice_constant_angstrom": 3.615,
                "vacuum_padding_per_side_angstrom": 8.0,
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




def test_project_run_secondary_docx_pdf_binding_flows_to_inventory_and_candidate_selection(tmp_path):
    from pipeline_contracts.integrations.data_analysis import (
        DataAnalysisArtifactAPI, EXPECTED_DATA_ANALYSIS_COMMIT,
    )

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        source_root = tmp_path / "intake"
        source_root.mkdir()
        toml_path = source_root / "SYNTHETIC_TEST.toml"
        toml_bytes = b"[SYNTHETIC_TEST]\nformula = 'Cu13'\n"
        toml_path.write_bytes(toml_bytes)
        toml_sha = hashlib.sha256(toml_bytes).hexdigest()

        profile = {"project_id": PROJECT_ID, "systems": {}}
        profile_path_external = source_root / "project_profile.json"
        profile_path_external.write_text(json.dumps(profile), encoding="utf-8")
        profile_sha = hashlib.sha256(profile_path_external.read_bytes()).hexdigest()

        manifest = {
            "schema_version": "1.0.0",
            "project": {"project_id": PROJECT_ID, "source_format": "toml"},
            "models": [],
            "method": {},
            "tasks": [],
            "claims": [
                {
                    "claim_id": "SYNTHETIC_TEST-owner-formula",
                    "field": "systems.Cu-20.cluster.formula",
                    "value": "Cu13",
                    "status": "CONFIRMED",
                    "evidence_ids": ["ev-owner-formula"],
                    "source_text": "SYNTHETIC_TEST TOML formula",
                },
                {
                    "claim_id": "SYNTHETIC_TEST-docx-shape",
                    "field": "systems.Cu-20.cluster.shape",
                    "value": "icosahedron",
                    "status": "CONFIRMED",
                    "evidence_ids": ["ev-docx-shape"],
                    "source_text": "SYNTHETIC_TEST DOCX shape",
                },
            ],
            "diagnostics": [],
            "compilation_status": "NEEDS_REVIEW",
            "field_provenance": {},
            "profile_overlay": {
                "source_kind": "profile",
                "profile_source": "SYNTHETIC_TEST profile",
                "profile_version": "SYNTHETIC_TEST/1",
                "values": profile,
            },
            "profile_field_provenance": {},
            "profile_reconciliation": [],
            "unresolved_structured_fields": [],
            "unresolved_definitions": [],
            "intake_source": {
                "source_type": "owner_intake",
                "file_name": toml_path.name,
                "sha256": toml_sha,
            },
            "source_document": {
                "file_name": toml_path.name,
                "sha256": toml_sha,
                "size_bytes": len(toml_bytes),
            },
            "evidence": [
                {
                    "evidence_id": "ev-owner-formula",
                    "field_path": "systems.Cu-20.cluster.formula",
                    "source": {"line": 2},
                },
                {
                    "evidence_id": "ev-docx-shape",
                    "source": {"part": "word/document.xml", "paragraph": 17},
                },
                {
                    "evidence_id": "ev-pdf-page",
                    "source": {"page": 4},
                },
            ],
            "systems": [
                _target("target-cu", "Cu isolated fragment", "Cu", "ev-owner-formula"),
            ],
        }
        manifest["systems"][0]["evidence_ids"].append("ev-docx-shape")
        run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
        run_root = pipeline.output_root / run_id
        retained_source = run_root / "source"
        retained_source.mkdir(parents=True)
        retained_toml = retained_source / toml_path.name
        retained_profile = retained_source / "project_profile.json"
        retained_toml.write_bytes(toml_bytes)
        retained_profile.write_bytes(profile_path_external.read_bytes())
        manifest_path = _write_json(run_root / "manifest.json", manifest)
        pipeline.lifecycle.transition(
            run_id, "DOCX_INGEST", "COMPLETED",
            outputs={
                "source_intake": str(retained_toml),
                "source_sha256": toml_sha,
                "project_profile_path": str(retained_profile),
                "project_profile_sha256": profile_sha,
            },
        )
        pipeline.lifecycle.transition(
            run_id, "PLAN_COMPILE", "COMPLETED",
            outputs={"manifest_path": str(manifest_path)},
        )

        # Build a synthetic Data_analysis workspace using the same public Artifact
        # record shape and resolver contract as the pinned upstream integration.
        da_root = tmp_path / "data-analysis-project"
        artifacts_dir = da_root / "registry" / "artifacts"
        artifacts_dir.mkdir(parents=True)
        payloads = [
            (
                "ART-0123456789ABCDEF", "SYNTHETIC_TEST_plan.docx",
                b"SYNTHETIC_PRIVATE_DOCX_BYTES_FOR_FIXTURE",
                "ev-docx-shape",
            ),
            (
                "ART-FEDCBA9876543210", "SYNTHETIC_TEST_literature.pdf",
                b"SYNTHETIC_PRIVATE_PDF_BYTES_FOR_FIXTURE",
                "ev-pdf-page",
            ),
        ]
        for artifact_id, name, content, _ in payloads:
            stored_relative = f"data/original_received/SYNTHETIC_BATCH/{name}"
            stored_path = da_root / stored_relative
            stored_path.parent.mkdir(parents=True, exist_ok=True)
            stored_path.write_bytes(content)
            record = {
                "schema_version": "1.0.0",
                "artifact_id": artifact_id,
                "batch_id": "BATCH-SYNTHETIC",
                "custody_class": "original_as_received",
                "source_class": "literature_document",
                "original_name": name,
                "received_relative_path": name,
                "stored_relative_path": stored_relative,
                "size_bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
                "parse_status": "parsed",
                "quality_status": "not_assessed",
                "analysis_eligibility": "not_assessed",
                "use_status": "undecided",
            }
            (artifacts_dir / f"{artifact_id}.json").write_text(
                json.dumps(record, ensure_ascii=False), encoding="utf-8",
            )

        def _resolve_artifact(project_root, artifact_id):
            record_path = Path(project_root) / "registry" / "artifacts" / f"{artifact_id}.json"
            record = json.loads(record_path.read_text(encoding="utf-8"))
            return Path(project_root) / record["stored_relative_path"]

        api = DataAnalysisArtifactAPI(
            register_inputs_function=lambda *args, **kwargs: {},
            register_derived_artifact_function=lambda *args, **kwargs: {},
            resolve_artifact_path_function=_resolve_artifact,
            checkout_root=tmp_path,
            checkout_commit=EXPECTED_DATA_ANALYSIS_COMMIT,
            module_origins={},
        )
        bound = pipeline.bind_secondary_evidence_sources(
            run_id,
            [
                {
                    "source_id": "secondary-plan-docx",
                    "source_type": "document",
                    "artifact_id": "ART-0123456789ABCDEF",
                    "evidence_ids": ["ev-docx-shape"],
                },
                {
                    "source_id": "secondary-literature-pdf",
                    "source_type": "document",
                    "artifact_id": "ART-FEDCBA9876543210",
                    "evidence_ids": ["ev-pdf-page"],
                },
            ],
            expected_manifest_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            data_analysis_api=api,
            data_analysis_project_root=da_root,
        )
        assert bound["status"] == "SECONDARY_EVIDENCE_BOUND"
        assert bound["binding_revision"] == 1
        assert bound["evidence_ref_count"] == 2
        assert pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")["status"] == "BLOCKED"
        assert not (run_root / "structures").exists()

        binding_path = run_root / bound["binding_path"]
        binding_text = binding_path.read_text(encoding="utf-8")
        assert "SYNTHETIC_PRIVATE_DOCX_BYTES_FOR_FIXTURE" not in binding_text
        assert "SYNTHETIC_PRIVATE_PDF_BYTES_FOR_FIXTURE" not in binding_text
        assert str(da_root) not in binding_text
        assert "source_id" in binding_text and "artifact_id" in binding_text

        # Evidence Review and Inventory consume the same immutable binding.
        review = pipeline.build_manifest_evidence_review(run_id)
        assert review["package"] is not None
        assert review["secondary_evidence_binding_sha256"] == bound["binding_sha256"]
        review_sources = review["package"]["source_lineage"]["evidence_sources"]
        assert {item["source_id"] for item in review_sources} == {
            "manifest-primary", "secondary-plan-docx", "secondary-literature-pdf",
        }
        review_refs = {
            item["evidence_id"] for item in review["package"]["evidence_refs"]
        }
        assert review_refs == {"ev-owner-formula", "ev-docx-shape", "ev-pdf-page"}

        # The retained Manifest is unchanged: only the separate binding revision
        # knows how each external source is associated with this exact Project Run.
        retained_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert "evidence_sources" not in retained_manifest
        assert retained_manifest == manifest
        assert pipeline.lifecycle.run_info(run_id)["manifest"] == manifest

        inventory_result = pipeline.build_structure_inventory(run_id)
        inventory = inventory_result["inventory"]
        target = inventory["targets"][0]
        refs = {item["evidence_id"]: item for item in target["source_evidence_refs"]}
        assert set(refs) == {"ev-owner-formula", "ev-docx-shape"}
        assert "ev-pdf-page" not in refs
        assert refs["ev-owner-formula"]["locator"]["kind"] == "field"
        assert refs["ev-docx-shape"]["locator"] == {
            "kind": "paragraph", "value": "word/document.xml#paragraph=17",
        }
        assert inventory["provenance"]["secondary_evidence_binding_sha256"] == bound["binding_sha256"]
        assert inventory["provenance"]["frozen_docx_sha256"] is None

        candidate_set = _candidate_set_for_inventory_target(
            target,
            composition_ref=refs["ev-owner-formula"],
            shape_ref=refs["ev-docx-shape"],
        )
        candidate_id = candidate_set["geometry_candidates"][0]["candidate_id"]
        selection = pipeline.select_structure_targets(
            run_id, mode="ALL", selected_by="SYNTHETIC_TEST",
            rationale="SYNTHETIC_TEST exact Owner Intake and DOCX refs are present on the selected target",
            expected_inventory_sha256=inventory["inventory_sha256"],
            selected_target_id=target["target_id"],
            candidate_set=candidate_set,
            selected_candidate_id=candidate_id,
            expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
        )
        assert selection["selection"]["candidate_selection_status"] == "SELECTED"
        assert selection["builder_invoked"] is False
        assert selection["artifact_registered"] is False
        validated = pipeline.validate_structure_selection(run_id)
        assert validated["selection"]["selected_candidate_id"] == candidate_id
        assert {
            ref["evidence_id"] for ref in validated["candidate_set"]["source_evidence_refs"]
        } == {"ev-owner-formula", "ev-docx-shape"}

        # The append-only binding SHA is anchored by ProjectLifecycle; rewriting
        # the revision invalidates subsequent Inventory/Selection reads.
        tampered = json.loads(binding_path.read_text(encoding="utf-8"))
        tampered["sources"][0]["sha256"] = "f" * 64
        binding_path.write_text(json.dumps(tampered), encoding="utf-8")
        with pytest.raises(ValueError, match="binding revision SHA-256"):
            pipeline.build_structure_inventory(run_id)
    finally:
        pipeline.close()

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
        run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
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

        target_ids = [item["target_id"] for item in inventory["targets"]]
        selected_target = next(item for item in inventory["targets"] if item["target_id"] == target_ids[0])
        candidate_set = _candidate_set_for_inventory_target(selected_target)
        candidate_id = candidate_set["geometry_candidates"][0]["candidate_id"]
        selected = pipeline.select_structure_targets(
            run_id, mode="SPECIFIED", target_ids=[target_ids[0]],
            selected_by="SYNTHETIC_TEST owner",
            rationale="SYNTHETIC_TEST explicitly scopes one target and one exact candidate",
            expected_inventory_sha256=generated["inventory_sha256"],
            selected_target_id=target_ids[0],
            candidate_set=candidate_set,
            selected_candidate_id=candidate_id,
            expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
        )
        validated = pipeline.validate_structure_selection(run_id)
        assert validated["selection"]["selection_sha256"] == selected["selection"]["selection_sha256"]
        assert validated["candidate_set"] == candidate_set
        assert selected["selection"]["candidate_selection_status"] == "SELECTED"
        assert selected["selection"]["selected_candidate_id"] == candidate_id
        assert selected["selection"]["selected_candidate_sha256"] == candidate_set["geometry_candidates"][0]["candidate_sha256"]
        assert selected["candidate_set_path"] == str(run_root / selected["selection"]["candidate_set_path"])
        assert Path(selected["candidate_set_path"]).is_file()
        assert selected["selection"]["manifest_sha256"] == inventory["provenance"]["manifest_sha256"]
        assert selected["selection"]["inventory_sha256"] == inventory["inventory_sha256"]
        assert selected["builder_invoked"] is False
        assert selected["artifact_registered"] is False
        assert validated["selection"]["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"
        candidate_path = Path(selected["candidate_set_path"])
        tampered = copy.deepcopy(candidate_set)
        tampered["geometry_candidates"][0]["candidate_sha256"] = "f" * 64
        _write_json(candidate_path, tampered)
        with pytest.raises(ValueError, match="fingerprint mismatch"):
            pipeline.validate_structure_selection(run_id)
        _write_json(candidate_path, candidate_set)
        pipeline.validate_structure_selection(run_id)
        assert len(list((run_root / "structure_selections").glob("selection_revision_*.json"))) == 1
        assert pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"] == "PENDING"
        assert pipeline.store._db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0
        assert pipeline._single_target_structure_selection_gate(run_id)["diagnostics"][0]["code"] == "TARGET_SCOPED_EXECUTOR_NOT_IMPLEMENTED"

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



def test_secondary_document_claim_bindings_attach_only_to_the_exact_target_and_block_missing_claims():
    manifest, profile, task1 = _inputs()
    task1["provenance"]["source_type"] = "owner_intake"
    task1["provenance"]["source_document_sha256"] = MANIFEST_SHA
    task1["provenance"]["frozen_docx_sha256"] = None
    task1["provenance"]["evidence_sources"] = [
        {
            "source_id": "manifest-primary",
            "source_type": "owner_intake",
            "source_sha256": MANIFEST_SHA,
            "source_uri": "SYNTHETIC_TEST.toml",
            "file_name": "SYNTHETIC_TEST.toml",
            "custody": "project_run_primary_source",
        },
        {
            "source_id": "secondary-docx",
            "source_type": "document",
            "source_sha256": DOCX_SHA,
            "source_uri": "data-analysis://artifact/ART-0123456789ABCDEF",
            "artifact_id": "ART-0123456789ABCDEF",
            "file_name": "SYNTHETIC_TEST_plan.docx",
            "size_bytes": 321,
            "custody_class": "original_as_received",
            "source_class": "literature_document",
            "schema_version": "1.0.0",
            "relative_path": "data/original_received/SYNTHETIC_TEST_plan.docx",
            "parse_status": "parsed",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "custody": "data_analysis_artifact_registry_record",
        },
        {
            "source_id": "secondary-pdf",
            "source_type": "document",
            "source_sha256": "d" * 64,
            "source_uri": "data-analysis://artifact/ART-FEDCBA9876543210",
            "artifact_id": "ART-FEDCBA9876543210",
            "file_name": "SYNTHETIC_TEST.pdf",
            "size_bytes": 654,
            "custody_class": "original_as_received",
            "source_class": "literature_document",
            "schema_version": "1.0.0",
            "relative_path": "data/original_received/SYNTHETIC_TEST.pdf",
            "parse_status": "parsed",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "custody": "data_analysis_artifact_registry_record",
        },
    ]
    task1["evidence_refs"] = [
        {
            "evidence_id": "ev-cu", "source_id": "manifest-primary",
            "source_type": "owner_intake", "source_sha256": MANIFEST_SHA,
            "source_uri": "SYNTHETIC_TEST.toml",
            "locator": {"kind": "field", "value": "systems.Cu-20.cluster.formula@line=5"},
        },
        {
            "evidence_id": "ev-sn", "source_id": "manifest-primary",
            "source_type": "owner_intake", "source_sha256": MANIFEST_SHA,
            "source_uri": "SYNTHETIC_TEST.toml",
            "locator": {"kind": "field", "value": "systems.Sn-20.cluster.formula@line=6"},
        },
        {
            "evidence_id": "ev-secondary-shape", "source_id": "secondary-docx",
            "source_type": "document", "source_sha256": DOCX_SHA,
            "source_uri": "data-analysis://artifact/ART-0123456789ABCDEF",
            "locator": {"kind": "paragraph", "value": "word/document.xml#paragraph=18"},
        },
        {
            "evidence_id": "ev-secondary-pdf", "source_id": "secondary-pdf",
            "source_type": "document", "source_sha256": "d" * 64,
            "source_uri": "data-analysis://artifact/ART-FEDCBA9876543210",
            "locator": {"kind": "page", "value": "6"},
        },
    ]
    task1["systems"] = [
        {"source_manifest_path": "systems[0]", "evidence_ids": ["ev-cu"]},
        {"source_manifest_path": "systems[1]", "evidence_ids": ["ev-sn"]},
    ]
    manifest["intake_source"] = {
        "source_type": "owner_intake", "file_name": "SYNTHETIC_TEST.toml",
        "sha256": MANIFEST_SHA,
    }
    manifest["source_document"] = {
        "file_name": "SYNTHETIC_TEST.toml", "sha256": MANIFEST_SHA,
    }
    manifest["systems"] = [
        _target("target-cu", "Cu isolated fragment", "Cu", "ev-cu"),
        _target("target-sn", "Sn isolated fragment", "Sn", "ev-sn"),
    ]
    # Structure Inventory derives public target IDs from the immutable target
    # identity; it does not reuse the raw Manifest's source target_id field.
    prebinding_inventory = build_structure_inventory(
        manifest, profile, task1,
        project_id=PROJECT_ID, project_run_id=RUN_ID,
        manifest_sha256=MANIFEST_SHA,
        source_document_sha256=MANIFEST_SHA,
        source_type="owner_intake",
        profile_sha256=PROFILE_SHA,
        builder_routes=BUILDER_ROUTES,
    )
    prebinding_targets = {
        item["name"]: item["target_id"] for item in prebinding_inventory["targets"]
    }
    cu_target_id = prebinding_targets["Cu isolated fragment"]
    sn_target_id = prebinding_targets["Sn isolated fragment"]
    task1["provenance"]["secondary_evidence_target_bindings"] = [
        {
            "target_id": cu_target_id, "field_path": "systems.Cu-20.cluster.shape",
            "expected_value": "icosahedron", "target_composition": "Cu13",
            "source_id": "secondary-docx", "artifact_id": "ART-0123456789ABCDEF",
            "artifact_sha256": DOCX_SHA,
            "source_uri": "data-analysis://artifact/ART-0123456789ABCDEF",
            "status": "SUPPORTED", "evidence_ids": ["ev-secondary-shape"],
        },
        {
            "target_id": cu_target_id, "field_path": "systems.Cu-20.cluster.atom_count",
            "expected_value": "13", "target_composition": "Cu13",
            "source_id": "secondary-pdf", "artifact_id": "ART-FEDCBA9876543210",
            "artifact_sha256": "d" * 64,
            "source_uri": "data-analysis://artifact/ART-FEDCBA9876543210",
            "status": "SUPPORTED", "evidence_ids": ["ev-secondary-pdf"],
        },
        {
            "target_id": sn_target_id, "field_path": "systems.Sn-20.cluster.shape",
            "expected_value": "icosahedron", "target_composition": "Sn13",
            "source_id": "secondary-pdf", "artifact_id": "ART-FEDCBA9876543210",
            "artifact_sha256": "d" * 64,
            "source_uri": "data-analysis://artifact/ART-FEDCBA9876543210",
            "status": "SOURCE_EVIDENCE_MISSING", "evidence_ids": [],
            "reason": "No parser-derived page contains the exact target claim.",
        },
    ]

    inventory = build_structure_inventory(
        manifest, profile, task1,
        project_id=PROJECT_ID, project_run_id=RUN_ID,
        manifest_sha256=MANIFEST_SHA,
        source_document_sha256=MANIFEST_SHA,
        source_type="owner_intake",
        secondary_evidence_binding_sha256="e" * 64,
        profile_sha256=PROFILE_SHA,
        builder_routes=BUILDER_ROUTES,
    )
    by_id = {item["target_id"]: item for item in inventory["targets"]}
    cu = by_id[cu_target_id]
    sn = by_id[sn_target_id]
    cu_refs = {item["evidence_id"] for item in cu["source_evidence_refs"]}
    sn_refs = {item["evidence_id"] for item in sn["source_evidence_refs"]}

    assert cu_refs == {"ev-cu", "ev-secondary-shape", "ev-secondary-pdf"}
    assert sn_refs == {"ev-sn"}
    assert "ev-secondary-shape" not in sn_refs
    assert cu["status"] == "READY"
    assert cu["evidence_status"] == "VERIFIED"
    assert sn["status"] == "MISSING_SOURCE_EVIDENCE"
    assert "SOURCE_EVIDENCE_MISSING" in sn["blocking_reasons"]
    assert sn["source_evidence_missing_claims"][0]["field_path"] == "systems.Sn-20.cluster.shape"
    validate_structure_inventory(inventory)

    candidate_set = _candidate_set_for_inventory_target(
        cu,
        composition_ref=next(ref for ref in cu["source_evidence_refs"] if ref["evidence_id"] == "ev-cu"),
        shape_ref=next(ref for ref in cu["source_evidence_refs"] if ref["evidence_id"] == "ev-secondary-shape"),
        extra_source_refs=[
            next(ref for ref in cu["source_evidence_refs"] if ref["evidence_id"] == "ev-secondary-pdf")
        ],
    )
    selected = create_selection_record(
        inventory, mode="SPECIFIED", selected_by="SYNTHETIC_TEST",
        rationale="Select only the target whose shape claim has exact secondary support.",
        selection_revision=1, target_ids=[cu_target_id], selected_target_id=cu_target_id,
        candidate_set=candidate_set,
        selected_candidate_id=candidate_set["geometry_candidates"][0]["candidate_id"],
        expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
        candidate_set_path=f"structure_candidate_sets/{candidate_set['candidate_set_id']}.json",
    )
    assert selected["candidate_selection_status"] == "SELECTED"

    forged = copy.deepcopy(candidate_set)
    alias_ref = {
        **next(item for item in forged["source_evidence_refs"] if item["evidence_id"] == "ev-secondary-shape"),
        "evidence_id": "docx-art-e438dc49cff44c83-paragraph-17",
    }
    forged["source_evidence_refs"] = [
        alias_ref if item["evidence_id"] == "ev-secondary-shape" else dict(item)
        for item in forged["source_evidence_refs"]
    ]
    forged["shape_resolution"]["evidence_ref"] = copy.deepcopy(alias_ref)
    from pipeline_contracts.scientific_planning.finite_cluster_candidates import _sha256
    body = {
        key: value for key, value in forged.items()
        if key not in {"candidate_set_id", "candidate_set_sha256"}
    }
    forged_sha = _sha256(body)
    forged["candidate_set_sha256"] = forged_sha
    forged["candidate_set_id"] = f"finite-cluster-set-{forged_sha[:20]}"
    # A self-consistent CandidateSet with a fabricated historical alias still
    # fails the unchanged exact Inventory EvidenceRef equality gate.
    with pytest.raises(ValueError, match="EvidenceRef|evidence"):
        create_selection_record(
            inventory, mode="SPECIFIED", selected_by="SYNTHETIC_TEST",
            rationale="Must reject a forged legacy alias.",
            selection_revision=2, target_ids=[cu_target_id], selected_target_id=cu_target_id,
            candidate_set=forged,
            selected_candidate_id=forged["geometry_candidates"][0]["candidate_id"],
            expected_candidate_set_sha256=forged_sha,
            candidate_set_path=f"structure_candidate_sets/{forged['candidate_set_id']}.json",
        )


def test_owner_intake_claim_binding_generates_hash_chained_docx_pdf_rows_and_selects_only_supported_target(tmp_path):
    fitz = pytest.importorskip("fitz")
    from zipfile import ZIP_DEFLATED, ZipFile
    from pipeline_contracts.integrations.data_analysis import (
        DataAnalysisArtifactAPI, EXPECTED_DATA_ANALYSIS_COMMIT,
    )

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        intake_root = tmp_path / "intake"
        intake_root.mkdir()
        toml_path = intake_root / "Cu13.toml"
        toml_bytes = b"[SYNTHETIC_TEST]\nformula = 'Cu13'\n"
        toml_path.write_bytes(toml_bytes)
        toml_sha = hashlib.sha256(toml_bytes).hexdigest()

        profile = {"project_id": PROJECT_ID, "systems": {}}
        external_profile = intake_root / "project_profile.json"
        external_profile.write_text(json.dumps(profile), encoding="utf-8")
        profile_sha = hashlib.sha256(external_profile.read_bytes()).hexdigest()

        manifest = {
            "schema_version": "1.0.0",
            "project": {"project_id": PROJECT_ID, "source_format": "toml"},
            "intake_source": {
                "source_type": "owner_intake", "file_name": toml_path.name,
                "sha256": toml_sha,
            },
            "source_document": {
                "file_name": toml_path.name, "sha256": toml_sha,
                "size_bytes": len(toml_bytes),
            },
            "profile_overlay": {
                "source_kind": "profile", "profile_source": "SYNTHETIC_TEST",
                "profile_version": "SYNTHETIC_TEST/1", "values": profile,
            },
            "evidence": [{
                "evidence_id": "ev-owner-formula",
                "field_path": "systems.Cu-20.cluster.formula",
                "source": {"line": 2},
            }],
            "systems": [
                _target("target-cu13", "Cu13 isolated cluster", "Cu", "ev-owner-formula"),
            ],
            "claims": [], "diagnostics": [], "confirmations": [],
        }
        run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
        run_root = pipeline.output_root / run_id
        retained_source = run_root / "source"
        retained_source.mkdir(parents=True)
        retained_toml = retained_source / toml_path.name
        retained_profile = retained_source / "project_profile.json"
        retained_toml.write_bytes(toml_bytes)
        retained_profile.write_bytes(external_profile.read_bytes())
        manifest_path = _write_json(run_root / "manifest.json", manifest)
        pipeline.lifecycle.transition(
            run_id, "DOCX_INGEST", "COMPLETED",
            outputs={
                "source_intake": str(retained_toml), "source_sha256": toml_sha,
                "project_profile_path": str(retained_profile),
                "project_profile_sha256": profile_sha,
            },
        )
        pipeline.lifecycle.transition(
            run_id, "PLAN_COMPILE", "COMPLETED",
            outputs={"manifest_path": str(manifest_path)},
        )

        # Create local, synthetic parser inputs. Paragraph 17 intentionally does
        # not support the shape; the genuine supporting sentence is paragraph 18.
        paragraphs = [""] * 16 + [
            "Cu13 appears in this paragraph, but no geometry is stated.",
            "The Cu13 cluster adopts an icosahedral structure.",
        ]
        body = "".join(
            f'<w:p><w:r><w:t xml:space="preserve">{value}</w:t></w:r></w:p>'
            for value in paragraphs
        )
        document_xml = (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}<w:sectPr/></w:body></w:document>"
        )
        da_root = tmp_path / "data-analysis-project"
        artifacts_dir = da_root / "registry" / "artifacts"
        artifacts_dir.mkdir(parents=True)

        for artifact_id, name in (
            ("ART-E438DC49CFF44C83", "Cu13_plan.docx"),
            ("ART-3B045D7D61BA4FBB", "Cu13_literature.pdf"),
            ("ART-AAAAAAAAAAAAAAAA", "Cu13_second_plan.docx"),
        ):
            artifact_path = da_root / "data" / "original_received" / "SYNTHETIC_BATCH" / name
            artifact_path.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".docx"):
                with ZipFile(artifact_path, "w", ZIP_DEFLATED) as archive:
                    archive.writestr("word/document.xml", document_xml)
                    archive.writestr(
                        "[Content_Types].xml",
                        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                        '<Default Extension="xml" ContentType="application/xml"/></Types>',
                    )
            else:
                pdf = fitz.open()
                page = pdf.new_page()
                page.insert_text(
                    (72, 72),
                    "The Cu13 cluster is not icosahedral; this page does not support that shape claim.",
                )
                pdf.save(artifact_path)
                pdf.close()
            raw = artifact_path.read_bytes()
            record = {
                "schema_version": "1.0.0",
                "artifact_id": artifact_id,
                "batch_id": "BATCH-SYNTHETIC",
                "custody_class": "original_as_received",
                "source_class": "literature_document",
                "original_name": name,
                "received_relative_path": name,
                "stored_relative_path": str(artifact_path.relative_to(da_root)).replace("\\", "/"),
                "size_bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "parse_status": "parsed",
                "quality_status": "not_assessed",
                "analysis_eligibility": "not_assessed",
                "use_status": "undecided",
            }
            (artifacts_dir / f"{artifact_id}.json").write_text(
                json.dumps(record), encoding="utf-8",
            )

        def _resolve_artifact(project_root, artifact_id):
            record_path = Path(project_root) / "registry" / "artifacts" / f"{artifact_id}.json"
            record = json.loads(record_path.read_text(encoding="utf-8"))
            return Path(project_root) / record["stored_relative_path"]

        api = DataAnalysisArtifactAPI(
            register_inputs_function=lambda *args, **kwargs: {},
            register_derived_artifact_function=lambda *args, **kwargs: {},
            resolve_artifact_path_function=_resolve_artifact,
            checkout_root=tmp_path,
            checkout_commit=EXPECTED_DATA_ANALYSIS_COMMIT,
            module_origins={},
        )

        # The pre-binding Inventory supplies the exact target ID and the expected
        # claim value. The caller cannot supply a replacement claim value.
        initial_inventory = pipeline.build_structure_inventory(run_id)["inventory"]
        target_id = initial_inventory["targets"][0]["target_id"]
        manifest_bytes_before = manifest_path.read_bytes()
        manifest_sha_before = hashlib.sha256(manifest_bytes_before).hexdigest()
        binding_args = {
            "expected_manifest_sha256": manifest_sha_before,
            "data_analysis_api": api,
            "data_analysis_project_root": da_root,
        }

        with pytest.raises(ValueError, match="not present in this Run's Inventory"):
            pipeline.bind_secondary_evidence_sources(
                run_id,
                [{
                    "source_id": "cross-run-target",
                    "source_type": "document",
                    "artifact_id": "ART-E438DC49CFF44C83",
                    "claim_bindings": [{
                        "target_id": "target-from-another-run",
                        "field_path": "systems.Cu-20.cluster.shape",
                    }],
                }],
                **binding_args,
            )
        assert not (run_root / "secondary_evidence_bindings").exists()

        # The legacy #226 caller-supplied evidence_rows input is intentionally
        # rejected: new claim-bearing rows must come from parser-backed
        # claim_bindings, while evidence_ids only names existing Manifest rows.
        with pytest.raises(ValueError, match="unsupported fields: evidence_rows"):
            pipeline.bind_secondary_evidence_sources(
                run_id,
                [{
                    "source_id": "caller-authored-evidence-row",
                    "source_type": "document",
                    "artifact_id": "ART-E438DC49CFF44C83",
                    "evidence_rows": [{
                        "evidence_id": "fabricated-shape-claim",
                        "source": {"part": "word/document.xml", "paragraph": 18},
                    }],
                }],
                **binding_args,
            )
        assert not (run_root / "secondary_evidence_bindings").exists()

        with pytest.raises(ValueError, match="duplicate secondary source_id or Data_analysis Artifact identity"):
            pipeline.bind_secondary_evidence_sources(
                run_id,
                [
                    {
                        "source_id": "same-artifact-one",
                        "source_type": "document",
                        "artifact_id": "ART-E438DC49CFF44C83",
                        "claim_bindings": [{
                            "target_id": target_id,
                            "field_path": "systems.Cu-20.cluster.shape",
                        }],
                    },
                    {
                        "source_id": "same-artifact-two",
                        "source_type": "document",
                        "artifact_id": "ART-E438DC49CFF44C83",
                        "claim_bindings": [{
                            "target_id": target_id,
                            "field_path": "systems.Cu-20.cluster.shape",
                        }],
                    },
                ],
                **binding_args,
            )
        assert not (run_root / "secondary_evidence_bindings").exists()

        first = pipeline.bind_secondary_evidence_sources(
            run_id,
            [
                {
                    "source_id": "secondary-plan-docx",
                    "source_type": "document",
                    "artifact_id": "ART-E438DC49CFF44C83",
                    "claim_bindings": [{
                        "target_id": target_id,
                        "field_path": "systems.Cu-20.cluster.shape",
                    }],
                },
                {
                    "source_id": "secondary-literature-pdf",
                    "source_type": "document",
                    "artifact_id": "ART-3B045D7D61BA4FBB",
                    "claim_bindings": [{
                        "target_id": target_id,
                        "field_path": "systems.Cu-20.cluster.shape",
                    }],
                },
            ],
            **binding_args,
        )
        assert first["binding_revision"] == 1
        assert first["generated_evidence_row_count"] == 1
        assert first["supported_claim_count"] == 1
        assert first["missing_claim_count"] == 1
        first_revision = run_root / first["binding_path"]
        first_revision_bytes = first_revision.read_bytes()
        first_record = json.loads(first_revision_bytes)
        docx_row = first_record["evidence_rows"][0]
        assert docx_row["source"]["paragraph"] == 18
        assert docx_row["source_id"] == "secondary-plan-docx"
        assert not docx_row["evidence_id"].startswith("docx-art-")

        # A second call appends a new revision and preserves revision 1 byte-for-byte.
        second = pipeline.bind_secondary_evidence_sources(
            run_id,
            [{
                "source_id": "secondary-plan-docx-v2",
                "source_type": "document",
                "artifact_id": "ART-AAAAAAAAAAAAAAAA",
                "claim_bindings": [{
                    "target_id": target_id,
                    "field_path": "systems.Cu-20.cluster.shape",
                }],
            }],
            **binding_args,
        )
        assert second["binding_revision"] == 2
        assert first_revision.read_bytes() == first_revision_bytes
        second_revision = run_root / second["binding_path"]
        second_record = json.loads(second_revision.read_text(encoding="utf-8"))
        assert second_record["previous_binding_sha256"] == first["binding_sha256"]
        assert len(second_record["evidence_rows"]) == 2

        review = pipeline.build_manifest_evidence_review(run_id)
        assert review["package"] is not None
        review_refs = {
            item["evidence_id"] for item in review["package"]["evidence_refs"]
        }
        assert "ev-owner-formula" in review_refs
        assert {row["evidence_id"] for row in second_record["evidence_rows"]}.issubset(review_refs)

        # The retained TOML Manifest bytes are untouched; the binding is an overlay.
        assert manifest_path.read_bytes() == manifest_bytes_before
        assert hashlib.sha256(manifest_path.read_bytes()).hexdigest() == manifest_sha_before
        assert json.loads(manifest_path.read_text(encoding="utf-8")) == manifest
        assert "evidence_sources" not in json.loads(manifest_path.read_text(encoding="utf-8"))

        inventory = pipeline.build_structure_inventory(run_id)["inventory"]
        target = inventory["targets"][0]
        refs = {item["evidence_id"]: item for item in target["source_evidence_refs"]}
        assert "ev-owner-formula" in refs
        assert {row["evidence_id"] for row in second_record["evidence_rows"]}.issubset(refs)
        assert all(refs[row["evidence_id"]]["locator"]["kind"] == "paragraph" for row in second_record["evidence_rows"])
        assert not any(item["source_id"] == "secondary-literature-pdf" for item in refs.values())

        # CandidateSet contains the exact refs for this Inventory target. The
        # legacy paragraph-17 alias is not synthesized and cannot satisfy equality.
        docx_refs = [
            item for item in target["source_evidence_refs"]
            if item["source_id"] in {"secondary-plan-docx", "secondary-plan-docx-v2"}
        ]
        candidate_set = _candidate_set_for_inventory_target(
            target,
            composition_ref=refs["ev-owner-formula"],
            shape_ref=docx_refs[0],
            extra_source_refs=docx_refs[1:],
        )
        candidate_id = candidate_set["geometry_candidates"][0]["candidate_id"]
        selection = pipeline.select_structure_targets(
            run_id, mode="ALL", selected_by="SYNTHETIC_TEST",
            rationale="The exact same-Run TOML and parser-derived DOCX refs support this target.",
            expected_inventory_sha256=inventory["inventory_sha256"],
            selected_target_id=target_id,
            candidate_set=candidate_set,
            selected_candidate_id=candidate_id,
            expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
        )
        assert selection["selection"]["candidate_selection_status"] == "SELECTED"
        assert selection["builder_invoked"] is False
        assert selection["artifact_registered"] is False
    finally:
        pipeline.close()
