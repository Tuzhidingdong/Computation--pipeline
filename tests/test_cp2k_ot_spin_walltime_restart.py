"""Generic synthetic-fixture tests for CP2K OT/spin/walltime/restart policy.

No specific molecule, composition or system identifier is used here. All inputs
are synthetic and neutral; no scientific result or authorization is claimed.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from pipeline_contracts import cp2k_input_policy as policy
from pipeline_contracts.cp2k_input_policy import (
    CP2KInputPolicyError,
    RestartBindingError,
    apply_cp2k_input_policy,
    bind_restart_artifacts,
    classify_system,
    ensure_global_walltime,
    estimate_cp2k_walltime,
    resolve_scf_strategy,
)


def _deck(*, uks: bool = True, smearing: bool = True) -> str:
    lines = [
        "&GLOBAL",
        "  PROJECT synthetic_policy",
        "  RUN_TYPE GEO_OPT",
        "&END GLOBAL",
        "&FORCE_EVAL",
        "  METHOD QS",
        "  &DFT",
        f"    UKS {'.TRUE.' if uks else '.FALSE.'}",
        "    MULTIPLICITY 1",
        "&END DFT",
        "  &SUBSYS",
        "    &CELL",
        "      ABC 20 20 20",
        "      PERIODIC NONE",
        "    &END CELL",
        "  &END SUBSYS",
        "&END FORCE_EVAL",
    ]
    scf = [
        "    &SCF",
        "      SCF_GUESS ATOMIC",
        "      EPS_SCF 1.0E-7",
        "      &DIAGONALIZATION",
        "        ALGORITHM STANDARD",
        "      &END DIAGONALIZATION",
    ]
    if smearing:
        scf += [
            "      &SMEAR ON",
            "        METHOD FERMI_DIRAC",
            "        ELECTRONIC_TEMPERATURE 300",
            "      &END SMEAR",
            "      ADDED_MOS 100",
        ]
    scf.append("    &END SCF")
    return "\n".join(lines[:8] + scf + lines[8:]) + "\n"


def _complex_system(**overrides):
    system = {
        "system_type": "COORDINATION_COMPLEX",
        "boundary_conditions": "NONE",
        "atom_count": 26,
        "elements": ["Fe", "O", "N", "C", "H"],
        "band_gap_ev": 1.8,
        "uks": True,
        "open_shell": True,
        "multiplicity": 1,
    }
    system.update(overrides)
    return system


def _method(**overrides):
    method = {
        "uks": True,
        "scf": {"method": "DIAGONALIZATION"},
        "broken_symmetry": [{"kind_label": "SiteA", "atom_indices": [0]}],
    }
    method.update(overrides)
    return method


def _sha_for(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- 1) molecular / complex OT and spin population prints -----------------

def test_coordination_complex_uses_ot_without_smear_and_prints_spin_populations():
    receipt = apply_cp2k_input_policy(
        _deck(), system=_complex_system(), method=_method(),
        task_type="GEO_OPT", resources={"atom_count": 26},
    )
    deck = receipt["deck"]
    assert receipt["scf_strategy"]["solver"] == "OT"
    assert "&OT" in deck
    assert "MINIMIZER DIIS" in deck
    assert "PRECONDITIONER FULL_ALL" in deck
    assert "&OUTER_SCF" in deck
    assert "&DIAGONALIZATION" not in deck
    assert "&SMEAR" not in deck
    assert "ADDED_MOS" not in deck
    assert "&MULLIKEN" in deck
    assert "&HIRSHFELD" in deck
    assert "WALLTIME" in deck
    assert "spin_population_print" in receipt["applied"]


def test_spin_population_prints_are_idempotent_and_uks_only():
    first = apply_cp2k_input_policy(
        _deck(), system=_complex_system(), method=_method(), task_type="GEO_OPT",
        resources={"atom_count": 26},
    )["deck"]
    second = apply_cp2k_input_policy(
        first, system=_complex_system(), method=_method(), task_type="GEO_OPT",
        resources={"atom_count": 26},
    )
    assert second["deck"] == first
    assert second["spin_population_sections"] == []
    closed = apply_cp2k_input_policy(
        _deck(uks=False), system=_complex_system(uks=False, open_shell=False),
        method=_method(uks=False, broken_symmetry=None), task_type="SP",
        resources={"atom_count": 26},
    )
    assert "&MULLIKEN" not in closed["deck"]
    assert "UKS .FALSE." in closed["deck"]


def test_spin_prints_target_dft_print_not_nested_scf_print():
    deck = _deck().replace(
        "      EPS_SCF 1.0E-7\n",
        "      EPS_SCF 1.0E-7\n      &PRINT\n        &RESTART\n        &END RESTART\n      &END PRINT\n",
    )
    revised, added = policy.ensure_spin_population_print(deck, uks=True)
    assert set(added) == {"MULLIKEN", "HIRSHFELD"}
    scf_start = revised.index("    &SCF")
    assert revised.index("    &MULLIKEN") < scf_start
    assert "        &MULLIKEN" not in revised


def test_metal_cluster_keeps_explicit_diagonalization_and_smear():
    system = {
        "system_type": "ISOLATED_CLUSTER_METAL", "atom_count": 13,
        "elements": ["Fe"] * 13, "band_gap_ev": 0.0, "uks": True,
    }
    strategy = resolve_scf_strategy(system, _method())
    assert strategy["solver"] == "DIAGONALIZATION"
    assert strategy["smearing"] is True
    receipt = apply_cp2k_input_policy(
        _deck(), system=system, method=_method(), task_type="SP",
        resources={"atom_count": 13},
    )
    assert "&DIAGONALIZATION" in receipt["deck"]
    assert "&SMEAR" in receipt["deck"]
    assert "&OT" not in receipt["deck"]


def test_strict_diagonalization_and_group_lock_are_respected_generically():
    strategy = resolve_scf_strategy(
        _complex_system(), _method(), group_policy={"strict_diagonalization": True}
    )
    assert strategy["solver"] == "DIAGONALIZATION"
    assert "strict_diagonalization" in strategy["reason_codes"]
    assert classify_system({"system_type": "periodic_bulk_metal"}) == "periodicbulkmetal"


def test_production_policy_module_has_no_specific_system_names():
    source = (Path(policy.__file__)).read_text(encoding="utf-8")
    for forbidden in ("Cu13", "Cu-20", "SnCu", "H2CCO"):
        assert forbidden not in source


# --- 2) walltime estimation and GLOBAL WALLTIME ----------------------------

def test_large_system_walltime_is_generous_with_safety_buffer():
    estimate = estimate_cp2k_walltime(80, "GEO_OPT", uks=True)
    assert estimate["slurm_walltime_seconds"] >= 28800
    assert estimate["cp2k_walltime_seconds"] == estimate["slurm_walltime_seconds"] - 600
    assert estimate["cp2k_walltime_seconds"] > 1800
    assert estimate["status"] == "ESTIMATED"
    assert estimate["scientific_approval"] == "NOT_CLAIMED"


def test_walltime_task_multipliers_and_minimums_are_ordered():
    values = {task: estimate_cp2k_walltime(40, task)["slurm_walltime_seconds"]
              for task in ("SP", "GEO_OPT", "VIB", "TS")}
    assert values["SP"] < values["GEO_OPT"] < values["VIB"] < values["TS"]
    assert estimate_cp2k_walltime(8, "SP")["slurm_walltime_seconds"] >= 3600
    assert estimate_cp2k_walltime(40, "GEO_OPT", uks=True)["slurm_walltime_seconds"] > \
           estimate_cp2k_walltime(40, "GEO_OPT", uks=False)["slurm_walltime_seconds"]


def test_owner_walltime_is_authoritative_and_buffer_floor_holds():
    owner = estimate_cp2k_walltime(80, "GEO_OPT", slurm_walltime_seconds=1800)
    assert owner["status"] == "OWNER_PROVIDED"
    assert owner["slurm_walltime_seconds"] == 1800
    assert owner["cp2k_walltime_seconds"] == 1200
    tiny = estimate_cp2k_walltime(2, "SP", slurm_walltime_seconds=600)
    assert tiny["cp2k_walltime_seconds"] == 300


def test_unknown_task_type_fails_closed():
    with pytest.raises(CP2KInputPolicyError, match="unsupported task_type"):
        estimate_cp2k_walltime(20, "not-a-task")


def test_global_walltime_insertion_is_idempotent_and_replaces_existing():
    deck = _deck()
    once, changed = ensure_global_walltime(deck, 28800)
    assert changed is True
    assert "  WALLTIME 28800" in once
    twice, changed_again = ensure_global_walltime(once, 28800)
    assert changed_again is False
    assert twice == once
    updated, _ = ensure_global_walltime(once, 100)
    assert "  WALLTIME 100" in updated
    assert "  WALLTIME 28800" not in updated
    with pytest.raises(CP2KInputPolicyError, match="GLOBAL section is missing"):
        ensure_global_walltime("&FORCE_EVAL\n&END FORCE_EVAL\n", 100)


# --- 3) immutable restart binding with tamper fail-closed ------------------

def _binding(tmp_path: Path, *, role: str, name: str, parent_run_id: str = "RUN-PARENT-1") -> tuple[dict, Path]:
    path = tmp_path / name
    path.write_text(f"synthetic {role} bytes\n", encoding="utf-8")
    binding = {
        "artifact_id": f"ART-{role.upper()}-1",
        "sha256": _sha_for(path),
        "parent_run_id": parent_run_id,
        "role": role,
        "file_name": name,
    }
    return binding, path


def test_restart_and_wfn_artifacts_are_bound_into_generated_input(tmp_path: Path):
    restart, restart_path = _binding(tmp_path, role="restart", name="parent-1.restart")
    wfn, wfn_path = _binding(tmp_path, role="wfn", name="parent-RESTART.wfn")
    deck, receipt = bind_restart_artifacts(
        _deck(), restart_binding=restart, wfn_binding=wfn,
        local_paths={"restart": restart_path, "wfn": wfn_path},
        expected_parent_run_id="RUN-PARENT-1",
    )
    assert "&EXT_RESTART" in deck
    assert "RESTART_FILE_NAME parent-1.restart" in deck
    assert "SCF_GUESS RESTART" in deck
    assert "SCF_GUESS ATOMIC" not in deck
    assert "WFN_RESTART_FILE_NAME parent-RESTART.wfn" in deck
    dft = policy._block(deck, "DFT")
    scf = policy._block(deck, "SCF")
    assert dft is not None and scf is not None
    assert "WFN_RESTART_FILE_NAME parent-RESTART.wfn" in dft.group("body")
    assert "WFN_RESTART_FILE_NAME" not in scf.group("body")
    assert "SCF_GUESS RESTART" in scf.group("body")
    global_block = policy._block(deck, "GLOBAL")
    ext_restart = policy._block(deck, "EXT_RESTART")
    assert global_block is not None and ext_restart is not None
    assert ext_restart.group("indent") == global_block.group("indent")
    assert "RESTART_FILE_NAME parent-1.restart" in ext_restart.group("body")
    assert {item["role"]: item["file_name"] for item in receipt["bindings"]} == {
        "restart": "parent-1.restart", "wfn": "parent-RESTART.wfn",
    }
    assert deck.count("WFN_RESTART_FILE_NAME parent-RESTART.wfn") == 1
    assert receipt["new_run_identity"] == "INDEPENDENT_DIGEST"
    assert len(receipt["parent_binding_sha256"]) == 2
    assert receipt["bound_sections"] == ["restart", "wfn"]
    again, _ = bind_restart_artifacts(
        deck, restart_binding=restart, wfn_binding=wfn,
        local_paths={"restart": restart_path, "wfn": wfn_path},
    )
    assert again == deck



def test_shared_filesystem_wfn_absolute_path_is_sha_verified_and_emitted(tmp_path: Path):
    wfn, wfn_path = _binding(tmp_path, role="wfn", name="parent-RESTART.wfn")
    shared_path = f"/shared/cp2k/parents/{wfn_path.name}"
    wfn["shared_filesystem_path"] = shared_path

    deck, receipt = bind_restart_artifacts(
        _deck(),
        wfn_binding=wfn,
        local_paths={"wfn": wfn_path},
        expected_parent_run_id="RUN-PARENT-1",
    )

    assert f"WFN_RESTART_FILE_NAME {shared_path}" in deck
    dft = policy._block(deck, "DFT")
    scf = policy._block(deck, "SCF")
    assert dft is not None and scf is not None
    assert f"WFN_RESTART_FILE_NAME {shared_path}" in dft.group("body")
    assert "WFN_RESTART_FILE_NAME" not in scf.group("body")
    assert receipt["bindings"][0]["shared_filesystem_path"] == shared_path

    again, again_receipt = bind_restart_artifacts(
        deck,
        wfn_binding=wfn,
        local_paths={"wfn": wfn_path},
        expected_parent_run_id="RUN-PARENT-1",
    )
    assert again == deck
    assert again_receipt["bindings"][0]["sha256"] == wfn["sha256"]


def test_shared_filesystem_wfn_path_requires_absolute_safe_path_and_matching_basename(tmp_path: Path):
    wfn, wfn_path = _binding(tmp_path, role="wfn", name="parent-RESTART.wfn")
    for unsafe in ("relative/parent-RESTART.wfn", "/shared/../escape.wfn", "/shared/other.wfn"):
        invalid = dict(wfn, shared_filesystem_path=unsafe)
        with pytest.raises(RestartBindingError):
            bind_restart_artifacts(
                _deck(), wfn_binding=invalid, local_paths={"wfn": wfn_path},
            )


def test_nested_ext_restart_is_moved_to_top_level(tmp_path: Path):
    restart, restart_path = _binding(tmp_path, role="restart", name="parent-1.restart")
    nested = _deck().replace(
        "&FORCE_EVAL\n",
        "&FORCE_EVAL\n  &EXT_RESTART\n    RESTART_FILE_NAME parent-1.restart\n  &END EXT_RESTART\n",
        1,
    )
    revised, _ = bind_restart_artifacts(
        nested, restart_binding=restart, local_paths={"restart": restart_path},
    )
    global_block = policy._block(revised, "GLOBAL")
    ext_restart = policy._block(revised, "EXT_RESTART")
    assert global_block is not None and ext_restart is not None
    assert ext_restart.group("indent") == global_block.group("indent")
    assert revised.count("&EXT_RESTART") == 1
    assert "RESTART_FILE_NAME parent-1.restart" in ext_restart.group("body")


def test_legacy_wfn_keyword_inside_scf_is_moved_to_dft(tmp_path: Path):
    wfn, wfn_path = _binding(tmp_path, role="wfn", name="parent-RESTART.wfn")
    legacy = _deck().replace(
        "    &END SCF",
        "      WFN_RESTART_FILE_NAME misplaced.wfn\n    &END SCF",
    )

    revised, _ = bind_restart_artifacts(
        legacy, wfn_binding=wfn, local_paths={"wfn": wfn_path},
    )
    dft = policy._block(revised, "DFT")
    scf = policy._block(revised, "SCF")
    assert dft is not None and scf is not None
    assert "WFN_RESTART_FILE_NAME parent-RESTART.wfn" in dft.group("body")
    assert "WFN_RESTART_FILE_NAME" not in scf.group("body")
    assert "misplaced.wfn" not in revised
    assert revised.count("WFN_RESTART_FILE_NAME") == 1


def test_runtime_eps_scf_and_ot_linesearch_overrides_are_applied_idempotently():
    overrides = {
        "eps_scf": 5.0e-6,
        "outer_scf_eps_scf": 1.0e-6,
        "ot_linesearch": "2PNT",
    }
    once = policy.apply_cp2k_runtime_overrides(_deck(), overrides)
    twice = policy.apply_cp2k_runtime_overrides(once, overrides)
    assert twice == once

    scf = policy._block(once, "SCF")
    outer_scf = policy._block(once, "OUTER_SCF")
    ot = policy._block(once, "OT")
    assert scf is not None and outer_scf is not None and ot is not None
    assert "EPS_SCF 5e-06" in scf.group("body")
    assert "EPS_SCF 1e-06" in outer_scf.group("body")
    assert "LINESEARCH 2PNT" in ot.group("body")
    assert once.count("&OT") == 1
    assert once.count("&OUTER_SCF") == 1


def test_geo_opt_eps_scf_rejects_overly_coarse_convergence_threshold():
    with pytest.raises(CP2KInputPolicyError, match=r"GEO_OPT eps_scf must be <= 5\.0e-5"):
        policy.apply_cp2k_runtime_overrides(_deck(), {"eps_scf": 1.0e-4})


def test_tampered_sha_and_missing_parent_lineage_fail_closed(tmp_path: Path):
    restart, path = _binding(tmp_path, role="restart", name="parent-1.restart")
    tampered = dict(restart, sha256="0" * 64)
    with pytest.raises(RestartBindingError, match="SHA-256 mismatch"):
        bind_restart_artifacts(_deck(), restart_binding=tampered,
                               local_paths={"restart": path})
    with pytest.raises(RestartBindingError, match="parent_run_id"):
        bind_restart_artifacts(_deck(), restart_binding={k: v for k, v in restart.items()
                               if k != "parent_run_id"})
    with pytest.raises(RestartBindingError, match="parent_run_id"):
        bind_restart_artifacts(_deck(), restart_binding=restart,
                               expected_parent_run_id="RUN-OTHER")


def test_restart_object_ref_and_file_name_are_strictly_validated(tmp_path: Path):
    restart, path = _binding(tmp_path, role="restart", name="parent-1.restart")
    bad_ref = dict(restart, object_ref={
        "object_type": "DataAnalysisArtifact", "object_id": restart["artifact_id"],
        "schema_version": "1.0.0", "sha256": "f" * 64,
    })
    with pytest.raises(RestartBindingError, match="object_ref SHA-256"):
        bind_restart_artifacts(_deck(), restart_binding=bad_ref,
                               local_paths={"restart": path})
    traversal = dict(restart, file_name="../outside.restart")
    with pytest.raises(RestartBindingError, match="safe base name"):
        bind_restart_artifacts(_deck(), restart_binding=traversal)
    wrong_role = dict(restart, file_name="parent-RESTART.wfn")
    with pytest.raises(RestartBindingError, match="\\*\\.restart"):
        bind_restart_artifacts(_deck(), restart_binding=wrong_role)


def test_missing_target_sections_fail_closed(tmp_path: Path):
    wfn, _path = _binding(tmp_path, role="wfn", name="parent-RESTART.wfn")
    with pytest.raises(RestartBindingError, match="&SCF section is missing"):
        bind_restart_artifacts("&GLOBAL\n&END GLOBAL\n", wfn_binding=wfn)
