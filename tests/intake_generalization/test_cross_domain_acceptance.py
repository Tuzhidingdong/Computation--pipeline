"""Cross-domain Intake acceptance characterization.

The CORR checks characterize the immutable PR #125 candidate. The generic tests
are isolated and skip only while the #129/#130 public APIs are absent from that
pinned candidate. They become active as soon as those modules land.
No test runs a solver, Builder, Calculator, DFT, HPC job, Approval, or Freeze.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import textwrap
from zipfile import ZipFile

import pytest

from pipeline_contracts.cli import main as pipeline_cli_main
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
from pipeline_contracts.scientific_planning.model_recipe_planner import plan_model_recipe_from_context
from pipeline_contracts.scientific_planning.structure_inventory import (
    build_structure_inventory, create_selection_record,
    validate_selection_record, validate_structure_inventory,
)
from projects.corr_dft_v4_1.intake_compiler import V41IntakeCompilationError, compile_v41_intake
from projects.corr_dft_v4_1.plan_compiler import compile_v41_docx
from projects.corr_dft_v4_1.plan_rules import load_v41_profile


ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "intake_generalization"
SYNTHETIC = FIXTURES / "synthetic_scalar_grid"
CORR_CATALOG = ROOT / "projects" / "corr_dft_v4_1" / "intake_field_catalog.json"
CORR_TEMPLATE = ROOT / "projects" / "corr_dft_v4_1" / "intake_template.toml"
CORR_PROFILE = ROOT / "projects" / "corr_dft_v4_1" / "project_profile.json"
CORR_PROJECT_ID = "corr_dft_v4_1"
CORR_INTAKE_VERSION = "1.0.0"


def _write(tmp_path: Path, body: str, name: str = "owner_intake.toml") -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return path


def _corr_base(body: str = "") -> str:
    return (
        f'project_id = "{CORR_PROJECT_ID}"\n'
        f'intake_schema_version = "{CORR_INTAKE_VERSION}"\n'
        + textwrap.dedent(body).lstrip()
    )


def _field_evidence_id(path: str) -> str:
    suffix = hashlib.sha256(f"{CORR_PROJECT_ID}:{path}".encode("utf-8")).hexdigest()[:20]
    return f"intake-field-{suffix}"


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_synthetic_docx(path: Path) -> None:
    xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>SYNTHETIC_TEST: empty legacy DOCX input</w:t></w:r></w:p>'
        '</w:body></w:document>'
    )
    with ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)


def test_corr_catalog_matches_exact_190_path_type_scope_snapshot():
    catalog = _read_json(CORR_CATALOG)
    baseline = _read_json(FIXTURES / "corr_v41_catalog_baseline.json")
    fields = [{
        "path": item["path"], "type": item["type"], "unit": item.get("unit"),
        "allowed_values": item.get("allowed_values"),
        "scope_dimensions": item.get("scope_dimensions", []),
        "applicability": item.get("applicability", []), "stage": item.get("stage"),
        "missing_behavior": item.get("missing_behavior"),
        "owner_confirmation_required": item.get("owner_confirmation_required"),
    } for item in catalog["fields"]]
    assert catalog["project_id"] == baseline["project_id"] == CORR_PROJECT_ID
    assert catalog["catalog_schema_version"] == baseline["catalog_schema_version"]
    assert catalog["intake_schema_version"] == baseline["intake_schema_version"]
    assert len(fields) == baseline["field_count"] == 190
    assert sorted(fields, key=lambda item: item["path"]) == baseline["fields"]
    assert catalog["object_schema_audit"] == baseline["object_schema_audit"] == {
        "audited_object_field_count": 41,
        "supported_schema_count": 0,
        "unspecified_pending_count": 41,
        "policy": (
            "Unspecified object shapes retain source lineage and canonical object SHA-256, "
            "but are excluded from validated Intake claims and remain pending."
        ),
    }
    assert [item["path"] for item in baseline["fields"] if item["type"] == "object"] == baseline["object_field_paths"]
    assert baseline["type_counts"] == {
        "boolean": 12, "integer": 54, "integer_array": 11, "number": 11,
        "object": 41, "string": 40, "string_array": 21,
    }
    assert baseline["scope_dimension_counts"] == {
        '["model_id"]': 3, '["system_id","model_id"]': 92,
        '["work_package"]': 56, "[]": 39,
    }


def test_synthetic_second_pack_is_structurally_non_corr_and_conspicuously_synthetic():
    import tomllib

    schema_text = (SYNTHETIC / "schema_pack.json").read_text(encoding="utf-8")
    intake_text = (SYNTHETIC / "owner_intake.toml").read_text(encoding="utf-8")
    profile_text = (SYNTHETIC / "project_profile.json").read_text(encoding="utf-8")
    pack = json.loads(schema_text)
    paths = {item["field_path"] for item in pack["fields"]}
    parsed_intake = tomllib.loads(intake_text)
    forbidden = ("Cu-20", "SnCu-20", "WP1", "retain_all_six", "fragment_spin", "corr_dft_v4_1")
    combined = schema_text + intake_text + profile_text
    assert all(token.casefold() not in combined.casefold() for token in forbidden)
    assert paths == {
        "task.kind", "task.label", "task.review_note", "task.required_checkpoint",
        "task.profile_tag", "grid.shape", "grid.axis_labels", "grid.unit",
        "execution.mode", "outputs.formats",
    }
    assert all(not any(part in path.casefold() for part in ("system", "model_recipe", "tasks.wp")) for path in paths)
    assert "profile_tag" not in parsed_intake["task"]
    assert parsed_intake["execution"]["mode"] == "metadata_only"
    assert "SYNTHETIC_TEST" in schema_text and "SYNTHETIC_TEST" in intake_text
    assert pack["schema_pack_id"] == "synthetic.scalar_grid_metadata"


def test_corr_template_keeps_top_level_identity_and_two_system_scopes():
    import tomllib

    data = tomllib.loads(CORR_TEMPLATE.read_text(encoding="utf-8"))
    assert data["project_id"] == CORR_PROJECT_ID
    assert data["intake_schema_version"] == CORR_INTAKE_VERSION
    assert data["systems"]["Cu-20"]["system_id"] == "Cu-20"
    assert data["systems"]["SnCu-20"]["system_id"] == "SnCu-20"
    assert set(data["systems"]) == {"Cu-20", "SnCu-20"}
    assert set(data["tasks"]) == {"unscoped", "WP1", "WP2", "WP3", "WP4", "WP5"}


def test_owner_intake_evidence_retains_exact_sha_line_locator_and_scope(tmp_path):
    source = _write(tmp_path, _corr_base("""
        [project]
        scientific_role = "SYNTHETIC_TEST: owner note for scope locator QA"

        [systems."Cu-20"]
        system_id = "Cu-20"
    """))
    expected_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest = compile_v41_intake(source).manifest
    evidence = {item["field_path"]: item for item in manifest["evidence"]}
    claims = {item["field"]: item for item in manifest["claims"]}
    for path, expected_line in (
        ("project.scientific_role", 4), ("systems.Cu-20.system_id", 7),
    ):
        item = evidence[path]
        assert item["source_type"] == "owner_intake"
        assert item["source_sha256"] == expected_sha
        assert item["source"]["file"] == source.name
        assert item["source"]["line"] == expected_line
        assert item["source"]["record"] == f"line={expected_line};field={path}"
        assert claims[path]["source_sha256"] == expected_sha
    assert claims["systems.Cu-20.system_id"]["context"] == {"system_id": "Cu-20"}


def test_profile_only_values_do_not_become_owner_intake_claims(tmp_path):
    source = _write(tmp_path, _corr_base())
    manifest = compile_v41_intake(source).manifest
    owner_claim_paths = {item["field"] for item in manifest["claims"]}
    target = next(item for item in manifest["profile_reconciliation"] if item["field"] == "method.cutoff_ry")
    assert target["profile_value"] is not None
    assert target["status"] == "profile_only"
    assert "method.cutoff_ry" not in owner_claim_paths
    assert manifest["profile_field_provenance"]["method.cutoff_ry"]["source_kind"] == "profile"
    assert manifest["profile_field_provenance"]["method.cutoff_ry"]["evidence_ids"] == []
    assert manifest["field_provenance"]["method.cutoff_ry"]["source_kind"] == "owner_intake_pending"
    assert manifest["field_provenance"]["method.cutoff_ry"]["evidence_ids"] == []


def test_pending_conflict_and_decision_record_axes_remain_independent(tmp_path):
    source = _write(tmp_path, _corr_base("""
        [systems."Cu-20".support]
        atom_count = 69

        [tasks.WP1]
        orientation_scope = "per_catalyst"

        [[decision_records]]
        decision_id = "wp1-scope-pending"
        decision = "tasks.WP1.orientation_scope"
        status = "pending"
    """))
    manifest = compile_v41_intake(source).manifest
    reconciliation = {item["field"]: item for item in manifest["profile_reconciliation"]}
    assert reconciliation["systems.Cu-20.support.atom_count"]["status"] == "conflict"
    assert reconciliation["systems.Cu-20.support.atom_count"]["intake_value"] == 69
    assert reconciliation["tasks.WP1.orientation_scope"]["decision_status"] == "pending"
    assert "confirmed_resolutions" not in manifest
    assert manifest["compilation_status"] == "NEEDS_REVIEW"
    assert any(item.get("field") == "tasks.WP1.orientation_scope"
               for item in manifest["unresolved_structured_fields"])


def test_unspecified_object_schema_remains_pending_and_not_a_claim(tmp_path):
    source = _write(tmp_path, _corr_base("""
        [model_recipe]
        parameters = { arbitrary_owner_key = "SYNTHETIC_TEST: opaque object payload" }
    """))
    manifest = compile_v41_intake(source).manifest
    path = "model_recipe.parameters"
    pending = next(item for item in manifest["unresolved_structured_fields"] if item.get("field_path") == path)
    evidence = next(item for item in manifest["evidence"] if item.get("field_path") == path)
    assert pending["status"] == "pending"
    assert pending["schema_status"] == "unspecified_pending"
    assert pending["raw_value"] == {"arbitrary_owner_key": "SYNTHETIC_TEST: opaque object payload"}
    assert len(pending["object_sha256"]) == 64
    assert evidence["block_kind"] == "toml_object_pending_schema"
    assert evidence["object_sha256"] == pending["object_sha256"]
    assert not any(item.get("field") == path for item in manifest["claims"])


def _wp1_decision_intake(candidate_ids: list[str]) -> str:
    orientation_id = _field_evidence_id("tasks.WP1.orientation_scope")
    spin_evidence = [
        _field_evidence_id("tasks.WP1.isolated_fragment_spin_candidates.Cu13"),
        _field_evidence_id("tasks.WP1.isolated_fragment_spin_candidates.Cu20_support"),
        _field_evidence_id("tasks.WP1.isolated_fragment_spin_candidates.SnCu20_support"),
        _field_evidence_id("tasks.WP1.isolated_fragment_spin_candidate_count"),
        _field_evidence_id("tasks.WP1.summary_fragment_single_point_count"),
    ]
    return _corr_base(f'''
        [tasks.WP1]
        orientation_scope = "per_catalyst"
        isolated_fragment_spin_candidate_count = 6
        summary_fragment_single_point_count = 6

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
        rationale = "SYNTHETIC_TEST: explicit scope decision"
        evidence_refs = ["{orientation_id}"]

        [[decision_records]]
        decision_id = "wp1-fragment-spin-retention"
        decision = "wp1_fragment_spin_count_resolution"
        status = "confirmed"
        value = "retain_all_six"
        selected_fragment_spin_candidates = {json.dumps(candidate_ids)}
        confirmed_by = "SYNTHETIC_TEST_OWNER"
        rationale = "SYNTHETIC_TEST: retain the exact six Profile candidates"
        evidence_refs = {json.dumps(spin_evidence)}
    ''')


def test_pr66_wp1_resolver_requires_exact_decisions_and_six_candidate_order(tmp_path):
    expected = [
        "Cu13:M2", "Cu13:M4", "Cu13:M6",
        "Cu20_support:M1", "Cu20_support:M3", "SnCu20_support:M2",
    ]
    manifest = compile_v41_intake(_write(tmp_path, _wp1_decision_intake(expected))).manifest
    assert manifest["confirmed_resolutions"]["wp1_orientation_scope"] == "per_catalyst"
    assert manifest["confirmed_resolutions"]["wp1_fragment_spin_count_resolution"] == "retain_all_six"
    assert manifest["confirmed_resolutions"]["wp1_selected_fragment_spin_candidates"] == expected
    assert manifest["wp1_plan"]["orientation"]["total_orientations"] == 30
    assert len(manifest["project_decision_records"]) == 1
    assert manifest["project_decision_records"][0]["confirmed_by"] == "SYNTHETIC_TEST_OWNER"
    reordered = [expected[1], expected[0], *expected[2:]]
    reordered_manifest = compile_v41_intake(
        _write(tmp_path, _wp1_decision_intake(reordered), name="reordered_wp1.toml")
    ).manifest
    # The Resolver fails closed by retaining unresolved blockers; it does not
    # raise an input exception and must not create a partial resolution/plan.
    assert "confirmed_resolutions" not in reordered_manifest
    assert "wp1_plan" not in reordered_manifest


def test_python_compile_v41_intake_api_and_cli_remain_compatible(tmp_path, capsys):
    source = _write(tmp_path, _corr_base("""
        [project]
        scientific_role = "SYNTHETIC_TEST: API compatibility only"
    """))
    direct = compile_v41_intake(source)
    assert direct.manifest["intake_source"]["source_type"] == "owner_intake"
    output = tmp_path / "manifest.json"
    exit_code = pipeline_cli_main(["compile-v41-intake", str(source), "--output", str(output)])
    response = json.loads(capsys.readouterr().out)
    serialized = _read_json(output)
    assert exit_code == 0
    assert response["valid"] is True
    assert response["source_type"] == "owner_intake"
    assert response["source_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert canonical_sha256(serialized) == canonical_sha256(direct.manifest)

def test_legacy_docx_python_compiler_and_compile_v41_docx_cli_remain_independent(tmp_path, capsys):
    docx = tmp_path / "synthetic_legacy_input.docx"
    _write_synthetic_docx(docx)
    direct = compile_v41_docx(docx)
    assert direct.manifest["compilation_status"] == "BLOCKED"
    output = tmp_path / "legacy_manifest.json"
    exit_code = pipeline_cli_main(["compile-v41-docx", str(docx), "--output", str(output)])
    payload = json.loads(capsys.readouterr().out)
    legacy_manifest = _read_json(output)
    assert exit_code == 2
    assert payload["compilation_status"] == "BLOCKED"
    assert legacy_manifest["compilation_status"] == direct.manifest["compilation_status"]
    assert legacy_manifest["source_document"] == direct.manifest["source_document"]


def test_checked_in_template_manifest_roundtrip_and_planner_inventory_selection_handoff(tmp_path, capsys):
    import tomllib

    raw = CORR_TEMPLATE.read_bytes()
    parsed = tomllib.loads(raw.decode("utf-8"))
    expected_source_sha = hashlib.sha256(raw).hexdigest()
    assert parsed["project_id"] == CORR_PROJECT_ID
    assert parsed["intake_schema_version"] == CORR_INTAKE_VERSION
    assert parsed["systems"]["Cu-20"]["system_id"] == "Cu-20"
    assert parsed["systems"]["SnCu-20"]["system_id"] == "SnCu-20"

    output = tmp_path / "checked_in_template_manifest.json"
    exit_code = pipeline_cli_main(["compile-v41-intake", str(CORR_TEMPLATE), "--output", str(output)])
    response = json.loads(capsys.readouterr().out)
    manifest = _read_json(output)
    assert exit_code == 0
    assert response["valid"] is True
    assert manifest["intake_source"]["source_type"] == "owner_intake"
    assert manifest["intake_source"]["sha256"] == expected_source_sha
    assert manifest["compilation_status"] == "NEEDS_REVIEW"

    # Fixed identity metadata is retained. Exact root-system scope correctness
    # is isolated in the focused evidence test above.
    identity_claims = {item["field"]: item for item in manifest["claims"]}
    expected_identity = {
        "project_id", "intake_schema_version",
        "systems.Cu-20.system_id", "systems.SnCu-20.system_id",
    }
    assert set(identity_claims) == expected_identity
    for field_path in expected_identity:
        ev = next(item for item in manifest["evidence"] if item.get("field_path") == field_path)
        assert ev["source_type"] == "owner_intake"
        assert ev["source_sha256"] == expected_source_sha
        assert ev["source"]["line"] > 0
    assert "method.cutoff_ry" not in identity_claims

    roundtrip_path = tmp_path / "manifest_roundtrip.json"
    roundtrip_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    loaded = _read_json(roundtrip_path)
    assert canonical_sha256(loaded) == canonical_sha256(manifest)
    assert loaded["intake_source"]["sha256"] == expected_source_sha

    manifest_sha = canonical_sha256(loaded)
    run_id = "synthetic-qa-checked-template-handoff"
    planning_input = adapt_manifest_for_scientific_planning(
        loaded, project_id=CORR_PROJECT_ID, project_run_id=run_id, manifest_sha256=manifest_sha,
    )
    assert planning_input["provenance"]["source_type"] == "owner_intake"
    assert planning_input["provenance"]["source_document_sha256"] == expected_source_sha
    assert planning_input["evidence_refs"]
    assert all(item["source_sha256"] == expected_source_sha for item in planning_input["evidence_refs"])

    recipe_result = plan_model_recipe_from_context(planning_input, capability_routes={})
    assert recipe_result["status"] in {
        "BLOCKED", "DECISION_REQUIRED", "TOOL_UNAVAILABLE", "IMPLEMENTATION_GAP",
    }
    assert recipe_result["status"] != "READY"
    assert not any(item.get("code") == "PLANNING_INPUT_SCHEMA_UNSUPPORTED"
                   for item in recipe_result.get("evidence_gaps", []))

    profile = load_v41_profile()
    profile_sha = hashlib.sha256(CORR_PROFILE.read_bytes()).hexdigest()
    inventory = build_structure_inventory(
        loaded, profile, planning_input,
        project_id=CORR_PROJECT_ID, project_run_id=run_id,
        manifest_sha256=manifest_sha, frozen_docx_sha256=None,
        source_document_sha256=expected_source_sha, source_type="owner_intake",
        profile_sha256=profile_sha, profile_source="pinned CORR v4.1 Profile",
        profile_path=str(CORR_PROFILE), builder_routes={},
    )
    validate_structure_inventory(inventory)
    selection = create_selection_record(
        inventory, mode="ALL", selected_by="SYNTHETIC_TEST_OWNER",
        rationale="SYNTHETIC_TEST: scope selection only; no scientific approval.",
        selection_revision=1,
    )
    validate_selection_record(selection, inventory, current_manifest_sha256=manifest_sha)
    assert selection["scientific_approval"] == "NOT_GRANTED_BY_SCOPE_SELECTION"


def _generic_api():
    schema_module = pytest.importorskip(
        "pipeline_contracts.intake.schema",
        reason="integration dependency: #129 schema-pack loader is not in pinned baseline",
    )
    compiler_module = pytest.importorskip(
        "pipeline_contracts.intake.compiler",
        reason="integration dependency: #130 generic compiler is not in pinned baseline",
    )
    loader = getattr(schema_module, "load_schema_pack", None)
    compiler = getattr(compiler_module, "compile_intake", None)
    assert callable(loader), "expected #129 API: pipeline_contracts.intake.schema.load_schema_pack"
    assert callable(compiler), "expected #130 API: pipeline_contracts.intake.compiler.compile_intake"
    return loader, compiler


def test_generic_core_source_has_no_project_imports_or_corr_literals():
    pytest.importorskip(
        "pipeline_contracts.intake.compiler",
        reason="integration dependency: #130 generic compiler is not in pinned baseline",
    )
    source_paths = [
        ROOT / "pipeline_contracts" / "intake" / "compiler.py",
        ROOT / "pipeline_contracts" / "intake" / "evidence.py",
        ROOT / "pipeline_contracts" / "intake" / "reconciliation.py",
    ]
    for path in source_paths:
        assert path.is_file(), f"generic core module missing: {path.relative_to(ROOT)}"
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(not alias.name.startswith("projects.corr_dft_v4_1") for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("projects.corr_dft_v4_1")
        lower = source.casefold()
        for literal in (
            "corr_dft_v4_1", "cu-20", "sncu-20", "wp1",
            "retain_all_six", "wp1_fragment_spin_count_resolution",
        ):
            assert literal not in lower, f"CORR-specific literal leaked into {path.name}: {literal}"


def test_generic_compiler_accepts_second_pack_and_preserves_existing_manifest_contract():
    loader, compile_intake = _generic_api()
    pack_path = SYNTHETIC / "schema_pack.json"
    intake_path = SYNTHETIC / "owner_intake.toml"
    profile = _read_json(SYNTHETIC / "project_profile.json")
    schema_validation = pytest.importorskip("pipeline_contracts.intake.schema_validation")
    pack_document = _read_json(pack_path)
    assert schema_validation.validate_schema_pack(pack_document) == ()
    assert pack_document["schema_pack_id"] == "synthetic.scalar-grid-metadata"
    import tomllib
    intake_metadata = tomllib.loads(intake_path.read_text(encoding="utf-8"))
    assert intake_metadata["schema_pack_id"] == pack_document["schema_pack_id"]
    pack = loader(pack_path)
    assert pack.schema_format_version == "1.0.0"
    assert pack.schema_pack_id == "synthetic.scalar-grid-metadata"
    assert pack.schema_pack_version == "0.1.0"
    assert {item.field_path for item in pack.fields} == {
        "task.kind", "task.label", "task.review_note", "task.required_checkpoint",
        "task.profile_tag", "grid.shape", "grid.axis_labels", "grid.unit",
        "execution.mode", "outputs.formats",
    }
    # Pass the actual immutable #129 SchemaPack object into #130 directly;
    # pre-flattening it here would conceal a cross-lane contract incompatibility.
    result = compile_intake(intake_path, schema_pack=pack, profile=profile)
    manifest = result.manifest
    source_sha = hashlib.sha256(intake_path.read_bytes()).hexdigest()

    assert manifest["project"]["project_id"] == "SYNTHETIC_TEST: scalar-grid metadata fixture"
    assert manifest["compilation_status"] == "NEEDS_REVIEW"
    assert manifest["intake_source"]["source_type"] == "owner_intake"
    assert manifest["intake_source"]["sha256"] == source_sha
    assert manifest["source_document"]["sha256"] == source_sha
    claims = {item["field"]: item for item in manifest["claims"]}
    assert claims["task.label"]["value"] == "SYNTHETIC_TEST: owner-provided metadata-only label"
    assert claims["task.label"]["scope"] == {"dimensions": ["task"]}
    assert claims["grid.shape"]["scope"] == {"dimensions": ["grid"]}
    assert "task.profile_tag" not in claims
    assert all(item["source_type"] == "owner_intake" for item in manifest["evidence"])
    assert all(item["source_sha256"] == source_sha for item in manifest["evidence"])
    assert all(item["source"]["line"] > 0 for item in manifest["evidence"])
    evidence_by_path = {item["field_path"]: item for item in manifest["evidence"]}
    for field_path, expected_line in (
        ("task.kind", 9),
        ("task.label", 10),
        ("grid.shape", 15),
        ("grid.axis_labels", 16),
        ("grid.unit", 17),
        ("execution.mode", 20),
        ("outputs.formats", 23),
    ):
        assert evidence_by_path[field_path]["source"]["line"] == expected_line
        assert evidence_by_path[field_path]["source_sha256"] == source_sha
    reconciliation = {item["field"]: item for item in manifest["profile_reconciliation"]}
    assert reconciliation["task.label"]["status"] == "conflict"
    assert reconciliation["task.profile_tag"]["status"] == "profile_only"
    profile_only = reconciliation["task.profile_tag"]
    assert len(profile_only["scoped_reconciliation"]) == 1
    assert profile_only["scoped_reconciliation"][0]["profile_values"] == [
        "SYNTHETIC_TEST: profile-only tag; never an owner claim"
    ]
    pending = manifest.get("unresolved_structured_fields", [])
    review_note = next(item for item in pending if item.get("field_path") == "task.review_note")
    assert review_note["missing_behavior"] == "pending"
    assert review_note["stage"] == "intake"
    stage_blocker = next(
        item for item in pending if item.get("field_path") == "task.required_checkpoint"
    )
    assert stage_blocker["missing_behavior"] == "stage_blocker"
    assert stage_blocker["stage"] == "planning"
    assert stage_blocker["status"] == "stage_blocker"
    assert any(
        item.get("code") == "INTAKE_STAGE_FIELD_MISSING" and item.get("blocks_execution") is True
        for item in manifest.get("diagnostics", [])
    )
    serialized = json.dumps(manifest)
    assert "Cu-20" not in serialized and "SnCu-20" not in serialized and "retain_all_six" not in serialized
    round_trip = json.loads(json.dumps(manifest, ensure_ascii=False, sort_keys=True))
    assert canonical_sha256(round_trip) == canonical_sha256(manifest)
    assert round_trip["intake_source"]["sha256"] == source_sha
    round_trip_evidence = {item["field_path"]: item for item in round_trip["evidence"]}
    assert round_trip_evidence["grid.shape"]["source"]["line"] == 15
    assert round_trip_evidence["grid.shape"]["source_sha256"] == source_sha
