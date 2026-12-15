from __future__ import annotations

from copy import deepcopy

import pytest

from pipeline_contracts.calculation_plan import CalculationPlan, PlanValidationError
from pipeline_contracts.calculation_input import (
    CalculationInputError,
    get_calculation_input_backend,
)
from pipeline_contracts.scientific_planning.calculation_plan_compiler import (
    expand_owner_approved_spin_branches,
)


PROJECT = "SYNTHETIC_SPIN_PROJECT"
RUN = "SYNTHETIC_SPIN_RUN"
TARGET = "SYNTHETIC_CU13_TARGET"
STRUCTURE_ARTIFACT = "SYNTHETIC_CU13_STRUCTURE_ARTIFACT"
STRUCTURE_SHA = "a" * 64


def _owner_decision(subject, value, token):
    return {
        "decision_id": f"owner-decision-{token}",
        "subject": subject,
        "status": "APPROVED_BY_USER",
        "selected_value": deepcopy(value),
        "project_id": PROJECT,
        "project_run_id": RUN,
        "target_id": TARGET,
        "owner_identity": "SYNTHETIC_TEST_OWNER",
        "owner_authority": "PROJECT_OWNER",
        "requires_user_approval": False,
        "approval_ref": {
            "object_type": "LifecycleOwnerDecisionRecord",
            "object_id": f"decision-record-{token}",
            "sha256": (token[0].lower() * 64),
        },
    }


def _model_recipe():
    return {
        "schema_version": "1.1.0",
        "recipe_id": "recipe-cu13-spin-test",
        "project_id": PROJECT,
        "project_run_id": RUN,
        "target_id": TARGET,
        "model_type": "FINITE_CLUSTER",
        "composition": {"Cu": 13},
        "electronic_state": {
            "charge": 0,
            "multiplicity": 2,
            "multiplicities": [2, 4, 6],
            "spin_label": "Owner-approved open-shell branch set",
        },
        "decision_records": [
            _owner_decision(
                "model_recipe.construction_mode",
                "OWNER_APPROVED_BUILDER_GENERATION",
                "A",
            ),
            _owner_decision(
                "model_recipe.electronic_state.charge",
                0,
                "B",
            ),
            _owner_decision(
                "model_recipe.electronic_state.multiplicities",
                [2, 4, 6],
                "C",
            ),
        ],
    }


def _raw_plan():
    return {
        "schema_version": "1.0",
        "plan_id": "synthetic-cu13-spin-plan",
        "title": "Synthetic Cu13 spin-branch regression",
        "scientific_question": "Verify same-structure open-shell calculation branches",
        "project_root": ".",
        "structure": {
            "artifact_id": STRUCTURE_ARTIFACT,
            "sha256": STRUCTURE_SHA,
            "cell": {
                "a": 15.0, "b": 15.0, "c": 15.0,
                "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
            },
            "system_type": "finite_cluster",
        },
        "method": {
            "xc": "PBE",
            "basis_set": "DZVP-MOLOPT-SR-GTH",
            "pseudopotential": "GTH-PBE",
            "cutoff_ry": 500,
            "rel_cutoff_ry": 60,
            "charge": 0,
            "multiplicity": 2,
            "uks": True,
            "is_metal": True,
            "center_coordinates": True,
            "cell_periodicity": "NONE",
            "poisson_periodicity": "NONE",
            "poisson_solver": "MT",
            "basis_file_name": "BASIS_MOLOPT",
            "potential_file_name": "GTH_POTENTIALS",
            "kind_definitions": {
                "Cu": {
                    "element": "Cu",
                    "basis_set": "DZVP-MOLOPT-SR-GTH",
                    "potential": "GTH-PBE",
                },
            },
            "scf": {
                "method": "OT",
                "eps_scf": 1.0e-6,
                "max_scf": 120,
            },
        },
        "calculations": [
            {
                "id": "geo-opt",
                "operation": "cp2k.geo_opt",
                "tool_version": "2026.1",
                "output_files": {
                    "cp2k_output": "geo-opt.out",
                    "optimized_structure": "geo-opt.xyz",
                },
            },
            {
                "id": "energy",
                "operation": "cp2k.energy",
                "tool_version": "2026.1",
                "depends_on": ["geo-opt"],
                "output_files": {"cp2k_output": "energy.out"},
            },
        ],
        "execution": {
            "backend": "cp2k",
            "input_backend_id": "cp2k",
            "resources": {"mpi_ranks": 16, "total_mem_gb": 128},
        },
        "analysis": {"operation": "dft.artifact.read"},
        "quality_gates": {"geo_opt_converged": {"required": True}},
        "retry_policy": {"infrastructure_retries": 0},
        "metadata": {},
    }


def _expanded_plan():
    base = CalculationPlan.from_mapping(_raw_plan())
    base.require_valid()
    recipe = _model_recipe()
    expanded = expand_owner_approved_spin_branches(
        base,
        recipe,
        project_id=PROJECT,
        project_run_id=RUN,
        target_id=TARGET,
        approved_artifact={
            "artifact_id": STRUCTURE_ARTIFACT,
            "structure_sha256": STRUCTURE_SHA,
        },
    )
    expanded.require_valid()
    return expanded


def test_owner_multiplicity_decision_expands_one_plan_into_three_same_cycle_branches():
    plan = _expanded_plan()
    geo = [item for item in plan.calculations if item["operation"] == "cp2k.geo_opt"]
    energy = [item for item in plan.calculations if item["operation"] == "cp2k.energy"]

    assert len(geo) == len(energy) == 3
    assert [item["spin_multiplicity"] for item in geo] == [2, 4, 6]
    assert len({item["adsorption_cycle_id"] for item in plan.calculations}) == 1
    assert plan.metadata["adsorption_cycle"]["cycle_id"] == plan.metadata["spin_branch_contract"]["cycle_id"]
    assert plan.metadata["adsorption_cycle"]["structure_artifact_id"] == STRUCTURE_ARTIFACT
    assert plan.metadata["adsorption_cycle"]["structure_sha256"] == STRUCTURE_SHA
    assert all(item["method_overrides"]["charge"] == 0 for item in geo)
    assert all(item["method_overrides"]["uks"] is True for item in geo)
    assert all(item["method_overrides"]["scf"]["method"] == "DIAGONALIZATION" for item in geo)
    assert all(item["method_overrides"]["strict_diagonalization"] is True for item in geo)
    assert all(item["method_overrides"]["is_metal"] is True for item in geo)
    assert all(
        energy_stage["depends_on"] == [geo_stage["id"]]
        for energy_stage in energy
        for geo_stage in geo
        if energy_stage["spin_branch_id"] == geo_stage["spin_branch_id"]
    )
    assert len({
        item["output_files"]["cp2k_output"]
        for item in plan.calculations
    }) == 6


def test_unbranched_legacy_plan_defers_energy_until_geo_opt_converges():
    raw = _raw_plan()
    # Older single-spin plans may rely on the implicit GEO_OPT -> unique ENERGY
    # transition instead of carrying an explicit depends_on edge.
    raw["calculations"][1].pop("depends_on", None)
    raw["calculations"][1].pop("dependencies", None)
    plan = CalculationPlan.from_mapping(raw)
    plan.require_valid()

    backend = get_calculation_input_backend("cp2k")
    initial = backend.compile_initial_tasks(plan)
    assert [item["operation"] for item in initial] == ["cp2k.geo_opt"]
    dependent = backend.compile_dependent_task(
        plan,
        initial[0],
        {"artifact_id": "OPTIMIZED-STRUCTURE", "sha256": STRUCTURE_SHA},
    )
    assert dependent["operation"] == "cp2k.energy"
    assert dependent["stage_id"] == "energy"


def test_unbranched_multiple_geo_roots_cannot_share_an_implicit_energy_stage():
    raw = _raw_plan()
    second_geo = deepcopy(raw["calculations"][0])
    second_geo["id"] = "geo-opt-second"
    second_geo["output_files"] = {
        "cp2k_output": "geo-opt-second.out",
        "optimized_structure": "geo-opt-second.xyz",
    }
    raw["calculations"].insert(1, second_geo)
    raw["calculations"][2].pop("depends_on", None)
    plan = CalculationPlan.from_mapping(raw)
    plan.require_valid()

    backend = get_calculation_input_backend("cp2k")
    initial = backend.compile_initial_tasks(plan)
    assert len(initial) == 2
    assert {item["stage_id"] for item in initial} == {"geo-opt", "geo-opt-second"}
    with pytest.raises(CalculationInputError, match="no declared cp2k.energy stage"):
        backend.compile_dependent_task(
            plan,
            initial[0],
            {"artifact_id": "OPTIMIZED-STRUCTURE", "sha256": STRUCTURE_SHA},
        )


def test_spin_expansion_fails_closed_without_exact_owner_decision_records():
    base = CalculationPlan.from_mapping(_raw_plan())
    recipe = _model_recipe()
    recipe["decision_records"] = [
        row for row in recipe["decision_records"]
        if row["subject"] != "model_recipe.electronic_state.multiplicities"
    ]
    with pytest.raises(PlanValidationError, match="multiplicities"):
        expand_owner_approved_spin_branches(
            base, recipe,
            project_id=PROJECT, project_run_id=RUN, target_id=TARGET,
            approved_artifact={"artifact_id": STRUCTURE_ARTIFACT, "structure_sha256": STRUCTURE_SHA},
        )


def test_cp2k_backend_rejects_owner_spin_branch_override_tampering():
    plan = _expanded_plan()
    raw = plan.as_dict()
    raw["calculations"][0]["method_overrides"]["uks"] = False
    with pytest.raises(PlanValidationError, match="spin branch"):
        CalculationPlan.from_mapping(raw).require_valid()


def test_cp2k_backend_compiles_all_initial_spin_tasks_and_matches_energy_by_branch():
    plan = _expanded_plan()
    backend = get_calculation_input_backend("cp2k")
    tasks = backend.compile_initial_tasks(plan)
    assert len(tasks) == 3
    assert [item["parameters"]["method"]["multiplicity"] for item in tasks] == [2, 4, 6]
    assert all(item["parameters"]["method"]["uks"] is True for item in tasks)
    assert all(
        item["parameters"]["method"]["scf"]["method"] == "DIAGONALIZATION"
        for item in tasks
    )

    for task in tasks:
        dependent = backend.compile_dependent_task(
            plan,
            task,
            {"artifact_id": f"OPT-{task['spin_branch_id']}", "sha256": STRUCTURE_SHA},
        )
        assert dependent["spin_branch_id"] == task["spin_branch_id"]
        assert dependent["parameters"]["method"]["multiplicity"] == task["parameters"]["method"]["multiplicity"]
        assert dependent["stage_id"] == next(
            item["id"] for item in plan.calculations
            if item["operation"] == "cp2k.energy"
            and item["spin_branch_id"] == task["spin_branch_id"]
        )


class _RecordingBuilder:
    def __init__(self):
        self.arguments = None

    def build_finite_system(self, **kwargs):
        self.arguments = dict(kwargs)
        atoms = kwargs["atoms"]
        cell = kwargs["cell"]
        coordinates = "\n".join(
            f"      {kind} {x:.8f} {y:.8f} {z:.8f}"
            for kind, x, y, z in atoms
        )
        return (
            "&GLOBAL\n"
            "  PROJECT cu13_spin_test\n"
            f"  RUN_TYPE {kwargs['run_type']}\n"
            "&END GLOBAL\n"
            "&FORCE_EVAL\n"
            "  METHOD QS\n"
            "  &DFT\n"
            f"    BASIS_SET_FILE_NAME {kwargs['basis_file_name']}\n"
            f"    POTENTIAL_FILE_NAME {kwargs['potential_file_name']}\n"
            "    &MGRID\n"
            f"      CUTOFF {kwargs['cutoff_ry']}\n"
            f"      REL_CUTOFF {kwargs['rel_cutoff_ry']}\n"
            "    &END MGRID\n"
            "    &SCF\n"
            f"      CHARGE {kwargs['total_charge']}\n"
            f"      MULTIPLICITY {kwargs['multiplicity']}\n"
            "      UKS .TRUE.\n"
            f"      EPS_SCF {kwargs['eps_scf']}\n"
            "      &DIAGONALIZATION\n"
            "        ALGORITHM STANDARD\n"
            "      &END DIAGONALIZATION\n"
            "    &END SCF\n"
            "    &POISSON\n"
            "      PERIODIC NONE\n"
            "      PSOLVER MT\n"
            "    &END POISSON\n"
            "  &END DFT\n"
            "  &SUBSYS\n"
            "    &CELL\n"
            f"      ABC {cell['a']} {cell['b']} {cell['c']}\n"
            "      PERIODIC NONE\n"
            "    &END CELL\n"
            "    &COORD\n"
            f"{coordinates}\n"
            "    &END COORD\n"
            "    &KIND Cu\n"
            "      ELEMENT Cu\n"
            "      BASIS_SET DZVP-MOLOPT-SR-GTH\n"
            "      POTENTIAL GTH-PBE\n"
            "    &END KIND\n"
            "  &END SUBSYS\n"
            "&END FORCE_EVAL\n"
            "&MOTION\n"
            "  &GEO_OPT\n"
            "    MAX_ITER 200\n"
            "  &END GEO_OPT\n"
            "&END MOTION\n"
        )


def test_cp2k_generator_routes_each_owner_spin_branch_through_metallic_uks_advisor():
    pytest.importorskip("ase")
    from ase.cluster import Icosahedron

    plan = _expanded_plan()
    atoms = Icosahedron("Cu", noshells=2, latticeconstant=3.615)
    atoms.set_cell([15.0, 15.0, 15.0])
    atoms.center()
    cell = {
        "a": float(atoms.cell.lengths()[0]),
        "b": float(atoms.cell.lengths()[1]),
        "c": float(atoms.cell.lengths()[2]),
        "alpha": 90.0,
        "beta": 90.0,
        "gamma": 90.0,
    }
    positions = atoms.get_positions().tolist()
    symbols = atoms.get_chemical_symbols()
    backend = get_calculation_input_backend("cp2k")
    geo_stages = [
        item for item in plan.calculations if item["operation"] == "cp2k.geo_opt"
    ]

    for stage in geo_stages:
        builder = _RecordingBuilder()
        multiplicity = stage["spin_multiplicity"]
        geometry = {
            "elements": symbols,
            "positions": positions,
            "atom_count": len(symbols),
            "cell": cell,
            "boundary_conditions": "NONE",
            "system_type": "finite_cluster",
            "charge": 0,
            "multiplicity": multiplicity,
            "is_metallic": True,
            "strict_diagonalization": True,
            "psolver": "MT",
        }
        deck = backend.generate_input(
            plan,
            stage,
            context={
                "cp2k_builder": builder,
                "atoms": [
                    (symbol, float(point[0]), float(point[1]), float(point[2]))
                    for symbol, point in zip(symbols, positions)
                ],
                "cp2k_advisor_geometry": geometry,
                "resources": {"total_mem_gb": 128.0, "mpi_ranks": 16},
                "project_name": f"cu13-m{multiplicity}",
            },
        )
        assert builder.arguments["total_charge"] == 0
        assert builder.arguments["multiplicity"] == multiplicity
        assert builder.arguments["uks"] is True
        assert builder.arguments["scf_method"] == "DIAGONALIZATION"
        assert deck.generation_status in {"PASS", "PASS_AFTER_REWRITE"}
        assert "&DIAGONALIZATION" in str(deck)
        assert "&OT" not in str(deck)
        assert "&SMEAR ON" in str(deck)
        assert "ADDED_MOS" in str(deck)
        assert "UKS .TRUE." in str(deck)
        assert f"MULTIPLICITY {multiplicity}" in str(deck)
        assert "PERIODIC NONE" in str(deck)
        assert validate_cp2k_square_mpi(deck) is True


def validate_cp2k_square_mpi(deck):
    # The Advisor receipt is exposed on the string-compatible draft object.
    resources = getattr(deck, "resources", {}) or {}
    ranks = resources.get("mpi_ranks")
    if not isinstance(ranks, int) or isinstance(ranks, bool):
        return False
    root = int(round(ranks ** 0.5))
    return root * root == ranks


@pytest.mark.parametrize(
    ("branch_status", "expected_status", "expected_event"),
    [
        (
            "PREPARED_AND_REGISTERED",
            "PREPARED_AND_REGISTERED",
            "CP2K_SPIN_BRANCH_INPUTS_PREPARED",
        ),
        (
            "BLOCKED",
            "BLOCKED",
            "CP2K_SPIN_BRANCH_INPUT_PREPARATION_BLOCKED",
        ),
    ],
)
def test_project_pipeline_fans_out_and_aggregates_owner_spin_prepared_inputs(
    tmp_path, monkeypatch, branch_status, expected_status, expected_event,
):
    """The ProjectPipeline fan-out must preserve all branch receipts and fail closed."""
    import hashlib
    import json
    from pathlib import Path

    from pipeline_contracts.project_pipeline import ProjectPipeline

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        plan = _expanded_plan()
        run_id = RUN
        run_root = pipeline._run_root(run_id)
        run_root.mkdir(parents=True, exist_ok=True)
        plan_path = run_root / "calculation_plan.json"
        plan_path.write_text(
            json.dumps(plan.as_dict(), ensure_ascii=False, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        plan_file_sha = hashlib.sha256(plan_path.read_bytes()).hexdigest()
        frozen_outputs = {
            "plan_path": str(plan_path),
            "plan_file_sha256": plan_file_sha,
            "plan_id": plan.plan_id,
            "plan_sha256": plan.sha256,
        }
        stage_rows = {
            "MODEL_APPROVAL": {"status": "COMPLETED", "outputs": {}},
            "MODEL_ARTIFACT_FREEZE": {"status": "COMPLETED", "outputs": {}},
            "CALCULATION_PLAN": {"status": "COMPLETED", "outputs": frozen_outputs},
            "WORKFLOW_EXECUTION": {"status": "PENDING", "outputs": {}},
        }
        monkeypatch.setattr(
            pipeline.lifecycle,
            "stage",
            lambda requested_run_id, stage_name: stage_rows[stage_name],
        )
        monkeypatch.setattr(
            pipeline,
            "_approved_model_inputs",
            lambda _run_id, _api, _root: (
                {
                    "artifact_id": STRUCTURE_ARTIFACT,
                    "structure_sha256": STRUCTURE_SHA,
                },
                {"target_id": TARGET},
                tmp_path / "approved.extxyz",
                tmp_path,
            ),
        )
        monkeypatch.setattr(
            "pipeline_contracts.project_pipeline._verify_cp2k_basis_potential_assets",
            lambda _profile: {},
        )
        emitted_events = []
        monkeypatch.setattr(
            pipeline.store,
            "event",
            lambda _run_id, _task_id, event_name, payload: emitted_events.append(
                (event_name, deepcopy(dict(payload)))
            ),
        )

        prepared_branch_ids = []

        def prepare_one_branch(requested_run_id, **kwargs):
            assert requested_run_id == run_id
            branch_id = str(kwargs["spin_branch_id"])
            prepared_branch_ids.append(branch_id)
            receipt_path = run_root / f"synthetic-{branch_id}.json"
            receipt_path.write_text(
                json.dumps({"spin_branch_id": branch_id, "status": branch_status}),
                encoding="utf-8",
            )
            return {
                "status": branch_status,
                "spin_branch_id": branch_id,
                "input_artifact_id": f"INPUT-{branch_id}" if branch_status == "PREPARED_AND_REGISTERED" else None,
                "input_sha256": "f" * 64 if branch_status == "PREPARED_AND_REGISTERED" else None,
                "record_path": str(receipt_path),
                "resource_overrides": {"mpi_ranks": 16},
                "diagnostics": [] if branch_status == "PREPARED_AND_REGISTERED" else [
                    {"code": "SYNTHETIC_BRANCH_BLOCKED", "blocks_execution": True},
                ],
            }

        # The outer call runs the real ProjectPipeline fan-out/aggregate code;
        # only each branch's already-covered single-input preparation result is
        # substituted so this test isolates the durable multi-branch contract.
        monkeypatch.setattr(pipeline, "prepare_cp2k_inputs", prepare_one_branch)
        result = ProjectPipeline.prepare_cp2k_inputs(
            pipeline,
            run_id,
            data_analysis_api=object(),
            chem_scitoolkit={},
            data_analysis_project_root=tmp_path,
        )

        expected_branches = [
            str(item["spin_branch_id"])
            for item in plan.metadata["spin_branch_contract"]["branches"]
        ]
        assert prepared_branch_ids == expected_branches
        assert result["status"] == expected_status
        assert result["all_branches_prepared"] is (branch_status == "PREPARED_AND_REGISTERED")
        assert result["input_artifact_registered"] is (branch_status == "PREPARED_AND_REGISTERED")
        assert [item["spin_branch_id"] for item in result["prepared_inputs"]] == expected_branches
        assert [item["multiplicity"] for item in result["prepared_inputs"]] == [2, 4, 6]
        assert all(item["record_sha256"] and len(item["record_sha256"]) == 64 for item in result["prepared_inputs"])
        assert result["resource_overrides"] == {
            branch_id: {"mpi_ranks": 16} for branch_id in expected_branches
        }
        assert result["execution_status"] == "NOT_STARTED"
        assert result["workflow_run_created"] is False
        assert result["scheduler_submission"] == "NOT_REQUESTED"
        assert emitted_events[-1][0] == expected_event
        assert emitted_events[-1][1]["calculation_plan_sha256"] == plan.sha256
        assert emitted_events[-1][1]["approved_structure_sha256"] == STRUCTURE_SHA
        assert Path(result["record_path"]).is_file()
    finally:
        pipeline.close()


def test_arbitrary_owner_multiplicity_list_routes_closed_shell_large_gap_and_open_shell_independently():
    recipe = _model_recipe()
    recipe["composition"] = {"C": 2}
    recipe["electronic_state"].update({
        "charge": 0,
        "multiplicity": 1,
        "multiplicities": [1, 3],
        "band_gap_ev": 2.0,
        "is_metal": False,
    })
    mult_decision = next(
        row for row in recipe["decision_records"]
        if row["subject"] == "model_recipe.electronic_state.multiplicities"
    )
    mult_decision["selected_value"] = [1, 3]

    raw = _raw_plan()
    raw["method"].update({
        "multiplicity": 1,
        "uks": False,
        "is_metal": False,
        "band_gap_ev": 2.0,
        "kind_definitions": {
            "C": {
                "element": "C",
                "basis_set": "DZVP-MOLOPT-SR-GTH",
                "potential": "GTH-PBE",
            },
        },
        "scf": {
            "method": "OT",
            "eps_scf": 1.0e-6,
            "max_scf": 120,
        },
    })
    base = CalculationPlan.from_mapping(raw)
    base.require_valid()
    expanded = expand_owner_approved_spin_branches(
        base,
        recipe,
        project_id=PROJECT,
        project_run_id=RUN,
        target_id=TARGET,
        approved_artifact={
            "artifact_id": STRUCTURE_ARTIFACT,
            "structure_sha256": STRUCTURE_SHA,
        },
    )
    expanded.require_valid()
    branches = expanded.metadata["spin_branch_contract"]["branches"]
    assert [row["multiplicity"] for row in branches] == [1, 3]
    singlet, triplet = branches
    assert singlet["scf_method"] == "OT"
    assert singlet["smearing"] is False
    assert singlet["strict_diagonalization"] is False
    assert singlet["open_shell"] is False
    assert triplet["scf_method"] == "DIAGONALIZATION"
    assert triplet["smearing"] is True
    assert triplet["strict_diagonalization"] is True
    assert triplet["open_shell"] is True
    assert all(
        row["method_overrides"]["band_gap_ev"] == 2.0
        for row in expanded.calculations
    )
