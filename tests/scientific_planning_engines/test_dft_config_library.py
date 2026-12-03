from __future__ import annotations

from copy import deepcopy
import json

import pytest

from pipeline_contracts.scientific_planning.dft_config_library import (
    canonical_sha256,
    check_basis_potential_xc_compatibility,
    check_kind_definitions,
    check_profile_element_resources,
    check_runtime_cp2k_version,
    check_runtime_data_files,
    infer_system_family,
    load_dft_profile_library,
    resolve_dft_configuration,
)
from pipeline_contracts.scientific_planning.engines.method_planner import plan_method
from pipeline_contracts.scientific_planning.contracts import validate_object


def _library():
    return load_dft_profile_library()


def _approved_periodic_library():
    library = _library()
    profile = library["profiles"][0]
    profile["status"] = "APPROVED"
    profile["content_sha256"] = canonical_sha256({
        key: value for key, value in profile.items() if key != "content_sha256"
    })
    return library, profile


def test_seed_library_hashes_sources_and_declares_honest_family_coverage():
    library = _library()
    assert library["library_sha256"]
    assert len(library["profiles"]) == 2
    assert len(library["profiles"][0]["element_resources"]) == 118
    assert library["profiles"][0]["status"] == "REFERENCE_ONLY"
    assert library["profiles"][0]["upstream"]["tag"] == "v0.1.7"
    assert library["profiles"][0]["content_sha256"] == canonical_sha256({
        key: value for key, value in library["profiles"][0].items()
        if key != "content_sha256"
    })
    families = {item["system_family"]: item["status"] for item in library["family_contracts"]}
    assert families["finite_supported_cluster"] == "NO_VALIDATED_PROFILE"
    assert families["slab_surface"] == "NO_VALIDATED_PROFILE"
    assert families["isolated_molecule"] == "CAPABILITY_REFERENCE_ONLY"


def test_reference_profile_stays_candidate_and_cannot_make_method_ready():
    library = _library()
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
    )
    assert result["status"] == "PROFILE_REVIEW_REQUIRED"
    assert result["method_sources"]
    assert result["method_sources"][0]["source_kind"] == "candidate"
    method = plan_method({
        "engine": "cp2k",
        "task_type": "cp2k.geo_opt",
        "execution_mode": "mock",
        "structure": {"periodicity": "XYZ"},
        "sources": result["method_sources"],
    })
    assert method["ready_for_core_compilation"] is False
    assert method["parameter_defaults_applied"] is False
    assert method["status"] != "METHOD_FIELDS_RESOLVED"


def test_explicit_owner_approval_is_required_and_remains_runtime_unverified():
    library, profile = _approved_periodic_library()
    approval_id = "owner-profile-approval"
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval={
            "approved": True, "profile_id": profile["profile_id"],
            "profile_sha256": profile["content_sha256"], "evidence_id": approval_id,
        },
        available_evidence_ids=[approval_id],
    )
    assert result["status"] == "PROFILE_APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED"
    assert result["method_sources"][0]["source_kind"] == "approved_profile"
    assert result["plan_metadata"]["profile_sha256"] == profile["content_sha256"]
    assert result["plan_metadata"]["runtime_validation_status"] == "NOT_CHECKED"
    assert result["decision_record"]["status"] == "APPROVED_BY_USER"
    validate_object(result["decision_record"], "DecisionRecord")


def test_existing_dossier_decisionrecord_can_approve_a_profile_without_new_evidence_api():
    library, profile = _approved_periodic_library()
    approval_ref = {
        "object_type": "DecisionRecord",
        "object_id": "dft-profile-approval-record",
        "schema_version": "1.0",
        "sha256": "a" * 64,
    }
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval={
            "approved": True,
            "profile_id": profile["profile_id"],
            "profile_sha256": profile["content_sha256"],
            "decision_status": "APPROVED_BY_USER",
            "approval_ref": approval_ref,
        },
    )
    assert result["status"] == "PROFILE_APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED"
    assert result["decision_record"]["approval_ref"] == approval_ref
    validate_object(result["decision_record"], "DecisionRecord")


def test_dossier_approved_project_override_uses_existing_decisionrecord_reference():
    library, profile = _approved_periodic_library()
    profile_approval = {
        "approved": True, "profile_id": profile["profile_id"],
        "profile_sha256": profile["content_sha256"],
        "decision_status": "APPROVED_BY_USER",
        "approval_ref": {
            "object_type": "DecisionRecord", "object_id": "profile-choice",
            "schema_version": "1.0", "sha256": "a" * 64,
        },
    }
    override_approval = {
        "approved": True, "decision_status": "APPROVED_BY_USER",
        "approved_override_set_sha256": canonical_sha256({"rel_cutoff_ry": 60}),
        "approval_ref": {
            "object_type": "DecisionRecord", "object_id": "cutoff-override",
            "schema_version": "1.0", "sha256": "b" * 64,
        },
    }
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval=profile_approval,
        project_overrides={"rel_cutoff_ry": 60},
        override_approval=override_approval,
    )
    assert result["status"] == "PROFILE_APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED"
    assert result["override_conflicts"] == []
    assert result["method_sources"][-1]["source_kind"] == "user_explicit"
    assert result["plan_metadata"]["override_approval_record_id"] == "cutoff-override"


def test_bulk_profile_is_rejected_for_a_finite_supported_cluster():
    result = resolve_dft_configuration(
        system_family="finite_supported_cluster",
        calculation_task="cp2k.geo_opt",
        profile_id="cp2k-periodic-bulk-atomate2-reference",
    )
    assert result["status"] == "PROFILE_FAMILY_MISMATCH"
    assert result["method_sources"] == []


def test_pbc_alone_does_not_guess_bulk_or_slab_family():
    assert infer_system_family({"periodic_boundary_conditions": [True, True, True]}) is None
    assert infer_system_family({"model_type": "SLAB"}) == "slab_surface"
    assert infer_system_family({"model_type": "SUPPORTED_CLUSTER"}) == "finite_supported_cluster"


def test_finite_supported_cluster_reports_missing_profile_not_fake_defaults():
    result = resolve_dft_configuration(
        system_family="finite_supported_cluster", calculation_task="cp2k.geo_opt",
    )
    assert result["status"] == "NO_APPLICABLE_PROFILE"
    assert result["method_sources"] == []
    assert result["decision_record"] is None
    assert result["report"]["family_contract"]["status"] == "NO_VALIDATED_PROFILE"


def test_molecule_generator_capability_reference_does_not_create_method_approval_gate():
    result = resolve_dft_configuration(
        system_family="isolated_molecule", calculation_task="cp2k.energy",
    )
    assert result["status"] == "CAPABILITY_REFERENCE_ONLY"
    assert result["method_sources"] == []
    assert result["decision_record"] is None
    assert result["plan_metadata"] is None
    assert result["report"]["profile_candidates"][0]["method_values"] == {}


def test_explicitly_requested_capability_only_profile_is_reported_as_unusable():
    result = resolve_dft_configuration(
        system_family="isolated_molecule", calculation_task="cp2k.energy",
        profile_id="cp2k-molecule-input-generator-capability-reference",
    )
    assert result["status"] == "PROFILE_HAS_NO_METHOD_VALUES"
    assert result["decision_record"] is None
    assert result["report"]["profile_selection_required"] is True


def test_task_overlay_conflicts_are_not_silently_resolved():
    library = _library()
    library["task_overlays"][0]["method_values"] = {"rel_cutoff_ry": 60}
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
    )
    assert result["status"] == "BLOCKED_PROFILE_LAYER_CONFLICT"
    assert result["layer_conflicts"][0]["field"] == "rel_cutoff_ry"
    assert result["method_sources"] == []


def test_unapproved_project_override_cannot_replace_profile_value():
    result = resolve_dft_configuration(
        system_family="periodic_bulk", calculation_task="cp2k.geo_opt",
        project_overrides={"rel_cutoff_ry": 60},
    )
    assert result["status"] == "BLOCKED_PROFILE_LAYER_CONFLICT"
    assert result["override_conflicts"][0]["field"] == "rel_cutoff_ry"


def test_approved_project_override_is_explicit_user_source():
    library, profile = _approved_periodic_library()
    approval_id = "owner-profile-approval"
    override_id = "owner-override-approval"
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval={
            "approved": True, "profile_id": profile["profile_id"],
            "profile_sha256": profile["content_sha256"], "evidence_id": approval_id,
        },
        project_overrides={"rel_cutoff_ry": 60},
        override_approval={
            "approved": True, "evidence_id": override_id,
            "approved_override_set_sha256": canonical_sha256({"rel_cutoff_ry": 60}),
        },
        available_evidence_ids=[approval_id, override_id],
    )
    assert not result["override_conflicts"]
    assert result["method_sources"][-1]["source_kind"] == "user_explicit"


def test_one_dossier_override_approval_cannot_authorize_another_field():
    library, profile = _approved_periodic_library()
    profile_approval = {
        "approved": True, "profile_id": profile["profile_id"],
        "profile_sha256": profile["content_sha256"],
        "evidence_id": "owner-profile-approval",
    }
    one_field_approval = {
        "field_approvals": {
            "rel_cutoff_ry": {
                "approved": True, "value": 60,
                "decision_status": "APPROVED_BY_USER",
                "approval_ref": {
                    "object_type": "DecisionRecord", "object_id": "rel-cutoff-approval",
                    "schema_version": "1.0", "sha256": "a" * 64,
                },
            }
        }
    }
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval=profile_approval,
        available_evidence_ids=["owner-profile-approval"],
        project_overrides={"rel_cutoff_ry": 60, "scf.eps_scf": 1e-8},
        override_approval=one_field_approval,
    )
    assert [item["field"] for item in result["override_conflicts"]] == ["scf.eps_scf"]
    assert result["status"] == "BLOCKED_PROFILE_LAYER_CONFLICT"


def test_each_dossier_override_field_must_have_its_own_approval_record():
    library, profile = _approved_periodic_library()
    profile_approval = {
        "approved": True, "profile_id": profile["profile_id"],
        "profile_sha256": profile["content_sha256"],
        "evidence_id": "owner-profile-approval",
    }
    field_approvals = {
        "rel_cutoff_ry": {
            "approved": True, "value": 60, "decision_status": "APPROVED_BY_USER",
            "approval_ref": {
                "object_type": "DecisionRecord", "object_id": "rel-cutoff-approval",
                "schema_version": "1.0", "sha256": "a" * 64,
            },
        },
        "scf.eps_scf": {
            "approved": True, "value": 1e-8, "decision_status": "APPROVED_BY_USER",
            "approval_ref": {
                "object_type": "DecisionRecord", "object_id": "eps-scf-approval",
                "schema_version": "1.0", "sha256": "b" * 64,
            },
        },
    }
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval=profile_approval,
        available_evidence_ids=["owner-profile-approval"],
        project_overrides={"rel_cutoff_ry": 60, "scf.eps_scf": 1e-8},
        override_approval={"field_approvals": field_approvals},
    )
    assert result["override_conflicts"] == []
    assert result["method_sources"][-1]["source_kind"] == "user_explicit"
    assert set(result["plan_metadata"]["override_field_approval_records"]) == {
        "rel_cutoff_ry", "scf.eps_scf",
    }


def test_profile_element_resource_lookup_and_missing_element():
    profile = _library()["profiles"][0]
    cu_o = check_profile_element_resources(profile, ["Cu", "O"])
    assert cu_o["status"] == "UPSTREAM_BASIS_RESOURCE_IDS_PRESENT_POTENTIAL_MAPPING_UNRESOLVED"
    assert cu_o["missing_elements"] == []
    assert cu_o["unresolved_potential_elements"] == ["Cu", "O"]
    cu_ac = check_profile_element_resources(profile, ["Cu", "Ac"])
    assert cu_ac["missing_elements"] == ["Ac"]
    assert cu_ac["status"] == "UPSTREAM_BASIS_RESOURCE_ID_MISSING"


def test_kind_definition_requires_complete_element_coverage_and_atom_mapping():
    definitions = {
        "Cu_A": {"element": "Cu", "basis_set": "BASIS", "potential": "GTH"},
        "Cu_B": {"element": "Cu", "basis_set": "BASIS", "potential": "GTH"},
        "O": {"element": "O", "basis_set": "BASIS", "potential": "GTH"},
    }
    no_map = check_kind_definitions(["Cu", "O"], definitions)
    assert no_map["status"] == "FAIL"
    mapped = check_kind_definitions(
        ["Cu", "Cu", "O"], definitions,
        atom_elements={"atom-1": "Cu", "atom-2": "Cu", "atom-3": "O"},
        atom_kind_by_id={"atom-1": "Cu_A", "atom-2": "Cu_B", "atom-3": "O"},
    )
    assert mapped["status"] == "PASS"
    assert check_kind_definitions(["Cu", "O"], {"Cu": definitions["Cu_A"]})["missing_elements"] == ["O"]


def test_basis_potential_xc_compatibility_requires_exact_per_kind_source_evidence():
    definitions = {
        "Cu": {"element": "Cu", "basis_set": "DZVP-MOLOPT-SR-GTH", "potential": "GTH-PBE-q11"},
        "O": {"element": "O", "basis_set": "DZVP-MOLOPT-SR-GTH", "potential": "GTH-PBE-q6"},
    }
    records = [
        {
            "kind_label": "Cu", "element": "Cu", "xc_functional": "PBE",
            "basis_file_name": "BASIS_MOLOPT", "basis_set": "DZVP-MOLOPT-SR-GTH",
            "potential_file_name": "POTENTIAL", "potential": "GTH-PBE-q11",
            "compatibility_status": "VERIFIED", "evidence_id": "cu-compatibility",
            "source_sha256": "a" * 64,
        },
        {
            "kind_label": "O", "element": "O", "xc_functional": "PBE",
            "basis_file_name": "BASIS_MOLOPT", "basis_set": "DZVP-MOLOPT-SR-GTH",
            "potential_file_name": "POTENTIAL", "potential": "GTH-PBE-q6",
            "compatibility_status": "VERIFIED", "evidence_id": "o-compatibility",
            "source_sha256": "b" * 64,
        },
    ]
    passed = check_basis_potential_xc_compatibility(
        elements=["Cu", "O"], xc_functional="PBE",
        basis_file_name="BASIS_MOLOPT", potential_file_name="POTENTIAL",
        kind_definitions=definitions, compatibility_records=records,
    )
    assert passed["status"] == "PASS"
    assert {item["kind_label"] for item in passed["accepted_evidence"]} == {"Cu", "O"}
    mismatch = check_basis_potential_xc_compatibility(
        elements=["Cu", "O"], xc_functional="PBE0",
        basis_file_name="BASIS_MOLOPT", potential_file_name="POTENTIAL",
        kind_definitions=definitions, compatibility_records=records,
    )
    assert mismatch["status"] == "COMPATIBILITY_NOT_VERIFIED"
    assert mismatch["unverified_kind_labels"] == ["Cu", "O"]


def test_runtime_data_files_require_existing_basis_and_potential(tmp_path):
    assert check_runtime_data_files(None)["status"] == "RUNTIME_PREFLIGHT_REQUIRED"
    basis = tmp_path / "BASIS"
    potential = tmp_path / "POTENTIAL"
    basis.write_text("basis", encoding="utf-8")
    potential.write_text("potential", encoding="utf-8")
    assert check_runtime_data_files({"basis": basis, "potential": potential})["status"] == "PRESENT_HASHES_RECORDED_NOT_PINNED"
    assert check_runtime_data_files({"basis": basis})["missing_roles"] == ["potential"]
    hashed = check_runtime_data_files(
        {"basis": basis, "potential": potential},
        {"basis": __import__("hashlib").sha256(b"basis").hexdigest(),
         "potential": __import__("hashlib").sha256(b"potential").hexdigest()},
    )
    assert hashed["status"] == "PASS"
    bad_hash = check_runtime_data_files(
        {"basis": basis, "potential": potential},
        {"basis": "0" * 64, "potential": __import__("hashlib").sha256(b"potential").hexdigest()},
    )
    assert bad_hash["sha256_mismatch_roles"] == ["basis"]
    assert bad_hash["status"] == "FAIL"


def test_validated_profile_requires_exact_runtime_hashes_and_scope_validation():
    library, profile = _approved_periodic_library()
    profile.update({
        "status": "VALIDATED_FOR_SCOPE",
        "basis_potential_compatibility": "VERIFIED",
        "supported_cp2k_versions": ["2026.1"],
        "validation_evidence_refs": [
            {
                "evidence_id": "compatibility-check",
                "source_type": "validated_compatibility_record",
                "source_uri": "https://example.invalid/compatibility.json",
                "source_sha256": "e" * 64,
                "locator": {"kind": "record", "value": "Cu,O:PBE:BASIS_MOLOPT:POTENTIAL"},
                "scope": "Per-KIND XC/BASIS/POTENTIAL compatibility validation",
            },
            {
                "evidence_id": "runtime-preflight",
                "source_type": "runtime_preflight",
                "source_uri": "https://example.invalid/runtime.json",
                "source_sha256": "f" * 64,
                "locator": {"kind": "record", "value": "CP2K 2026.1;BASIS/POTENTIAL SHA-256"},
                "scope": "Exact executable and data-file validation",
            },
            {
                "evidence_id": "cutoff-convergence",
                "source_type": "convergence_study",
                "source_uri": "https://example.invalid/convergence.json",
                "source_sha256": "c" * 64,
                "locator": {"kind": "report", "value": "cutoff-basis-convergence#periodic_bulk/cp2k.geo_opt"},
                "scope": "Scope-specific cutoff and basis convergence evidence",
            },
        ],
        "validation": {
            "status": "PASS",
            "runtime_validation_status": "PASS",
            "compatibility_evidence_id": "compatibility-check",
            "compatibility_evidence_sha256": "e" * 64,
            "runtime_evidence_id": "runtime-preflight",
            "runtime_evidence_sha256": "f" * 64,
            "runtime_cp2k_version": "2026.1",
            "data_file_sha256": {"basis": "a" * 64, "potential": "b" * 64},
            "validated_systems": ["periodic_bulk"],
            "validated_tasks": ["cp2k.geo_opt"],
            "convergence_evidence": {
                "evidence_id": "cutoff-convergence",
                "report_sha256": "c" * 64,
            },
        },
    })
    profile["content_sha256"] = canonical_sha256({
        key: value for key, value in profile.items() if key != "content_sha256"
    })
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval={
            "approved": True, "profile_id": profile["profile_id"],
            "profile_sha256": profile["content_sha256"],
            "decision_status": "APPROVED_BY_USER",
            "approval_ref": {
                "object_type": "DecisionRecord", "object_id": "validated-profile",
                "schema_version": "1.0", "sha256": "d" * 64,
            },
        },
    )
    assert result["status"] == "PROFILE_APPROVED_AND_VALIDATED_FOR_SCOPE"
    assert result["plan_metadata"]["status"] == "VALIDATED_FOR_SCOPE"
    assert result["plan_metadata"]["runtime_validation_status"] == "PASS"
    assert result["plan_metadata"]["runtime_cp2k_version"] == "2026.1"
    assert result["plan_metadata"]["runtime_evidence_id"] == "runtime-preflight"
    assert result["plan_metadata"]["basis_potential_compatibility_evidence_id"] == "compatibility-check"
    assert result["plan_metadata"]["convergence_status"]["evidence_id"] == "cutoff-convergence"
    assert set(result["plan_metadata"]["basis_potential_file_sha256"]) == {"basis", "potential"}
    assert {"compatibility-check", "runtime-preflight", "cutoff-convergence"}.issubset(
        set(result["plan_metadata"]["source_evidence_ids"])
    )


def test_validated_profile_cp2k_version_must_match_an_explicit_supported_version():
    library, profile = _approved_periodic_library()
    profile.update({
        "status": "VALIDATED_FOR_SCOPE",
        "basis_potential_compatibility": "VERIFIED",
        "supported_cp2k_versions": ["2026.1"],
        "validation": {
            "status": "PASS", "runtime_validation_status": "PASS",
            "runtime_cp2k_version": "2026.2",
            "compatibility_evidence_id": "compat",
            "compatibility_evidence_sha256": "e" * 64,
            "runtime_evidence_id": "runtime", "runtime_evidence_sha256": "f" * 64,
            "data_file_sha256": {"basis": "a" * 64, "potential": "b" * 64},
            "validated_systems": ["periodic_bulk"],
            "validated_tasks": ["cp2k.geo_opt"],
            "convergence_evidence": {"evidence_id": "conv", "report_sha256": "c" * 64},
        },
        "validation_evidence_refs": [
            {
                "evidence_id": key, "source_type": "validation_record",
                "source_uri": f"https://example.invalid/{key}.json",
                "source_sha256": digest,
                "locator": {"kind": "record", "value": key},
                "scope": "Test-only validation reference",
            }
            for key, digest in [("compat", "e" * 64), ("runtime", "f" * 64), ("conv", "c" * 64)]
        ],
    })
    profile["content_sha256"] = canonical_sha256({
        key: value for key, value in profile.items() if key != "content_sha256"
    })
    result = resolve_dft_configuration(
        library=library, system_family="periodic_bulk",
        calculation_task="cp2k.geo_opt",
        profile_approval={
            "approved": True, "profile_id": profile["profile_id"],
            "profile_sha256": profile["content_sha256"],
            "decision_status": "APPROVED_BY_USER",
            "approval_ref": {
                "object_type": "DecisionRecord", "object_id": "validated-profile",
                "schema_version": "1.0", "sha256": "d" * 64,
            },
        },
    )
    assert result["status"] == "PROFILE_APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED"
    assert result["plan_metadata"]["status"] == "APPROVED_FOR_PROJECT_NOT_RUNTIME_VALIDATED"


def test_cp2k_version_mismatch_is_never_production_ready():
    assert check_runtime_cp2k_version("2025.1", "2025.2")["status"] == "VERSION_MISMATCH"
    assert check_runtime_cp2k_version("2025.1", None)["production_ready"] is False
    assert check_runtime_cp2k_version("2025.1", "2025.1", ["2025.1"])["production_ready"] is True
    assert check_runtime_cp2k_version("2025.1", "2025.1")["production_ready"] is False
