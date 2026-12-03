from __future__ import annotations

# All CIF bytes and HTTP payloads below are SYNTHETIC_TEST fixtures, never live COD data.

from importlib import metadata
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import hashlib
import json

import pytest

from pipeline_contracts.scientific_planning.structure_sources.cod import (
    CODClient,
    CODError,
    CODFormulaMismatch,
    CODHashMismatch,
    CODHTTPError,
    CODParseError,
    HTTPResponse,
    _composition_from_atoms,
    _formula_counts,
    _parse_cif,
    fetch_cod_source_record,
    search_corr_v41_motifs,
)


ORDERED_CIF = b"""data_copper_oxide
_chemical_formula_sum 'Cu O'
_cell_length_a 4.0
_cell_length_b 4.0
_cell_length_c 4.0
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_name_H-M_alt 'P 1'
_space_group_IT_number 1
loop_
_space_group_symop_operation_xyz
'x,y,z'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Cu1 Cu 0 0 0 1
O1 O 0.5 0.5 0.5 1
"""


DISORDERED_CIF = b"""data_partial_occupancy
_cell_length_a 4.0
_cell_length_b 4.0
_cell_length_c 4.0
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_name_H-M_alt 'P 1'
_space_group_IT_number 1
loop_
_space_group_symop_operation_xyz
'x,y,z'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Cu1 Cu 0 0 0 0.5
Zn1 Zn 0 0 0 0.5
O1 O 0.5 0.5 0.5 1
"""


class QueueTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, *, timeout, headers):
        self.calls.append({"url": url, "timeout": timeout, "headers": dict(headers)})
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response


def _response(body, status=200, headers=None, url="https://www.crystallography.net/cod/result"):
    if isinstance(body, str):
        body = body.encode("utf-8")
    return HTTPResponse(status, body, headers or {}, url)


def _client(transport, sleeps=None):
    return CODClient(
        transport=transport,
        min_interval_seconds=0,
        backoff_seconds=0,
        sleep=(sleeps.append if sleeps is not None else (lambda _: None)),
    )


def test_query_encoding_uses_documented_cod_parameters_and_hill_formula():
    client = CODClient(min_interval_seconds=0)
    url = client.build_query_url(
        formula="C28 H20 Cu2 O20",
        elements=("Cu", "O"),
        free_text="copper gallate",
        smarts="[O;H1]",
    )
    params = parse_qs(urlsplit(url).query)
    assert params["format"] == ["json"]
    assert params["formula"] == ["C28 H20 Cu2 O20"]
    assert params["el1"] == ["Cu"]
    assert params["el2"] == ["O"]
    assert params["text"] == ["copper gallate"]
    assert params["smarts"] == ["[O;H1]"]


def test_search_deduplicates_cod_ids_applies_limit_and_slices_pages_locally():
    rows = [
        {"file": str(value), "formula": "Cu O", "doi": f"10.1/{value}"}
        for value in (123, 124, 125)
    ]
    rows.insert(1, {"file": "123", "formula": "DUPLICATE"})
    transport = QueueTransport([_response(json.dumps(rows))])
    result = _client(transport).search(formula="Cu O", max_results=2, page_size=1)

    assert [row["file"] for row in result.records] == ["123", "124"]
    assert result.total_records == 3
    assert result.truncated is True
    pages = list(result.iter_pages())
    assert [page.page_index for page in pages] == [0, 1]
    assert [page.records[0]["file"] for page in pages] == ["123", "124"]
    assert pages[0].next_cursor == "1"
    assert pages[1].next_cursor is None
    query_params = parse_qs(urlsplit(transport.calls[0]["url"]).query)
    assert "page" not in query_params and "offset" not in query_params


def test_search_retries_rate_limit_and_honours_retry_after():
    sleeps = []
    transport = QueueTransport([
        _response("busy", status=429, headers={"Retry-After": "2"}),
        _response('[{"file":"12345","formula":"Cu O"}]'),
    ])
    result = _client(transport, sleeps).search(formula="Cu O")
    assert len(result.records) == 1
    assert len(transport.calls) == 2
    assert 2.0 in sleeps


def test_search_does_not_retry_non_retryable_client_error():
    transport = QueueTransport([_response("bad query", status=400)])
    client = _client(transport)
    with pytest.raises(CODHTTPError) as error:
        client.search(formula="not a formula")
    assert error.value.status == 400
    assert len(transport.calls) == 1


def test_search_retries_temporary_network_error():
    from urllib.error import URLError

    transport = QueueTransport([
        URLError("temporary DNS failure"),
        _response('[{"file":"23456"}]'),
    ])
    result = _client(transport).search(formula="Cu O")
    assert [row["file"] for row in result.records] == ["23456"]
    assert len(transport.calls) == 2


def test_response_byte_limit_rejects_oversized_payload():
    transport = QueueTransport([_response("x" * 32)])
    client = CODClient(transport=transport, min_interval_seconds=0, max_response_bytes=16)
    with pytest.raises(CODError, match="max_response_bytes"):
        client.search(formula="Cu O")


def test_cif_retrieval_hash_and_byte_count_are_exact():
    expected_sha = hashlib.sha256(ORDERED_CIF).hexdigest()
    transport = QueueTransport([_response(ORDERED_CIF, url="https://www.crystallography.net/cod/12345.cif")])
    cif_bytes, uri = _client(transport).fetch_cif("12345", expected_sha256=expected_sha)
    assert cif_bytes == ORDERED_CIF
    assert len(cif_bytes) == len(ORDERED_CIF)
    assert uri.endswith("/12345.cif")


def test_cif_hash_mismatch_fails_closed():
    transport = QueueTransport([_response(ORDERED_CIF)])
    with pytest.raises(CODHashMismatch):
        _client(transport).fetch_cif("12345", expected_sha256="0" * 64)


def test_malformed_cif_is_rejected():
    pytest.importorskip("ase")
    with pytest.raises(CODParseError):
        _parse_cif(b"this is not a CIF data block")


def test_cif_formula_mismatch_is_rejected():
    pytest.importorskip("ase")
    with pytest.raises(CODFormulaMismatch):
        _parse_cif(ORDERED_CIF, expected_formula="Cu O2")


def test_disorder_and_partial_occupancy_preserve_each_source_row_and_ase_site_map():
    pytest.importorskip("ase")
    _, parsed, _ = _parse_cif(DISORDERED_CIF)

    # Cu1 and Zn1 are distinct CIF source records at the same coordinate,
    # each with 0.5 occupancy.  ASE represents them as one mixed-occupancy
    # structure site, but the source evidence must retain both original rows.
    assert parsed["disorder_status"] == "MIXED_OR_PARTIAL_OCCUPANCY"
    assert parsed["atom_site_count"] == 3
    assert parsed["structure_atom_count"] == 2
    assert parsed["ase_occupancy_site_count"] == 2

    source_sites = parsed["occupancy_sites"]
    assert [site["label"] for site in source_sites] == ["Cu1", "Zn1", "O1"]
    assert [site["source_record_index"] for site in source_sites] == [0, 1, 2]
    assert [site["fractional_coordinates"] for site in source_sites] == [
        [0.0, 0.0, 0.0],
        [0.0, 0.0, 0.0],
        [0.5, 0.5, 0.5],
    ]
    assert [site["occupancy"] for site in source_sites] == [0.5, 0.5, 1.0]
    assert source_sites[0]["source_fields"]["_atom_site_label"] == "Cu1"
    assert source_sites[1]["source_fields"]["_atom_site_type_symbol"] == "Zn"
    assert all(site["partial_occupancy"] for site in source_sites[:2])

    # Keep ASE's separate normalized representation for formula/read-back checks.
    assert parsed["ase_occupancy_sites"][0]["occupancies"] == {"Cu": 0.5, "Zn": 0.5}
    assert parsed["symmetry"]["space_group_symbol"] == "P 1"
    assert parsed["cell"]["a_angstrom"] == pytest.approx(4.0)


def test_fetch_entry_preserves_raw_and_derived_artifacts_and_evidenceref_shape(tmp_path):
    pytest.importorskip("ase")
    from pipeline_contracts.models import EvidenceRef

    transport = QueueTransport([_response(ORDERED_CIF)])
    entry = _client(transport).fetch_entry(
        "12345",
        metadata_row={"file": "12345", "doi": "10.1000/example", "journal": "Test Journal"},
        expected_formula="Cu O",
        output_dir=tmp_path,
    )
    record = entry.as_record()
    raw = record["raw_cif_artifact"]
    derived = record["derived_structure_artifact"]
    assert raw["sha256"] == hashlib.sha256(ORDERED_CIF).hexdigest()
    assert raw["byte_count"] == len(ORDERED_CIF)
    assert Path(raw["local_path"]).read_bytes() == ORDERED_CIF
    assert Path(derived["local_path"]).is_file()
    assert derived["sha256"] == hashlib.sha256(entry.structure_bytes).hexdigest()
    assert record["source"]["bibliography"]["doi"] == "10.1000/example"
    candidate = record["evidence_ref_candidate"]
    evidence = EvidenceRef(
        evidence_id=candidate["evidence_id"],
        source_artifact_ids=tuple(candidate["source_artifact_ids"]),
        source_hashes=candidate["source_hashes"],
        source_locator=candidate["source_locator"],
        contract_id=candidate["contract_id"],
        contract_version=candidate["contract_version"],
    )
    assert evidence.evidence_id.startswith("COD-CIF-12345-")
    assert record["scientific_assessment"] == "NOT_ASSESSED"
    assert raw["registration_status"] == "EXTERNAL_SOURCE_NOT_REGISTERED"


def test_stable_public_callable_persists_raw_cif_bytes(tmp_path):
    pytest.importorskip("ase")
    transport = QueueTransport([_response(ORDERED_CIF)])
    record = fetch_cod_source_record(
        "12345",
        client=_client(transport),
        metadata_row={"file": "12345", "doi": "10.1000/example"},
        expected_formula="Cu O",
        output_dir=tmp_path,
    )
    raw_path = Path(record["raw_cif_artifact"]["local_path"])
    assert raw_path.read_bytes() == ORDERED_CIF
    assert record["raw_cif_artifact"]["sha256"] == hashlib.sha256(ORDERED_CIF).hexdigest()
    assert record["raw_cif_artifact"]["registration_status"] == "EXTERNAL_SOURCE_NOT_REGISTERED"


def test_duplicate_cod_ids_are_deduplicated_by_search_parser():
    from pipeline_contracts.scientific_planning.structure_sources.cod import _deduplicate_records

    rows = _deduplicate_records([
        {"file": 12345, "title": "first"},
        {"file": "12345", "title": "duplicate"},
        {"file": "23456", "title": "second"},
    ])
    assert [row["file"] for row in rows] == [12345, "23456"]
    assert rows[0]["title"] == "first"


def test_corr_profile_formula_queries_are_evidence_grounded_and_skip_unstated_name_smarts(tmp_path):
    profile = {
        "systems": {
            "Cu-20": {"support_motif": "[Cu2(C7H5O5)4]^0"},
            "SnCu-20": {"support_motif": "[CuSn(C7H5O5)2(C7H4O5)2(H2O)]^0"},
        }
    }
    profile_path = tmp_path / "project_profile.json"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    transport = QueueTransport([_response("[]") for _ in range(5)])
    report = search_corr_v41_motifs(
        _client(transport),
        profile_path=profile_path,
        max_results_per_query=20,
        max_cif_retrievals=10,
    )
    formulas = [parse_qs(urlsplit(call["url"]).query)["formula"][0] for call in transport.calls]
    assert formulas == [
        "C28 H20 Cu2 O20",
        "C7 H5 O5",
        "C28 H20 Cu O21 Sn",
        "C7 H5 O5",
        "C7 H4 O5",
    ]
    assert report["overall_status"] == "NO_MATCH_FOUND"
    assert report["ligand_name_and_smarts_queries"]["status"] == "SKIPPED_NOT_PRESENT_IN_DECLARED_SOURCE_EVIDENCE"
    assert report["safety"]["synthetic_coordinates_created"] is False
    assert report["safety"]["csd_accessed"] is False


def test_max_result_ceiling_is_enforced_before_network_call():
    client = CODClient(min_interval_seconds=0)
    with pytest.raises(ValueError, match="capped at 1000"):
        client.search(formula="Cu O", max_results=1001)


def test_sbu_optional_dependency_is_exactly_pinned():
    text = Path("requirements-cod-sbu.txt").read_text(encoding="utf-8")
    assert "mofstructure==0.1.9.1" in text


def test_cod_fractional_empirical_formula_is_parsed_without_rounding():
    assert _formula_counts("C5.14 Cu O5.27") == {
        "C": 5.14,
        "Cu": 1.0,
        "O": 5.27,
    }


def test_cif_declared_formula_mismatch_is_preserved_as_a_warning_not_a_parse_failure():
    pytest.importorskip("ase")
    cif = ORDERED_CIF.replace(b"_chemical_formula_sum 'Cu O'", b"_chemical_formula_sum 'Cu O2'")
    atoms, parsed, structure_bytes = _parse_cif(cif)

    assert len(atoms) == 2
    assert structure_bytes
    assert parsed["formula"] == "Cu O"
    assert parsed["formula_consistency"]["status"] == "MISMATCH"
    assert parsed["formula_consistency"]["declared_composition"] == {"Cu": 1.0, "O": 2.0}
    assert parsed["formula_consistency"]["atom_site_composition"] == {"Cu": 1.0, "O": 1.0}
    assert parsed["formula_consistency"]["reason"]


def test_raw_cif_is_persisted_before_a_later_parse_failure(tmp_path):
    pytest.importorskip("ase")
    raw_cif = b"this is not a CIF data block"
    transport = QueueTransport([_response(raw_cif)])

    with pytest.raises(CODParseError) as caught:
        _client(transport).fetch_entry("12345", output_dir=tmp_path)

    saved = tmp_path / "raw_cif" / "12345.cif"
    assert saved.read_bytes() == raw_cif
    raw_evidence = getattr(caught.value, "raw_cif_artifact")
    assert raw_evidence["sha256"] == hashlib.sha256(raw_cif).hexdigest()
    assert raw_evidence["local_path"] == str(saved.resolve())



def test_expanded_atoms_use_spacegroup_kind_for_source_occupancy_lookup():
    class ExpandedAtoms:
        info = {
            "occupancy": {
                "0": {"Cu": 0.5},
                "1": {"O": 0.75},
                "2": {"O": 1.0},
            }
        }
        arrays = {
            # Multiple expanded atoms map back to the same original asymmetric-unit
            # site. Their expanded atom indices must not be used as occupancy keys.
            "spacegroup_kinds": [0, 0, 0, 1, 1, 2],
        }

        @staticmethod
        def get_chemical_symbols():
            return ["Cu", "Cu", "Cu", "O", "O", "O"]

    composition, checks = _composition_from_atoms(ExpandedAtoms())

    assert composition == {"Cu": 1.5, "O": 2.5}
    assert [item["source_site_kind"] for item in checks] == [0, 0, 0, 1, 1, 2]
    assert [item["occupancy_sum"] for item in checks] == [0.5, 0.5, 0.5, 0.75, 0.75, 1.0]


def test_expanded_atom_occupancy_falls_back_to_atom_index_without_spacegroup_kinds():
    class PlainAtoms:
        info = {"occupancy": {"0": {"Cu": 0.5}, "1": {"O": 1.0}}}
        arrays = {}

        @staticmethod
        def get_chemical_symbols():
            return ["Cu", "O"]

    composition, checks = _composition_from_atoms(PlainAtoms())
    assert composition == {"Cu": 0.5, "O": 1.0}
    assert [item["source_site_kind"] for item in checks] == [0, 1]



def test_cif_formula_rounding_tolerance_accepts_small_refinement_difference():
    pytest.importorskip("ase")
    cif = ORDERED_CIF.replace(
        b"_chemical_formula_sum 'Cu O'",
        b"_chemical_formula_sum 'Cu O1.001'",
    )
    _, parsed, _ = _parse_cif(cif)
    assert parsed["formula_consistency"]["status"] == "MATCH"
    assert parsed["formula_consistency"]["normalized_fraction_tolerance"] == 1e-3
    assert parsed["cell_formula_units_z"] is None


def test_cif_formula_material_disagreement_remains_a_mismatch():
    pytest.importorskip("ase")
    cif = ORDERED_CIF.replace(
        b"_chemical_formula_sum 'Cu O'",
        b"_chemical_formula_sum 'Cu O2'",
    )
    _, parsed, _ = _parse_cif(cif)
    assert parsed["formula_consistency"]["status"] == "MISMATCH"
