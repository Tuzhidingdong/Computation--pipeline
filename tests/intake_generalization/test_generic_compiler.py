from __future__ import annotations

import hashlib
import json

import pytest

from pipeline_contracts.intake.compiler import (
    INTAKE_SCHEMA_VERSION,
    IntakeAdapterRegistry,
    IntakeCompilationError,
    compile_intake,
)
from pipeline_contracts.intake.evidence import stable_evidence_id


def _pack(fields, *, pack_id="synthetic-compute", version="1.0.0"):
    return {
        "schema_pack_id": pack_id,
        "schema_pack_version": version,
        "label": "Synthetic non-project schema pack",
        "fields": fields,
    }


def _header(*, pack_id="synthetic-compute", version="1.0.0", project_id="demo-project", profile_version=None):
    lines = [
        f'intake_schema_version = "{INTAKE_SCHEMA_VERSION}"',
        f'schema_pack_id = "{pack_id}"',
        f'schema_pack_version = "{version}"',
        f'project_id = "{project_id}"',
    ]
    if profile_version is not None:
        lines.append(f'profile_version = "{profile_version}"')
    return "\n".join(lines) + "\n"


def _compile(tmp_path, text, schema_pack, *, profile=None, adapter=None):
    path = tmp_path / "owner_intake.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return compile_intake(path, schema_pack=schema_pack, profile=profile, adapter=adapter), path


def test_metadata_only_partial_intake_produces_review_manifest(tmp_path):
    pack = _pack([
        {"field_path": "method.engine", "type": "string", "missing_behavior": "pending"},
        {"field_path": "method.cutoff", "type": "number", "unit": "eV", "missing_behavior": "pending"},
    ])
    result, path = _compile(tmp_path, _header(), pack)

    assert result.manifest["compilation_status"] == "NEEDS_REVIEW"
    assert result.manifest["claims"] == []
    assert result.manifest["evidence"] == []
    assert {item["field_path"] for item in result.manifest["unresolved_structured_fields"]} == {
        "method.engine", "method.cutoff",
    }
    assert result.manifest["intake_source"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert result.manifest["intake_source"]["schema_pack_id"] == "synthetic-compute"


def test_two_different_schema_packs_use_the_same_compiler(tmp_path):
    first_pack = _pack([{"field_path": "software.name", "type": "string"}])
    first_result, _ = _compile(
        tmp_path / "first",
        _header() + '\n[software]\nname = "solver-a"\n',
        first_pack,
    )
    second_pack = _pack(
        [{"field_path": "ensemble.temperature", "type": "number", "unit": "K"}],
        pack_id="synthetic-molecular-dynamics",
        version="2.1.0",
    )
    second_header = _header(
        pack_id="synthetic-molecular-dynamics",
        version="2.1.0",
        project_id="demo-md",
    )
    second_result, _ = _compile(
        tmp_path / "second",
        second_header + '\n[ensemble]\ntemperature = 300\n',
        second_pack,
    )

    assert first_result.manifest["claims"][0]["field_path"] == "software.name"
    assert second_result.manifest["claims"][0]["field_path"] == "ensemble.temperature"
    assert first_result.manifest["project"]["project_id"] == "demo-project"
    assert second_result.manifest["project"]["project_id"] == "demo-md"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (_header(version="9.9.9"), "schema_pack_version"),
        (_header() + '\n[method]\nunknown = "value"\n', "unknown canonical field path"),
        (_header() + '\n[method]\ncutoff = "high"\n', "invalid type"),
        (_header() + '\n[method]\nengine = "unsupported"\n', "invalid value"),
        (_header() + '\n[method]\ncutoff = "350 Ha"\n', "invalid unit"),
        (_header() + '\n[method]\ncutoff = 350\ncutoff = 400\n', "invalid TOML"),
    ],
)
def test_invalid_metadata_paths_types_enums_units_and_duplicate_keys(tmp_path, text, message):
    pack = _pack([
        {"field_path": "method.engine", "type": "string", "enum": ["solver-a", "solver-b"]},
        {"field_path": "method.cutoff", "type": "number", "unit": "eV"},
    ])
    with pytest.raises(IntakeCompilationError, match=message):
        _compile(tmp_path, text, pack)


def test_profile_version_must_match_the_declared_profile(tmp_path):
    pack = _pack([{"field_path": "method.engine", "type": "string"}])
    profile = {
        "project_id": "demo-project",
        "profile_version": "2.0.0",
        "values": {"method": {"engine": "profile-engine"}},
    }
    text = _header(profile_version="1.0.0")
    with pytest.raises(IntakeCompilationError, match="profile_version"):
        _compile(tmp_path, text, pack, profile=profile)


def test_confirmed_decision_requires_actor_rationale_and_resolvable_evidence(tmp_path):
    pack = _pack([
        {
            "field_path": "method.engine",
            "type": "string",
            "owner_confirmation_required": True,
        },
    ])
    evidence_id = stable_evidence_id("synthetic-compute", "method.engine")
    text = (
        _header()
        + '\n[method]\nengine = "solver-a"\n'
        + '\n[[decision_records]]\n'
        + 'decision_id = "engine-choice"\n'
        + 'decision = "method.engine"\n'
        + 'status = "confirmed"\n'
        + 'confirmed_by = "project-owner"\n'
        + 'rationale = "Reviewed and accepted."\n'
        + f'evidence_refs = ["{evidence_id}"]\n'
    )
    result, _ = _compile(tmp_path, text, pack)

    claim = result.manifest["claims"][0]
    decision = result.manifest["intake_decision_records"][0]
    assert decision["status"] == "confirmed"
    assert claim["decision_status"] == "confirmed"
    # A populated field and even a separate DecisionRecord do not rewrite the
    # source Claim into an approved/executable scientific assertion.
    assert claim["status"] == "requires_confirmation"


@pytest.mark.parametrize(
    "decision_block",
    [
        (
            '[[decision_records]]\n'
            'decision_id = "bad-confirmation"\n'
            'decision = "method.engine"\n'
            'status = "confirmed"\n'
            'rationale = "No actor or evidence."\n'
            'evidence_refs = []\n'
        ),
        (
            '[[decision_records]]\n'
            'decision_id = "bad-reference"\n'
            'decision = "method.engine"\n'
            'status = "confirmed"\n'
            'confirmed_by = "owner"\n'
            'rationale = "Reviewed."\n'
            'evidence_refs = ["missing-evidence-id"]\n'
        ),
    ],
)
def test_malformed_decision_records_and_bad_evidence_refs_fail_closed(tmp_path, decision_block):
    pack = _pack([{"field_path": "method.engine", "type": "string"}])
    text = _header() + '\n[method]\nengine = "solver-a"\n' + "\n" + decision_block
    expected = "resolvable evidence_refs" if "missing-evidence-id" not in decision_block else "unresolved EvidenceRefs"
    with pytest.raises(IntakeCompilationError, match=expected):
        _compile(tmp_path, text, pack)


def test_profile_conflicts_are_retained_by_field_and_scope_without_copying_profile_claims(tmp_path):
    pack = _pack([
        {
            "field_path": "systems.alpha.cutoff",
            "type": "number",
            "unit": "eV",
            "scope_bindings": {"system_id": 1},
        },
        {
            "field_path": "systems.beta.cutoff",
            "type": "number",
            "unit": "eV",
            "scope_bindings": {"system_id": 1},
        },
    ])
    profile = {
        "project_id": "demo-project",
        "profile_version": "3.0.0",
        "values": {
            "systems": {
                "alpha": {"cutoff": 350},
                "beta": {"cutoff": 400},
            },
        },
    }
    text = (
        _header(profile_version="3.0.0")
        + "\n[systems.alpha]\ncutoff = 400\n"
        + "\n[systems.beta]\ncutoff = 400\n"
    )
    result, _ = _compile(tmp_path, text, pack, profile=profile)

    assert len(result.manifest["source_conflicts"]) == 1
    conflict = result.manifest["source_conflicts"][0]
    assert conflict["field_path"] == "systems.alpha.cutoff"
    assert conflict["scope"] == {"system_id": "alpha"}
    assert {item["source_kind"] for item in conflict["values"]} == {"owner_intake", "profile"}
    rows = {item["field_path"]: item for item in result.manifest["profile_reconciliation"]}
    assert rows["systems.alpha.cutoff"]["status"] == "conflict"
    assert rows["systems.beta.cutoff"]["status"] == "consistent"
    assert all(claim["source_type"] == "owner_intake" for claim in result.manifest["claims"])
    assert result.manifest["profile_field_provenance"]["systems.alpha.cutoff"]["source_kind"] == "profile"


def test_manifest_round_trip_preserves_source_hash_locators_pending_conflicts_and_decisions(tmp_path):
    pack = _pack([
        {
            "field_path": "systems.alpha.cutoff",
            "type": "number",
            "unit": "eV",
            "owner_confirmation_required": True,
            "scope_bindings": {"system_id": 1},
        },
        {"field_path": "method.engine", "type": "string", "owner_confirmation_required": True},
    ])
    profile = {
        "project_id": "demo-project",
        "profile_version": "3.0.0",
        "values": {"systems": {"alpha": {"cutoff": 350}}},
    }
    text = (
        _header(profile_version="3.0.0")
        + "\n[systems.alpha]\ncutoff = 400\n"
        + '\n[method]\nengine = "solver-a"\n'
    )
    result, path = _compile(tmp_path, text, pack, profile=profile)
    encoded = json.dumps(result.manifest, ensure_ascii=False)
    decoded = json.loads(encoded)

    assert decoded["intake_source"]["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert decoded["field_provenance"]["systems.alpha.cutoff"]["line"] == 8
    assert decoded["source_conflicts"][0]["field_path"] == "systems.alpha.cutoff"
    assert decoded["profile_reconciliation"][0]["field_path"] == "systems.alpha.cutoff"
    assert any(item["field_path"] == "method.engine" for item in decoded["unresolved_structured_fields"])
    assert decoded["claims"][0]["source"]["record"].startswith("line=")


def test_unspecified_object_schema_is_preserved_as_pending_evidence_not_a_claim(tmp_path):
    pack = _pack([
        {
            "field_path": "model.seed",
            "type": "object",
            "schema_status": "unspecified_pending",
        },
    ])
    text = _header() + "\n[model.seed]\ncoordinates = [1.0, 2.0, 3.0]\n"
    result, _ = _compile(tmp_path, text, pack)

    assert result.manifest["claims"] == []
    assert result.manifest["evidence"][0]["block_kind"] == "toml_object_pending_schema"
    assert result.manifest["evidence"][0]["schema_status"] == "unspecified_pending"
    assert result.manifest["unresolved_structured_fields"][0]["status"] == "pending_schema"


def test_adapter_must_be_explicitly_registered_and_its_result_is_namespaced(tmp_path):
    pack = _pack([{"field_path": "method.engine", "type": "string"}])
    text = _header() + '\n[method]\nengine = "solver-a"\n'
    with pytest.raises(IntakeCompilationError, match="RegisteredIntakeAdapter"):
        _compile(tmp_path, text, pack, adapter="some.module:adapter")

    registry = IntakeAdapterRegistry()
    registered = registry.register(
        "example.read-only-handoff",
        lambda manifest, **kwargs: {
            "project_id": manifest["project"]["project_id"],
            "schema_pack_id": kwargs["schema_pack_id"],
        },
    )
    result, _ = _compile(tmp_path, text, pack, adapter=registered)
    assert result.manifest["adapter_handoff"] == {
        "adapter_id": "example.read-only-handoff",
        "result": {"project_id": "demo-project", "schema_pack_id": "synthetic-compute"},
    }
    assert result.manifest["claims"][0]["field_path"] == "method.engine"
