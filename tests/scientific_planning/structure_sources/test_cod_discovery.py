from __future__ import annotations

# Synthetic HTTP payloads only; no fixture is a live COD structure.
from urllib.parse import parse_qs, urlsplit
import json

import pytest

from pipeline_contracts.scientific_planning.structure_sources.cod import (
    CODClient,
    CODHTTPError,
    CODNetworkError,
    CODResponseTruncatedError,
    HTTPResponse,
)
from pipeline_contracts.scientific_planning.structure_sources.cod_discovery import (
    CODDiscoveryClient,
    CODQuerySpec,
    search_corr_v41_discovery,
    _classify_discovery_candidate,
)


class QueueTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, *, timeout, headers):
        self.calls.append({"url": url, "timeout": timeout, "headers": dict(headers)})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def response(body, status=200):
    if isinstance(body, str):
        body = body.encode()
    return HTTPResponse(
        status_code=status,
        content=body,
        headers={},
        url="https://www.crystallography.net/cod/result",
    )


def client(transport):
    return CODClient(
        transport=transport,
        min_interval_seconds=0,
        backoff_seconds=0,
        max_retries=0,
        sleep=lambda _: None,
    )


def test_typed_query_builds_required_excluded_and_count_range_parameters():
    query = CODQuerySpec(
        query_id="cu_c_o_optional_h",
        query_kind="required_elements",
        required_elements=("Cu", "C", "O"),
        excluded_elements=("Sn",),
        min_distinct_elements=3,
        max_distinct_elements=4,
        source_evidence_locator="project_profile.json#systems.Cu-20.support_motif",
        source_evidence_sha256="a" * 64,
    )
    params = parse_qs(urlsplit(CODDiscoveryClient(client(QueueTransport([]))).build_query_url(query)).query)
    assert params["el1"] == ["Cu"]
    assert params["el2"] == ["C"]
    assert params["el3"] == ["O"]
    assert params["nel1"] == ["Sn"]
    assert params["strictmin"] == ["3"]
    assert params["strictmax"] == ["4"]


def test_typed_query_supports_formula_free_text_and_smarts_modes():
    discovery = CODDiscoveryClient(client(QueueTransport([])))
    formula = CODQuerySpec(query_id="formula", query_kind="formula", formula="C O Cu")
    text = CODQuerySpec(query_id="text", query_kind="text", free_text="validated source name")
    smarts = CODQuerySpec(query_id="smarts", query_kind="smarts", smarts="c1ccccc1")
    assert parse_qs(urlsplit(discovery.build_query_url(formula)).query)["formula"] == ["C O Cu"]
    assert parse_qs(urlsplit(discovery.build_query_url(text)).query)["text"] == ["validated source name"]
    assert parse_qs(urlsplit(discovery.build_query_url(smarts)).query)["smarts"] == ["c1ccccc1"]


@pytest.mark.parametrize("kwargs", [
    {"required_elements": ("Cu", "Cu")},
    {"required_elements": ("Cu",), "excluded_elements": ("Cu",)},
    {"required_elements": ("Cu",), "min_distinct_elements": 5, "max_distinct_elements": 2},
    {"excluded_elements": ("Cu", "O", "C", "H", "Sn")},
])
def test_query_model_rejects_invalid_element_constraints(kwargs):
    with pytest.raises(ValueError):
        CODQuerySpec(query_id="invalid", query_kind="test", **kwargs)


def test_search_receipt_records_http_status_time_and_response_size():
    transport = QueueTransport([response('[{"file":"12345"}]')])
    result = CODDiscoveryClient(client(transport)).search(
        CODQuerySpec(
            query_id="copper_oxygen",
            query_kind="required_elements",
            required_elements=("Cu", "O"),
        )
    )
    assert result.http_status == 200
    assert result.requested_at_utc.endswith("Z")
    assert result.completed_at_utc.endswith("Z")
    assert result.response_bytes == len('[{"file":"12345"}]'.encode())
    assert result.total_records == result.returned_count == 1


def test_response_byte_cap_is_reported_as_truncation_not_no_match():
    transport = QueueTransport([response("x" * 128)])
    capped = CODClient(
        transport=transport,
        min_interval_seconds=0,
        max_response_bytes=32,
        max_retries=0,
        sleep=lambda _: None,
    )
    with pytest.raises(CODResponseTruncatedError):
        CODDiscoveryClient(capped).search(
            CODQuerySpec(
                query_id="copper_oxygen",
                query_kind="required_elements",
                required_elements=("Cu", "O"),
            )
        )


def test_dns_failure_is_distinct_from_no_match():
    from urllib.error import URLError
    transport = QueueTransport([URLError("DNS unavailable")])
    with pytest.raises(CODNetworkError):
        CODDiscoveryClient(client(transport)).search(
            CODQuerySpec(
                query_id="copper_oxygen",
                query_kind="required_elements",
                required_elements=("Cu", "O"),
            )
        )


def test_corr_profile_executes_four_element_queries_and_blocks_ungrounded_text_smarts(tmp_path):
    profile_path = tmp_path / "project_profile.json"
    profile_path.write_text(json.dumps({
        "systems": {
            "Cu-20": {"support_motif": "[Cu2(C7H5O5)4]^0"},
            "SnCu-20": {"support_motif": "[CuSn(C7H5O5)2(C7H4O5)2(H2O)]^0"},
        }
    }))
    transport = QueueTransport([response("[]") for _ in range(4)])
    report = search_corr_v41_discovery(
        client(transport),
        profile_path=profile_path,
        max_results_per_query=8,
        max_cif_retrievals=0,
    )
    assert len(transport.calls) == 4
    assert [item["query_id"] for item in report["queries"]] == [
        "cu_c_o_no_h_excluding_sn",
        "cu_c_o_h_excluding_sn",
        "cu_sn_c_o_no_h",
        "cu_sn_c_o_h",
    ]
    assert all(item["status"] == "NO_MATCH_FOUND" for item in report["queries"])
    assert report["text_search"]["status"] == "BLOCKED_NOT_ENOUGH_SOURCE_EVIDENCE"
    assert report["ligand_substructure_search"]["status"] == "BLOCKED_NOT_ENOUGH_SOURCE_EVIDENCE"
    assert report["overall_status"] == "NO_MATCH_FOUND"
    assert report["safety"]["donor_atoms_assigned"] is False


def test_http_and_network_failures_are_not_collapsed_into_no_match(tmp_path):
    from urllib.error import URLError
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps({
        "systems": {
            "Cu-20": {"support_motif": "[Cu2(C7H5O5)4]^0"},
            "SnCu-20": {"support_motif": "[CuSn(C7H5O5)2(H2O)]^0"},
        }
    }))
    transport = QueueTransport([
        response("forbidden", status=403),
        response("[]"),
        response("[]"),
        URLError("DNS unavailable"),
    ])
    report = search_corr_v41_discovery(
        client(transport),
        profile_path=profile_path,
        max_results_per_query=5,
        max_cif_retrievals=0,
    )
    assert report["queries"][0]["status"] == "HTTP_ERROR"
    assert report["queries"][0]["http_status"] == 403
    assert report["queries"][3]["status"] == "NETWORK_BLOCKED"
    assert report["overall_status"] == "NETWORK_BLOCKED"


def test_local_result_cap_is_explicitly_truncated_not_no_match(tmp_path):
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps({
        "systems": {
            "Cu-20": {"support_motif": "[Cu2(C7H5O5)4]^0"},
            "SnCu-20": {"support_motif": "[CuSn(C7H5O5)2(H2O)]^0"},
        }
    }))
    many = json.dumps([{"file": "12345"}, {"file": "12346"}])
    transport = QueueTransport([response(many), response("[]"), response("[]"), response("[]")])
    report = search_corr_v41_discovery(
        client(transport),
        profile_path=profile_path,
        max_results_per_query=1,
        max_cif_retrievals=0,
    )
    assert report["queries"][0]["status"] == "TRUNCATED_WITH_HITS"
    assert report["queries"][0]["cod_result_count"] == 2
    assert report["queries"][0]["returned_count"] == 1
    assert report["overall_status"] == "HITS_FOUND_BUT_REVIEW_REQUIRED"
    assert report["safety"]["coordination_topology_equivalence_asserted"] is False


def test_names_and_smarts_are_run_only_when_source_fields_exist(tmp_path):
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(json.dumps({
        "systems": {
            "Cu-20": {
                "support_motif": "[Cu2(C7H5O5)4]^0",
                "ligand_names": ["source-backed ligand phrase"],
                "ligand_smarts": ["c1ccccc1[O;H1]"],
            },
            "SnCu-20": {"support_motif": "[CuSn(C7H5O5)2(H2O)]^0"},
        }
    }))
    transport = QueueTransport([response("[]") for _ in range(6)])
    report = search_corr_v41_discovery(
        client(transport),
        profile_path=profile_path,
        max_results_per_query=2,
        max_cif_retrievals=0,
    )
    assert len(transport.calls) == 6
    assert report["text_search"]["status"] == "READY"
    assert report["ligand_substructure_search"]["status"] == "READY"
    assert any(q["query_kind"] == "source_backed_free_text" for q in report["queries"])
    assert any(q["query_kind"] == "source_backed_ligand_smarts" for q in report["queries"])



def test_formula_tag_mismatch_cannot_be_promoted_to_a_composition_candidate():
    target = {
        "system_id": "Cu-20",
        "motif_composition": {"Cu": 1.0, "C": 1.0, "O": 1.0},
    }
    parsed = {
        "composition": {"Cu": 1.0, "C": 1.0, "O": 1.0},
        "element_set": ["C", "Cu", "O"],
        "formula_consistency": {
            "status": "MISMATCH",
            "reason": "declared formula and atom-site composition disagree",
        },
    }
    category, reason = _classify_discovery_candidate(
        target,
        parsed,
        {"metal_sites": []},
        "f" * 64,
    )
    assert category == "rejected_candidate"
    assert "MISMATCH" in reason
