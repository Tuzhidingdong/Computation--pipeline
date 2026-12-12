from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pipeline_contracts.model_plugins.structure import (
    STRUCTURE_PLUGIN_REGISTRY, StructureInput, StructureInputError, import_user_supplied_structure,
    intake_validate_and_bind_structure, validate_structure_artifact, bind_user_supplied_structure,
)

PROJECT = "SYNTHETIC_TEST_project"
RUN = "SYNTHETIC_TEST_run"
TARGET = "SYNTHETIC_TEST_target"


def request(path: Path, **updates):
    value = {"schema_version": "structure_input/1.0.0", "source_type": "USER_SUPPLIED",
             "source_path": str(path), "project_id": PROJECT, "project_run_id": RUN, "target_id": TARGET}
    return {**value, **updates}


def xyz(path: Path, ext: bool = False) -> bytes:
    text = ('2\nLattice="5 0 0 0 5 0 0 0 5" Properties=species:S:1:pos:R:3 pbc="T T T"\n'
            'Na 0 0 0\nCl 2.5 2.5 2.5\n' if ext else
            '3\nsynthetic water\nO 0 0 0\nH 0.96 0 0\nH -0.24 0.93 0\n')
    path.write_bytes(text.encode("utf-8"))
    return path.read_bytes()


def test_multiple_compositions_share_model_neutral_intake_and_keep_exact_bytes(tmp_path):
    a, b = tmp_path / "water molecule.xyz", tmp_path / "salt mixture.extxyz"
    a_bytes, b_bytes = xyz(a), xyz(b, ext=True)
    first = intake_validate_and_bind_structure(request(a), custody_root=tmp_path / "custody")
    second = intake_validate_and_bind_structure(request(b, target_id="SYNTHETIC_TEST_target_2"),
                                                 custody_root=tmp_path / "custody")
    assert first["artifact"]["sha256"] == hashlib.sha256(a_bytes).hexdigest()
    assert second["artifact"]["sha256"] == hashlib.sha256(b_bytes).hexdigest()
    assert (tmp_path / "custody" / first["artifact"]["custody_path"]).read_bytes() == a_bytes
    assert (tmp_path / "custody" / second["artifact"]["custody_path"]).read_bytes() == b_bytes
    assert first["validation_report"]["composition"] == {"H": 2, "O": 1}
    assert second["validation_report"]["composition"] == {"Cl": 1, "Na": 1}
    assert second["validation_report"]["periodic_boundary_conditions"] == [True, True, True]
    assert first["binding"]["project_run_id"] == RUN and first["binding"]["target_id"] == TARGET
    assert first["builder_invocations"] == second["builder_invocations"] == 0
    assert first["binding"]["owner_approval_status"] == "NOT_REQUESTED"
    first_mapping = first["validation_report"]["structure_mapping"]
    second_mapping = second["validation_report"]["structure_mapping"]
    assert first_mapping["model_family"] == "USER_SUPPLIED_STRUCTURE"
    assert first_mapping["periodicity"] == "NONE"
    assert {"orca.sp", "orca.opt", "orca.freq", "lammps.minimize"} <= set(
        first_mapping["compatible_calculation_operations"]
    )
    assert second_mapping["periodicity"] == "PERIODIC"
    assert set(second_mapping["compatible_calculation_operations"]) == {
        "lammps.minimize", "lammps.nvt", "lammps.npt"
    }




def test_legacy_positional_structure_input_constructor_remains_compatible(tmp_path):
    path = tmp_path / "legacy-water.xyz"
    xyz(path)
    # Preserve source_type/schema_version positional slots from the public API.
    value = StructureInput(
        str(path), PROJECT, RUN, TARGET, None, None, None, None,
        "USER_SUPPLIED", "structure_input/1.0.0",
    )
    assert value.source_type == "USER_SUPPLIED"
    assert value.schema_version == "structure_input/1.0.0"
    assert value.model_family is None
    result = intake_validate_and_bind_structure(value, custody_root=tmp_path / "custody")
    assert result["builder_invocations"] == 0
    assert result["validation_report"]["structure_mapping"]["model_family"] == "USER_SUPPLIED_STRUCTURE"

def test_user_supplied_structure_can_request_only_compatible_engine_operations(tmp_path):
    path = tmp_path / "water.xyz"
    xyz(path)
    result = intake_validate_and_bind_structure(
        request(path, requested_calculation_operations=["orca.sp", "orca.opt"]),
        custody_root=tmp_path / "custody",
    )
    declared = result["validation_report"]["structure_mapping"]["compatible_calculation_operations"]
    # Keep the registered policy order stable rather than alphabetically reordering tasks.
    assert declared == ["orca.sp", "orca.opt"]

    periodic = tmp_path / "periodic.extxyz"
    xyz(periodic, ext=True)
    with pytest.raises(ValueError, match="orca.sp"):
        intake_validate_and_bind_structure(
            request(periodic, requested_calculation_operations=["orca.sp"]),
            custody_root=tmp_path / "custody",
        )

def test_cif_and_poscar_work_through_same_interface(tmp_path):
    cif = tmp_path / "salt.cif"
    cif.write_text(
        "data_salt\n_symmetry_space_group_name_H-M 'P 1'\n"
        "_cell_length_a 5\n_cell_length_b 5\n_cell_length_c 5\n"
        "_cell_angle_alpha 90\n_cell_angle_beta 90\n_cell_angle_gamma 90\n"
        "_symmetry_Int_Tables_number 1\nloop_\n_atom_site_label\n_atom_site_type_symbol\n"
        "_atom_site_fract_x\n_atom_site_fract_y\n_atom_site_fract_z\n"
        "Na1 Na 0 0 0\nCl1 Cl 0.5 0.5 0.5\n", encoding="utf-8")
    poscar = tmp_path / "POSCAR"
    poscar.write_text("salt\n1.0\n5 0 0\n0 5 0\n0 0 5\nNa Cl\n1 1\nDirect\n0 0 0\n0.5 0.5 0.5\n",
                      encoding="utf-8")
    c = intake_validate_and_bind_structure(request(cif), custody_root=tmp_path / "custody")
    p = intake_validate_and_bind_structure(request(poscar, target_id="SYNTHETIC_TEST_poscar"),
                                            custody_root=tmp_path / "custody")
    assert c["validation_report"]["composition"] == p["validation_report"]["composition"] == {"Cl": 1, "Na": 1}


def test_wrong_sha_unknown_format_and_multiframe_are_rejected(tmp_path):
    path = tmp_path / "water.xyz"
    xyz(path)
    with pytest.raises(StructureInputError, match="expected_sha256"):
        import_user_supplied_structure(request(path, expected_sha256="0" * 64), custody_root=tmp_path / "custody")
    unknown = tmp_path / "file.pdb"
    unknown.write_text("bad", encoding="utf-8")
    with pytest.raises(StructureInputError, match="cannot determine"):
        import_user_supplied_structure(request(unknown), custody_root=tmp_path / "custody")
    multi = tmp_path / "multi.xyz"
    multi.write_text("1\nframe 1\nH 0 0 0\n1\nframe 2\nH 1 0 0\n", encoding="utf-8")
    art = import_user_supplied_structure(request(multi), custody_root=tmp_path / "custody")
    with pytest.raises(StructureInputError, match="exactly one structure"):
        validate_structure_artifact(art, custody_root=tmp_path / "custody",
                                    expected_project_id=PROJECT, expected_project_run_id=RUN,
                                    expected_target_id=TARGET)


def test_tamper_and_cross_run_target_fail_closed(tmp_path):
    path = tmp_path / "water.xyz"
    xyz(path)
    art = import_user_supplied_structure(request(path), custody_root=tmp_path / "custody")
    with pytest.raises(StructureInputError, match="different Project, Run or target"):
        validate_structure_artifact(art, custody_root=tmp_path / "custody", expected_project_id=PROJECT,
                                    expected_project_run_id="OTHER_RUN", expected_target_id=TARGET)
    report = validate_structure_artifact(art, custody_root=tmp_path / "custody", expected_project_id=PROJECT,
                                         expected_project_run_id=RUN, expected_target_id=TARGET)
    with pytest.raises(StructureInputError, match="across Project, Run or target"):
        bind_user_supplied_structure(art, report, custody_root=tmp_path / "custody", project_id=PROJECT,
                                     project_run_id=RUN, target_id="OTHER_TARGET")
    stored = tmp_path / "custody" / art["custody_path"]
    stored.write_bytes(stored.read_bytes() + b"tampered")
    with pytest.raises(StructureInputError, match="SHA-256"):
        validate_structure_artifact(art, custody_root=tmp_path / "custody", expected_project_id=PROJECT,
                                    expected_project_run_id=RUN, expected_target_id=TARGET)


def test_existing_structure_never_calls_builder_and_importer_is_model_neutral(tmp_path, monkeypatch):
    path = tmp_path / "water.xyz"
    xyz(path)
    def no_builder(*args, **kwargs):
        raise AssertionError("user-supplied structure must not call Builder")
    monkeypatch.setattr(STRUCTURE_PLUGIN_REGISTRY, "query_builders", no_builder)
    result = intake_validate_and_bind_structure(request(path), custody_root=tmp_path / "custody")
    assert result["builder_invocations"] == 0
    importer = STRUCTURE_PLUGIN_REGISTRY.importer_for("extxyz", platform="linux")
    assert importer["model_type_scope"] == "MODEL_NEUTRAL"
    assert importer["model_types"] == [] and importer["supported_elements"] == []
    assert importer["supported_compositions"] == []


def test_registered_finite_cluster_builder_has_generic_ase_element_and_composition_scope():
    rows = STRUCTURE_PLUGIN_REGISTRY.descriptors("BUILDER", include_model_neutral=True)
    model_scoped = [row for row in rows if row.get("model_type_scope") == "MODEL_SCOPED"]
    model_neutral = [row for row in rows if row.get("model_type_scope") == "MODEL_NEUTRAL"]
    plugin_ids = {row["plugin_id"] for row in model_scoped}
    assert {"ase_parameterized_finite_cluster", "ase_finite_metal_cluster_builder"}.issubset(plugin_ids)
    assert "ase_supported_cluster_adsorption" in {row["plugin_id"] for row in model_neutral}
    builder = next(row for row in model_scoped if row["plugin_id"] == "ase_parameterized_finite_cluster")
    assert builder["model_types"] == ["FINITE_CLUSTER"]
    assert builder["element_scope"] == "ASE_PERIODIC_TABLE"
    assert builder["composition_scope"] == "ANY_VALID_COMPOSITION"
    assert {"icosahedron", "decahedron", "octahedron", "cuboctahedron", "wulff"}.issubset(
        set(builder["geometry_types"])
    )
    assert builder["execution_status"] == "AVAILABLE"
    assert builder["applicability_status"] == "VERIFIED_FOR_SCOPE"
    schema = builder["parameter_schema"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["composition"]["minProperties"] == 1
def test_cu13_seed_builder_stays_narrow_and_generic_cluster_builder_is_separate():
    rows = STRUCTURE_PLUGIN_REGISTRY.descriptors("BUILDER")
    by_plugin = {row["plugin_id"]: row for row in rows}
    # The Cu13-specific capability was removed. Both retained Builder
    # capabilities are generic: any ASE element and explicit composition.
    assert set(by_plugin) == {
        "ase_finite_metal_cluster_builder",
        "ase_parameterized_finite_cluster",
    }
    generic = by_plugin["ase_finite_metal_cluster_builder"]
    assert generic["composition_scope_policy"] == "ANY_VALID_COMPOSITION"
    assert generic["supported_elements"] == ["*"]
    assert generic["supported_compositions"] == []
    assert by_plugin["ase_parameterized_finite_cluster"]["model_types"] == ["FINITE_CLUSTER"]
    parameters = {
        "shape": "icosahedron", "composition": {"Cu": 13}, "element": "Cu",
        "lattice_constant_angstrom": 3.615, "number_of_shells": 2,
        "vacuum_padding_per_side_angstrom": 10.0,
    }
    assert len(STRUCTURE_PLUGIN_REGISTRY.query_builders(
        "FINITE_CLUSTER", elements=["Cu"], composition={"Cu": 13}, geometry="icosahedron",
        parameters=parameters, platform="linux")["selected"]) == 1
    assert not STRUCTURE_PLUGIN_REGISTRY.query_builders(
        "FINITE_CLUSTER", elements=["Cu"], composition={"Cu": 55}, geometry="icosahedron",
        parameters={}, platform="linux")["selected"]
    assert not STRUCTURE_PLUGIN_REGISTRY.query_builders(
        "FINITE_CLUSTER", elements=["Ni"], composition={"Ni": 13}, geometry="icosahedron",
        parameters={}, platform="linux")["selected"]

    for element, count, shape, parameters in (
        ("Ni", 55, "icosahedron", {
            "shape": "icosahedron", "composition": {"Ni": 55}, "element": "Ni",
            "lattice_constant_angstrom": 3.52, "number_of_shells": 3,
            "vacuum_padding_per_side_angstrom": 8.0,
        }),
        ("Pt", 7, "decahedron", {
            "shape": "decahedron", "composition": {"Pt": 7}, "element": "Pt",
            "lattice_constant_angstrom": 3.92, "p": 2, "q": 1, "r": 0,
            "vacuum_padding_per_side_angstrom": 8.0,
        }),
    ):
        result = STRUCTURE_PLUGIN_REGISTRY.query_builders(
            "FINITE_CLUSTER", elements=[element], composition={element: count},
            geometry=shape, parameters=parameters, platform="linux",
        )
        assert len(result["selected"]) == 1, result

    alloy_parameters = {
        "shape": "octahedron",
        "composition": {"Au": 4, "Pt": 3},
        "element": "Au",
        "lattice_constant_angstrom": 4.08,
        "length": 3,
        "cutoff": 0,
        "alloy_site_ordering": ["Au", "Pt", "Au", "Pt", "Au", "Pt", "Au"],
        "vacuum_padding_per_side_angstrom": 8.0,
    }
    alloy = STRUCTURE_PLUGIN_REGISTRY.query_builders(
        "FINITE_CLUSTER", elements=["Au", "Pt"], composition={"Au": 4, "Pt": 3},
        geometry="octahedron", parameters=alloy_parameters, platform="linux",
    )
    assert len(alloy["selected"]) == 1, alloy

def test_artifact_record_cannot_be_mutated_or_replayed_with_different_scope(tmp_path):
    path = tmp_path / "water.xyz"
    xyz(path)
    result = intake_validate_and_bind_structure(request(path), custody_root=tmp_path / "custody")
    altered = dict(result["artifact"])
    altered["target_id"] = "different_target"
    with pytest.raises(StructureInputError, match="immutable custodied record"):
        validate_structure_artifact(altered, custody_root=tmp_path / "custody", expected_project_id=PROJECT,
                                    expected_project_run_id=RUN, expected_target_id=TARGET)
