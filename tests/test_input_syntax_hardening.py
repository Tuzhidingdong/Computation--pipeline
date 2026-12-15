from __future__ import annotations

import builtins

from pipeline_contracts.cp2k_ast_guard import validate_cp2k_deck_syntax
from pipeline_contracts.orca_syntax_schema import validate_orca_input_syntax
from pipeline_contracts.lammps_syntax_schema import validate_lammps_input_syntax


ORCA_GOOD = """! B3LYP def2-SVP SP TightSCF Grid5 RIJCOSX
%pal
  nprocs 2
end
%maxcore 1200
* xyz 0 1
H 0.0 0.0 0.0
H 0.0 0.0 0.74
*
"""

LAMMPS_GOOD = """clear
units metal
dimension 3
boundary p p p
atom_style atomic
read_data structure.data
pair_style eam/alloy
pair_coeff * * Cu.eam.alloy Cu
thermo 10
thermo_style custom step temp pe etotal press vol
minimize 1e-8 1e-8 1000 2000
"""


def test_cp2k_guard_never_passes_when_dependency_or_linter_is_missing():
    result = validate_cp2k_deck_syntax("&GLOBAL\\n RUN_TYPE ENERGY\\n&END GLOBAL\\n")
    assert result["status"] in {"PASS", "BLOCKED", "FAIL"}
    if result["status"] == "BLOCKED":
        assert result.get("hint") or result.get("errors")
    assert result["status"] != "PASS" or result.get("lint") == "PASS"


def test_cp2k_missing_ast_dependency_is_explicitly_blocked(monkeypatch):
    real_import = builtins.__import__

    def without_cp2k_input_tools(name, *args, **kwargs):
        if name == "cp2k_input_tools.parser":
            raise ImportError("simulated missing cp2k-input-tools")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_cp2k_input_tools)
    result = validate_cp2k_deck_syntax(
        "&GLOBAL\\n RUN_TYPE ENERGY\\n&END GLOBAL\\n", strict=True
    )
    assert result["status"] == "BLOCKED"
    assert "cp2k-input-tools" in " ".join(result.get("errors", []))
    assert result.get("hint")


def test_orca_valid_orca5_and_orca6_routes():
    assert validate_orca_input_syntax(ORCA_GOOD, version_dialect="orca_5")["status"] == "PASS"
    assert validate_orca_input_syntax(ORCA_GOOD, version_dialect="orca_6")["status"] == "PASS"


def test_orca_rejects_unclosed_block_unknown_field_and_bad_keyword():
    broken = ORCA_GOOD.replace("  nprocs 2", "  nproc 0").replace("end\\n", "", 1).replace("Grid5", "Grid99")
    result = validate_orca_input_syntax(broken, version_dialect="orca_5")
    assert result["status"] == "FAIL"
    assert result["errors"]


def test_orca_rejects_bad_element_electron_parity_and_cpcm_smd_conflict():
    bad_element = ORCA_GOOD.replace("H 0.0", "Xx 0.0")
    assert validate_orca_input_syntax(bad_element, version_dialect="orca_5")["status"] == "FAIL"
    bad_spin = ORCA_GOOD.replace("* xyz 0 1", "* xyz 0 2")
    assert validate_orca_input_syntax(bad_spin, version_dialect="orca_5")["status"] == "FAIL"
    conflict = ORCA_GOOD.replace("Grid5", "Grid5 CPCM(water) SMD(water)")
    assert validate_orca_input_syntax(conflict, version_dialect="orca_5")["status"] == "FAIL"


def test_lammps_accepts_core_signature_script_and_rejects_wrong_signatures():
    good = validate_lammps_input_syntax(LAMMPS_GOOD, target_version="22 Jul 2025", runtime_packages=["MANYBODY"])
    assert good["status"] == "PASS"
    bad = LAMMPS_GOOD.replace("units metal", "units metals").replace("minimize 1e-8 1e-8 1000 2000", "minimize 1e-8 1e-8 1000")
    result = validate_lammps_input_syntax(bad, target_version="22 Jul 2025", runtime_packages=["MANYBODY"])
    assert result["status"] == "FAIL"
    assert result["errors"]


def test_lammps_version_package_and_unit_consistency_are_fail_closed():
    result = validate_lammps_input_syntax(LAMMPS_GOOD, target_version="7 Aug 2019", runtime_packages=["KSPACE"])
    assert result["status"] == "FAIL"
    new_style = LAMMPS_GOOD.replace("eam/alloy", "mace")
    assert validate_lammps_input_syntax(new_style, target_version="7 Aug 2019")["status"] == "FAIL"


def test_cp2k_rejects_mismatched_end_and_unknown_schema_keyword():
    malformed = "&GLOBAL\n  RUN_TYPE ENERGY\n&END FORCE_EVAL\n"
    result = validate_cp2k_deck_syntax(malformed, cp2k_version="2025.2", strict=True)
    assert result["status"] in {"FAIL", "BLOCKED"}
    assert result.get("errors")


def test_orca_accepts_typed_blocks_and_enforces_orca6_only_grid_keyword():
    deck = ORCA_GOOD.replace(
        "%maxcore 1200",
        """%scf
  MaxIter 120
end
%geom
  MaxIter 100
  Constraints
    { B 0 1 C }
  end
end
%freq
  Temp 298.15
end
%cpcm
  Epsilon 78.4
end
%elprop
  Dipole true
end
%maxcore 1200""",
    )
    assert validate_orca_input_syntax(deck, version_dialect="orca_5")["status"] == "PASS"
    grid3 = deck.replace("Grid5", "DefGrid3")
    assert validate_orca_input_syntax(grid3, version_dialect="orca_5")["status"] == "FAIL"
    assert validate_orca_input_syntax(grid3, version_dialect="orca_6")["status"] == "PASS"


def test_orca_rejects_unknown_blocks_fields_and_smd_block_route_conflicts():
    unknown = ORCA_GOOD.replace("%maxcore 1200", "%unknown\n  Value 1\nend\n%maxcore 1200")
    assert validate_orca_input_syntax(unknown, version_dialect="orca_6")["status"] == "FAIL"
    field = ORCA_GOOD.replace("%pal", "%pal").replace("  nprocs 2", "  nprocs 2\n  typo 1")
    assert validate_orca_input_syntax(field, version_dialect="orca_6")["status"] == "FAIL"
    cpcm_smd = ORCA_GOOD.replace("Grid5", "Grid5 CPCM(water)").replace(
        "%maxcore 1200", "%cpcm\n  SMD true\nend\n%maxcore 1200"
    )
    assert validate_orca_input_syntax(cpcm_smd, version_dialect="orca_6")["status"] == "FAIL"


def test_lammps_nvt_npt_and_molecular_kspace_command_signatures():
    molecular = """clear
units real
dimension 3
boundary p p p
atom_style full
read_data structure.data
pair_style lj/cut/coul/long 10.0 10.0
pair_coeff 1 1 0.0103 3.4
kspace_style pppm 1.0e-4
timestep 0.25
velocity all create 300.0 12345 mom yes dist gaussian
fix integrator all npt temp 300.0 300.0 100.0 iso 1.0 1.0 1000.0
thermo 10
thermo_style custom step temp pe etotal press vol
run 0
unfix integrator
"""
    result = validate_lammps_input_syntax(
        molecular, target_version="22 Jul 2025", runtime_packages=["MOLECULE", "KSPACE"]
    )
    assert result["status"] == "PASS", result["errors"]
    broken = molecular.replace("1000.0", "0").replace("pppm 1.0e-4", "pppm")
    rejected = validate_lammps_input_syntax(
        broken, target_version="22 Jul 2025", runtime_packages=["MOLECULE"]
    )
    assert rejected["status"] == "FAIL"
    assert rejected["errors"]


def test_lammps_rejects_unit_mismatch_unknown_commands_and_invalid_fix_signature():
    wrong_units = LAMMPS_GOOD.replace("units metal", "units real")
    assert validate_lammps_input_syntax(wrong_units, target_version="22 Jul 2025", runtime_packages=["MANYBODY"])["status"] == "FAIL"
    unknown = LAMMPS_GOOD.replace("thermo 10", "pair_stlye eam\nthermo 10")
    assert validate_lammps_input_syntax(unknown)["status"] == "FAIL"
    bad_fix = """clear
units metal
dimension 3
boundary p p p
atom_style atomic
read_data structure.data
pair_style eam/alloy
pair_coeff * * Cu.eam.alloy Cu
timestep 0.25
velocity all create 300 12345 mom yes dist gaussian
fix integrator all nvt temp 300 300
thermo 10
thermo_style custom step temp pe
run 0
unfix integrator
"""
    assert validate_lammps_input_syntax(bad_fix, runtime_packages=["MANYBODY"])["status"] == "FAIL"
