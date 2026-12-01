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
        "source_path": "profile.json",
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
    # Preserve the legacy aliases for each field's single, unambiguous scope.
    assert rows["systems.alpha.cutoff"]["profile_value"] == 350
    assert rows["systems.beta.cutoff"]["profile_value"] == 400
    assert rows["systems.alpha.cutoff"]["profile_source"] == "profile.json"
    assert rows["systems.beta.cutoff"]["profile_source"] == "profile.json"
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


def test_immutable_schema_pack_dataclass_api_is_consumed_without_mapping_shim(tmp_path):
    from dataclasses import dataclass
    from types import MappingProxyType
    from typing import Any

    @dataclass(frozen=True)
    class FieldSpec:
        field_path: str
        field_id: str | None
        type: str
        description: str
        unit: str | None
        allowed_values: tuple[Any, ...]
        constraints: Any
        scope_dimensions: tuple[str, ...]
        applicability: Any
        target_stage: str
        missing_behavior: str
        owner_confirmation_required: bool
        evidence_policy: Any
        items_type: str | None
        object_schema: Any

    @dataclass(frozen=True)
    class ObjectMemberSpec:
        field_path: str
        type: str
        description: str
        unit: str | None
        allowed_values: tuple[Any, ...]
        constraints: Any

    @dataclass(frozen=True)
    class ObjectSchemaSpec:
        schema_id: str
        schema_version: str
        label: str
        description: str
        fields: tuple[ObjectMemberSpec, ...]
        required_fields: tuple[str, ...]

    @dataclass(frozen=True)
    class SchemaPack:
        schema_format_version: str
        schema_pack_id: str
        schema_pack_version: str
        label: str
        description: str
        scope_dimensions: tuple[str, ...]
        fields: tuple[FieldSpec, ...]
        object_schemas: tuple[ObjectSchemaSpec, ...]

    common = {
        "constraints": MappingProxyType({}),
        "applicability": MappingProxyType({"all": ()}),
        "evidence_policy": MappingProxyType({"required": False, "accepted_sources": ()}),
    }
    fields = (
        FieldSpec(
            field_path="task.kind", field_id="task-kind", type="string",
            description="Synthetic task category.", unit=None,
            allowed_values=("example_operation",), scope_dimensions=("task",),
            target_stage="intake", missing_behavior="input_error",
            owner_confirmation_required=False, items_type=None, object_schema=None,
            **common,
        ),
        FieldSpec(
            field_path="task.label", field_id="task-label", type="string",
            description="Synthetic display label.", unit=None,
            allowed_values=("demo", "sample"), scope_dimensions=("task",),
            target_stage="intake", missing_behavior="optional",
            owner_confirmation_required=False, items_type=None, object_schema=None,
            constraints=common["constraints"],
            applicability=MappingProxyType({"all": (
                MappingProxyType({
                    "field_path": "task.kind",
                    "operator": "equals",
                    "value": "example_operation",
                }),
            )}),
            evidence_policy=common["evidence_policy"],
        ),
        FieldSpec(
            field_path="task.retry_limit", field_id="retry-limit", type="integer",
            description="Bounded synthetic count.", unit=None,
            allowed_values=(), constraints=MappingProxyType({"minimum": 0, "maximum": 3}),
            scope_dimensions=("execution",), applicability=MappingProxyType({"all": ()}),
            target_stage="planning", missing_behavior="optional",
            owner_confirmation_required=False,
            evidence_policy=common["evidence_policy"], items_type=None, object_schema=None,
        ),
        FieldSpec(
            field_path="task.samples", field_id="samples", type="array",
            description="Synthetic integer samples.", unit=None,
            allowed_values=(), constraints=MappingProxyType({"min_items": 1, "max_items": 3}),
            scope_dimensions=("execution",), applicability=MappingProxyType({"all": ()}),
            target_stage="planning", missing_behavior="optional",
            owner_confirmation_required=False,
            evidence_policy=common["evidence_policy"], items_type="integer", object_schema=None,
        ),
        FieldSpec(
            field_path="task.context", field_id="task-context", type="object",
            description="Opaque object with no member contract.", unit=None,
            allowed_values=(), scope_dimensions=("task",),
            target_stage="intake", missing_behavior="pending",
            owner_confirmation_required=False, items_type=None,
            object_schema=MappingProxyType({"status": "unspecified"}),
            **common,
        ),
        FieldSpec(
            field_path="task.metadata", field_id="task-metadata", type="object",
            description="Versioned synthetic metadata.", unit=None,
            allowed_values=(), scope_dimensions=("task",),
            target_stage="planning", missing_behavior="optional",
            owner_confirmation_required=False, items_type=None,
            object_schema=MappingProxyType({
                "status": "referenced",
                "schema_id": "example.task-metadata",
                "schema_version": "1.0.0",
            }),
            **common,
        ),
        FieldSpec(
            field_path="task.required_by_stage", field_id="stage-required", type="string",
            description="Missing field used to test stage blocker status.", unit=None,
            allowed_values=(), scope_dimensions=("task",),
            target_stage="planning", missing_behavior="stage_blocker",
            owner_confirmation_required=False, items_type=None, object_schema=None,
            **common,
        ),
        FieldSpec(
            field_path="task.unavailable_note", field_id="unavailable-note", type="string",
            description="Field explicitly inapplicable to the selected task kind.", unit=None,
            allowed_values=(), scope_dimensions=("task",),
            target_stage="planning", missing_behavior="optional",
            owner_confirmation_required=False, items_type=None, object_schema=None,
            constraints=common["constraints"],
            applicability=MappingProxyType({"all": (
                MappingProxyType({
                    "field_path": "task.kind",
                    "operator": "equals",
                    "value": "another_operation",
                }),
            )}),
            evidence_policy=common["evidence_policy"],
        ),
    )
    object_schema = ObjectSchemaSpec(
        schema_id="example.task-metadata",
        schema_version="1.0.0",
        label="Synthetic metadata",
        description="A small versioned object schema.",
        fields=(
            ObjectMemberSpec(
                field_path="label", type="string", description="Metadata label.",
                unit=None, allowed_values=(), constraints=MappingProxyType({}),
            ),
        ),
        required_fields=("label",),
    )
    pack = SchemaPack(
        schema_format_version="1.0.0",
        schema_pack_id="example.immutable-task-pack",
        schema_pack_version="1.0.0",
        label="Synthetic immutable schema pack",
        description="Test-only shape matching the public #129 dataclasses.",
        scope_dimensions=("task", "execution"),
        fields=fields,
        object_schemas=(object_schema,),
    )
    text = (
        _header(pack_id=pack.schema_pack_id, version=pack.schema_pack_version, project_id="typed-project")
        + '\n[task]\n'
        + 'kind = "example_operation"\n'
        + 'label = "demo"\n'
        + 'retry_limit = 2\n'
        + 'samples = [1, 2]\n'
        + '\n[task.context]\nopaque = true\n'
        + '\n[task.metadata]\nlabel = "sample"\n'
    )
    result, _ = _compile(tmp_path, text, pack)

    by_path = {claim["field_path"]: claim for claim in result.manifest["claims"]}
    assert set(by_path) == {
        "task.kind", "task.label", "task.retry_limit", "task.samples", "task.metadata",
    }
    assert by_path["task.label"]["value"] == "demo"
    assert by_path["task.samples"]["value"] == [1, 2]
    assert by_path["task.metadata"]["value"] == {"label": "sample"}
    assert not any(claim["field_path"] == "task.context" for claim in result.manifest["claims"])
    opaque = next(
        item for item in result.manifest["unresolved_structured_fields"]
        if item["field_path"] == "task.context"
    )
    assert opaque["status"] == "pending_schema"
    stage_pending = next(
        item for item in result.manifest["unresolved_structured_fields"]
        if item["field_path"] == "task.required_by_stage"
    )
    assert stage_pending["stage"] == "planning"
    assert stage_pending["status"] == "stage_blocker"
    assert any(
        item["code"] == "INTAKE_STAGE_FIELD_MISSING" and item["blocks_execution"]
        for item in result.manifest["diagnostics"]
    )
    unavailable = next(
        item for item in result.manifest["unresolved_structured_fields"]
        if item["field_path"] == "task.unavailable_note"
    )
    assert unavailable["status"] == "not_applicable"

    populated_inapplicable = text.replace(
        'samples = [1, 2]\n',
        'samples = [1, 2]\nunavailable_note = "must-not-be-accepted"\n',
    )
    with pytest.raises(IntakeCompilationError, match="is populated but is not applicable"):
        _compile(tmp_path / "inapplicable", populated_inapplicable, pack)



def test_profile_value_compatibility_projection_does_not_collapse_multiple_scopes():
    from pipeline_contracts.intake.reconciliation import reconcile_field

    result, conflicts = reconcile_field(
        field_path="measurements.value",
        scope={"measurement": "default"},
        owner_present=False,
        owner_value=None,
        owner_evidence_ids=[],
        profile_facts=[
            {
                "source_path": "profile-a.json",
                "value": 10,
                "scope": {"measurement": "alpha"},
            },
            {
                "source_path": "profile-b.json",
                "value": 20,
                "scope": {"measurement": "beta"},
            },
        ],
    )

    assert conflicts == []
    assert result["status"] == "multi_scope"
    assert result["profile_value"] is None
    assert result["profile_source"] is None
    assert [
        row["profile_values"]
        for row in result["scoped_reconciliation"]
        if row["profile_values"]
    ] == [[10], [20]]
