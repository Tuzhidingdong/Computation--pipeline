from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

pymatgen = pytest.importorskip("pymatgen")
ase = pytest.importorskip("ase")
jsonschema = pytest.importorskip("jsonschema")

from pipeline_contracts.scientific_planning import finite_cluster_candidates as engine


FORMULA_EVIDENCE = {
    "evidence_id": "SYNTHETIC_TEST-cluster-formula",
    "source_type": "document",
    "source_uri": "fixture://corr-source",
    "source_sha256": "a" * 64,
    "locator": {"kind": "paragraph", "value": "paragraph=17"},
}
SHAPE_EVIDENCE = {
    "evidence_id": "SYNTHETIC_TEST-shape",
    "source_type": "document",
    "source_uri": "fixture://corr-source",
    "source_sha256": "b" * 64,
    "locator": {"kind": "paragraph", "value": "paragraph=18"},
}


def _claim(formula: str = "Cu13", *, scope: str = "cluster"):
    return engine.parse_source_formula_claim({
        "formula": formula,
        "scope": scope,
        "evidence_ref": deepcopy(FORMULA_EVIDENCE),
        "source_field": f"{scope}_formula",
    })


def _enumerate(formula: str = "Cu13", **kwargs):
    parsed = _claim(formula)
    assert parsed["status"] == "PARSED", parsed
    return engine.enumerate_ase_cluster_candidates(parsed, **kwargs)


def test_cu13_strict_formula_parse_preserves_literal_scope_and_source_lineage():
    parsed = _claim()
    assert parsed["status"] == "PARSED"
    assert parsed["raw_formula"] == "Cu13"
    assert parsed["normalized_formula"] == "Cu13"
    assert parsed["normalized_composition"] == {"Cu": 13}
    assert parsed["total_atom_count"] == 13
    assert parsed["element"] == "Cu"
    assert parsed["ordered_elements"] == ["Cu"]
    assert parsed["is_alloy"] is False
    assert parsed["source_sha256"] == FORMULA_EVIDENCE["source_sha256"]
    assert parsed["source_location"] == FORMULA_EVIDENCE["locator"]
    assert parsed["source_evidence_ref"] == FORMULA_EVIDENCE
    assert parsed["parser"]["name"] == "pymatgen.core.Composition"
    assert parsed["parser"]["element_validator"] == "pymatgen.core.Element"
    assert parsed["parser"]["version"] != "not-installed"


@pytest.mark.parametrize("formula", ["Xx13", "Cu13+", "Cu1.5", "Cu13Sn-"])
def test_invalid_element_or_formula_syntax_is_not_silently_normalized(formula):
    parsed = _claim(formula)
    assert parsed["status"] == "INVALID"
    assert parsed["normalized_composition"] is None
    assert parsed["total_atom_count"] is None


def test_element_only_formula_is_pending_not_assigned_a_magic_atom_count():
    parsed = _claim("Cu")
    assert parsed["status"] == "PENDING"
    assert parsed["code"] == "ATOM_COUNT_NOT_EXPLICIT"
    assert parsed["total_atom_count"] is None
    assert parsed["normalized_composition"] is None


def test_source_text_extraction_requires_one_unambiguous_formula_token():
    parsed = engine.extract_source_formula_claim(
        "The finite cluster formula is Cu13.",
        scope="cluster",
        evidence_ref=FORMULA_EVIDENCE,
        source_field="source_text",
    )
    assert parsed["status"] == "PARSED"
    assert parsed["raw_formula"] == "Cu13"

    ambiguous = engine.extract_source_formula_claim(
        "The cluster is Cu13 and the support is Sn2.",
        scope="cluster",
        evidence_ref=FORMULA_EVIDENCE,
    )
    assert ambiguous["status"] == "PENDING"
    assert ambiguous["code"] == "FORMULA_TEXT_AMBIGUOUS"
    assert ambiguous["total_atom_count"] is None


def test_scope_is_required_and_support_or_complete_model_never_drives_cluster_candidates():
    no_scope = engine.parse_source_formula_claim({
        "formula": "Cu13", "evidence_ref": FORMULA_EVIDENCE,
    })
    assert no_scope["status"] == "PENDING"
    assert no_scope["code"] == "SCOPE_NOT_EXPLICIT"

    support = _claim("TiO2", scope="support")
    whole_model = _claim("Cu20Sn3", scope="complete_model")
    assert support["status"] == whole_model["status"] == "PARSED"
    assert support["normalized_composition"] == {"Ti": 1, "O": 2}
    assert whole_model["normalized_composition"] == {"Cu": 20, "Sn": 3}
    assert engine.enumerate_ase_cluster_candidates(support)["status"] == "SCOPE_NOT_CLUSTER"
    assert engine.enumerate_ase_cluster_candidates(whole_model)["status"] == "SCOPE_NOT_CLUSTER"


def test_cu_sn_formula_retains_ordered_element_set_but_does_not_invent_site_ordering():
    parsed = _claim("Cu12Sn")
    assert parsed["status"] == "PARSED"
    assert parsed["normalized_composition"] == {"Cu": 12, "Sn": 1}
    assert parsed["element"] is None
    assert parsed["ordered_elements"] == ["Cu", "Sn"]
    assert parsed["is_alloy"] is True

    result = engine.enumerate_ase_cluster_candidates(parsed)
    assert result["status"] == "ALLOY_ORDERING_UNRESOLVED"
    assert result["geometry_candidates"] == []
    assert result["selected_candidate_ids"] == []
    assert result["unresolved_slots"][0]["field_path"] == "alloy_site_ordering"


def test_missing_or_invalid_evidence_provenance_does_not_make_a_valid_source_claim():
    missing = engine.parse_source_formula_claim({"formula": "Cu13", "scope": "cluster"})
    assert missing["status"] == "INVALID"
    assert missing["code"] == "EVIDENCE_REF_INVALID"

    bad = deepcopy(FORMULA_EVIDENCE)
    bad["source_sha256"] = "not-a-sha"
    invalid = engine.parse_source_formula_claim({
        "formula": "Cu13", "scope": "cluster", "evidence_ref": bad,
    })
    assert invalid["status"] == "INVALID"
    assert invalid["normalized_composition"] is None


def test_cu13_enumerates_only_real_ase_candidates_with_exact_atom_count_and_no_selection(tmp_path):
    result = _enumerate()
    assert result["status"] == "CANDIDATES_READY_SHAPE_UNRESOLVED"
    candidate_set = result["candidate_set"]
    assert candidate_set["formula"] == "Cu13"
    assert candidate_set["composition"] == {"Cu": 13}
    assert candidate_set["requested_atom_count"] == 13
    assert candidate_set["shape_resolution"]["status"] == "UNRESOLVED"
    assert candidate_set["shape_resolution"]["selected_candidate_ids"] == []
    assert candidate_set["shape_resolution"]["selection_status"] == "NOT_SELECTED"
    assert candidate_set["scientific_approval"] is False
    assert candidate_set["geometry_candidates"]
    assert any(item["geometry_family"] == "icosahedron" for item in candidate_set["geometry_candidates"])

    from ase.cluster import Decahedron, Icosahedron, Octahedron

    for candidate in candidate_set["geometry_candidates"]:
        assert candidate["actual_atom_count"] == candidate["requested_atom_count"] == 13
        assert candidate["composition"] == {"Cu": 13}
        assert candidate["constructor_version"] == candidate_set["generation"]["ase_version"]
        assert candidate["composition_source_sha256"] == FORMULA_EVIDENCE["source_sha256"]
        assert candidate["composition_evidence_id"] == FORMULA_EVIDENCE["evidence_id"]
        assert candidate["fingerprint"].startswith("sha256:")
        params = candidate["parameters"]
        if candidate["constructor_shape"] == "icosahedron":
            atoms = Icosahedron("Cu", params["number_of_shells"], latticeconstant=1.0)
        elif candidate["constructor_shape"] == "decahedron":
            atoms = Decahedron("Cu", params["p"], params["q"], params["r"], latticeconstant=1.0)
        else:
            assert candidate["constructor_shape"] == "octahedron"
            atoms = Octahedron("Cu", params["length"], cutoff=params["cutoff"], latticeconstant=1.0, alloy=False)
        assert len(atoms) == candidate["actual_atom_count"]
        assert set(atoms.get_chemical_symbols()) == {"Cu"}

    schema_path = Path(__file__).parents[2] / "docs" / "architecture" / "schemas" / "finite-cluster-candidate-set.schema.json"
    jsonschema.Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8"))).validate(candidate_set)
    engine.validate_finite_cluster_candidate_set(candidate_set)

    artifact_dir = os.environ.get("FINITE_CLUSTER_CANDIDATES_ARTIFACT_DIR")
    if artifact_dir:
        root = Path(artifact_dir)
        root.mkdir(parents=True, exist_ok=True)
        (root / "cu13_candidate_set.json").write_text(
            json.dumps(candidate_set, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        report = {
            "result_type": "SYNTHETIC_API_ACCEPTANCE",
            "formula": candidate_set["formula"],
            "candidate_set_sha256": candidate_set["candidate_set_sha256"],
            "candidate_count": len(candidate_set["geometry_candidates"]),
            "ase_version": candidate_set["generation"]["ase_version"],
            "pymatgen_version": candidate_set["generation"]["pymatgen_version"],
            "actual_atom_counts": sorted({item["actual_atom_count"] for item in candidate_set["geometry_candidates"]}),
            "scientific_approval": False,
        }
        (root / "acceptance_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )


def test_explicit_shape_constraint_filters_candidates_but_never_selects_one():
    result = _enumerate(shape_constraint={
        "value": "icosahedron",
        "evidence_ref": deepcopy(SHAPE_EVIDENCE),
    })
    candidate_set = result["candidate_set"]
    assert result["status"] == "CANDIDATES_READY_SHAPE_CONSTRAINED"
    assert candidate_set["shape_resolution"]["explicit_shape"] == "icosahedron"
    assert candidate_set["shape_resolution"]["evidence_ref"] == SHAPE_EVIDENCE
    assert candidate_set["shape_resolution"]["selected_candidate_ids"] == []
    assert {item["constructor_shape"] for item in candidate_set["geometry_candidates"]} == {"icosahedron"}


def test_invalid_or_unproven_shape_constraints_are_rejected():
    invalid = _enumerate(shape_constraint={"value": "magic_cluster", "evidence_ref": SHAPE_EVIDENCE})
    assert invalid["status"] == "INVALID_SHAPE_CONSTRAINT"
    missing_evidence = _enumerate(shape_constraint={"value": "icosahedron"})
    assert missing_evidence["status"] == "INVALID_SHAPE_CONSTRAINT"


def test_unsupported_atom_count_is_reported_without_claiming_exhaustive_search():
    limits = {
        "max_icosahedron_shells": 1,
        "max_decahedron_p": 1,
        "max_decahedron_q": 1,
        "max_decahedron_r": 0,
        "max_octahedron_length": 2,
        "max_octahedron_cutoff": 0,
        "max_constructor_calls": 8,
    }
    result = _enumerate("Cu14", limits=limits)
    assert result["status"] == "NO_EXACT_COUNT_CANDIDATES"
    assert result["candidate_set"]["geometry_candidates"] == []
    assert any(slot["field_path"] == "geometry_candidates"
               for slot in result["candidate_set"]["unresolved_slots"])


def test_atom_count_hard_cap_is_a_targeted_result_not_a_global_program_abort():
    result = engine.enumerate_ase_cluster_candidates(
        _claim("Cu13"),
        limits={"max_target_atoms": 12},
    )
    assert result["status"] == "TARGET_ATOM_COUNT_LIMIT_EXCEEDED"
    assert result["candidate_set"] is None


def test_candidate_ids_fingerprints_and_registry_are_repeatable_and_version_sensitive(monkeypatch):
    first = _enumerate()["candidate_set"]
    second = _enumerate()["candidate_set"]
    assert first["candidate_set_id"] == second["candidate_set_id"]
    assert first["candidate_set_sha256"] == second["candidate_set_sha256"]
    assert [x["candidate_id"] for x in first["geometry_candidates"]] == [
        x["candidate_id"] for x in second["geometry_candidates"]
    ]

    original = engine._dependency_version

    def bumped(distribution, import_name=None):
        if distribution == "ase":
            return "test-version-bump"
        return original(distribution, import_name)

    monkeypatch.setattr(engine, "_dependency_version", bumped)
    third = _enumerate()["candidate_set"]
    assert third["generation"]["ase_version"] == "test-version-bump"
    assert third["candidate_set_sha256"] != first["candidate_set_sha256"]
    assert {x["candidate_sha256"] for x in third["geometry_candidates"]}.isdisjoint(
        {x["candidate_sha256"] for x in first["geometry_candidates"]}
    )


def test_component_plan_and_model_recipe_handoff_uses_a_separate_geometry_sidecar():
    candidate_set = _enumerate()["candidate_set"]
    handoff = engine.build_planning_handoff(_claim(), candidate_set)
    patch = handoff["component_plan_patch"]
    assert patch["source_facts"] == [{
        "field_path": "composition",
        "value": {"Cu": 13},
        "evidence_ids": [FORMULA_EVIDENCE["evidence_id"]],
    }]
    assert patch["parameter_sources"][0]["source_kind"] == "EVIDENCE_REF"
    assert patch["parameter_sources"][0]["source_sha256"] == FORMULA_EVIDENCE["source_sha256"]
    assert any(slot["field_path"] == "shape" for slot in patch["uncertainty_slots"])
    assert handoff["candidate_space_sidecar_ref"]["semantic_role"] == "FINITE_CLUSTER_GEOMETRY_CANDIDATES"
    assert "CandidateSpace v1.0.0 topology_options" in handoff["candidate_space_sidecar_ref"]["note"]
    recipe_input = handoff["model_recipe_dag_input"]
    assert recipe_input["selection_required"] is True
    assert recipe_input["selected_candidate_ids"] == []
    assert recipe_input["scientific_approval"] is False


def test_geometry_sidecar_is_not_embedded_as_topology_candidate_space():
    result = _enumerate()
    handoff = engine.build_planning_handoff(_claim(), result["candidate_set"])
    assert "topology_options" not in handoff["candidate_space_sidecar_ref"]
    assert "electronic_state_options" not in handoff["candidate_space_sidecar_ref"]
    assert handoff["candidate_space_sidecar_ref"]["candidate_set_ref"]["candidate_set_sha256"] == (
        result["candidate_set"]["candidate_set_sha256"]
    )



def test_composition_record_revalidation_rejects_mutated_counts_before_ase_call():
    parsed = _claim()
    parsed["normalized_composition"] = {"Cu": 12}
    result = engine.enumerate_ase_cluster_candidates(parsed)
    assert result["status"] == "INVALID_COMPOSITION_RECORD"
    assert result["candidate_set"] is None
    assert "normalized_composition" in result["errors"][0]


def test_invalid_limits_return_a_targeted_status():
    result = engine.enumerate_ase_cluster_candidates(
        _claim(),
        limits={"max_candidates": 0},
    )
    assert result["status"] == "INVALID_ENUMERATION_LIMITS"
    assert result["candidate_set"] is None


def test_source_backed_lattice_reference_is_pinned_to_each_candidate():
    lattice_evidence = {
        "evidence_id": "SYNTHETIC_TEST-lattice-reference",
        "source_type": "database",
        "source_uri": "fixture://lattice-reference",
        "source_sha256": "c" * 64,
        "locator": {"kind": "record", "value": "reference-01"},
    }
    result = _enumerate(lattice_reference={
        "value_angstrom": 3.615,
        "evidence_ref": lattice_evidence,
    })
    candidate_set = result["candidate_set"]
    assert lattice_evidence in candidate_set["source_evidence_refs"]
    for candidate in candidate_set["geometry_candidates"]:
        assert candidate["count_probe"]["lattice_constant_angstrom"] == 3.615
        assert candidate["count_probe"]["meaning"] == "SOURCE_BACKED_LATTICE_REFERENCE"
        assert candidate["count_probe"]["lattice_reference_evidence_id"] == lattice_evidence["evidence_id"]
        assert lattice_evidence["evidence_id"] in candidate["additional_evidence_ids"]



AU_FORMULA_EVIDENCE = {
    "evidence_id": "SYNTHETIC_TEST-au13-cluster-formula",
    "source_type": "document",
    "source_uri": "fixture://project-neutral-au13",
    "source_sha256": "d" * 64,
    "locator": {"kind": "paragraph", "value": "paragraph=31"},
}
AU_SHAPE_EVIDENCE = {
    "evidence_id": "SYNTHETIC_TEST-au13-cuboctahedron-shape",
    "source_type": "document",
    "source_uri": "fixture://project-neutral-au13",
    "source_sha256": "e" * 64,
    "locator": {"kind": "paragraph", "value": "paragraph=32"},
}


def test_au13_cuboctahedron_uses_real_ase_output_for_second_element_and_geometry_family(tmp_path):
    parsed = engine.parse_source_formula_claim({
        "formula": "Au13",
        "scope": "cluster",
        "source_field": "cluster_formula",
        "evidence_ref": deepcopy(AU_FORMULA_EVIDENCE),
    })
    assert parsed["status"] == "PARSED", parsed
    assert parsed["normalized_composition"] == {"Au": 13}
    assert parsed["element"] == "Au"
    assert parsed["total_atom_count"] == 13

    result = engine.enumerate_ase_cluster_candidates(
        parsed,
        shape_constraint={
            "value": "cuboctahedron",
            "evidence_ref": deepcopy(AU_SHAPE_EVIDENCE),
        },
    )
    assert result["status"] == "CANDIDATES_READY_SHAPE_CONSTRAINED", result
    candidate_set = result["candidate_set"]
    assert candidate_set["formula"] == "Au13"
    assert candidate_set["composition"] == {"Au": 13}
    assert candidate_set["requested_atom_count"] == 13
    assert candidate_set["shape_resolution"]["explicit_shape"] == "cuboctahedron"
    assert candidate_set["shape_resolution"]["selected_candidate_ids"] == []
    assert candidate_set["scientific_approval"] is False
    assert AU_FORMULA_EVIDENCE in candidate_set["source_evidence_refs"]
    assert AU_SHAPE_EVIDENCE in candidate_set["source_evidence_refs"]

    from ase.cluster import Octahedron

    assert candidate_set["geometry_candidates"]
    assert {item["geometry_family"] for item in candidate_set["geometry_candidates"]} == {"cuboctahedron"}
    for candidate in candidate_set["geometry_candidates"]:
        assert candidate["constructor"] == "ase.cluster.Octahedron"
        assert candidate["constructor_shape"] == "octahedron"
        assert candidate["actual_atom_count"] == candidate["requested_atom_count"] == 13
        assert candidate["composition"] == {"Au": 13}
        assert candidate["composition_evidence_id"] == AU_FORMULA_EVIDENCE["evidence_id"]
        assert candidate["composition_source_sha256"] == AU_FORMULA_EVIDENCE["source_sha256"]
        assert candidate["parameters"] == {"length": 3, "cutoff": 1}
        atoms = Octahedron(
            "Au", candidate["parameters"]["length"],
            cutoff=candidate["parameters"]["cutoff"],
            latticeconstant=1.0,
            alloy=False,
        )
        assert len(atoms) == 13
        assert set(atoms.get_chemical_symbols()) == {"Au"}

    repeated = engine.enumerate_ase_cluster_candidates(
        parsed,
        shape_constraint={
            "value": "cuboctahedron",
            "evidence_ref": deepcopy(AU_SHAPE_EVIDENCE),
        },
    )["candidate_set"]
    assert repeated["candidate_set_sha256"] == candidate_set["candidate_set_sha256"]
    assert [item["candidate_id"] for item in repeated["geometry_candidates"]] == [
        item["candidate_id"] for item in candidate_set["geometry_candidates"]
    ]
    engine.validate_finite_cluster_candidate_set(candidate_set)

    artifact_dir = os.environ.get("FINITE_CLUSTER_CANDIDATES_ARTIFACT_DIR")
    if artifact_dir:
        root = Path(artifact_dir)
        root.mkdir(parents=True, exist_ok=True)
        (root / "au13_cuboctahedron_candidate_set.json").write_text(
            json.dumps(candidate_set, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        report = {
            "result_type": "SYNTHETIC_API_ACCEPTANCE",
            "fixture": "Au13_cuboctahedron",
            "formula": candidate_set["formula"],
            "candidate_set_sha256": candidate_set["candidate_set_sha256"],
            "candidate_count": len(candidate_set["geometry_candidates"]),
            "ase_version": candidate_set["generation"]["ase_version"],
            "actual_atom_counts": sorted({
                item["actual_atom_count"] for item in candidate_set["geometry_candidates"]
            }),
            "geometry_families": sorted({
                item["geometry_family"] for item in candidate_set["geometry_candidates"]
            }),
            "scientific_approval": False,
        }
        (root / "au13_cuboctahedron_acceptance.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
