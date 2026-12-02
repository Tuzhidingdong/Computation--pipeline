from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts.calculation_input import (
    BackendCapability,
    CalculationInput,
    CalculationInputError,
    calculation_input_from_user_supplied_handoff,
    validate_user_supplied_handoff,
    get_calculation_input_backend,
    prepare_calculation_input,
    register_calculation_input_backend,
    unregister_calculation_input_backend,
)
from pipeline_contracts.calculation_plan import CalculationPlan, PlanValidationError


class SyntheticTextBackend:
    def __init__(self, backend_id: str = "fixture-text"):
        self.calls = {"parse": 0, "validate": 0, "generate": 0, "probe": 0}
        self.capability = BackendCapability(
            backend_id=backend_id,
            backend_version="0.1.0",
            input_formats=("fixture_text",),
            operations=("fixture.optimize",),
            capabilities=("parse_input", "validate_input", "generate_input", "probe_runtime_version"),
            executable_names=("fixture-engine",),
            version_policy="exact-match-to-calculation-stage-tool_version",
        )

    def validate_plan(self, plan):
        # Deliberately no CP2K method requirements.
        return []

    def parse_input(self, input_path: Path, *, format_id: str, context):
        self.calls["parse"] += 1
        text = input_path.read_text(encoding="utf-8")
        return {
            "status": "PASS" if text.startswith("FIXTURE_INPUT") else "FAIL",
            "format_id": format_id,
        }

    def validate_input(self, input_path: Path, *, format_id: str, parsed, context):
        self.calls["validate"] += 1
        return {"status": "PASS", "technical_only": True}

    def generate_input(self, plan, stage, *, context):
        self.calls["generate"] += 1
        return "FIXTURE_INPUT\noperation=optimize\n"

    def probe_version(self, context):
        self.calls["probe"] += 1
        return {"status": "PASS", "version": context.get("probed_version", "1.0")}


def _plan(backend_id: str, *, version: str = "1.0") -> CalculationPlan:
    return CalculationPlan.from_mapping({
        "schema_version": "1.0",
        "plan_id": "fixture-plan-001",
        "title": "Synthetic backend contract fixture",
        "scientific_question": "Verify backend-neutral plan and input dispatch",
        "project_root": ".",
        "structure": {"artifact_id": "STRUCTURE-001", "sha256": "a" * 64},
        "method": {"opaque_method_parameters": {"model": "synthetic"}},
        "calculations": [
            {"id": "initial", "operation": "fixture.optimize", "tool_version": version}
        ],
        "execution": {
            "input_backend_id": backend_id,
            "backend": "fixture-executor",
            "resources": {"profile": "fixture-small"},
        },
        "analysis": {},
        "quality_gates": {},
        "retry_policy": {"infrastructure_retries": 0},
        "metadata": {},
    })


def _structure_ref():
    return {"artifact_id": "STRUCTURE-001", "sha256": "a" * 64}


@pytest.fixture
def synthetic_backend():
    backend = SyntheticTextBackend()
    register_calculation_input_backend(backend)
    try:
        yield backend
    finally:
        unregister_calculation_input_backend(backend.capability.backend_id)


def test_generic_calculation_plan_accepts_non_cp2k_method_and_operation(synthetic_backend):
    plan = _plan(synthetic_backend.capability.backend_id)

    assert plan.validate() == []
    assert plan.input_backend_id == "fixture-text"
    assert "xc" not in plan.method
    assert "basis_set" not in plan.method


def test_existing_input_is_parsed_and_validated_without_calling_generator(
    tmp_path, synthetic_backend
):
    plan = _plan(synthetic_backend.capability.backend_id)
    existing = tmp_path / "owner-prepared.input"
    existing.write_text("FIXTURE_INPUT\nowner supplied\n", encoding="utf-8")

    result = prepare_calculation_input(
        plan,
        run_id="RUN-001",
        target_id="TARGET-001",
        structure_ref=_structure_ref(),
        existing_input_path=existing,
        format_id="fixture_text",
        source={"kind": "USER_SUPPLIED", "source_ref": "package-input-001"},
    )

    assert result["generator_called"] is False
    assert synthetic_backend.calls == {
        "parse": 1, "validate": 1, "generate": 0, "probe": 0
    }
    record = CalculationInput.from_mapping(result["calculation_input"])
    assert record.validate() == []
    assert record.validation_status == "PASS"
    assert record.file["sha256"] == hashlib.sha256(existing.read_bytes()).hexdigest()
    assert record.source["kind"] == "USER_SUPPLIED"
    assert result["execution_authorized"] is False
    assert result["scientifically_approved"] is False
    assert result["preview_status"] == "PREVIEW_NOT_FOR_EXECUTION"


def test_missing_input_calls_registered_generator_only_after_plan_validation(
    tmp_path, synthetic_backend
):
    plan = _plan(synthetic_backend.capability.backend_id)
    output = tmp_path / "generated.input"

    result = prepare_calculation_input(
        plan,
        run_id="RUN-002",
        target_id="TARGET-002",
        structure_ref=_structure_ref(),
        output_path=output,
        format_id="fixture_text",
    )

    assert result["generator_called"] is True
    assert synthetic_backend.calls["generate"] == 1
    assert output.read_text(encoding="utf-8").startswith("FIXTURE_INPUT")
    assert result["calculation_input"]["validation_status"] == "PASS"


def test_generator_is_not_called_for_incomplete_plan(tmp_path, synthetic_backend):
    raw = _plan(synthetic_backend.capability.backend_id).as_dict()
    raw["calculations"] = []
    invalid = CalculationPlan.from_mapping(raw)

    with pytest.raises(PlanValidationError):
        prepare_calculation_input(
            invalid,
            run_id="RUN-003",
            target_id="TARGET-003",
            structure_ref=_structure_ref(),
            output_path=tmp_path / "must-not-exist.input",
            format_id="fixture_text",
        )

    assert synthetic_backend.calls["generate"] == 0
    assert not (tmp_path / "must-not-exist.input").exists()


def test_unknown_backend_and_wrong_format_fail_closed(synthetic_backend, tmp_path):
    unknown = _plan("not-installed-backend")
    assert any("INPUT_BACKEND_UNAVAILABLE" in item for item in unknown.validate())
    with pytest.raises(PlanValidationError):
        unknown.require_valid()

    plan = _plan(synthetic_backend.capability.backend_id)
    existing = tmp_path / "wrong-format.input"
    existing.write_text("FIXTURE_INPUT\n", encoding="utf-8")
    with pytest.raises(CalculationInputError) as error:
        prepare_calculation_input(
            plan,
            run_id="RUN-004",
            target_id="TARGET-004",
            structure_ref=_structure_ref(),
            existing_input_path=existing,
            format_id="cp2k_input",
        )
    assert error.value.code == "INPUT_FORMAT_UNSUPPORTED"
    assert synthetic_backend.calls["generate"] == 0


def test_runtime_version_mismatch_is_blocked_not_silently_accepted(
    tmp_path, synthetic_backend
):
    plan = _plan(synthetic_backend.capability.backend_id, version="1.0")
    existing = tmp_path / "version.input"
    existing.write_text("FIXTURE_INPUT\n", encoding="utf-8")

    result = prepare_calculation_input(
        plan,
        run_id="RUN-005",
        target_id="TARGET-005",
        structure_ref=_structure_ref(),
        existing_input_path=existing,
        format_id="fixture_text",
        context={"probe_runtime": True, "probed_version": "2.0"},
    )

    assert result["runtime_version_result"]["version"] == "2.0"
    assert "version mismatch" in result["runtime_version_result"]["reason"]
    assert result["technical_validation_status"] == "BLOCKED"
    assert result["calculation_input"]["validation_status"] == "BLOCKED"


def test_calculation_input_is_a_technical_record_not_an_approval_record():
    digest = "b" * 64
    item = CalculationInput(
        schema_version="1.0.0",
        input_id="input-preview-001",
        run_id="RUN-USER-001",
        target_id="TARGET-USER-001",
        backend_id="fixture",
        format_id="fixture_text",
        source={"kind": "USER_SUPPLIED", "package_ref": "PACKAGE-001"},
        file={"path": "provided.input", "sha256": digest, "size_bytes": 42},
        structure_ref={"artifact_id": "STRUCTURE-USER-001", "sha256": "a" * 64},
        validation_status="NOT_VALIDATED",
    )

    assert item.validate() == []
    payload = item.as_dict()
    assert payload["validation_status"] == "NOT_VALIDATED"
    assert "owner_approval" not in payload
    assert "execution_authorized" not in payload
    assert "artifact_registry" not in payload


def test_cp2k_backend_parses_sections_and_delegates_actual_lint(tmp_path):
    backend = get_calculation_input_backend("cp2k")
    deck = tmp_path / "test.inp"
    deck.write_text(
        "&GLOBAL\n  PROJECT smoke\n  RUN_TYPE GEO_OPT\n&END GLOBAL\n"
        "&FORCE_EVAL\n  METHOD Quickstep\n&END FORCE_EVAL\n",
        encoding="utf-8",
    )

    parsed = backend.parse_input(deck, format_id="cp2k_input", context={})
    assert parsed["status"] == "PASS"
    assert parsed["run_type"] == "GEO_OPT"
    assert "FORCE_EVAL" in parsed["sections"]

    lint_calls = []

    def fake_linter(input_path):
        lint_calls.append(str(input_path))
        return {"status": "passed", "warnings": []}

    validation = backend.validate_input(
        deck,
        format_id="cp2k_input",
        parsed=parsed,
        context={"cp2k_validator": fake_linter},
    )
    assert validation["status"] == "PASS"
    assert validation["technical_only"] is True
    assert validation["scientific_approval"] is False
    assert lint_calls == [str(deck)]


def test_cp2k_backend_rejects_unbalanced_or_mismatched_sections(tmp_path):
    backend = get_calculation_input_backend("cp2k")
    deck = tmp_path / "broken.inp"
    deck.write_text("&GLOBAL\n&END FORCE_EVAL\n", encoding="utf-8")

    parsed = backend.parse_input(deck, format_id="cp2k_input", context={})
    assert parsed["status"] == "FAIL"
    assert any("closes" in item for item in parsed["errors"])


def test_cp2k_plan_method_requirements_remain_plugin_owned():
    backend = get_calculation_input_backend("cp2k")
    assert "xc" in backend.capability.metadata["input_syntax"].lower() or (
        "generate_input" in backend.capability.capabilities
    )
    # The generic CalculationPlan module does not export a CP2K global field list.
    import pipeline_contracts.calculation_plan as core
    assert not hasattr(core, "REQUIRED_METHOD")
    assert not hasattr(core, "ALLOWED_OPERATIONS")



def test_cp2k_generator_uses_pinned_builder_coordinate_and_dispersion_contract():
    from pathlib import Path

    backend = get_calculation_input_backend("cp2k")
    example = Path(__file__).parents[1] / "examples" / "cp2k_geo_opt_energy_plan.json"
    raw = CalculationPlan.load(example).as_dict()
    raw["method"]["dispersion_model"] = "DFTD3(BJ)"
    raw["method"]["dispersion_reference_functional"] = "PBE"
    raw["method"]["dispersion_parameter_file"] = "dftd3.dat"
    plan = CalculationPlan.from_mapping(raw)
    captured = {}

    class PinnedBuilderShape:
        def build_finite_system(self, **kwargs):
            captured.update(kwargs)
            return (
                "&GLOBAL\n  RUN_TYPE GEO_OPT\n&END GLOBAL\n"
                "&MOTION\n  &GEO_OPT\n  &END GEO_OPT\n&END MOTION\n"
            )

    generated = backend.generate_input(
        plan,
        plan.calculations[0],
        context={
            "cp2k_builder": PinnedBuilderShape(),
            "atoms": [("H", 0.0, 0.0, 0.0)],
        },
    )

    assert captured["atoms"] == [("H", 0.0, 0.0, 0.0)]
    assert captured["run_type"] == "GEO_OPT"
    assert captured["dispersion_model"] == "DFTD3(BJ)"
    assert captured["dispersion_reference_functional"] == "PBE"
    assert captured["dispersion_parameter_file"] == "dftd3.dat"
    assert "FILENAME optimized_structure.xyz" in generated



def test_issue245_user_supplied_handoff_projects_into_generic_input_without_copying_authorization(tmp_path):
    # Mirrors the current #245 handoff shape: its backend_id is the HPC/execution
    # adapter, while the CP2K input parser is selected separately.
    package_root = tmp_path / "package-abc"
    deck_path = package_root / "decks" / "M=4.inp"
    deck_path.parent.mkdir(parents=True)
    deck_bytes = b"&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
    deck_path.write_bytes(deck_bytes)
    deck_sha = hashlib.sha256(deck_bytes).hexdigest()
    handoff = {
        "schema_version": "1.0.0",
        "source_kind": "USER_SUPPLIED",
        "package_id": "package-abc",
        "package_path": str(package_root),
        "package_digest": "c" * 64,
        "project_run_id": "project-run-245",
        "case_id": "case-002",
        "deck_path": "decks/M=4.inp",
        "deck_sha256": deck_sha,
        "deck_artifact_id": "ART-DECK-4",
        "structure_artifact_id": "ART-STRUCTURE",
        "structure_sha256": "a" * 64,
        "authorization_id": "AUTH-245",
        "authorization_digest": "e" * 64,
        "validation_report_digest": "f" * 64,
        "cp2k_version": "2025.2",
        "backend_id": "ucas",
        "resource_profile": "fixture-small",
    }

    record = calculation_input_from_user_supplied_handoff(
        handoff,
        input_backend_id="cp2k",
        format_id="cp2k_input",
    )

    assert record.validate() == []
    payload = record.as_dict()
    assert payload["run_id"] == "project-run-245"
    assert payload["target_id"] == "case-002"
    assert payload["backend_id"] == "cp2k"
    assert payload["file"]["artifact_id"] == "ART-DECK-4"
    assert payload["file"]["sha256"] == deck_sha
    assert payload["file"]["size_bytes"] == len(deck_bytes)
    assert handoff["backend_id"] == "ucas"  # execution/HPC adapter remains separate
    assert "authorization_id" not in payload
    assert "authorization_digest" not in payload
    assert handoff["authorization_id"] == "AUTH-245"  # #245 remains authoritative



def test_generic_parser_without_explicit_pass_status_fails_closed(tmp_path, synthetic_backend):
    plan = _plan(synthetic_backend.capability.backend_id)
    existing = tmp_path / "ambiguous.input"
    existing.write_text("FIXTURE_INPUT\n", encoding="utf-8")

    original = synthetic_backend.parse_input

    def parser_without_status(input_path, *, format_id, context):
        original(input_path, format_id=format_id, context=context)
        return {"parsed": True}

    synthetic_backend.parse_input = parser_without_status
    with pytest.raises(CalculationInputError) as error:
        prepare_calculation_input(
            plan,
            run_id="RUN-006",
            target_id="TARGET-006",
            structure_ref=_structure_ref(),
            existing_input_path=existing,
            format_id="fixture_text",
        )
    assert error.value.code == "INPUT_PARSER_BLOCKED"


def test_cp2k_validator_rejects_run_type_mismatch_with_plan_operation(tmp_path):
    backend = get_calculation_input_backend("cp2k")
    deck = tmp_path / "wrong-operation.inp"
    deck.write_text(
        "&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
        "&FORCE_EVAL\n&END FORCE_EVAL\n",
        encoding="utf-8",
    )
    parsed = backend.parse_input(deck, format_id="cp2k_input", context={})
    assert parsed["status"] == "PASS"

    result = backend.validate_input(
        deck,
        format_id="cp2k_input",
        parsed=parsed,
        context={"operation": "cp2k.geo_opt", "cp2k_validator": lambda path: {"status": "passed"}},
    )
    assert result["status"] == "FAIL"
    assert "does not match CalculationPlan operation" in result["reason"]


def test_cp2k_output_names_and_builder_overrides_are_rejected(tmp_path):
    backend = get_calculation_input_backend("cp2k")
    raw = CalculationPlan.load(
        Path(__file__).parents[1] / "examples" / "cp2k_geo_opt_energy_plan.json"
    ).as_dict()
    raw["calculations"][0]["output_files"]["optimized_structure"] = "../escape.xyz"
    bad_output_plan = CalculationPlan.from_mapping(raw)
    assert any("safe basename" in item for item in backend.validate_plan(bad_output_plan))

    raw = CalculationPlan.load(
        Path(__file__).parents[1] / "examples" / "cp2k_geo_opt_energy_plan.json"
    ).as_dict()
    plan = CalculationPlan.from_mapping(raw)

    class Builder:
        def build_finite_system(self, **kwargs):
            return "&GLOBAL\nRUN_TYPE GEO_OPT\n&END GLOBAL\n&MOTION\n&END MOTION\n"

    with pytest.raises(CalculationInputError) as error:
        backend.generate_input(
            plan,
            plan.calculations[0],
            context={
                "cp2k_builder": Builder(),
                "atoms": [("H", 0.0, 0.0, 0.0)],
                "builder_arguments": {"cutoff_ry": 1},
            },
        )
    assert error.value.code == "CP2K_BUILDER_OPTIONS_UNSAFE"



def test_generic_calculation_plan_rejects_dependency_cycles():
    raw = _plan("cp2k").as_dict()
    raw["calculations"] = [
        {"id": "first", "operation": "cp2k.geo_opt", "depends_on": ["second"], "tool_version": "2025.2",
         "output_files": {"cp2k_output": "cp2k.out", "optimized_structure": "optimized.xyz"}},
        {"id": "second", "operation": "cp2k.energy", "depends_on": ["first"], "tool_version": "2025.2",
         "output_files": {"cp2k_output": "energy.out"}},
    ]
    plan = CalculationPlan.from_mapping(raw)
    assert any("contains a cycle" in item for item in plan.validate())


def test_cp2k_backend_compiles_standalone_energy_stage():
    raw = CalculationPlan.load(
        Path(__file__).parents[1] / "examples" / "cp2k_geo_opt_energy_plan.json"
    ).as_dict()
    raw["calculations"] = [dict(raw["calculations"][1])]
    raw["calculations"][0]["id"] = "single-point-only"
    plan = CalculationPlan.from_mapping(raw)
    plan.require_valid()

    from pipeline_contracts.calculation_plan import compile_initial_tasks
    tasks = compile_initial_tasks(plan)

    assert len(tasks) == 1
    assert tasks[0]["operation"] == "cp2k.energy"
    assert tasks[0]["input_backend_id"] == "cp2k"
    assert tasks[0]["expected_outputs"] == ["cp2k_output"]



def test_reserved_cp2k_backend_id_cannot_be_claimed_by_a_plugin():
    impostor = SyntheticTextBackend("cp2k")
    with pytest.raises(CalculationInputError) as error:
        register_calculation_input_backend(impostor)
    assert error.value.code == "BACKEND_ALREADY_REGISTERED"


def test_same_deck_in_different_run_targets_has_distinct_input_identity(tmp_path):
    package_root = tmp_path / "same-package"
    deck_path = package_root / "deck.inp"
    package_root.mkdir()
    deck_path.write_text("same bytes", encoding="utf-8")
    digest = hashlib.sha256(deck_path.read_bytes()).hexdigest()
    base = {
        "source_kind": "USER_SUPPLIED",
        "package_id": "same-package",
        "package_path": str(package_root),
        "package_digest": "c" * 64,
        "project_run_id": "RUN-A",
        "case_id": "TARGET-A",
        "deck_path": "deck.inp",
        "deck_sha256": digest,
        "deck_artifact_id": "ART-DECK",
        "structure_artifact_id": "ART-STRUCTURE",
        "structure_sha256": "a" * 64,
    }
    first = calculation_input_from_user_supplied_handoff(
        base, input_backend_id="cp2k", format_id="cp2k_input"
    )
    second = calculation_input_from_user_supplied_handoff(
        {**base, "project_run_id": "RUN-B", "case_id": "TARGET-B"},
        input_backend_id="cp2k", format_id="cp2k_input"
    )
    assert first.file["sha256"] == second.file["sha256"]
    assert first.input_id != second.input_id



def test_cp2k_linter_contradictory_failure_signal_is_never_overridden_by_pass():
    backend = get_calculation_input_backend("cp2k")
    parsed = {"status": "PASS", "run_type": "ENERGY"}
    result = backend.validate_input(
        Path("deck.inp"),
        format_id="cp2k_input",
        parsed=parsed,
        context={
            "cp2k_validator": lambda path: {"status": "passed", "passed": False},
        },
    )
    assert result["status"] == "FAIL"


def test_cp2k_linter_reported_runtime_version_mismatch_is_blocked():
    backend = get_calculation_input_backend("cp2k")
    parsed = {"status": "PASS", "run_type": "ENERGY"}
    result = backend.validate_input(
        Path("deck.inp"),
        format_id="cp2k_input",
        parsed=parsed,
        context={
            "expected_runtime_version": "2025.2",
            "cp2k_validator": lambda path: {"status": "passed", "cp2k_version": "2024.1"},
        },
    )
    assert result["status"] == "BLOCKED"
    assert "runtime version mismatch" in result["reason"]



def test_plan_operation_and_runtime_version_cannot_be_overridden_by_context(
    tmp_path, synthetic_backend
):
    plan = _plan(synthetic_backend.capability.backend_id)
    existing = tmp_path / "context.input"
    existing.write_text("FIXTURE_INPUT\n", encoding="utf-8")

    with pytest.raises(CalculationInputError) as operation_error:
        prepare_calculation_input(
            plan,
            run_id="RUN-007",
            target_id="TARGET-007",
            structure_ref=_structure_ref(),
            existing_input_path=existing,
            format_id="fixture_text",
            context={"operation": "fixture.energy"},
        )
    assert operation_error.value.code == "INPUT_CONTEXT_PLAN_MISMATCH"

    with pytest.raises(CalculationInputError) as version_error:
        prepare_calculation_input(
            plan,
            run_id="RUN-008",
            target_id="TARGET-008",
            structure_ref=_structure_ref(),
            existing_input_path=existing,
            format_id="fixture_text",
            context={"expected_runtime_version": "99.0"},
        )
    assert version_error.value.code == "INPUT_CONTEXT_PLAN_MISMATCH"


def test_runtime_probe_is_optional_unless_explicitly_requested(tmp_path):
    backend = SyntheticTextBackend("fixture-no-probe")
    backend.capability = BackendCapability(
        backend_id="fixture-no-probe",
        backend_version="0.1.0",
        input_formats=("fixture_text",),
        operations=("fixture.optimize",),
        capabilities=("parse_input", "validate_input"),
    )
    backend.probe_version = None
    register_calculation_input_backend(backend)
    try:
        plan = _plan("fixture-no-probe")
        existing = tmp_path / "no-probe.input"
        existing.write_text("FIXTURE_INPUT\n", encoding="utf-8")
        # Pure input parsing works without an executable version probe.
        result = prepare_calculation_input(
            plan,
            run_id="RUN-009",
            target_id="TARGET-009",
            structure_ref=_structure_ref(),
            existing_input_path=existing,
            format_id="fixture_text",
        )
        assert result["technical_validation_status"] == "PASS"

        with pytest.raises(CalculationInputError) as error:
            prepare_calculation_input(
                plan,
                run_id="RUN-010",
                target_id="TARGET-010",
                structure_ref=_structure_ref(),
                existing_input_path=existing,
                format_id="fixture_text",
                context={"probe_runtime": True},
            )
        assert error.value.code == "BACKEND_VERSION_PROBE_UNAVAILABLE"
    finally:
        unregister_calculation_input_backend("fixture-no-probe")



def test_cp2k_plan_rejects_invalid_cell_geometry():
    backend = get_calculation_input_backend("cp2k")
    raw = CalculationPlan.load(
        Path(__file__).parents[1] / "examples" / "cp2k_geo_opt_energy_plan.json"
    ).as_dict()
    raw["structure"]["cell"]["a"] = float("nan")
    raw["structure"]["cell"]["gamma"] = 180
    plan = CalculationPlan.from_mapping(raw)

    issues = backend.validate_plan(plan)
    assert any("structure.cell.a must be positive and finite" in item for item in issues)
    assert any("structure.cell.gamma must be finite" in item for item in issues)



def _minimal_cp2k_input_plan() -> CalculationPlan:
    return CalculationPlan.from_mapping({
        "schema_version": "1.0",
        "plan_id": "user-input-only",
        "title": "Owner supplied CP2K deck",
        "scientific_question": "Validate the provided input without regenerating it",
        "project_root": ".",
        "structure": {"artifact_id": "STRUCT-USER", "sha256": "a" * 64},
        "method": {},
        "calculations": [
            {"id": "single-point", "operation": "cp2k.energy", "tool_version": "2025.2"}
        ],
        "execution": {
            "input_backend_id": "cp2k",
            "backend": "ucas",
            "resources": {"profile": "owner-selected"},
        },
        "analysis": {},
        "quality_gates": {},
        "retry_policy": {"infrastructure_retries": 0},
        "metadata": {},
    })


def test_owner_supplied_cp2k_deck_needs_no_generation_method_fields(tmp_path):
    plan = _minimal_cp2k_input_plan()
    existing = tmp_path / "owner-written.inp"
    existing.write_text(
        "&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
        "&FORCE_EVAL\n  METHOD Quickstep\n&END FORCE_EVAL\n",
        encoding="utf-8",
    )
    calls = []

    def linter(input_path):
        calls.append(str(input_path))
        return {"status": "passed", "cp2k_version": "2025.2"}

    result = prepare_calculation_input(
        plan,
        run_id="RUN-USER-INP",
        target_id="single-point",
        structure_ref={"artifact_id": "STRUCT-USER", "sha256": "a" * 64},
        existing_input_path=existing,
        format_id="cp2k_input",
        context={"cp2k_validator": linter},
    )

    assert result["generator_called"] is False
    assert result["technical_validation_status"] == "PASS"
    assert result["calculation_input"]["backend_id"] == "cp2k"
    assert plan.method == {}
    assert calls == [str(existing)]


def test_owner_supplied_cp2k_plan_without_method_cannot_generate_a_deck(tmp_path):
    plan = _minimal_cp2k_input_plan()
    output = tmp_path / "must-not-generate.inp"

    with pytest.raises(PlanValidationError):
        prepare_calculation_input(
            plan,
            run_id="RUN-USER-INP-GENERATE",
            target_id="single-point",
            structure_ref={"artifact_id": "STRUCT-USER", "sha256": "a" * 64},
            output_path=output,
            format_id="cp2k_input",
        )

    assert not output.exists()



def test_multiple_initial_stages_require_explicit_stage_selection(tmp_path, synthetic_backend):
    raw = _plan(synthetic_backend.capability.backend_id).as_dict()
    raw["calculations"] = [
        {"id": "left", "operation": "fixture.optimize", "tool_version": "1.0"},
        {"id": "right", "operation": "fixture.optimize", "tool_version": "1.0"},
    ]
    plan = CalculationPlan.from_mapping(raw)
    existing = tmp_path / "ambiguous-stage.input"
    existing.write_text("FIXTURE_INPUT\n", encoding="utf-8")

    with pytest.raises(CalculationInputError) as error:
        prepare_calculation_input(
            plan,
            run_id="RUN-STAGE-AMBIGUOUS",
            target_id="case-ambiguous",
            structure_ref=_structure_ref(),
            existing_input_path=existing,
            format_id="fixture_text",
        )
    assert error.value.code == "INPUT_STAGE_AMBIGUOUS"

    result = prepare_calculation_input(
        plan,
        run_id="RUN-STAGE-EXPLICIT",
        target_id="case-ambiguous",
        structure_ref=_structure_ref(),
        existing_input_path=existing,
        format_id="fixture_text",
        context={"stage_id": "right"},
    )
    assert result["technical_validation_status"] == "PASS"



def test_issue245_handoff_runs_backend_parser_and_linter_without_new_custody(tmp_path):
    plan = _minimal_cp2k_input_plan()
    package_root = tmp_path / "package-integration"
    deck_path = package_root / "decks" / "M=4.inp"
    deck_path.parent.mkdir(parents=True)
    deck_bytes = (
        b"&GLOBAL\n  RUN_TYPE ENERGY\n&END GLOBAL\n"
        b"&FORCE_EVAL\n  METHOD Quickstep\n&END FORCE_EVAL\n"
    )
    deck_path.write_bytes(deck_bytes)
    deck_sha = hashlib.sha256(deck_bytes).hexdigest()
    handoff = {
        "source_kind": "USER_SUPPLIED",
        "package_id": "package-integration",
        "package_path": str(package_root),
        "package_digest": "c" * 64,
        "project_run_id": "RUN-245-INTEGRATION",
        "case_id": "M=4",
        "deck_path": "decks/M=4.inp",
        "deck_sha256": deck_sha,
        "deck_artifact_id": "ART-245-DECK",
        "structure_artifact_id": "ART-245-STRUCTURE",
        "structure_sha256": "a" * 64,
        "validation_report_digest": "f" * 64,
        "authorization_id": "AUTH-245-DO-NOT-COPY",
        "authorization_digest": "e" * 64,
        "backend_id": "ucas",
    }
    calls = []

    def linter(input_path):
        calls.append(str(input_path))
        return {"status": "passed", "cp2k_version": "2025.2"}

    result = validate_user_supplied_handoff(
        handoff,
        plan,
        input_backend_id="cp2k",
        format_id="cp2k_input",
        context={"cp2k_validator": linter},
    )

    record = result["calculation_input"]
    assert result["generator_called"] is False
    assert result["technical_validation_status"] == "PASS"
    assert record["file"]["artifact_id"] == "ART-245-DECK"
    assert record["file"]["sha256"] == deck_sha
    assert record["source"]["validation_report_digest"] == "f" * 64
    assert record["backend_id"] == "cp2k"
    assert handoff["backend_id"] == "ucas"
    assert "authorization_id" not in record["source"]
    assert "authorization_digest" not in record["source"]
    assert calls == [str(deck_path.resolve())]



def test_cp2k_linter_unavailable_is_blocked_not_reported_as_invalid_deck():
    backend = get_calculation_input_backend("cp2k")
    parsed = {"status": "PASS", "run_type": "ENERGY"}

    def unavailable_linter(input_path):
        raise FileNotFoundError("cp2klint executable missing")

    result = backend.validate_input(
        Path("deck.inp"),
        format_id="cp2k_input",
        parsed=parsed,
        context={"cp2k_validator": unavailable_linter},
    )

    assert result["status"] == "BLOCKED"
    assert "linter runtime is unavailable" in result["reason"]


def test_input_changed_during_lint_is_rejected(tmp_path, synthetic_backend):
    plan = _plan(synthetic_backend.capability.backend_id)
    existing = tmp_path / "mutating.input"
    existing.write_text("FIXTURE_INPUT\n", encoding="utf-8")

    def mutating_linter(input_path, *, format_id, parsed, context):
        Path(input_path).write_text("FIXTURE_INPUT\nmutated\n", encoding="utf-8")
        return {"status": "PASS"}

    synthetic_backend.validate_input = mutating_linter
    with pytest.raises(CalculationInputError) as error:
        prepare_calculation_input(
            plan,
            run_id="RUN-MUTATED",
            target_id="TARGET-MUTATED",
            structure_ref=_structure_ref(),
            existing_input_path=existing,
            format_id="fixture_text",
        )
    assert error.value.code == "INPUT_FILE_CHANGED_DURING_VALIDATION"
