from __future__ import annotations

from pipeline_contracts.cp2k_electronic_workflows import (
    ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION,
    build_electronic_properties_handoff_manifest,
    validate_electronic_properties_handoff_manifest,
)

_DATA_ANALYSIS_OPERATIONS = {
    "cdd": "dft.cube.cdd",
    "d_band_center": "dft.pdos.d_band_center",
    "bader": "dft.charge.bader",
    "fukui": "dft.fukui.analysis",
    "bond_order": "dft.multiwfn.bond_order",
}
_SYNTHETIC_SHA256 = "a" * 64
_SYNTHETIC_PROJECT_ROOT = "synthetic-project-root"


def _synthetic_handoff() -> dict:
    manifest = build_electronic_properties_handoff_manifest(
        system_label="synthetic-electronic-handoff",
        charge=0,
        multiplicity=1,
        expected_valence_electrons=2,
        cell_angstrom=(
            (30.0, 0.0, 0.0),
            (0.0, 30.0, 0.0),
            (0.0, 0.0, 30.0),
        ),
        effective_core_charges={"H": 1},
        cp2k_out_path="calculation.out",
        wfn_restart_path="restart.wfn",
        e_density_cube_path="electron-density.cube",
        molden_path="orbitals.molden",
        pdos=[
            {
                "path": "projected-density-of-states.pdos",
                "sha256": _SYNTHETIC_SHA256,
                "scope": "kind",
                "group_label": "synthetic-kind",
                "atom_indices_1based": [1, 2],
                "spin": "unpolarized",
            }
        ],
        cdd_fragments={
            "complex_ab": {
                "e_density_cube": "complex-density.cube",
                "sha256": _SYNTHETIC_SHA256,
                "charge": 0,
                "multiplicity": 1,
            },
            "fragment_a": {
                "e_density_cube": "fragment-a-density.cube",
                "sha256": _SYNTHETIC_SHA256,
                "atom_indices_0based": [0],
                "charge": 0,
                "multiplicity": 2,
            },
            "fragment_b": {
                "e_density_cube": "fragment-b-density.cube",
                "sha256": _SYNTHETIC_SHA256,
                "atom_indices_0based": [1],
                "charge": 0,
                "multiplicity": 2,
            },
        },
        fukui_states={
            "neutral_n": {
                "e_density_cube": "neutral-density.cube",
                "charge": 0,
                "multiplicity": 1,
            },
            "cation_n_minus_1": {
                "e_density_cube": "cation-density.cube",
                "charge": 1,
                "multiplicity": 2,
            },
            "anion_n_plus_1": {
                "e_density_cube": "anion-density.cube",
                "charge": -1,
                "multiplicity": 2,
            },
        },
    )
    artifacts = manifest["artifacts"]
    artifacts["cubes"]["e_density"]["sha256"] = _SYNTHETIC_SHA256
    artifacts["molden"]["sha256"] = _SYNTHETIC_SHA256
    validate_electronic_properties_handoff_manifest(manifest)
    return manifest


def _registered_artifact_ids(manifest: dict) -> dict[str, str]:
    artifacts = manifest["artifacts"]
    paths = [
        artifacts["cubes"]["e_density"]["path"],
        *(item["path"] for item in artifacts["pdos"]),
        *(artifacts["cdd_fragments"][role]["e_density_cube"]
          for role in ("complex_ab", "fragment_a", "fragment_b")),
        *(item["e_density_cube"] for item in artifacts["fukui_states"].values()),
        artifacts["molden"]["path"],
    ]
    assert len(paths) == len(set(paths))
    return {
        path: f"ART-{index:016X}"
        for index, path in enumerate(paths, start=1)
    }


def test_handoff_projects_all_five_data_analysis_operation_contracts():
    manifest = _synthetic_handoff()
    assert manifest["schema_version"] == ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION
    assert manifest["schema_version"] == "electronic_properties_handoff.v1.0.0"

    artifacts = manifest["artifacts"]
    registered = _registered_artifact_ids(manifest)

    # CDD consumes three registered Cube Artifact IDs in AB, fragment-A, fragment-B order.
    cdd_roles = ("complex_ab", "fragment_a", "fragment_b")
    cdd_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "artifact_ids": [
            registered[artifacts["cdd_fragments"][role]["e_density_cube"]]
            for role in cdd_roles
        ],
    }
    assert _DATA_ANALYSIS_OPERATIONS["cdd"] == "dft.cube.cdd"
    assert len(cdd_parameters["artifact_ids"]) == 3
    assert len(set(cdd_parameters["artifact_ids"])) == 3
    assert [
        artifacts["cdd_fragments"][role]["sha256"] for role in cdd_roles
    ] == [_SYNTHETIC_SHA256] * 3

    # d-band center consumes registered CP2K PDOS IDs; row metadata is retained
    # in Artifact registration provenance, while task-family/Fermi evidence is
    # independently verified by Data_analysis.
    pdos_rows = artifacts["pdos"]
    pdos_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "artifact_ids": [registered[item["path"]] for item in pdos_rows],
        "group_label": pdos_rows[0]["group_label"],
    }
    pdos_registration_provenance = {
        "scope": pdos_rows[0]["scope"],
        "atom_indices_1based": pdos_rows[0]["atom_indices_1based"],
        "spin": pdos_rows[0]["spin"],
    }
    assert _DATA_ANALYSIS_OPERATIONS["d_band_center"] == "dft.pdos.d_band_center"
    assert pdos_parameters["artifact_ids"]
    assert pdos_parameters["group_label"] == "synthetic-kind"
    assert pdos_registration_provenance == {
        "scope": "kind",
        "atom_indices_1based": [1, 2],
        "spin": "unpolarized",
    }
    assert all(item["sha256"] == _SYNTHETIC_SHA256 for item in pdos_rows)

    # Bader consumes the E_DENSITY Artifact plus the expected valence electron count.
    # The density unit is intentionally supplied by Artifact registration: it is
    # required upstream but is not a field in the frozen v1.0.0 handoff schema.
    density = artifacts["cubes"]["e_density"]
    bader_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "artifact_id": registered[density["path"]],
        "expected_valence_electrons": manifest["expected_valence_electrons"],
    }
    bader_registration_provenance = {
        "field_quantity": density["field_quantity"],
        "bader_eligible": density["bader_eligible"],
        "field_unit": "e/angstrom^3",
    }
    assert _DATA_ANALYSIS_OPERATIONS["bader"] == "dft.charge.bader"
    assert density["bader_eligible"] is True
    assert density["field_quantity"] == "electron_density"
    assert bader_parameters["expected_valence_electrons"] == 2
    assert bader_registration_provenance == {
        "field_quantity": "electron_density",
        "bader_eligible": True,
        "field_unit": "e/angstrom^3",
    }

    # Fukui state records retain their N/N-1/N+1 charge/spin data and gain the
    # registered Cube Artifact ID required by the downstream executor.
    fukui_states = artifacts["fukui_states"]
    fukui_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "fukui_states": {
            state: {
                **entry,
                "artifact_id": registered[entry["e_density_cube"]],
            }
            for state, entry in fukui_states.items()
        },
    }
    assert _DATA_ANALYSIS_OPERATIONS["fukui"] == "dft.fukui.analysis"
    assert set(fukui_parameters["fukui_states"]) == {
        "neutral_n", "cation_n_minus_1", "anion_n_plus_1"
    }
    for state, entry in fukui_states.items():
        mapped = fukui_parameters["fukui_states"][state]
        assert mapped["artifact_id"] == registered[entry["e_density_cube"]]
        assert mapped["charge"] == entry["charge"]
        assert mapped["multiplicity"] == entry["multiplicity"]

    # The GTH Molden payload is passed as a structured mapping with path, SHA,
    # family and element-to-effective-core-charge data.
    molden = artifacts["molden"]
    molden_parameters = {
        "project_root": _SYNTHETIC_PROJECT_ROOT,
        "molden": molden,
        "expected_total_valence_electrons": manifest["expected_valence_electrons"],
        "molecular_charge": manifest["charge"],
    }
    assert _DATA_ANALYSIS_OPERATIONS["bond_order"] == "dft.multiwfn.bond_order"
    assert set(molden_parameters["molden"]) == {
        "path", "sha256", "pseudopotential_family", "effective_core_charges"
    }
    assert molden["sha256"] == _SYNTHETIC_SHA256
    assert molden["pseudopotential_family"] == "GTH"
    assert molden["effective_core_charges"] == {"H": 1}
