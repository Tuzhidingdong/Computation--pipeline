from __future__ import annotations

import pytest

from pipeline_contracts.calculation_input import (
    CalculationInputError,
    get_calculation_input_backend,
    list_calculation_input_backends,
    prepare_calculation_input,
)
from pipeline_contracts.reporting_registry import ParserRegistry
from pipeline_contracts.scientific_planning.engines.registry import (
    find_capabilities,
    route_capability,
)


def test_builtin_input_registry_exposes_cp2k_orca_and_lammps_without_aliasing() -> None:
    backends = {item.backend_id: item for item in list_calculation_input_backends()}
    assert {"cp2k", "orca", "lammps"} <= set(backends)
    assert get_calculation_input_backend("CP2K").capability.backend_id == "cp2k"
    assert get_calculation_input_backend("orca").capability.operations == (
        "orca.sp", "orca.opt", "orca.freq", "orca.opt_freq"
    )
    assert get_calculation_input_backend("lammps").capability.operations == (
        "lammps.minimize", "lammps.nvt", "lammps.npt"
    )
    assert "generate_input" in backends["cp2k"].capabilities
    assert "generate_input" in backends["orca"].capabilities
    assert "generate_input" in backends["lammps"].capabilities
    assert {"parse_input", "validate_input", "probe_runtime_version"} <= set(
        backends["lammps"].capabilities
    )
    assert backends["lammps"].metadata["implementation_status"] == "IMPLEMENTED_INPUT_BACKEND"


def test_orca_periodic_slab_and_bulk_are_rejected_fail_closed() -> None:
    for model_family in ("PERIODIC_SLAB", "PERIODIC_BULK"):
        result = route_capability({
            "engine": "ORCA",
            "task_type": "orca.opt",
            "model_family": model_family,
            "execution_mode": "mock",
        })
        assert result["status_code"] == "UNSUPPORTED_ENGINE_CAPABILITY"
        assert result["blocker_codes"] == ["UNSUPPORTED_ENGINE_CAPABILITY"]
        assert result["can_enter_real_preflight"] is False


def test_orca_finite_system_task_families_are_declared_but_not_executable() -> None:
    for task_type in ("orca.sp", "orca.opt", "orca.freq"):
        assert find_capabilities("ORCA", task_type)
        result = route_capability({
            "engine": "orca",
            "task_type": task_type,
            "model_family": "FINITE_CLUSTER",
            "execution_mode": "real",
            "method": {
                "electronic_method": "B3LYP",
                "basis_set": "def2-SVP",
                "charge": 0,
                "multiplicity": 1,
                "solvent": "none",
            },
        })
        assert result["integration_status"] == "PLANNABLE_ONLY"
        assert result["can_enter_real_preflight"] is False
        assert result["status_code"] == "UNSUPPORTED_ENGINE_CAPABILITY"


def test_lammps_requires_an_explicit_force_field_declaration() -> None:
    result = route_capability({
        "engine": "LAMMPS",
        "task_type": "lammps.minimize",
        "model_family": "PERIODIC_BULK",
        "method": {},
    })
    assert result["status_code"] == "UNSUPPORTED_ENGINE_CAPABILITY"
    assert "force_field" in result["missing_prerequisites"]


def test_lammps_md_task_types_and_engine_categories_are_declared() -> None:
    for task_type in ("lammps.minimize", "lammps.nvt", "lammps.npt"):
        assert find_capabilities("LAMMPS", task_type)
    capability = find_capabilities("LAMMPS", "lammps.npt")[0]
    assert set(capability["engine_categories"]) == {
        "classical_md", "reactive_md", "mlip_md"
    }


def test_declared_orca_backend_never_falls_back_to_cp2k(tmp_path) -> None:
    class Plan:
        execution = {"input_backend_id": "orca"}
        calculations = ({"id": "target-1", "operation": "cp2k.energy"},)

        def require_valid(self, *, include_backend_plan=True):
            raise AssertionError("foreign-engine operation must block before generic plan validation")

    with pytest.raises(CalculationInputError) as error:
        prepare_calculation_input(
            Plan(),
            run_id="run-1",
            target_id="target-1",
            structure_ref={"artifact_id": "structure", "sha256": "a" * 64},
            existing_input_path=tmp_path / "not-created.inp",
        )
    assert error.value.code == "UNSUPPORTED_ENGINE_CAPABILITY"


def test_lammps_backend_rejects_foreign_operation_without_cp2k_fallback() -> None:
    class Plan:
        execution = {"input_backend_id": "lammps"}
        calculations = ({"id": "target-1", "operation": "cp2k.energy"},)

        def require_valid(self, *, include_backend_plan=True):
            raise AssertionError("undeclared engine operation must block before generic validation")

    with pytest.raises(CalculationInputError) as error:
        prepare_calculation_input(
            Plan(),
            run_id="run-1",
            target_id="target-1",
            structure_ref={"artifact_id": "structure", "sha256": "a" * 64},
            existing_input_path="unused.inp",
        )
    assert error.value.code == "UNSUPPORTED_ENGINE_CAPABILITY"


def test_reporting_registry_passes_authoritative_engine_name_to_parser() -> None:
    observed = {}

    class CaptureParser:
        engine_id = "ORCA"

        def parse(self, output_text, input_text="", *, engine_name=None, **kwargs):
            observed["engine_name"] = engine_name
            observed["output_text"] = output_text
            return {"engine_name": engine_name}

    registry = ParserRegistry()
    registry.register("orca", CaptureParser())
    assert registry.parse("ORCA", "ORCA OUTPUT") == {"engine_name": "ORCA"}
    assert observed == {"engine_name": "ORCA", "output_text": "ORCA OUTPUT"}
    with pytest.raises(ValueError, match="cannot override"):
        registry.parse("ORCA", "ORCA OUTPUT", engine_name="CP2K")


def test_mixed_orca_and_cp2k_operations_fail_closed_without_backend_ambiguity(tmp_path) -> None:
    class Plan:
        execution = {}
        calculations = (
            {"id": "target-orca", "operation": "orca.opt"},
            {"id": "target-cp2k", "operation": "cp2k.energy"},
        )

        def require_valid(self, *, include_backend_plan=True):
            raise AssertionError("mixed engine operation routes must fail before generic validation")

    with pytest.raises(CalculationInputError) as error:
        prepare_calculation_input(
            Plan(),
            run_id="run-mixed",
            target_id="target-orca",
            structure_ref={"artifact_id": "structure", "sha256": "a" * 64},
            existing_input_path=tmp_path / "not-created.inp",
        )
    assert error.value.code == "UNSUPPORTED_ENGINE_CAPABILITY"
