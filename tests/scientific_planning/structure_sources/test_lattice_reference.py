from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
import json

import pytest

from pipeline_contracts.scientific_planning.structure_sources.lattice_reference import (
    CachedCODLatticeRecord,
    LatticeReferenceError,
    LatticeCacheIntegrityError,
    LatticeReferenceRequest,
    cache_cod_lattice_entry,
    load_cod_lattice_cache,
    refresh_cod_lattice_cache,
    resolve_lattice_reference,
    validate_lattice_reference_result,
)


def _entry(
    cod_id: str,
    *,
    element: str = "Cu",
    structure: str = "fcc",
    phase: str = "alpha",
    temperature: float | None = None,
    a: float = 3.61,
    b: float | None = None,
    c: float | None = None,
    alpha: float = 90.0,
    beta: float = 90.0,
    gamma: float = 90.0,
    disorder: str = "ORDERED",
    formula_status: str = "MATCH",
):
    cif_bytes = f"data_SYNTHETIC_TEST_{cod_id}\n".encode("ascii")
    source_metadata = {}
    tags = {
        "_chemical_structure_type": structure,
        "_chemical_phase": phase,
    }
    if temperature is not None:
        tags["_diffrn_ambient_temperature"] = [str(temperature)]
    cell = {
        "a_angstrom": a,
        "b_angstrom": b if b is not None else a,
        "c_angstrom": c if c is not None else a,
        "alpha_degrees": alpha,
        "beta_degrees": beta,
        "gamma_degrees": gamma,
    }
    record = {
        "schema_version": "1.0.0",
        "record_type": "COD_EXPERIMENTAL_STRUCTURE_SOURCE",
        "source": {
            "database": "Crystallography Open Database",
            "cod_id": cod_id,
            "canonical_uri": f"https://www.crystallography.net/cod/{cod_id}.cif",
            "retrieved_at_utc": "2026-11-30T10:00:00Z",
            "license": "CC0 1.0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "source_metadata": source_metadata,
            "cif_retrieval_receipt": {
                "http_status": 200,
                "completed_at_utc": "2026-11-30T10:00:00Z",
                "response_bytes": len(cif_bytes),
                "sha256": sha256(cif_bytes).hexdigest(),
            },
        },
        "raw_cif_artifact": {
            "artifact_id": f"COD-CIF:{cod_id}",
            "format_id": "cif",
            "uri": f"https://www.crystallography.net/cod/{cod_id}.cif",
            "sha256": sha256(cif_bytes).hexdigest(),
            "byte_count": len(cif_bytes),
        },
        "parsed_structure": {
            "composition": {element: 4.0},
            "formula_consistency": {"status": formula_status},
            "disorder_status": disorder,
            "structure_atom_count": 4,
            "cell": cell,
            "symmetry": {"space_group_symbol": "F m -3 m", "space_group_number": 225},
            "parser": {"id": "ase-cif", "version": "3.24.0"},
        },
    }
    atoms = SimpleNamespace(info=tags)
    return SimpleNamespace(
        record=record,
        cif_bytes=cif_bytes,
        atoms=atoms,
        as_record=lambda: deepcopy(record),
    )


def _project_reference(
    *,
    source_type="PROJECT_REGISTRY_REFERENCE",
    record_id="project-lattice-001",
    element="Cu",
    structure="fcc",
    phase="alpha",
    length_unit="angstrom",
    angle_unit="degree",
    a=3.60,
):
    return {
        "source_type": source_type,
        "record_id": record_id,
        "element": element,
        "crystal_structure": structure,
        "phase": phase,
        "lattice_parameters": {
            "a": a, "b": a, "c": a,
            "alpha": 90.0, "beta": 90.0, "gamma": 90.0,
        },
        "length_unit": length_unit,
        "angle_unit": angle_unit,
        "source_sha256": "a" * 64,
        "source_uri": "project-registry://lattice/Cu/fcc",
    }


def test_explicit_cu_fcc_phase_resolves_to_cod_and_keeps_experimental_semantics():
    request = LatticeReferenceRequest(
        element="Cu",
        crystal_structure="fcc",
        phase="alpha",
        requires_single_lattice=True,
    )
    result = resolve_lattice_reference(
        request,
        cod_records=[_entry("12345")],
        include_ase_reference_state=False,
    )

    assert result["status"] == "RESOLVED"
    selected = result["selected_reference"]
    assert selected["source_type"] == "COD_EXPERIMENTAL_REFERENCE"
    assert selected["reference_semantics"] == "COD_EXPERIMENTAL_REFERENCE"
    assert selected["source"]["record_id"] == "12345"
    assert selected["source"]["license"] == "CC0 1.0"
    assert selected["source"]["source_sha256"] == sha256(_entry("12345").cif_bytes).hexdigest()
    assert selected["space_group"] == {"space_group_symbol": "F m -3 m", "space_group_number": 225}
    assert selected["lattice_parameters"]["a"] == pytest.approx(3.61)
    assert selected["lattice_constant_angstrom"] == pytest.approx(3.61)
    assert result["provenance"]["network_accessed"] is False
    validate_lattice_reference_result(result)


def test_no_phase_or_structure_for_cu_stays_pending_without_common_phase_guess():
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu"),
        ase_reference_state_data={"symmetry": "fcc", "a": 3.61},
        ase_version="3.24.0",
    )

    assert result["status"] == "PENDING"
    assert result["selected_reference"] is None
    assert result["candidates"] == []
    assert result["pending_reasons"] == ["EXPLICIT_CRYSTAL_STRUCTURE_OR_PHASE_CONTEXT_REQUIRED"]


def test_two_compatible_cod_records_remain_ambiguous_and_unselected():
    result = resolve_lattice_reference(
        LatticeReferenceRequest(
            element="Cu",
            crystal_structure="fcc",
            phase="alpha",
            requires_single_lattice=True,
        ),
        cod_records=[_entry("12345", a=3.60), _entry("12346", a=3.62)],
        include_ase_reference_state=False,
    )

    assert result["status"] == "AMBIGUOUS"
    assert result["selected_reference"] is None
    assert len(result["candidates"]) == 2
    assert result["requires_explicit_resolution"] is True
    assert "MULTIPLE_COMPATIBLE_CANDIDATES_AT_HIGHEST_SOURCE_PRIORITY" in result["pending_reasons"]
    validate_lattice_reference_result(result)


def test_ambiguous_candidate_pool_can_be_retained_without_forcing_a_decision():
    result = resolve_lattice_reference(
        LatticeReferenceRequest(
            element="Cu",
            crystal_structure="fcc",
            phase="alpha",
            requires_single_lattice=False,
        ),
        cod_records=[_entry("12345"), _entry("12346", a=3.62)],
        include_ase_reference_state=False,
    )

    assert result["status"] == "AMBIGUOUS"
    assert result["requires_explicit_resolution"] is False
    assert result["selected_reference"] is None


def test_project_registry_has_priority_over_cod_and_does_not_hide_lower_priority_candidate():
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        project_references=[_project_reference()],
        cod_records=[_entry("12345")],
        include_ase_reference_state=False,
    )

    assert result["status"] == "RESOLVED"
    assert result["selected_reference"]["source_type"] == "PROJECT_REGISTRY_REFERENCE"
    assert {item["source_type"] for item in result["candidates"]} == {
        "PROJECT_REGISTRY_REFERENCE", "COD_EXPERIMENTAL_REFERENCE"
    }


def test_approved_project_dft_value_requires_explicit_approval_and_method_match():
    request = LatticeReferenceRequest(
        element="Cu",
        crystal_structure="fcc",
        phase="alpha",
        method_context={"xc": "PBE", "dispersion": "D3(BJ)"},
    )
    approved = _project_reference(source_type="APPROVED_PROJECT_DECISION")
    approved.update({
        "decision_id": "decision-lattice-01",
        "decision_status": "APPROVED",
        "approval_ref": "approval://decision-lattice-01",
        "approved_by": "project-owner",
        "value_role": "DFT_OPTIMIZED",
        "method_context": {"xc": "PBE", "dispersion": "D3(BJ)"},
    })
    result = resolve_lattice_reference(
        request,
        project_references=[approved],
        include_ase_reference_state=False,
    )

    assert result["status"] == "RESOLVED"
    assert result["selected_reference"]["reference_semantics"] == "PROJECT_DFT_APPROVED_VALUE"
    assert result["selected_reference"]["method_compatibility"] == "EXACT_MATCH"

    unapproved = deepcopy(approved)
    unapproved["decision_status"] = "AWAITING_USER_APPROVAL"
    blocked = resolve_lattice_reference(
        request,
        project_references=[unapproved],
        include_ase_reference_state=False,
    )
    assert blocked["status"] == "PENDING"
    assert blocked["rejected_candidates"][0]["reason"] == "PROJECT_DECISION_NOT_EXPLICITLY_APPROVED"


def test_computed_bulk_reference_requires_artifact_lineage_and_matching_method():
    request = LatticeReferenceRequest(
        element="Cu",
        crystal_structure="fcc",
        phase="alpha",
        method_context={"xc": "PBE"},
    )
    record = _project_reference(source_type="COMPUTED_BULK_REFERENCE")
    record.update({
        "artifact_id": "ART-CU-BULK-01",
        "structure_sha256": "b" * 64,
        "method_context": {"xc": "PBE"},
    })
    result = resolve_lattice_reference(
        request,
        project_references=[record],
        include_ase_reference_state=False,
    )
    assert result["status"] == "RESOLVED"
    assert result["selected_reference"]["source"]["artifact_id"] == "ART-CU-BULK-01"
    assert result["selected_reference"]["reference_semantics"] == "COMPUTED_BULK_REFERENCE"

    record["method_context"] = {"xc": "RPBE"}
    mismatch = resolve_lattice_reference(
        request,
        project_references=[record],
        include_ase_reference_state=False,
    )
    assert mismatch["status"] == "PENDING"
    assert mismatch["rejected_candidates"][0]["reason"] == "TARGET_METHOD_CONTEXT_MISMATCH"


def test_non_cubic_cod_cell_keeps_six_parameters_and_does_not_collapse_to_scalar():
    entry = _entry(
        "23456",
        structure="hcp",
        phase="beta",
        a=2.50,
        b=2.50,
        c=4.05,
        alpha=90.0,
        beta=90.0,
        gamma=120.0,
    )
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="hcp", phase="beta"),
        cod_records=[entry],
        include_ase_reference_state=False,
    )

    assert result["status"] == "RESOLVED"
    cell = result["selected_reference"]["lattice_parameters"]
    assert cell == {
        "a": 2.50, "b": 2.50, "c": 4.05,
        "alpha": 90.0, "beta": 90.0, "gamma": 120.0,
        "length_unit": "angstrom", "angle_unit": "degree",
    }
    assert result["selected_reference"]["lattice_constant_angstrom"] is None


def test_explicit_unit_conversions_are_applied_to_complete_cell():
    project = _project_reference(length_unit="nm", angle_unit="radian", a=0.36)
    project["lattice_parameters"] = {
        "a": 0.36, "b": 0.36, "c": 0.36,
        "alpha": 1.5707963267948966,
        "beta": 1.5707963267948966,
        "gamma": 1.5707963267948966,
    }
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        project_references=[project],
        include_ase_reference_state=False,
    )

    assert result["status"] == "RESOLVED"
    cell = result["selected_reference"]["lattice_parameters"]
    assert cell["a"] == pytest.approx(3.6)
    assert cell["b"] == pytest.approx(3.6)
    assert cell["c"] == pytest.approx(3.6)
    assert cell["gamma"] == pytest.approx(90.0)


def test_unknown_units_are_not_guessed():
    project = _project_reference(length_unit="inch")
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        project_references=[project],
        include_ase_reference_state=False,
    )

    assert result["status"] == "PENDING"
    assert "INVALID_PROJECT_CELL_PARAMETERS" in result["rejected_candidates"][0]["reason"]


def test_requested_temperature_requires_recorded_compatible_cod_temperature():
    request = LatticeReferenceRequest(
        element="Cu",
        crystal_structure="fcc",
        phase="alpha",
        temperature_kelvin=300.0,
        temperature_tolerance_kelvin=2.0,
    )
    missing = resolve_lattice_reference(
        request,
        cod_records=[_entry("12345", temperature=None)],
        include_ase_reference_state=False,
    )
    assert missing["status"] == "PENDING"
    assert missing["rejected_candidates"][0]["reason"] == "REQUESTED_TEMPERATURE_NOT_RECORDED"

    matching = resolve_lattice_reference(
        request,
        cod_records=[_entry("12346", temperature=301.0)],
        include_ase_reference_state=False,
    )
    assert matching["status"] == "RESOLVED"
    assert matching["selected_reference"]["temperature_kelvin"] == pytest.approx(301.0)


def test_cod_quality_screen_rejects_disorder_and_formula_mismatch():
    disorder = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        cod_records=[_entry("12345", disorder="MIXED_OR_PARTIAL_OCCUPANCY")],
        include_ase_reference_state=False,
    )
    assert disorder["status"] == "PENDING"
    assert disorder["rejected_candidates"][0]["reason"] == "COD_RECORD_HAS_DISORDER_OR_UNKNOWN_ORDERING"

    mismatch = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        cod_records=[_entry("12346", formula_status="MISMATCH")],
        include_ase_reference_state=False,
    )
    assert mismatch["status"] == "PENDING"
    assert mismatch["rejected_candidates"][0]["reason"] == "COD_CIF_FORMULA_TAG_MISMATCH"


def test_ase_reference_state_is_only_used_for_the_explicit_matching_structure():
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc"),
        ase_reference_state_data={"symmetry": "fcc", "a": 3.61},
        ase_version="3.24.0",
        include_ase_reference_state=True,
    )
    assert result["status"] == "RESOLVED"
    assert result["selected_reference"]["source_type"] == "ASE_REFERENCE_STATE_DEFAULT"
    assert result["selected_reference"]["lattice_constant_angstrom"] == pytest.approx(3.61)
    assert result["selected_reference"]["reference_semantics"] == "ASE_REFERENCE_STATE_DEFAULT"
    assert result["selected_reference"]["method_compatibility"] == "GENERIC_REFERENCE_NOT_METHOD_OPTIMIZED"

    incompatible = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="bcc"),
        ase_reference_state_data={"symmetry": "fcc", "a": 3.61},
        ase_version="3.24.0",
        include_ase_reference_state=True,
    )
    assert incompatible["status"] == "PENDING"


def test_ase_hcp_reference_state_preserves_non_cubic_cell_metrics():
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Ti", crystal_structure="hcp"),
        ase_reference_state_data={"symmetry": "hcp", "a": 2.95, "c/a": 1.587},
        ase_version="3.24.0",
    )
    assert result["status"] == "RESOLVED"
    cell = result["selected_reference"]["lattice_parameters"]
    assert cell["a"] == pytest.approx(2.95)
    assert cell["b"] == pytest.approx(2.95)
    assert cell["c"] == pytest.approx(2.95 * 1.587)
    assert cell["gamma"] == 120.0
    assert result["selected_reference"]["lattice_constant_angstrom"] is None


def test_llm_origin_is_rejected_and_request_cannot_supply_a_lattice_value():
    llm_record = _project_reference()
    llm_record["origin"] = "LLM_GENERATED"
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        project_references=[llm_record],
        include_ase_reference_state=False,
    )
    assert result["status"] == "PENDING"
    assert result["rejected_candidates"][0]["reason"] == (
        "LLM_ORIGINATED_LATTICE_VALUES_ARE_NOT_AUTHORITATIVE"
    )

    with pytest.raises(LatticeReferenceError, match="LLM lattice values are not accepted"):
        resolve_lattice_reference({
            "element": "Cu",
            "crystal_structure": "fcc",
            "lattice_constant_angstrom": 3.61,
        })


def test_offline_empty_cache_returns_pending_and_never_claims_network_access(tmp_path):
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc"),
        cod_cache_dir=tmp_path / "empty-cache",
        include_ase_reference_state=False,
    )
    assert result["status"] == "PENDING"
    assert result["provenance"]["network_accessed"] is False
    assert result["provenance"]["cache_mode"] == "OFFLINE_READ_ONLY"


def test_cod_cache_round_trip_is_immutable_and_keeps_source_artifact_link(tmp_path):
    entry = _entry("34567")
    cif_sha = sha256(entry.cif_bytes).hexdigest()
    cached = cache_cod_lattice_entry(
        tmp_path / "cache",
        entry,
        discovery_receipt={"query_id": "lattice_cu_elemental", "truncated": False},
        artifact_ref={"artifact_id": "ART-ORIGINAL-COD", "sha256": cif_sha},
        evidence_ref={
            "evidence_id": "COD-SOURCE-EVIDENCE-34567",
            "source_artifact_ids": ["ART-ORIGINAL-COD"],
            "source_hashes": {"ART-ORIGINAL-COD": cif_sha},
            "source_locator": "https://www.crystallography.net/cod/34567.cif",
            "contract_id": "pipeline_contracts.models.EvidenceRef",
            "contract_version": "1.0.0",
        },
    )
    loaded = load_cod_lattice_cache(tmp_path / "cache")
    assert len(loaded) == 1
    assert isinstance(loaded[0], CachedCODLatticeRecord)
    assert loaded[0].cif_bytes == entry.cif_bytes
    assert loaded[0].cache_record_sha256 == cached.cache_record_sha256
    assert loaded[0].artifact_ref["artifact_id"] == "ART-ORIGINAL-COD"
    assert loaded[0].evidence_ref["evidence_id"] == "COD-SOURCE-EVIDENCE-34567"

    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        cod_cache_dir=tmp_path / "cache",
        include_ase_reference_state=False,
    )
    assert result["status"] == "RESOLVED"
    selected_source = result["selected_reference"]["source"]
    assert selected_source["artifact_id"] == "ART-ORIGINAL-COD"
    assert selected_source["evidence_ref"]["evidence_id"] == "COD-SOURCE-EVIDENCE-34567"
    assert selected_source["cod_discovery_receipt"]["query_id"] == "lattice_cu_elemental"




def test_cod_cache_rejects_evidence_ref_that_does_not_bind_original_bytes(tmp_path):
    entry = _entry("24680")
    with pytest.raises(LatticeReferenceError, match="original CIF SHA-256"):
        cache_cod_lattice_entry(
            tmp_path / "cache",
            entry,
            artifact_ref={"artifact_id": "ART-COD", "sha256": sha256(entry.cif_bytes).hexdigest()},
            evidence_ref={
                "evidence_id": "bad-evidence",
                "source_artifact_ids": ["ART-COD"],
                "source_hashes": {"ART-COD": "f" * 64},
                "source_locator": "https://www.crystallography.net/cod/24680.cif",
            },
        )


def test_same_cif_retrieved_twice_keeps_both_immutable_receipts(tmp_path):
    first_entry = _entry("13579")
    second_entry = _entry("13579")
    second_entry.record["source"]["retrieved_at_utc"] = "2026-12-01T10:00:00Z"
    second_entry.record["source"]["cif_retrieval_receipt"]["completed_at_utc"] = "2026-12-01T10:00:00Z"

    first = cache_cod_lattice_entry(tmp_path / "cache", first_entry)
    second = cache_cod_lattice_entry(tmp_path / "cache", second_entry)

    assert first.cache_record_sha256 != second.cache_record_sha256
    assert first_entry.cif_bytes == second_entry.cif_bytes
    loaded = load_cod_lattice_cache(tmp_path / "cache")
    assert len(loaded) == 2
    assert {item.cache_record_sha256 for item in loaded} == {
        first.cache_record_sha256, second.cache_record_sha256
    }


def test_corrupted_cached_cif_is_rejected_on_readback(tmp_path):
    entry = _entry("45678")
    cache_cod_lattice_entry(tmp_path / "cache", entry)
    cif_path = tmp_path / "cache" / "cif" / f"{sha256(entry.cif_bytes).hexdigest()}.cif"
    cif_path.write_bytes(b"tampered")
    with pytest.raises(LatticeCacheIntegrityError, match="CIF SHA-256/size mismatch"):
        load_cod_lattice_cache(tmp_path / "cache")


def test_same_pinned_query_and_data_snapshot_produce_same_result_sha():
    request = LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha")
    records = [_entry("56789")]
    pinned = "c" * 64
    first = resolve_lattice_reference(
        request, cod_records=records, include_ase_reference_state=False,
        pinned_data_snapshot_sha256=pinned,
    )
    second = resolve_lattice_reference(
        request, cod_records=records, include_ase_reference_state=False,
        pinned_data_snapshot_sha256=pinned,
    )
    assert first["provenance"]["input_snapshot_sha256"] == second["provenance"]["input_snapshot_sha256"]
    assert first["provenance"]["result_sha256"] == second["provenance"]["result_sha256"]
    assert first["provenance"]["pinned_data_snapshot_sha256"] == pinned
    validate_lattice_reference_result(first)

    tampered = deepcopy(first)
    tampered["selected_reference"]["lattice_parameters"]["a"] += 0.01
    with pytest.raises(LatticeReferenceError, match="SHA-256 mismatch"):
        validate_lattice_reference_result(tampered)


def test_explicit_cod_refresh_is_bounded_and_separate_from_offline_resolver(tmp_path):
    entry = _entry("67890")

    class FakeCODClient:
        def __init__(self):
            self.calls = []

        def fetch_entry(self, cod_id, *, metadata_row, expected_formula):
            self.calls.append((cod_id, expected_formula))
            return entry

    class FakeDiscoveryClient:
        def __init__(self):
            self.calls = []

        def search(self, query, *, max_results):
            self.calls.append((query, max_results))
            return SimpleNamespace(
                query_url="https://www.crystallography.net/cod/result?el1=Cu",
                http_status=200,
                requested_at_utc="2026-11-30T10:00:00Z",
                completed_at_utc="2026-11-30T10:00:01Z",
                response_bytes=20,
                response_url="https://www.crystallography.net/cod/result",
                total_records=1,
                returned_count=1,
                truncated=False,
                records=({"file": "67890"},),
            )

    client = FakeCODClient()
    discovery = FakeDiscoveryClient()
    receipt = refresh_cod_lattice_cache(
        "Cu", tmp_path / "cache", max_records=5,
        cod_client=client, discovery_client=discovery,
    )

    assert receipt["status"] == "REFRESHED"
    assert receipt["network_accessed"] is True
    assert receipt["resolver_invocation_network_accessed"] is False
    assert receipt["cache_record_count"] == 1
    assert client.calls == [("67890", "Cu")]
    assert discovery.calls[0][1] == 5

    offline = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        cod_cache_dir=tmp_path / "cache",
        include_ase_reference_state=False,
    )
    assert offline["status"] == "RESOLVED"
    assert offline["provenance"]["network_accessed"] is False



def test_constructor_compatibility_is_explicit_for_ase_defaults():
    fcc_octahedron = resolve_lattice_reference(
        LatticeReferenceRequest(
            element="Cu",
            crystal_structure="fcc",
            target_constructor="ase.cluster.Octahedron",
        ),
        ase_reference_state_data={"symmetry": "fcc", "a": 3.61},
        ase_version="3.24.0",
    )
    assert fcc_octahedron["status"] == "RESOLVED"

    bcc_octahedron = resolve_lattice_reference(
        LatticeReferenceRequest(
            element="Fe",
            crystal_structure="bcc",
            target_constructor="ase.cluster.Octahedron",
        ),
        ase_reference_state_data={"symmetry": "bcc", "a": 2.87},
        ase_version="3.24.0",
    )
    assert bcc_octahedron["status"] == "PENDING"
    assert bcc_octahedron["rejected_candidates"][0]["reason"] == (
        "TARGET_CONSTRUCTOR_STRUCTURE_MISMATCH"
    )

    unregistered = resolve_lattice_reference(
        LatticeReferenceRequest(
            element="Cu",
            crystal_structure="fcc",
            target_constructor="ase.cluster.Icosahedron",
        ),
        ase_reference_state_data={"symmetry": "fcc", "a": 3.61},
        ase_version="3.24.0",
    )
    assert unregistered["status"] == "PENDING"
    assert unregistered["rejected_candidates"][0]["reason"] == (
        "TARGET_CONSTRUCTOR_REFERENCE_COMPATIBILITY_NOT_REGISTERED"
    )


def test_non_cubic_cell_is_not_selected_when_constructor_requires_one_scalar():
    result = resolve_lattice_reference(
        LatticeReferenceRequest(
            element="Cu",
            crystal_structure="hcp",
            phase="beta",
            requires_single_lattice=True,
        ),
        cod_records=[_entry(
            "98765",
            structure="hcp",
            phase="beta",
            a=2.50,
            b=2.50,
            c=4.05,
            alpha=90.0,
            beta=90.0,
            gamma=120.0,
        )],
        include_ase_reference_state=False,
    )
    assert result["status"] == "PENDING"
    assert result["selected_reference"] is None
    assert result["rejected_candidates"][0]["reason"] == (
        "CONSTRUCTOR_REQUIRES_CUBIC_SCALAR_BUT_SOURCE_CELL_IS_NON_CUBIC"
    )
    assert result["rejected_candidates"][0]["source_type"] == "COD_EXPERIMENTAL_REFERENCE"

def test_bad_cod_record_without_original_cif_bytes_is_not_accepted():
    record_only = _entry("78901").record
    result = resolve_lattice_reference(
        LatticeReferenceRequest(element="Cu", crystal_structure="fcc", phase="alpha"),
        cod_records=[record_only],
        include_ase_reference_state=False,
    )
    assert result["status"] == "PENDING"
    assert "original cif_bytes" in result["rejected_candidates"][0]["reason"]



def test_resolver_result_is_independent_of_source_record_input_order():
    request = LatticeReferenceRequest(
        element="Cu",
        crystal_structure="fcc",
        phase="alpha",
        requires_single_lattice=True,
    )
    valid_project = _project_reference(record_id="project-valid")
    rejected_project = _project_reference(record_id="project-invalid")
    rejected_project["source_sha256"] = "not-a-sha256"
    valid_cod = _entry("11220")
    rejected_cod = _entry("11221", formula_status="MISMATCH")

    forward = resolve_lattice_reference(
        request,
        project_references=[rejected_project, valid_project],
        cod_records=[rejected_cod, valid_cod],
        include_ase_reference_state=False,
    )
    reverse = resolve_lattice_reference(
        request,
        project_references=[valid_project, rejected_project],
        cod_records=[valid_cod, rejected_cod],
        include_ase_reference_state=False,
    )

    assert forward == reverse
    assert forward["provenance"]["result_sha256"] == reverse["provenance"]["result_sha256"]
    validate_lattice_reference_result(forward)
