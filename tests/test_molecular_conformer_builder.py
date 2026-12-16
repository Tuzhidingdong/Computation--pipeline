from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
STRUCTURE_DIR = ROOT / "pipeline_contracts" / "model_plugins" / "structure"


def _load_module(module_name: str, path: Path):
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


molecular_conformer = _load_module(
    "pipeline_molecular_conformer_under_test",
    STRUCTURE_DIR / "molecular_conformer.py",
)

try:
    from rdkit import Chem
    from rdkit.Chem import AllChem
except ImportError:  # pragma: no cover - exercised in minimal optional-dependency installs
    Chem = None
    AllChem = None

pytestmark = pytest.mark.skipif(Chem is None, reason="RDKit is an optional molecular-conformer dependency")


def _recipe(smiles: str = "CCCC", **overrides):
    recipe = {
        "input": {"format": "smiles", "value": smiles},
        "n_conformers": 16,
        "random_seed": 20261216,
        "force_field": "MMFF94s",
        "top_k": 8,
        "rmsd_threshold_angstrom": 0.25,
        "bond_length_tolerance_angstrom": 0.55,
    }
    recipe.update(overrides)
    return recipe


def _write_sdf(path: Path, smiles: str) -> None:
    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(molecule, randomSeed=177) == 0
    writer = Chem.SDWriter(str(path))
    try:
        writer.write(molecule)
    finally:
        writer.close()


def test_real_etkdg_mmff94s_ranks_deduplicates_and_repeats_deterministically():
    recipe = _recipe()
    first = molecular_conformer.build_molecular_conformer(recipe)
    second = molecular_conformer.build_molecular_conformer(recipe)

    assert first["status"] == "STRUCTURE_BUILT_FOR_REVIEW", first
    assert first["generation"]["method"] == "RDKit ETKDGv3"
    assert first["generation"]["n_conformers_requested"] == 16
    assert first["generation"]["n_conformers_optimized_and_validated"] == 16
    assert first["generation"]["n_conformers_after_rmsd_deduplication"] < 16
    assert first["generation"]["duplicate_conformers"]
    assert first["top_k_conformers"]
    energies = [row["energy_kcal_mol"] for row in first["top_k_conformers"]]
    assert energies == sorted(energies)
    assert first["lowest_energy_conformer"] == first["top_k_conformers"][0]
    assert [row["random_seed"] for row in first["top_k_conformers"]] == [
        row["random_seed"] for row in second["top_k_conformers"]
    ]
    assert energies == pytest.approx(
        [row["energy_kcal_mol"] for row in second["top_k_conformers"]], abs=1e-10
    )
    for left, right in zip(first["top_k_conformers"], second["top_k_conformers"]):
        assert left["structure"]["species"] == right["structure"]["species"]
        for left_point, right_point in zip(
            left["structure"]["positions_angstrom"],
            right["structure"]["positions_angstrom"],
        ):
            assert left_point == pytest.approx(right_point, abs=1e-8)
        assert left["bond_length_validation"]["status"] == "PASS"
        assert left["stereochemistry_validation"]["status"] == "PASS"
    assert first["validation"]["status"] == "PASS"
    assert first["spin"]["electron_count"] == 34  # C4H10, including implicit H electrons
    assert first["spin"]["multiplicity"] == 1


def test_real_uff_optimizer_is_available_without_silent_force_field_substitution():
    result = molecular_conformer.build_molecular_conformer(
        _recipe("CCO", n_conformers=3, top_k=2, force_field="UFF")
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["force_field"] == "UFF"
    assert all(row["force_field"] == "UFF" for row in result["top_k_conformers"])


def test_sdf_and_mol2_sources_are_parsed_as_explicit_molecular_graphs(tmp_path: Path):
    sdf_path = tmp_path / "ethanol.sdf"
    _write_sdf(sdf_path, "CCO")
    sdf_result = molecular_conformer.build_molecular_conformer(
        _recipe(n_conformers=3, top_k=2, input={"format": "sdf", "path": str(sdf_path)})
    )
    assert sdf_result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", sdf_result
    assert sdf_result["molecular_identity"]["input_format"] == "sdf"
    assert len(sdf_result["molecular_identity"]["source_sha256"]) == 64

    mol2_path = tmp_path / "ethane.mol2"
    mol2_path.write_text(
        "@<TRIPOS>MOLECULE\nethane\n2 1 0 0 0\nSMALL\nUSER_CHARGES\n\n"
        "@<TRIPOS>ATOM\n"
        "1 C1 0.0000 0.0000 0.0000 C.3 1 ETH 0.0000\n"
        "2 C2 1.5400 0.0000 0.0000 C.3 1 ETH 0.0000\n"
        "@<TRIPOS>BOND\n1 1 2 1\n",
        encoding="utf-8",
    )
    mol2_result = molecular_conformer.build_molecular_conformer(
        _recipe(n_conformers=3, top_k=2, force_field="UFF", input={"format": "mol2", "path": str(mol2_path)})
    )
    assert mol2_result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", mol2_result
    assert mol2_result["molecular_identity"]["input_format"] == "mol2"


def test_charge_spin_parity_and_3d_stereochemistry_are_checked():
    result = molecular_conformer.build_molecular_conformer(
        _recipe("C[C@H](O)C(=O)O", n_conformers=4, top_k=2, multiplicity=1)
    )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["charge"]["formal_charge"] == 0
    assert result["spin"]["parity_validation"] == "PASS"
    assert result["validation"]["stereochemistry"] == "PASS"
    assert result["lowest_energy_conformer"]["stereochemistry_validation"]["input_assigned_centers"]

    wrong_charge = molecular_conformer.build_molecular_conformer(
        _recipe("CCO", n_conformers=2, top_k=1, charge=1)
    )
    assert wrong_charge["status"] == "FAILED_VALIDATION"
    assert wrong_charge["errors"][0]["code"] == "FORMAL_CHARGE_MISMATCH"

    wrong_spin = molecular_conformer.build_molecular_conformer(
        _recipe("CCO", n_conformers=2, top_k=1, multiplicity=2)
    )
    assert wrong_spin["status"] == "FAILED_VALIDATION"
    assert wrong_spin["errors"][0]["code"] == "SPIN_MULTIPLICITY_PARITY_MISMATCH"


def test_3d_stereochemistry_check_preserves_alkene_e_and_z_geometry():
    trans = molecular_conformer.build_molecular_conformer(
        _recipe("F/C=C/F", n_conformers=3, top_k=2, rmsd_threshold_angstrom=0.1)
    )
    cis = molecular_conformer.build_molecular_conformer(
        _recipe("F/C=C\\\\F", n_conformers=3, top_k=2, rmsd_threshold_angstrom=0.1)
    )
    assert trans["status"] == "STRUCTURE_BUILT_FOR_REVIEW", trans
    assert cis["status"] == "STRUCTURE_BUILT_FOR_REVIEW", cis
    trans_stereo = trans["lowest_energy_conformer"]["stereochemistry_validation"]
    cis_stereo = cis["lowest_energy_conformer"]["stereochemistry_validation"]
    assert trans_stereo["input_assigned_double_bonds"]
    assert cis_stereo["input_assigned_double_bonds"]
    assert trans_stereo["input_assigned_double_bonds"] != cis_stereo["input_assigned_double_bonds"]
    assert trans_stereo["input_assigned_double_bonds"] == trans_stereo["observed_3d_double_bonds"]
    assert cis_stereo["input_assigned_double_bonds"] == cis_stereo["observed_3d_double_bonds"]


def test_openbabel_ph_preprocessing_is_mocked_and_input_format_is_mapped_to_smi(tmp_path: Path):
    captured = {}

    def fake_obabel(command, *, expected_output):
        captured["command"] = list(command)
        ammonium = Chem.MolFromSmiles("[NH4+]")
        writer = Chem.SDWriter(str(expected_output))
        try:
            writer.write(ammonium)
        finally:
            writer.close()
        return True, "mocked Open Babel pH preprocessing"

    with patch.object(molecular_conformer.shutil, "which", return_value="/mock/bin/obabel"), patch.object(
        molecular_conformer, "_run_obabel", side_effect=fake_obabel
    ):
        result = molecular_conformer.build_molecular_conformer(
            _recipe("N", n_conformers=2, top_k=1, ph=2.0)
        )

    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert result["charge"]["formal_charge"] == 1
    assert result["preprocessing"]["openbabel_used"] is True
    assert result["preprocessing"]["ph"] == 2.0
    assert "-ismi" in captured["command"]
    assert "-p" in captured["command"]
    assert "2" in captured["command"]


def test_explicit_ph_fails_closed_when_obabel_is_not_installed():
    with patch.object(molecular_conformer.shutil, "which", return_value=None):
        result = molecular_conformer.build_molecular_conformer(
            _recipe("CCO", n_conformers=2, top_k=1, ph=7.4)
        )
    assert result["status"] == "BLOCKED"
    assert result["errors"][0]["code"] == "OPENBABEL_NOT_INSTALLED"


def test_openbabel_format_conversion_is_optional_and_records_artifact_hash(tmp_path: Path):
    def fake_obabel(command, *, expected_output):
        expected_output.write_text("mock converted structure\n", encoding="utf-8")
        return True, "mocked format conversion"

    with patch.object(molecular_conformer.shutil, "which", return_value="/mock/bin/obabel"), patch.object(
        molecular_conformer, "_run_obabel", side_effect=fake_obabel
    ):
        result = molecular_conformer.build_molecular_conformer(
            _recipe(
                "CCO", n_conformers=2, top_k=1,
                output_dir=str(tmp_path),
                openbabel={"output_format": "pdb"},
            )
        )
    assert result["status"] == "STRUCTURE_BUILT_FOR_REVIEW", result
    assert {row["format"] for row in result["artifacts"]} == {"sdf", "pdb"}
    assert all(len(row["sha256"]) == 64 for row in result["artifacts"])


def test_conflicting_top_level_and_openbabel_output_formats_fail_closed():
    result = molecular_conformer.build_molecular_conformer(
        _recipe(
            "CCO", n_conformers=2, top_k=1,
            output_format="pdb",
            openbabel={"output_format": "xyz"},
        )
    )
    assert result["status"] == "BLOCKED"
    assert result["errors"][0]["code"] == "CONFLICTING_OUTPUT_FORMATS"


def test_existing_conversion_target_is_detected_before_sdf_is_written(tmp_path: Path):
    converted = tmp_path / "molecular_conformers.pdb"
    converted.write_text("preserve existing output\n", encoding="utf-8")
    with patch.object(molecular_conformer.shutil, "which", return_value="/mock/bin/obabel"), patch.object(
        molecular_conformer, "_run_obabel"
    ) as run_obabel:
        result = molecular_conformer.build_molecular_conformer(
            _recipe(
                "CCO", n_conformers=2, top_k=1,
                output_dir=str(tmp_path),
                openbabel={"output_format": "pdb"},
            )
        )
    assert result["status"] == "BLOCKED"
    assert result["errors"][0]["code"] == "OUTPUT_ALREADY_EXISTS"
    assert not (tmp_path / "molecular_conformers.sdf").exists()
    assert converted.read_text(encoding="utf-8") == "preserve existing output\n"
    run_obabel.assert_not_called()


def test_failed_openbabel_conversion_rolls_back_new_sdf_and_partial_output(tmp_path: Path):
    def failed_obabel(command, *, expected_output):
        expected_output.write_text("partial conversion\n", encoding="utf-8")
        return False, "simulated conversion failure"

    with patch.object(molecular_conformer.shutil, "which", return_value="/mock/bin/obabel"), patch.object(
        molecular_conformer, "_run_obabel", side_effect=failed_obabel
    ):
        result = molecular_conformer.build_molecular_conformer(
            _recipe(
                "CCO", n_conformers=2, top_k=1,
                output_dir=str(tmp_path),
                openbabel={"output_format": "pdb"},
            )
        )
    assert result["status"] == "BLOCKED"
    assert result["errors"][0]["code"] == "OPENBABEL_CONVERSION_FAILED"
    assert not (tmp_path / "molecular_conformers.sdf").exists()
    assert not (tmp_path / "molecular_conformers.pdb").exists()


def test_structure_plugin_registry_discovers_capability_and_engine_compatibility():
    # The production registry imports the Structure package, whose public API
    # intentionally loads ASE-backed adapters. Keep RDKit-only tests usable
    # in minimal environments while exercising the real registry in CI.
    pytest.importorskip("ase")
    from pipeline_contracts.model_plugins.structure import StructurePluginRegistry

    registry = StructurePluginRegistry()
    parameters = {
        "input": {"format": "smiles", "value": "CCO"},
        "n_conformers": 4,
        "random_seed": 20261216,
        "force_field": "MMFF94s",
    }
    descriptor = registry.resolve_capability(
        "structure.molecule.rdkit_openbabel_conformer",
        parameters=parameters,
        platform="linux",
    )
    assert descriptor["entrypoint"].endswith(":build_molecular_conformer")
    assert descriptor["execution_status"] == "AVAILABLE"
    assert registry.supports_operation("build_molecular_conformer") is True
    assert descriptor["parameter_schema"]["x-compatible-calculation-engines"] == [
        "orca", "cp2k", "lammps"
    ]

    descriptor_path = (
        STRUCTURE_DIR / "operation_descriptors" / "build_molecular_conformer.v1.0.0.json"
    )
    operation = json.loads(descriptor_path.read_text(encoding="utf-8"))
    schema = json.loads((STRUCTURE_DIR / "operation_descriptor.schema.json").read_text(encoding="utf-8"))
    import jsonschema

    jsonschema.Draft202012Validator(schema).validate(operation)
    assert operation["operation_id"] == "build_molecular_conformer"
    assert all(engine in operation["scope"] for engine in ("ORCA", "CP2K", "LAMMPS"))
    assert operation["capability_id"] == descriptor["capability_id"]
