from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts.calculation_input import get_calculation_input_backend
from pipeline_contracts.calculation_plan import PlanValidationError
from pipeline_contracts.model_plugins.structure.operation_policy import (
    compatible_calculation_operations,
    validate_calculation_operation_compatibility,
)
from pipeline_contracts.scientific_planning.calculation_plan_compiler import (
    build_frozen_calculation_plan_object,
    compile_runtime_calculation_plan,
)


_SHA = "a" * 64


def _planning_inputs(
    *,
    engine: str,
    model_family: str = "FINITE_CLUSTER",
    structure: dict | None = None,
    parameters: dict | None = None,
    operation: str | None = None,
    runtime_packages: list[str] | None = None,
    version: str = "5.0.4",
):
    artifact_id = "artifact-front-end-structure-1"
    artifact_sha = _SHA
    structure = structure or {
        "model_family": model_family,
        "elements": ["H", "H"],
        "positions": [[0.0, 0.0, 0.0], [0.0, 0.0, 0.74]],
        "pbc": [False, False, False],
        "periodicity": "NONE",
    }
    model_recipe = {
        "recipe_id": "recipe-1",
        "schema_version": "1.0.0",
        "model_type": model_family,
        "input_artifact_refs": [{"object_id": artifact_id, "sha256": artifact_sha}],
        "planning_metadata": {
            "planning_status": "READY",
            "object_sha256": "b" * 64,
        },
    }
    method_plan = {
        "method_plan_id": "method-1",
        "schema_version": "1.0.0",
        "engine": {"engine_id": engine, "version": version},
        "parameters": parameters or {},
        "capability_assessment": {
            "capability_record_ref": {
                "object_type": "EngineCapabilityRecord",
                "object_id": f"{engine}-capability-1",
                "schema_version": "1.0.0",
                "sha256": "c" * 64,
            }
        },
        "planning_metadata": {
            "planning_status": "READY",
            "object_sha256": "d" * 64,
        },
    }
    operation = operation or ("orca.sp" if engine == "orca" else "lammps.minimize")
    execution_plan = {
        "execution_plan_id": "execution-1",
        "schema_version": "1.0.0",
        "backend": {
            "backend_id": "mock",
            "adapter_id": "pipeline-input-generation",
            "adapter_version": "1.0.0",
        },
        "task_nodes": [{
            "task_id": "task-1",
            "operation_id": operation,
            "depends_on": [],
            "input_refs": [],
            "resource_profile_ref": "resource-profile-1",
        }],
        "runtime_packages": runtime_packages or [],
        "planning_metadata": {
            "planning_status": "READY",
            "object_sha256": "e" * 64,
        },
    }
    qc_plan = {
        "qc_plan_id": "qc-1",
        "schema_version": "1.0.0",
        "gates": [],
        "planning_metadata": {
            "planning_status": "READY",
            "object_sha256": "f" * 64,
        },
    }
    runtime_config = {
        "calculations": [{"id": "stage-1", "operation": operation}],
        "analysis": {"operation": "input.prepare"},
        "retry_policy": {"infrastructure_retries": 0},
    }
    runtime_execution = {
        "resources": {"nprocs": 2, "mpi_ranks": 1},
        "runtime_packages": runtime_packages or [],
    }
    approved_artifact = {
        "artifact_id": artifact_id,
        "sha256": artifact_sha,
        "model_family": model_family,
        "structure": structure,
    }
    approval_ref = {
        "object_type": "ModelApproval",
        "object_id": "approval-1",
        "schema_version": "1.0.0",
        "sha256": "9" * 64,
    }
    common = {
        "project_id": "project-1",
        "project_root": ".",
        "title": f"{engine} input test",
        "scientific_question": "Generate engine-specific input from a frozen frontend structure.",
        "model_recipe": model_recipe,
        "method_plan": method_plan,
        "execution_plan": execution_plan,
        "qc_plan": qc_plan,
        "runtime_config": runtime_config,
        "runtime_execution": runtime_execution,
        "approved_artifact": approved_artifact,
        "approval_ref": approval_ref,
    }
    return common


def _orca_inputs(**overrides):
    common = _planning_inputs(
        engine="orca",
        parameters={
            "functional": "B3LYP",
            "basis_set": "def2-SVP",
            "charge": 0,
            "multiplicity": 1,
            "solvent": "none",
            "orca_version_dialect": "orca_5",
        },
        **overrides,
    )
    return common


def _lammps_profile(potential_path: Path, *, include_packages: bool = True, include_sha: bool = True):
    payload = potential_path.read_bytes()
    force_field = {
        "family": "eam",
        "pair_style": "eam/alloy",
        "pair_coeff": ["* * Cu.eam.alloy Cu"],
        "files": [{
            "path": str(potential_path),
            "input_name": "Cu.eam.alloy",
            **({"sha256": hashlib.sha256(payload).hexdigest()} if include_sha else {}),
        }],
    }
    if include_packages:
        force_field["required_packages"] = ["MANYBODY"]
    return {
        "units": "metal",
        "atom_style": "atomic",
        "boundary": ["f", "f", "f"],
        "ensemble": {
            "kind": "minimize",
            "parameters": {
                "thermo_every": 10,
                "etol": 0.0,
                "ftol": 1.0e-8,
                "maxiter": 100,
                "maxeval": 1000,
            },
        },
        "atom_masses": {"Cu": 63.546},
        "force_field": force_field,
        "dry_run": True,
    }


def test_frontend_finite_structure_compiles_to_orca_inp(tmp_path):
    common = _orca_inputs()
    common["project_root"] = str(tmp_path)
    plan = compile_runtime_calculation_plan(**common, engine_name="orca")

    assert plan.input_backend_id == "orca"
    assert plan.method["model_family"] == "FINITE_CLUSTER"
    assert plan.structure["compatible_calculation_operations"] == [
        "lammps.minimize", "lammps.npt", "lammps.nvt", "orca.freq", "orca.opt", "orca.sp"
    ]

    deck = get_calculation_input_backend("orca").generate_input(
        plan, plan.calculations[0], context={},
    )
    input_path = tmp_path / "orca.inp"
    input_path.write_text(str(deck), encoding="utf-8")

    assert input_path.is_file()
    input_text = input_path.read_text(encoding="utf-8")
    assert "! B3LYP def2-SVP SP TightSCF" in input_text
    assert "* xyz 0 1" in input_text
    backend = get_calculation_input_backend("orca")
    context = {
        "method": plan.method, "structure": plan.structure,
        "model_family": "FINITE_CLUSTER",
        "resources": {"nprocs": 2}, "operation": "orca.sp",
    }
    parsed = backend.parse_input(input_path, format_id="orca_input", context=context)
    assert parsed["status"] == "PASS"
    validated = backend.validate_input(
        input_path, format_id="orca_input", parsed=parsed, context=context,
    )
    assert validated["status"] == "PASS"


def test_orca_periodic_frontend_structure_fails_closed_without_engine_fallback(tmp_path):
    structure = {
        "model_family": "PERIODIC_BULK",
        "elements": ["Cu"],
        "positions": [[0.0, 0.0, 0.0]],
        "pbc": [True, True, True],
    }
    common = _orca_inputs(model_family="PERIODIC_BULK", structure=structure)
    common["project_root"] = str(tmp_path)

    with pytest.raises(PlanValidationError, match="ORCA does not support periodic"):
        compile_runtime_calculation_plan(**common, engine_name="orca")


def test_unknown_engine_does_not_silently_route_to_cp2k(tmp_path):
    common = _orca_inputs()
    common["project_root"] = str(tmp_path)

    with pytest.raises(PlanValidationError, match="engine_name must explicitly select"):
        compile_runtime_calculation_plan(**common, engine_name="dftb+")


def test_frontend_finite_structure_compiles_to_lammps_input_and_data(tmp_path):
    potential_path = tmp_path / "Cu.eam"
    potential_path.write_bytes(b"offline synthetic EAM potential payload\n")
    structure = {
        "model_family": "FINITE_CLUSTER",
        "elements": ["Cu", "Cu"],
        "positions": [[1.0, 1.0, 1.0], [2.0, 1.0, 1.0]],
        "cell": {"bounds": [[0.0, 10.0], [0.0, 10.0], [0.0, 10.0]]},
        "pbc": [False, False, False],
    }
    common = _planning_inputs(
        engine="lammps",
        model_family="FINITE_CLUSTER",
        structure=structure,
        parameters={"md_profile": _lammps_profile(potential_path)},
        runtime_packages=["MANYBODY"],
        version="22 Jul 2025",
    )
    common["project_root"] = str(tmp_path)
    plan = compile_runtime_calculation_plan(**common, engine_name="lammps")

    assert plan.input_backend_id == "lammps"
    assert plan.metadata["runtime_version_required"] is True
    assert plan.metadata["runtime_version_detected"] is False

    input_path = tmp_path / "lammps" / "in.lammps"
    deck = get_calculation_input_backend("lammps").generate_input(
        plan, plan.calculations[0],
        context={
            "output_path": str(input_path),
            "runtime_packages": ["MANYBODY"],
            "dry_run": True,
        },
    )
    input_path.write_text(str(deck), encoding="utf-8")

    assert input_path.is_file()
    assert (input_path.parent / "structure.data").is_file()
    assert "read_data structure.data" in input_path.read_text(encoding="utf-8")
    assert "2 atoms" in (input_path.parent / "structure.data").read_text(encoding="utf-8")
    assert (input_path.parent / "Cu.eam.alloy").read_bytes() == potential_path.read_bytes()
    assert plan.method["md_profile"]["force_field"]["required_packages"] == ["MANYBODY"]
    backend = get_calculation_input_backend("lammps")
    context = {
        "operation": "lammps.minimize", "runtime_packages": ["MANYBODY"],
        "calculation_plan": plan,
    }
    parsed = backend.parse_input(input_path, format_id="lammps_input", context=context)
    assert parsed["status"] == "PASS"
    validated = backend.validate_input(
        input_path, format_id="lammps_input", parsed=parsed, context=context,
    )
    assert validated["status"] == "PASS"
    assert validated["required_packages"] == ["MANYBODY"]


@pytest.mark.parametrize(
    "force_field_mutation, expected_message",
    [
        ("remove_force_field", "MISSING_FORCE_FIELD"),
        ("remove_required_packages", "required_packages"),
        ("remove_potential_sha", "SHA-256"),
    ],
)
def test_lammps_missing_force_field_package_or_potential_sha_fails_closed(
    tmp_path, force_field_mutation, expected_message,
):
    potential_path = tmp_path / "Cu.eam"
    potential_path.write_bytes(b"offline synthetic EAM potential payload\n")
    profile = _lammps_profile(
        potential_path,
        include_packages=force_field_mutation != "remove_required_packages",
        include_sha=force_field_mutation != "remove_potential_sha",
    )
    if force_field_mutation == "remove_force_field":
        profile.pop("force_field")
    common = _planning_inputs(
        engine="lammps",
        structure={
            "model_family": "FINITE_CLUSTER",
            "elements": ["Cu"],
            "positions": [[1.0, 1.0, 1.0]],
            "cell": {"bounds": [[0.0, 10.0], [0.0, 10.0], [0.0, 10.0]]},
            "pbc": [False, False, False],
        },
        parameters={"md_profile": profile},
        runtime_packages=["MANYBODY"],
        version="22 Jul 2025",
    )
    common["project_root"] = str(tmp_path)

    with pytest.raises(PlanValidationError, match=expected_message):
        compile_runtime_calculation_plan(**common, engine_name="lammps")


def test_frozen_plan_keeps_explicit_orca_engine_binding(tmp_path):
    common = _orca_inputs()
    common["project_root"] = str(tmp_path)
    runtime_plan = compile_runtime_calculation_plan(**common, engine_name="orca")
    common["method_plan"]["capability_assessment"]["capability_record_ref"] = {
        "object_type": "EngineCapabilityRecord",
        "object_id": "orca-capability",
        "schema_version": "1.0.0",
        "sha256": "c" * 64,
    }
    common["execution_plan"]["task_nodes"][0]["operation_id"] = "orca.sp"
    intent = {
        "intent_id": "intent-1",
        "schema_version": "1.0.0",
        "project_id": "project-1",
        "research_question": "Why does the finite cluster bind?",
        "planning_metadata": {"object_sha256": "1" * 64},
    }
    research = {
        "plan_id": "research-1",
        "schema_version": "1.0.0",
        "planning_metadata": {"object_sha256": "2" * 64},
    }
    bundle = {
        "scientific_intent": intent,
        "research_plan": research,
        "model_recipes": [common["model_recipe"]],
        "method_plan": common["method_plan"],
        "execution_plan": common["execution_plan"],
        "qc_plan": common["qc_plan"],
        "planning_metadata": {"source_evidence_refs": [], "selection_records": []},
    }

    frozen = build_frozen_calculation_plan_object(
        bundle=bundle,
        runtime_plan=runtime_plan,
        approval_ref=common["approval_ref"],
        frozen_at="2026-12-12T00:00:00Z",
        engine_name="orca",
    )

    assert frozen["engine_binding"]["engine_id"] == "orca"
    assert frozen["engine_binding"]["engine_version"] == "5.0.4"
    assert frozen["engine_binding"]["plugin_id"] == (
        "pipeline_contracts.input_backends.orca.OrcaCalculationInputBackend"
    )
    assert frozen["engine_binding"]["plugin_version"] == "1.0.0"
    assert frozen["task_graph"][0]["operation_id"] == "orca.sp"


def test_structure_operation_policy_exposes_orca_and_lammps_routes():
    finite = set(compatible_calculation_operations("FINITE_CLUSTER"))
    assert finite == {
        "orca.sp", "orca.opt", "orca.freq",
        "lammps.minimize", "lammps.nvt", "lammps.npt",
    }
    assert validate_calculation_operation_compatibility(
        "COORDINATION_COMPLEX", ["orca.opt", "lammps.minimize"],
    ) == ["lammps.minimize", "orca.opt"]

    periodic = set(compatible_calculation_operations("PERIODIC_BULK", periodicity=True))
    assert periodic == {"lammps.minimize", "lammps.nvt", "lammps.npt"}
    with pytest.raises(ValueError, match="orca.sp"):
        validate_calculation_operation_compatibility(
            "PERIODIC_BULK", ["orca.sp"], periodicity=True,
        )


def test_versioned_structure_descriptors_declare_engine_operation_compatibility():
    from pipeline_contracts.model_plugins.structure.operation_policy import load_operation_descriptor

    finite = load_operation_descriptor("build_finite_metal_cluster", "1.0.2")
    coordination = load_operation_descriptor("build_explicit_coordination_complex", "1.0.0")
    expected = {
        "orca.sp", "orca.opt", "orca.freq",
        "lammps.minimize", "lammps.nvt", "lammps.npt",
    }
    assert set(finite["compatible_calculation_operations"]) == expected
    assert set(coordination["compatible_calculation_operations"]) == expected


def test_lammps_requires_an_audited_version_and_declared_target_packages(tmp_path):
    potential_path = tmp_path / "Cu.eam"
    potential_path.write_bytes(b"offline synthetic EAM potential payload\n")
    profile = _lammps_profile(potential_path)
    structure = {
        "model_family": "FINITE_CLUSTER",
        "elements": ["Cu"],
        "positions": [[1.0, 1.0, 1.0]],
        "cell": {"bounds": [[0.0, 10.0], [0.0, 10.0], [0.0, 10.0]]},
        "pbc": [False, False, False],
    }
    unlisted_version = _planning_inputs(
        engine="lammps", structure=structure,
        parameters={"md_profile": profile}, runtime_packages=["MANYBODY"],
        version="1 Jan 2024",
    )
    unlisted_version["project_root"] = str(tmp_path)
    with pytest.raises(PlanValidationError, match="not one of the audited documented versions"):
        compile_runtime_calculation_plan(**unlisted_version, engine_name="lammps")

    missing_runtime_packages = _planning_inputs(
        engine="lammps", structure=structure,
        parameters={"md_profile": profile}, runtime_packages=[],
        version="22 Jul 2025",
    )
    missing_runtime_packages["project_root"] = str(tmp_path)
    with pytest.raises(PlanValidationError, match="runtime must explicitly declare available runtime_packages"):
        compile_runtime_calculation_plan(**missing_runtime_packages, engine_name="lammps")


def test_frozen_plan_keeps_explicit_lammps_engine_and_backend_binding(tmp_path):
    potential_path = tmp_path / "Cu.eam"
    potential_path.write_bytes(b"offline synthetic EAM potential payload\n")
    structure = {
        "model_family": "FINITE_CLUSTER",
        "elements": ["Cu"],
        "positions": [[1.0, 1.0, 1.0]],
        "cell": {"bounds": [[0.0, 10.0], [0.0, 10.0], [0.0, 10.0]]},
        "pbc": [False, False, False],
    }
    common = _planning_inputs(
        engine="lammps", structure=structure,
        parameters={"md_profile": _lammps_profile(potential_path)},
        runtime_packages=["MANYBODY"], version="22 Jul 2025",
    )
    common["project_root"] = str(tmp_path)
    runtime_plan = compile_runtime_calculation_plan(**common, engine_name="lammps")
    bundle = {
        "scientific_intent": {
            "intent_id": "intent-lammps", "schema_version": "1.0.0",
            "project_id": "project-1", "research_question": "How does the cluster relax?",
            "planning_metadata": {"object_sha256": "1" * 64},
        },
        "research_plan": {
            "plan_id": "research-lammps", "schema_version": "1.0.0",
            "planning_metadata": {"object_sha256": "2" * 64},
        },
        "model_recipes": [common["model_recipe"]],
        "method_plan": common["method_plan"],
        "execution_plan": common["execution_plan"],
        "qc_plan": common["qc_plan"],
        "planning_metadata": {"source_evidence_refs": [], "selection_records": []},
    }

    frozen = build_frozen_calculation_plan_object(
        bundle=bundle, runtime_plan=runtime_plan,
        approval_ref=common["approval_ref"],
        frozen_at="2026-12-12T00:00:00Z", engine_name="lammps",
    )

    assert frozen["engine_binding"]["engine_id"] == "lammps"
    assert frozen["engine_binding"]["engine_version"] == "22 Jul 2025"
    assert frozen["engine_binding"]["plugin_id"] == (
        "pipeline_contracts.input_backends.lammps.LAMMPSCalculationInputBackend"
    )
    assert frozen["engine_binding"]["plugin_version"] == "0.1.0"
    assert frozen["task_graph"][0]["operation_id"] == "lammps.minimize"
