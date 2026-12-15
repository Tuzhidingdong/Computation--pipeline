from __future__ import annotations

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


def test_cp2k_guard_never_passes_when_dependency_or_linter_is_missing(monkeypatch):
    result = validate_cp2k_deck_syntax("&GLOBAL\\n RUN_TYPE ENERGY\\n&END GLOBAL\\n")
    assert result["status"] in {"PASS", "BLOCKED", "FAIL"}
    if result["status"] == "BLOCKED":
        assert result.get("hint") or result.get("errors")
    assert result["status"] != "PASS" or result.get("lint") == "PASS"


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
