"""Synthetic regression tests for the CORR v4.1 TOML Intake vertical slice.

No fixture in this module is a real scientific source, approval, Builder run,
DFT calculation, or HPC submission.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import textwrap
from unittest.mock import patch

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.cli import main as pipeline_cli_main
from pipeline_contracts.scientific_planning.manifest_adapter import (
    adapt_manifest_for_scientific_planning,
)
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)
from pipeline_contracts.scientific_planning.structure_inventory import (
    build_structure_inventory,
    create_selection_record,
    validate_selection_record,
    validate_structure_inventory,
)
from projects.corr_dft_v4_1.intake_compiler import (
    V41IntakeCompilationError,
    compile_v41_intake,
)
from projects.corr_dft_v4_1.plan_rules import load_v41_profile


PROJECT_ID = "corr_dft_v4_1"
SCHEMA_VERSION = "1.0.0"


def _write(tmp_path: Path, source: str) -> Path:
    path = tmp_path / "owner_intake.toml"
    path.write_text(textwrap.dedent(source).lstrip(), encoding="utf-8")
    return path


def _field_id(path: str) -> str:
    # Publicly reproducible ID contract: decision_records in the same TOML can
    # refer to field evidence without creating a circular whole-file SHA.
    suffix = hashlib.sha256(f"{PROJECT_ID}:{path}".encode("utf-8")).hexdigest()[:20]
    return f"intake-field-{suffix}"


def _base(project_lines: str = "") -> str:
    body = textwrap.dedent(project_lines).lstrip()
    prefix = (
        f'project_id = "{PROJECT_ID}"\n'
        f'intake_schema_version = "{SCHEMA_VERSION}"\n'
    )
    return prefix + body


def test_partial_intake_compiles_to_manifest_with_source_sha_evidence_and_pending_fields(tmp_path):
    source = _write(tmp_path, _base('''
        [project]
        scientific_role = "SYNTHETIC_TEST: represent a reviewable catalyst model"

        [systems."Cu-20".cluster]
        formula = "Cu13"
        atom_count = 13
        multiplicities = [2, 4, 6]
    '''))
    result = compile_v41_intake(source)
    manifest = result.manifest

    expected_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    assert manifest["project"]["source_format"] == "toml"
    assert manifest["source_document"]["sha256"] == expected_sha
    assert manifest["intake_source"]["source_type"] == "owner_intake"
    assert manifest["intake_source"]["sha256"] == expected_sha
    assert manifest["compilation_status"] == "NEEDS_REVIEW"
    assert len(manifest["claims"]) == 6
    assert all(item["status"] == "requires_confirmation" for item in manifest["claims"])
    assert all(item["source_type"] == "owner_intake" for item in manifest["evidence"])
    assert all(item["source_sha256"] == expected_sha for item in manifest["evidence"])
    assert all(item["source"]["line"] > 0 for item in manifest["evidence"])
    assert any(item["field"] == "topology_requirements.explicit_atom_ids"
               for item in manifest["unresolved_structured_fields"])
    assert all(
        item.get("field_path") == item.get("field")
        for item in manifest["unresolved_structured_fields"]
    )
    reconciliation = {item["field"]: item for item in manifest["profile_reconciliation"]}
    assert reconciliation["project.scientific_role"]["status"] == "owner_decision_pending"
    assert reconciliation["method.cutoff_ry"]["status"] == "profile_only"
    assert reconciliation["project.research_goal"]["status"] == "both_missing"
    assert not any(item.get("blocks_execution") for item in result.diagnostics)


@pytest.mark.parametrize(
    ("source", "message"),
    [
        (_base('''
            project_id = "corr_dft_v4_1"
        '''), "duplicate TOML key 'project_id' at line 3"),
        (_base('''
            [project]
            unknown_scientific_field = "not allowed"
        '''), "unknown Intake field 'project.unknown_scientific_field' at line 4"),
        (_base('''
            [systems."Cu-20".cluster]
            atom_count = "thirteen"
        '''), "invalid type for systems.Cu-20.cluster.atom_count at line 4"),
        (_base('''
            [tasks.WP1]
            mace_fmax_ev_per_angstrom = "0.05 Ry"
        '''), "invalid unit 'Ry' for tasks.WP1.mace_fmax_ev_per_angstrom at line 4"),
    ],
)
def test_invalid_duplicate_unknown_type_and_unit_errors_are_field_and_line_specific(
    tmp_path, source, message
):
    path = _write(tmp_path, source)
    with pytest.raises(V41IntakeCompilationError, match=message.replace("'", r"'")):
        compile_v41_intake(path)


def test_profile_reconciliation_is_scope_aware_and_keeps_conflicts_explicit(tmp_path):
    source = _write(tmp_path, _base('''
        [systems."Cu-20".support]
        atom_count = 69
        multiplicities = [1, 3]

        [systems."SnCu-20".support]
        atom_count = 71
        multiplicities = [2]

        [tasks.WP1]
        orientation_count = 15
        orientation_scope = "per_catalyst"
    '''))
    result = compile_v41_intake(source)
    by_field = {item["field"]: item for item in result.manifest["profile_reconciliation"]}

    assert by_field["systems.Cu-20.support.atom_count"]["status"] == "conflict"
    assert by_field["systems.Cu-20.support.multiplicities"]["status"] == "consistent"
    assert by_field["systems.SnCu-20.support.multiplicities"]["status"] == "consistent"
    assert by_field["tasks.WP1.orientation_count"]["status"] == "consistent"
    assert by_field["tasks.WP1.orientation_scope"]["status"] == "owner_decision_pending"
    assert len([item for item in result.diagnostics if item.get("code") == "INTAKE_PROFILE_CONFLICT"]) == 1
    assert all(not item.get("blocks_execution") for item in result.diagnostics)


def test_wp1_values_remain_pending_without_independent_owner_decision_records(tmp_path):
    source = _write(tmp_path, _base('''
        [tasks.WP1]
        orientation_scope = "per_catalyst"
        isolated_fragment_spin_candidate_count = 6
        summary_fragment_single_point_count = 4

        [tasks.WP1.isolated_fragment_spin_candidates]
        Cu13 = [2, 4, 6]
        Cu20_support = [1, 3]
        SnCu20_support = [2]
    '''))
    result = compile_v41_intake(source)
    manifest = result.manifest
    pending_paths = {item["field"] for item in manifest["unresolved_structured_fields"]}

    assert "tasks.WP1.orientation_scope" in pending_paths
    assert "tasks.WP1.isolated_fragment_spin_candidates.Cu13" in pending_paths
    assert "tasks.WP1.isolated_fragment_spin_candidate_count" in pending_paths
    assert "confirmed_resolutions" not in manifest
    assert manifest["intake_decision_records"] == []
    assert manifest["compilation_status"] == "NEEDS_REVIEW"


def test_complete_wp1_intake_decisions_delegate_to_existing_v41_resolver(tmp_path):
    orientation_id = _field_id("tasks.WP1.orientation_scope")
    candidate_ids = [
        "Cu13:M2", "Cu13:M4", "Cu13:M6",
        "Cu20_support:M1", "Cu20_support:M3",
        "SnCu20_support:M2",
    ]
    spin_evidence = [
        _field_id("tasks.WP1.isolated_fragment_spin_candidates.Cu13"),
        _field_id("tasks.WP1.isolated_fragment_spin_candidates.Cu20_support"),
        _field_id("tasks.WP1.isolated_fragment_spin_candidates.SnCu20_support"),
        _field_id("tasks.WP1.isolated_fragment_spin_candidate_count"),
        _field_id("tasks.WP1.summary_fragment_single_point_count"),
    ]
    selected_four = [candidate_ids[0], candidate_ids[1], candidate_ids[3], candidate_ids[5]]
    source = _write(tmp_path, _base(f'''
        [tasks.WP1]
        orientation_scope = "per_catalyst"
        isolated_fragment_spin_candidate_count = 6
        summary_fragment_single_point_count = 4

        [tasks.WP1.isolated_fragment_spin_candidates]
        Cu13 = [2, 4, 6]
        Cu20_support = [1, 3]
        SnCu20_support = [2]

        [[decision_records]]
        decision_id = "wp1-orientation-scope"
        decision = "tasks.WP1.orientation_scope"
        status = "confirmed"
        value = "per_catalyst"
        confirmed_by = "SYNTHETIC_TEST_OWNER"
        rationale = "SYNTHETIC_TEST: explicit scope choice"
        evidence_refs = ["{orientation_id}"]

        [[decision_records]]
        decision_id = "wp1-fragment-spin-retention"
        decision = "wp1_fragment_spin_count_resolution"
        status = "confirmed"
        value = "select_four_explicitly"
        selected_fragment_spin_candidates = {selected_four!r}
        confirmed_by = "SYNTHETIC_TEST_OWNER"
        rationale = "SYNTHETIC_TEST: explicitly select four from the detailed six, matching the current #165 profile summary"
        evidence_refs = {spin_evidence!r}
    '''))

    result = compile_v41_intake(source)
    manifest = result.manifest
    assert manifest["confirmed_resolutions"]["wp1_orientation_scope"] == "per_catalyst"
    assert manifest["confirmed_resolutions"]["wp1_fragment_spin_count_resolution"] == "select_four_explicitly"
    assert manifest["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"] == selected_four
    assert len(manifest["project_decision_records"]) == 1
    assert len(manifest["intake_decision_records"]) == 2
    assert {item["decision_id"] for item in manifest["intake_decision_records"]} == {
        "wp1-orientation-scope", "wp1-fragment-spin-retention"
    }
    # Preserve the #165 profile's four-job summary; do not import #148's six-job profile.
    assert manifest["profile_overlay"]["values"]["tasks"]["WP1"]["summary_fragment_single_point_count"] == 4
    assert manifest["compilation_status"] == "NEEDS_REVIEW"
    assert not any(
        item.get("code") in {"WP1_ORIENTATION_SCOPE_UNRESOLVED", "WP1_FRAGMENT_SPIN_COUNT_MISMATCH"}
        for item in manifest.get("diagnostics", [])
    )
    assert all(
        manifest["claims"][index]["status"] == "requires_confirmation"
        for index in range(len(manifest["claims"]))
    )


def test_template_pending_field_path_and_scalar_enum_contract(tmp_path):
    source = _write(tmp_path, _base("""
        [tasks.WP1]
        orientation_scope = "across_both_systems"

        [[pending_fields]]
        field_path = "tasks.WP1.orientation_scope"
        reason = "SYNTHETIC_TEST: owner decision pending"

        [[decision_records]]
        decision_id = "wp1-orientation-scope"
        decision = "tasks.WP1.orientation_scope"
        status = "pending"
        confirmed_by = ""
        rationale = ""
        evidence_refs = []
    """))
    # A pending override and a supplied value cannot contradict each other.
    with pytest.raises(V41IntakeCompilationError, match="both a value and an explicit pending_fields"):
        compile_v41_intake(source)

    pending_only = _write(tmp_path, _base("""
        [[pending_fields]]
        field_path = "tasks.WP1.orientation_scope"
        reason = "SYNTHETIC_TEST: pending by Owner request"
    """))
    pending_result = compile_v41_intake(pending_only)
    pending_scope = next(
        item for item in pending_result.manifest["unresolved_structured_fields"]
        if item["field"] == "tasks.WP1.orientation_scope"
    )
    assert pending_scope["field_path"] == "tasks.WP1.orientation_scope"

    source = _write(tmp_path, _base("""
        [tasks.WP1]
        orientation_scope = "across_both_systems"

        [[decision_records]]
        decision_id = "wp1-orientation-scope"
        decision = "tasks.WP1.orientation_scope"
        status = "pending"
        confirmed_by = ""
        rationale = ""
        evidence_refs = []
    """))
    result = compile_v41_intake(source)
    assert result.manifest["claims"]
    orientation_claim = next(
        item for item in result.manifest["claims"]
        if item["field"] == "tasks.WP1.orientation_scope"
    )
    assert orientation_claim["value"] == "across_both_systems"

    bad = _write(tmp_path, _base("""
        [tasks.WP1]
        orientation_scope = "neither"
    """))
    with pytest.raises(V41IntakeCompilationError, match="allowed values"):
        compile_v41_intake(bad)

    bad = _write(tmp_path, _base("""
        [tasks.WP1]
        orientation_scope = 2
    """))
    with pytest.raises(V41IntakeCompilationError, match="invalid type"):
        compile_v41_intake(bad)

    bad = _write(tmp_path, _base("""
        [tasks.WP1]
        orientation_scope = "per_catalyst"

        [[decision_records]]
        decision_id = "duplicate"
        decision = "tasks.WP1.orientation_scope"
        status = "pending"

        [[decision_records]]
        decision_id = "duplicate"
        decision = "tasks.WP1.orientation_scope"
        status = "pending"
    """))
    with pytest.raises(V41IntakeCompilationError, match="duplicate decision_id"):
        compile_v41_intake(bad)


def test_owner_intake_hands_off_to_existing_planner_inventory_and_selection_without_builders(tmp_path):
    source = _write(tmp_path, _base('''
        [project]
        scientific_role = "SYNTHETIC_TEST: candidate catalyst model"
        model_type = "FINITE_CLUSTER"

        [systems."Cu-20".cluster]
        formula = "Cu13"
        atom_count = 13
        multiplicities = [2, 4, 6]
    '''))
    manifest = compile_v41_intake(source).manifest
    manifest_sha = canonical_sha256(manifest)
    project_run_id = "synthetic-intake-run-001"
    planning_input = adapt_manifest_for_scientific_planning(
        manifest,
        project_id=PROJECT_ID,
        project_run_id=project_run_id,
        manifest_sha256=manifest_sha,
    )

    assert planning_input["provenance"]["source_type"] == "owner_intake"
    assert planning_input["provenance"]["frozen_docx_sha256"] is None
    assert planning_input["provenance"]["source_document_sha256"] == manifest["intake_source"]["sha256"]
    assert planning_input["evidence_refs"]
    assert all(ref["source_type"] == "owner_intake" for ref in planning_input["evidence_refs"])
    assert all(ref["locator"]["kind"] == "field" for ref in planning_input["evidence_refs"])

    recipe_result = plan_model_recipe_from_context(planning_input, capability_routes={})
    assert recipe_result["provenance"]["source_type"] == "owner_intake"
    assert recipe_result["provenance"]["source_document_sha256"] == manifest["intake_source"]["sha256"]
    assert not any(
        item.get("code") in {
            "PLANNING_INPUT_SCHEMA_UNSUPPORTED",
            "PLANNING_INPUT_IDENTITY_INCOMPLETE",
            "PLANNING_INPUT_EVIDENCE_INVALID",
        }
        for item in recipe_result.get("evidence_gaps", [])
    )

    profile = load_v41_profile()
    profile_path = Path(__file__).parents[1] / "projects" / "corr_dft_v4_1" / "project_profile.json"
    profile_sha = hashlib.sha256(profile_path.read_bytes()).hexdigest()
    inventory = build_structure_inventory(
        manifest,
        profile,
        planning_input,
        project_id=PROJECT_ID,
        project_run_id=project_run_id,
        manifest_sha256=manifest_sha,
        frozen_docx_sha256=None,
        source_document_sha256=manifest["intake_source"]["sha256"],
        source_type="owner_intake",
        profile_sha256=profile_sha,
        profile_source="SYNTHETIC_TEST: pinned v4.1 Profile",
        profile_path=str(profile_path),
        builder_routes={},
    )
    validate_structure_inventory(inventory)
    assert inventory["provenance"]["source_type"] == "owner_intake"
    assert inventory["provenance"]["frozen_docx_sha256"] is None
    assert inventory["provenance"]["source_document_sha256"] == manifest["intake_source"]["sha256"]
    assert inventory["target_count"] > 0

    selection = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST_OWNER",
        rationale="SYNTHETIC_TEST: exercise the existing scope-selection contract only",
        selection_revision=1,
    )
    validate_selection_record(selection, inventory, current_manifest_sha256=manifest_sha)
    assert selection["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"


def test_cli_compiles_partial_intake_and_reports_source_digest(tmp_path, capsys):
    source = _write(tmp_path, _base('''
        [project]
        scientific_role = "SYNTHETIC_TEST: CLI entrypoint smoke test"
    '''))
    output = tmp_path / "compiled_manifest.json"

    exit_code = pipeline_cli_main([
        "compile-v41-intake",
        str(source),
        "--output",
        str(output),
    ])

    assert exit_code == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    response = json.loads(capsys.readouterr().out)
    expected_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    assert payload["intake_source"]["source_type"] == "owner_intake"
    assert payload["intake_source"]["sha256"] == expected_sha
    assert payload["compilation_status"] == "NEEDS_REVIEW"
    assert response["valid"] is True
    assert response["source_type"] == "owner_intake"
    assert response["source_sha256"] == expected_sha
    assert response["pending_fields"] > 0


def test_cli_reports_invalid_intake_with_nonzero_exit_and_field_line(tmp_path, capsys):
    source = _write(tmp_path, _base('''
        [project]
        unknown_parameter = "SYNTHETIC_TEST"
    '''))
    output = tmp_path / "must_not_exist.json"

    exit_code = pipeline_cli_main([
        "compile-v41-intake",
        str(source),
        "--output",
        str(output),
    ])

    response = json.loads(capsys.readouterr().out)
    assert exit_code == 2
    assert response["valid"] is False
    assert "unknown Intake field 'project.unknown_parameter'" in response["error"]
    assert "line" in response["error"]
    assert not output.exists()


def test_unspecified_object_schema_is_preserved_as_pending_with_object_digest(tmp_path):
    source = _write(tmp_path, _base("""
        [model_recipe]
        parameters = { arbitrary_owner_key = "preserve-me" }
    """))
    result = compile_v41_intake(source)
    path = "model_recipe.parameters"
    unresolved = next(item for item in result.manifest["unresolved_structured_fields"] if item.get("field_path") == path)
    evidence = next(item for item in result.manifest["evidence"] if item.get("field_path") == path)
    assert unresolved["status"] == "pending"
    assert unresolved["schema_status"] == "unspecified_pending"
    assert unresolved["raw_value"] == {"arbitrary_owner_key": "preserve-me"}
    assert len(unresolved["object_sha256"]) == 64
    assert evidence["block_kind"] == "toml_object_pending_schema"
    assert evidence["object_sha256"] == unresolved["object_sha256"]
    assert not any(claim.get("field") == path for claim in result.manifest["claims"])


def test_confirmed_decision_requires_value_and_exact_owner_decision_key(tmp_path):
    missing_value = _write(tmp_path, _base("""
        [project]
        scientific_role = "owner source note"
        [tasks.WP1]
        orientation_scope = "per_catalyst"
        [[decision_records]]
        decision_id = "orientation-1"
        decision = "tasks.WP1.orientation_scope"
        status = "confirmed"
        confirmed_by = "owner"
        rationale = "explicit owner confirmation"
        evidence_refs = ["PLACEHOLDER"]
    """).replace("PLACEHOLDER", _field_id("project.scientific_role")))
    with pytest.raises(V41IntakeCompilationError, match="requires confirmed_by, rationale and evidence_refs"):
        compile_v41_intake(missing_value)

    wrong_key = _write(tmp_path, _base("""
        [project]
        scientific_role = "owner source note"
        [[decision_records]]
        decision_id = "bad-key"
        decision = "the owner said yes"
        status = "pending"
    """))
    with pytest.raises(V41IntakeCompilationError, match="unknown/non-owner field"):
        compile_v41_intake(wrong_key)


def test_decision_records_reject_unknown_evidence_and_duplicate_ids(tmp_path):
    unknown = _write(tmp_path, _base("""
        [project]
        scientific_role = "owner source note"
        [[decision_records]]
        decision_id = "decision-1"
        decision = "tasks.WP1.orientation_scope"
        status = "confirmed"
        value = "per_catalyst"
        confirmed_by = "owner"
        rationale = "explicit owner confirmation"
        evidence_refs = ["missing-evidence"]
    """))
    with pytest.raises(V41IntakeCompilationError, match="unknown IDs"):
        compile_v41_intake(unknown)

    duplicate = _write(tmp_path, _base("""
        [[decision_records]]
        decision_id = "same-id"
        decision = "tasks.WP1.orientation_scope"
        status = "pending"
        [[decision_records]]
        decision_id = "same-id"
        decision = "tasks.WP1.orientation_scope"
        status = "pending"
    """))
    with pytest.raises(V41IntakeCompilationError, match="duplicate decision_id"):
        compile_v41_intake(duplicate)


def test_non_resolving_orientation_scope_remains_pending(tmp_path):
    source = _write(tmp_path, _base("""
        [project]
        scientific_role = "owner source note"
        [tasks.WP1]
        orientation_scope = "across_both_systems"
        [[decision_records]]
        decision_id = "orientation-1"
        decision = "tasks.WP1.orientation_scope"
        status = "confirmed"
        value = "across_both_systems"
        confirmed_by = "owner"
        rationale = "owner selected aggregate scope"
        evidence_refs = ["FIELD_EVIDENCE"]
        [[decision_records]]
        decision_id = "spin-1"
        decision = "wp1_fragment_spin_count_resolution"
        status = "confirmed"
        value = "retain_all_six"
        selected_fragment_spin_candidates = ["Cu13:M2", "Cu13:M4", "Cu13:M6", "Cu20_support:M1", "Cu20_support:M3", "SnCu20_support:M2"]
        confirmed_by = "owner"
        rationale = "retain the approved six candidates"
        evidence_refs = ["FIELD_EVIDENCE"]
    """).replace("FIELD_EVIDENCE", _field_id("project.scientific_role")))
    result = compile_v41_intake(source)
    assert result.manifest["compilation_status"] == "NEEDS_REVIEW"
    assert not result.manifest.get("project_decision_records")


def test_checked_in_template_cli_manifest_roundtrip_and_real_adapter_handoff(tmp_path, capsys):
    import tomllib

    template = Path(__file__).parents[1] / "projects" / "corr_dft_v4_1" / "intake_template.toml"
    raw = template.read_text(encoding="utf-8")
    parsed = tomllib.loads(raw)
    assert parsed["project_id"] == PROJECT_ID
    expected_source_sha = hashlib.sha256(template.read_bytes()).hexdigest()
    output = tmp_path / "checked_in_template_manifest.json"
    exit_code = pipeline_cli_main(["compile-v41-intake", str(template), "--output", str(output)])
    response = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert response["valid"] is True
    manifest = json.loads(output.read_text(encoding="utf-8"))
    assert manifest["intake_source"]["source_type"] == "owner_intake"
    assert manifest["intake_source"]["sha256"] == expected_source_sha
    assert manifest["compilation_status"] == "NEEDS_REVIEW"
    expected_identity_values = {
        "systems.Cu-20.system_id": ("Cu-20", "Cu-20"),
        "systems.SnCu-20.system_id": ("SnCu-20", "SnCu-20"),
    }
    claims_by_field = {item["field"]: item for item in manifest["claims"]}
    assert set(claims_by_field) == {
        "project_id", "intake_schema_version", *expected_identity_values
    }
    for field, (system_id, expected_value) in expected_identity_values.items():
        claim = claims_by_field[field]
        assert claim["value"] == expected_value
        assert claim["source_type"] == "owner_intake"
        assert claim["source_sha256"] == expected_source_sha
        assert claim["context"] == {"system_id": system_id}
        assert "model_id" not in claim["context"]
        evidence = next(
            item for item in manifest["evidence"]
            if item["evidence_id"] == claim["evidence_id"]
        )
        assert evidence["field_path"] == field
        assert evidence["parsed_value"] == expected_value
        assert evidence["source_type"] == "owner_intake"
        assert evidence["source_sha256"] == expected_source_sha
        assert evidence["source"] == claim["source"]
        assert evidence["source"]["line"] > 0
        assert evidence["source"]["record"] == (
            f"line={evidence['source']['line']};field={field}"
        )
    assert manifest["unresolved_structured_fields"]
    assert all(item.get("field_path") == item.get("field") for item in manifest["unresolved_structured_fields"])

    roundtrip = tmp_path / "roundtrip_manifest.json"
    roundtrip.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    loaded = json.loads(roundtrip.read_text(encoding="utf-8"))
    assert canonical_sha256(loaded) == canonical_sha256(manifest)
    assert loaded["intake_source"]["sha256"] == expected_source_sha

    manifest_sha = canonical_sha256(loaded)
    run_id = "checked-in-template-handoff"
    planning_input = adapt_manifest_for_scientific_planning(
        loaded, project_id=PROJECT_ID, project_run_id=run_id, manifest_sha256=manifest_sha,
    )
    assert planning_input["provenance"]["source_type"] == "owner_intake"
    assert planning_input["provenance"]["source_document_sha256"] == expected_source_sha
    planning_system_claims = {
        item["source_field"]: item
        for item in planning_input["systems"]
        if item.get("source_field") in expected_identity_values
    }
    assert set(planning_system_claims) == set(expected_identity_values)
    evidence_refs_by_id = {
        item["evidence_id"]: item for item in planning_input["evidence_refs"]
    }
    for field, (system_id, expected_value) in expected_identity_values.items():
        claim = claims_by_field[field]
        record = planning_system_claims[field]
        assert record["raw_value"] == expected_value
        assert record["source_context"] == {"system_id": system_id}
        ref = evidence_refs_by_id[claim["evidence_id"]]
        assert ref["source_type"] == "owner_intake"
        assert ref["source_sha256"] == expected_source_sha
        assert ref["locator"]["kind"] == "field"
        assert ref["locator"]["value"] == f"{field}@line={claim['source']['line']}"
    recipe_result = plan_model_recipe_from_context(planning_input, capability_routes={})
    assert recipe_result["status"] in {"BLOCKED", "DECISION_REQUIRED", "TOOL_UNAVAILABLE", "IMPLEMENTATION_GAP"}
    assert not any(item.get("code") == "PLANNING_INPUT_SCHEMA_UNSUPPORTED" for item in recipe_result.get("evidence_gaps", []))

    profile = load_v41_profile()
    profile_path = Path(__file__).parents[1] / "projects" / "corr_dft_v4_1" / "project_profile.json"
    profile_sha = hashlib.sha256(profile_path.read_bytes()).hexdigest()
    inventory = build_structure_inventory(
        loaded, profile, planning_input, project_id=PROJECT_ID, project_run_id=run_id,
        manifest_sha256=manifest_sha, frozen_docx_sha256=None,
        source_document_sha256=expected_source_sha, source_type="owner_intake",
        profile_sha256=profile_sha, profile_source="checked-in v4.1 Profile",
        profile_path=str(profile_path), builder_routes={},
    )
    validate_structure_inventory(inventory)
    selection = create_selection_record(
        inventory, mode="ALL", selected_by="INTEGRATION_TEST_OWNER",
        rationale="Record scope selection only; this does not grant scientific approval.",
        selection_revision=1,
    )
    validate_selection_record(selection, inventory, current_manifest_sha256=manifest_sha)
    assert selection["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"



def test_project_pipeline_owner_intake_preserves_toml_identity_through_inventory_selection_and_planner(tmp_path):
    source = _write(tmp_path, _base("""
        [project]
        scientific_role = "SYNTHETIC_TEST: candidate model for planning handoff"

        [systems."Cu-20".cluster]
        formula = "Cu13"
        atom_count = 13
        multiplicities = [2, 4, 6]
    """))
    compilation = compile_v41_intake(source)
    intake_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        started = pipeline.start_from_compilation(
            source,
            project_id=PROJECT_ID,
            compilation=compilation,
            compiler="corr_dft_v4_1_intake",
        )
        run_id = started["project_run_id"]
        run_root = pipeline._run_root(run_id)
        manifest = pipeline.lifecycle.manifest(run_id)
        ingest_outputs = pipeline.lifecycle.stage(run_id, "DOCX_INGEST")["outputs"]

        # New Owner Intake Runs use a type-specific path key, never source_docx.
        assert ingest_outputs["source_intake"]
        assert "source_docx" not in ingest_outputs
        retained_toml = Path(ingest_outputs["source_intake"])
        assert hashlib.sha256(retained_toml.read_bytes()).hexdigest() == intake_sha

        with patch("pipeline_contracts.model_plugins.structure.plugin_routes", return_value={}):
            generated = pipeline.build_structure_inventory(run_id)

            # Selection recomputes Inventory through the same production entry;
            # The private failing Run predates source_intake and retained its
            # TOML under the historical source_docx key. Simulate that exact
            # Stage output before Selection to exercise backwards compatibility.
            pipeline.lifecycle.transition(
                run_id,
                "DOCX_INGEST",
                "COMPLETED",
                outputs={
                    "source_docx": str(retained_toml),
                    "source_sha256": intake_sha,
                    "source_size_bytes": retained_toml.stat().st_size,
                },
            )
            selected = pipeline.select_structure_targets(
                run_id,
                mode="ALL",
                selected_by="SYNTHETIC_TEST_OWNER",
                rationale="SYNTHETIC_TEST: validate the source-preserving selection handoff",
                expected_inventory_sha256=generated["inventory_sha256"],
            )

        inventory = generated["inventory"]
        task1_path = Path(generated["task1_planning_input_path"])
        task1 = json.loads(task1_path.read_text(encoding="utf-8"))
        manifest_sha = hashlib.sha256((run_root / "manifest.json").read_bytes()).hexdigest()

        assert task1["schema_version"] == "manifest-planning-input/v1"
        assert task1["project"] == {
            "project_id": PROJECT_ID,
            "project_run_id": run_id,
            "manifest_project_id": PROJECT_ID,
        }
        assert task1["provenance"]["manifest_sha256"] == manifest_sha
        assert task1["provenance"]["source_type"] == "owner_intake"
        assert task1["provenance"]["source_document_sha256"] == intake_sha
        assert task1["provenance"]["frozen_docx_sha256"] is None
        assert task1["provenance"]["intake_source"]["sha256"] == intake_sha

        refs = task1["evidence_refs"]
        assert refs
        assert all(item["source_type"] == "owner_intake" for item in refs)
        assert all(item["source_sha256"] == intake_sha for item in refs)
        assert any(
            item["locator"]["kind"] == "field"
            and item["locator"]["value"].startswith("systems.Cu-20.cluster.formula@line=")
            for item in refs
        )

        # Project Profile provenance remains separate from owner Claims.
        profile_entry = next(
            item for item in task1["unresolved_or_unmapped"]
            if item["source_manifest_path"] == "profile_overlay"
        )
        assert profile_entry["raw_value"] == manifest["profile_overlay"]
        assert profile_entry["evidence_ids"] == []
        assert all(item.get("source_type") == "owner_intake" for item in manifest["claims"])

        assert inventory["project_id"] == PROJECT_ID
        assert inventory["project_run_id"] == run_id
        assert inventory["provenance"]["manifest_sha256"] == manifest_sha
        assert inventory["provenance"]["source_type"] == "owner_intake"
        assert inventory["provenance"]["source_document_sha256"] == intake_sha
        assert inventory["provenance"]["frozen_docx_sha256"] is None
        assert inventory["provenance"]["task1_planning_input_sha256"] == canonical_sha256(task1)
        assert inventory["target_count"] > 0
        assert inventory["provenance"]["project_profile_sha256"] == canonical_sha256(
            manifest["profile_overlay"]["values"]
        )

        validated = pipeline.validate_structure_selection(run_id)
        assert selected["builder_invoked"] is False
        assert selected["artifact_registered"] is False
        assert validated["selection"]["project_run_id"] == run_id
        assert validated["selection"]["manifest_sha256"] == manifest_sha
        assert validated["inventory"]["provenance"]["source_type"] == "owner_intake"

        # Use the exact persisted Task 1 output with the production Task 2 Planner.
        recipe_result = plan_model_recipe_from_context(task1, capability_routes={})
        assert recipe_result["status"] in {
            "BLOCKED", "DECISION_REQUIRED", "TOOL_UNAVAILABLE", "IMPLEMENTATION_GAP",
        }
        assert recipe_result["provenance"]["source_type"] == "owner_intake"
        assert recipe_result["provenance"]["source_document_sha256"] == intake_sha
        assert not any(
            item.get("code") in {
                "PLANNING_INPUT_SCHEMA_UNSUPPORTED",
                "PLANNING_INPUT_IDENTITY_INCOMPLETE",
                "PLANNING_INPUT_EVIDENCE_INVALID",
            }
            for item in recipe_result.get("evidence_gaps", [])
        )
        assert pipeline.lifecycle.stage(run_id, "MODEL_GENERATE")["status"] == "PENDING"
        assert pipeline.store._db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0
    finally:
        pipeline.close()


def _start_synthetic_owner_intake_run(tmp_path):
    source = _write(tmp_path, _base("""
        [project]
        scientific_role = "SYNTHETIC_TEST_ONLY: source identity regression fixture"
        model_type = "FINITE_CLUSTER"

        [systems."Cu-20".cluster]
        formula = "Cu13"
        atom_count = 13
        multiplicities = [2, 4, 6]
    """))
    compilation = compile_v41_intake(source)
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    started = pipeline.start_from_compilation(
        source,
        project_id=PROJECT_ID,
        compilation=compilation,
        compiler="corr_dft_v4_1_intake",
    )
    return pipeline, source, started["project_run_id"]


def test_owner_intake_source_byte_change_invalidates_existing_selection(tmp_path):
    pipeline, _source, run_id = _start_synthetic_owner_intake_run(tmp_path)
    try:
        with patch("pipeline_contracts.model_plugins.structure.plugin_routes", return_value={}):
            inventory = pipeline.build_structure_inventory(run_id)
            selected = pipeline.select_structure_targets(
                run_id,
                mode="ALL",
                selected_by="SYNTHETIC_TEST_OWNER",
                rationale="SYNTHETIC_TEST_ONLY: verify fail-closed source identity revalidation",
                expected_inventory_sha256=inventory["inventory_sha256"],
            )
        assert selected["builder_invoked"] is False
        assert selected["artifact_registered"] is False

        stage = pipeline.lifecycle.stage(run_id, "DOCX_INGEST")
        retained = Path(stage["outputs"]["source_intake"])
        retained.write_bytes(retained.read_bytes() + b"\\n# SYNTHETIC_TEST_ONLY tamper\\n")

        with pytest.raises(ValueError, match="retained Owner Intake TOML bytes do not match"):
            pipeline.validate_structure_selection(run_id)
    finally:
        pipeline.close()


def test_owner_intake_rejects_renamed_retained_toml_even_when_bytes_match(tmp_path):
    pipeline, _source, run_id = _start_synthetic_owner_intake_run(tmp_path)
    try:
        stage = pipeline.lifecycle.stage(run_id, "DOCX_INGEST")
        outputs = dict(stage["outputs"])
        original = Path(outputs["source_intake"])
        renamed = original.with_name("SYNTHETIC_TEST_ONLY-renamed.toml")
        renamed.write_bytes(original.read_bytes())
        outputs["source_intake"] = str(renamed)
        pipeline.lifecycle.transition(
            run_id, "DOCX_INGEST", "COMPLETED", outputs=outputs,
        )

        with patch("pipeline_contracts.model_plugins.structure.plugin_routes", return_value={}):
            with pytest.raises(ValueError, match="file name does not match Manifest.intake_source.file_name"):
                pipeline.build_structure_inventory(run_id)
    finally:
        pipeline.close()


def test_issue166_synthetic_complete_inputs_use_registered_finite_cluster_builder(tmp_path):
    pytest.importorskip("ase")
    from ase.io import read
    from pipeline_contracts.model_plugins.structure import materialize_operation_parameters
    from pipeline_contracts.model_plugins.structure.adapters import build_finite_metal_cluster

    # Deliberately synthetic software-conformance values. They are not CORR
    # scientific inputs, source claims, lattice evidence, or an approval.
    synthetic_parameters = {
        "shape": "icosahedron",
        "element": "Cu",
        "number_of_shells": 2,
        "composition": {"Cu": 13},
        "lattice_constant_angstrom": 3.615,
    }
    materialized = materialize_operation_parameters(
        "build_finite_metal_cluster",
        synthetic_parameters,
        {},
        descriptor_version="1.0.2",
    )
    assert materialized["status"] == "READY", materialized
    assert materialized["operation_descriptor_ref"]["descriptor_version"] == "1.0.2"
    assert materialized["parameter_sources"]["vacuum_padding_per_side_angstrom"][0]["source_kind"] == "OPERATION_DEFAULT"

    output = tmp_path / "SYNTHETIC_TEST_ONLY-finite-cluster.extxyz"
    owner_sha = hashlib.sha256(b"SYNTHETIC_TEST_ONLY finite-cluster Owner construction approval").hexdigest()
    project_id = "SYNTHETIC_TEST_ONLY_PROJECT"
    project_run_id = "SYNTHETIC_TEST_ONLY_RUN"
    target_id = "SYNTHETIC_TEST_ONLY_TARGET"
    decision_id = "SYNTHETIC_TEST_ONLY_OWNER_DECISION"
    step_id = "SYNTHETIC_TEST_ONLY-cluster"

    def owner_record(subject, selected_value, suffix):
        return {
            "decision_id": f"{decision_id}-{suffix}",
            "subject": subject,
            "status": "APPROVED_BY_USER",
            "selected_value": selected_value,
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "owner_identity": "SYNTHETIC_TEST_ONLY_OWNER",
            "owner_authority": "PROJECT_OWNER",
            "requires_user_approval": False,
            "applicable_scope": target_id,
            "approval_ref": {
                "object_type": "LifecycleOwnerDecisionRecord",
                "object_id": f"{decision_id}-{suffix}",
                "schema_version": "1.0.0",
                "sha256": hashlib.sha256(f"{subject}|{suffix}".encode("utf-8")).hexdigest(),
            },
        }

    mode = owner_record(
        "model_recipe.construction_mode", "OWNER_APPROVED_BUILDER_GENERATION", "construction-mode"
    )
    mode["decision_id"] = decision_id
    mode["approval_ref"] = {
        "object_type": "LifecycleOwnerDecisionRecord",
        "object_id": decision_id,
        "schema_version": "1.0.0",
        "sha256": owner_sha,
    }
    decisions = [mode]
    source_rows = []
    for name, value in materialized["parameters"].items():
        if name in materialized["parameter_sources"]:
            # The vacuum value is materialized from the pinned descriptor default.
            source_rows.extend(materialized["parameter_sources"][name])
            continue
        record = owner_record(f"model_recipe.construction_steps.parameters.{name}", value, name)
        decisions.append(record)
        source_rows.append({
            "parameter_path": name,
            "source_kind": "APPROVED_DECISION",
            "decision_id": record["decision_id"],
            "value_sha256": canonical_sha256(value),
        })
    recipe = {
        "schema_version": "1.0.0",
        "recipe_id": "SYNTHETIC_TEST_ONLY-finite-cluster-recipe",
        "model_type": "FINITE_CLUSTER",
        "composition": dict(synthetic_parameters["composition"]),
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "construction_steps": [{
            "step_id": step_id,
            "operation_id": "build_finite_metal_cluster",
            "parameters": dict(materialized["parameters"]),
            "parameter_sources": source_rows,
            "operation_descriptor_ref": dict(materialized["operation_descriptor_ref"]),
        }],
        "decision_records": decisions,
        "source_evidence_refs": [],
    }
    # The generic Builder only accepts an exact frozen ModelRecipe envelope with
    # per-parameter source provenance; a bare Owner receipt is not sufficient.
    builder_request = {
        **materialized["parameters"],
        "project_id": project_id,
        "project_run_id": project_run_id,
        "target_id": target_id,
        "composition": dict(recipe["composition"]),
        "model_recipe": recipe,
        "model_recipe_sha256": canonical_sha256(recipe),
        "construction_parameters": dict(materialized["parameters"]),
        "construction_parameters_sha256": canonical_sha256(materialized["parameters"]),
        "construction_parameter_sources": source_rows,
        "construction_parameter_sources_sha256": canonical_sha256(source_rows),
        "operation_descriptor_ref": dict(materialized["operation_descriptor_ref"]),
        "construction_step_id": step_id,
        "owner_construction_decision": {
            "decision_id": mode["decision_id"],
            "subject": mode["subject"],
            "selected_value": mode["selected_value"],
            "project_id": project_id,
            "project_run_id": project_run_id,
            "target_id": target_id,
            "owner_identity": mode["owner_identity"],
            "owner_authority": mode["owner_authority"],
            "requires_user_approval": False,
            "decision_sha256": owner_sha,
            "approval_ref": dict(mode["approval_ref"]),
        },
    }
    result = build_finite_metal_cluster(builder_request, output_path=output)
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["validation"]["readback"] == "PASS"
    assert output.is_file()

    atoms = read(str(output), format="extxyz")
    assert len(atoms) == result["provenance"]["atom_count"]
    assert len(atoms) > 0
    assert set(atoms.get_chemical_symbols()) == {"Cu"}
    assert result["provenance"]["output_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert result["structure"]["metadata"]["scientific_approval"] is False


def test_owner_intake_project_run_reaches_finite_cluster_candidate_planner_after_selection(tmp_path):
    pytest.importorskip(
        "pymatgen.core",
        reason="strict finite-cluster composition parsing is verified in the finite-cluster ModelRecipe CI environment",
    )
    import json

    from pipeline_contracts.model_plugins.structure import plugin_routes
    from pipeline_contracts.scientific_planning.planning_orchestrator import (
        prepare_manifest_model_planning,
    )

    source = _write(tmp_path, _base(f'''
        [project]
        scientific_role = "SYNTHETIC_TEST_ONLY: isolated cluster candidate-planning fixture"

        [model_recipe]
        model_type = "FINITE_CLUSTER"

        [systems."Cu-20".cluster]
        formula = "Cu13"
        atom_count = 13
        multiplicities = [2, 4, 6]

        [[decision_records]]
        decision_id = "synthetic-finite-cluster-model-family"
        decision = "model_recipe.model_type"
        status = "confirmed"
        value = "FINITE_CLUSTER"
        confirmed_by = "SYNTHETIC_TEST_OWNER"
        rationale = "SYNTHETIC_TEST_ONLY: exercise the registered FINITE_CLUSTER planning route"
        evidence_refs = ["{_field_id("model_recipe.model_type")}"]

        [[decision_records]]
        decision_id = "synthetic-finite-cluster-role"
        decision = "project.scientific_role"
        status = "confirmed"
        value = "SYNTHETIC_TEST_ONLY: isolated cluster candidate-planning fixture"
        confirmed_by = "SYNTHETIC_TEST_OWNER"
        rationale = "SYNTHETIC_TEST_ONLY: explicit test purpose only"
        evidence_refs = ["{_field_id("project.scientific_role")}"]
    '''))
    def synthetic_semantic_transport(request):
        # Test-only deterministic semantic proposal. The real ComponentPlan
        # compiler still validates schema, selected-target EvidenceRefs and
        # registered operations; this does not claim LLM semantic reasoning.
        payload = json.loads(request["user_payload"])
        selected_ids = set(payload["structure_selection"]["selected_target_ids"])
        target = payload["structure_inventory"]["selected_target"]
        assert target["target_id"] in selected_ids, target
        formula_ref = next(
            item for item in target["source_evidence_refs"]
            if item["locator"]["kind"] == "field"
            and item["locator"]["value"].startswith("systems.Cu-20.cluster.formula@line=")
        )
        operation_ids = payload["available_operation_ids"]
        assert "build_finite_metal_cluster" in operation_ids, operation_ids
        return {
            "component_roles": [{
                "role": "isolated_cluster_component",
                "description": "SYNTHETIC_TEST_ONLY: selected Cu13 cluster component",
                "evidence_ids": [formula_ref["evidence_id"]],
            }],
            "topology_intent": None,
            "topology_evidence_ids": [],
            "allowed_operation_intents": ["build_finite_metal_cluster"],
            "candidate_requests": [{
                "operation_id": "build_finite_metal_cluster",
                "intent": "SYNTHETIC_TEST_ONLY: plan an unselected candidate set from the explicit cluster formula",
                "parameter_paths": ["systems.Cu-20.cluster.formula"],
                "evidence_ids": [formula_ref["evidence_id"]],
            }],
            "constraints": [],
            "uncertainty_slots": [{
                "field_path": "cluster.shape",
                "status": "MISSING",
                "reason": "SYNTHETIC_TEST_ONLY: keep cluster shape unresolved",
                "evidence_ids": [],
                "required_to_proceed": False,
            }],
            "decision_record_refs": [],
        }

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        compilation = compile_v41_intake(source)
        started = pipeline.start_from_compilation(
            source,
            project_id=PROJECT_ID,
            compilation=compilation,
            compiler="corr_dft_v4_1_intake",
        )
        run_id = started["project_run_id"]

        inventory_result = pipeline.build_structure_inventory(run_id)
        inventory = inventory_result["inventory"]
        targets = [
            item for item in inventory["targets"]
            if item.get("model_family") == "FINITE_CLUSTER"
            and item.get("name", "").casefold() == "cluster"
            and item.get("role") == "isolated_fragment"
        ]
        assert len(targets) == 1, inventory["targets"]
        target = targets[0]
        assert _field_id("systems.Cu-20.cluster.formula") in target["source_evidence_ids"]

        selection_result = pipeline.select_structure_targets(
            run_id,
            mode="SPECIFIED",
            target_ids=[target["target_id"]],
            selected_by="SYNTHETIC_TEST_OWNER",
            rationale="SYNTHETIC_TEST_ONLY: select the exact Cu-20 cluster target for candidate planning",
            expected_inventory_sha256=inventory_result["inventory_sha256"],
        )
        assert selection_result["builder_invoked"] is False
        assert selection_result["artifact_registered"] is False

        result = prepare_manifest_model_planning(
            pipeline,
            run_id,
            capability_routes=plugin_routes(),
            semantic_transport=synthetic_semantic_transport,
        )
        planner = result["model_recipe_planner_result"]
        planning_input = result["planning_input"]
        original_model_type_claim = next(
            item for item in compilation.manifest["claims"]
            if item.get("field") == "model_recipe.model_type"
        )
        assert original_model_type_claim["status"] == "requires_confirmation"
        decision_record = next(
            item for item in planning_input["model_requirements"]
            if item.get("record_kind") == "owner_decision_record"
            and item.get("field_path") == "model_recipe.model_type"
        )
        assert decision_record["claim_status"] == "confirmed"
        assert decision_record["evidence_ids"] == [_field_id("model_recipe.model_type")]
        assert planner["model_recipe"]["model_type"] == "FINITE_CLUSTER"
        candidate_pipeline = planner["candidate_pipeline_result"]
        assert isinstance(candidate_pipeline, dict), planner
        for blocker in (planner.get("component_plan_result") or {}).get("blockers") or []:
            if blocker.get("code") == "SEMANTIC_INPUT_TOO_LARGE":
                print("SEMANTIC_INPUT_SIZE_DIAGNOSTICS=" + json.dumps(blocker.get("details", {}), sort_keys=True))
        assert planner["provenance"]["source_type"] == "owner_intake"
        assert planner["provenance"]["frozen_docx_sha256"] is None
        assert result["status"] == "PLANNABLE_WITH_UNRESOLVED_CANDIDATES"
        assert candidate_pipeline["status"] == "CANDIDATES_READY_SHAPE_UNRESOLVED"
        assert candidate_pipeline["lattice_reference_input"] is None
        assert candidate_pipeline["lattice_reference_result"]["status"] != "RESOLVED"
        candidate_set = candidate_pipeline["candidate_set"]
        assert candidate_set["shape_resolution"]["explicit_shape"] is None
        assert candidate_set["shape_resolution"]["selected_candidate_ids"] == []
        assert candidate_set["shape_resolution"]["selection_status"] == "NOT_SELECTED"
        assert candidate_set["scientific_approval"] is False
        assert candidate_set["geometry_candidates"]
        assert all(
            item["count_probe"]["coordinates_exported"] is False
            for item in candidate_set["geometry_candidates"]
        )
        assert candidate_pipeline["status"] not in {
            "NOT_RUN_COMPONENT_PLAN_UNAVAILABLE",
            "FINITE_CLUSTER_PLANNING_ADAPTER_UNAVAILABLE",
        }, {
            "candidate_pipeline": candidate_pipeline,
            "component_plan_result": planner.get("component_plan_result"),
        }
        composition = candidate_pipeline["composition_record"]
        assert composition["status"] == "PARSED"
        assert composition["normalized_composition"] == {"Cu": 13}
        assert composition["source_evidence_ref"]["source_type"] == "owner_intake"
        assert composition["source_evidence_ref"]["source_sha256"] == compilation.manifest["intake_source"]["sha256"]
        assert candidate_pipeline["candidate_selection"] == "NOT_SELECTED"
        assert candidate_pipeline["execution_status"] == "NOT_EXECUTED"
        assert candidate_pipeline["geometry_status"] == "NOT_GENERATED"
        assert candidate_pipeline["scientific_approval"] is False
        assert candidate_pipeline["artifact_registration"] == "NOT_PERFORMED"
        assert result["candidate_set_sidecar_ref"] is not None
        assert planner["semantic_provider"]["status"] == "AVAILABLE"
        assert planner["semantic_provider"]["kind"] == "INJECTED"
        assert planner["component_plan_result"]["provider"]["kind"] == "INJECTED"
    finally:
        pipeline.close()
