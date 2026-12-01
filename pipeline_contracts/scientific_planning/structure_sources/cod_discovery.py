"""Evidence-bounded, multi-mode discovery queries against the COD REST API."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote, urlencode
import hashlib
import json
import math
import re

from .cod import (
    CODHTTPError,
    CODNetworkError,
    CODResponseTruncatedError,
    CODClient,
    CODError,
    _SHA256_RE,
    _deduplicate_records,
    _normalise_metadata_rows,
    _now_utc,
    _profile_targets,
    _record_cod_id,
    _same_stoichiometry,
)


_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")


@dataclass(frozen=True)
class CODQuerySpec:
    """Typed representation of one documented COD REST query mode."""

    query_id: str
    query_kind: str
    formula: str | None = None
    required_elements: tuple[str, ...] = ()
    excluded_elements: tuple[str, ...] = ()
    min_distinct_elements: int | None = None
    max_distinct_elements: int | None = None
    free_text: str | None = None
    smarts: str | None = None
    source_evidence_locator: str | None = None
    source_evidence_sha256: str | None = None

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", self.query_id):
            raise ValueError("query_id must be a short stable identifier")
        if not str(self.query_kind).strip():
            raise ValueError("query_kind must not be blank")
        required = tuple(str(item) for item in self.required_elements)
        excluded = tuple(str(item) for item in self.excluded_elements)
        if len(required) > 8:
            raise ValueError("COD supports at most eight required element filters")
        if len(excluded) > 4:
            raise ValueError("COD supports at most four excluded element filters")
        if len(set(required)) != len(required) or len(set(excluded)) != len(excluded):
            raise ValueError("element filters must not contain duplicates")
        for element in (*required, *excluded):
            if not _ELEMENT_RE.fullmatch(element):
                raise ValueError(f"invalid element symbol: {element!r}")
        overlap = set(required) & set(excluded)
        if overlap:
            raise ValueError(f"elements cannot be both required and excluded: {sorted(overlap)}")
        for name, value in (
            ("formula", self.formula),
            ("free_text", self.free_text),
            ("smarts", self.smarts),
        ):
            if value is not None and not str(value).strip():
                raise ValueError(f"{name} must not be blank")
        if not any((
            self.formula, required, excluded, self.free_text, self.smarts,
            self.min_distinct_elements is not None,
            self.max_distinct_elements is not None,
        )):
            raise ValueError("at least one COD query term is required")
        for name, value in (
            ("min_distinct_elements", self.min_distinct_elements),
            ("max_distinct_elements", self.max_distinct_elements),
        ):
            if value is not None and (
                isinstance(value, bool) or int(value) < 1 or int(value) > 118
            ):
                raise ValueError(f"{name} must be an integer between 1 and 118")
        if (
            self.min_distinct_elements is not None
            and self.max_distinct_elements is not None
            and self.min_distinct_elements > self.max_distinct_elements
        ):
            raise ValueError("minimum distinct-element count cannot exceed maximum")
        if self.source_evidence_sha256 is not None and not _SHA256_RE.fullmatch(
            self.source_evidence_sha256
        ):
            raise ValueError("source_evidence_sha256 must be a 64-character SHA-256")

    def as_dict(self) -> dict[str, Any]:
        return {
            "query_id": self.query_id,
            "query_kind": self.query_kind,
            "formula": self.formula,
            "required_elements": list(self.required_elements),
            "excluded_elements": list(self.excluded_elements),
            "min_distinct_elements": self.min_distinct_elements,
            "max_distinct_elements": self.max_distinct_elements,
            "free_text": self.free_text,
            "smarts": self.smarts,
            "source_evidence_locator": self.source_evidence_locator,
            "source_evidence_sha256": self.source_evidence_sha256,
        }


@dataclass(frozen=True)
class CODDiscoverySearchResult:
    query: CODQuerySpec
    query_url: str
    records: tuple[Mapping[str, Any], ...]
    total_records: int
    returned_count: int
    truncated: bool
    http_status: int
    requested_at_utc: str
    completed_at_utc: str
    response_bytes: int
    response_url: str


class CODDiscoveryClient:
    """Typed query builder layered on the existing bounded CODClient transport."""

    def __init__(self, client: CODClient | None = None) -> None:
        self.client = client or CODClient()

    def build_query_url(self, query: CODQuerySpec) -> str:
        if not isinstance(query, CODQuerySpec):
            raise TypeError("query must be a CODQuerySpec")
        params: list[tuple[str, str]] = [("format", "json")]
        if query.formula is not None:
            params.append(("formula", query.formula.strip()))
        for index, element in enumerate(query.required_elements, 1):
            params.append((f"el{index}", element))
        for index, element in enumerate(query.excluded_elements, 1):
            params.append((f"nel{index}", element))
        if query.min_distinct_elements is not None:
            params.append(("strictmin", str(query.min_distinct_elements)))
        if query.max_distinct_elements is not None:
            params.append(("strictmax", str(query.max_distinct_elements)))
        if query.free_text is not None:
            params.append(("text", query.free_text.strip()))
        if query.smarts is not None:
            params.append(("smarts", query.smarts.strip()))
        base = self.client.base_url.rstrip("/")
        return f"{base}/result?{urlencode(params, quote_via=quote)}"

    def search(
        self,
        query: CODQuerySpec,
        *,
        max_results: int = 40,
    ) -> CODDiscoverySearchResult:
        if not isinstance(query, CODQuerySpec):
            raise TypeError("query must be a CODQuerySpec")
        if max_results < 1 or max_results > 1000:
            raise ValueError("max_results must be between 1 and 1000")
        url = self.build_query_url(query)
        requested_at = _now_utc()
        response = self.client._get(url, accept="application/json")
        completed_at = _now_utc()
        try:
            payload = json.loads(response.content.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CODError(f"COD returned invalid JSON for {url}: {exc}") from exc
        rows = _deduplicate_records(_normalise_metadata_rows(payload))
        total = len(rows)
        bounded = rows[:max_results]
        return CODDiscoverySearchResult(
            query=query,
            query_url=url,
            records=tuple(bounded),
            total_records=total,
            returned_count=len(bounded),
            truncated=total > max_results,
            http_status=int(response.status_code),
            requested_at_utc=requested_at,
            completed_at_utc=completed_at,
            response_bytes=len(response.content),
            response_url=response.url,
        )


def _profile_source_terms(
    profile: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract only explicit names, SMARTS and SMILES from source profile fields."""
    text_terms: list[dict[str, Any]] = []
    smarts_terms: list[dict[str, Any]] = []
    smiles_terms: list[dict[str, Any]] = []

    def add(target: list[dict[str, Any]], value: Any, system_id: str, field: str) -> None:
        values = value if isinstance(value, (list, tuple)) else [value]
        for index, item in enumerate(values):
            if isinstance(item, str) and item.strip():
                target.append({
                    "system_id": system_id,
                    "value": item.strip(),
                    "field": field if len(values) == 1 else f"{field}[{index}]",
                })

    for system_id, system in (profile.get("systems") or {}).items():
        if not isinstance(system, Mapping):
            continue
        for field in (
            "ligand_name", "ligand_names", "common_name", "common_names",
            "systematic_name", "systematic_names", "validated_ligand_names",
        ):
            add(text_terms, system.get(field), str(system_id), field)
        for field in ("ligand_smarts", "ligand_smarts_queries", "smarts"):
            add(smarts_terms, system.get(field), str(system_id), field)
        for field in ("ligand_smiles", "ligand_smiles_queries", "smiles"):
            add(smiles_terms, system.get(field), str(system_id), field)
        ligand_rows = system.get("ligands")
        if isinstance(ligand_rows, list):
            for ligand_index, ligand in enumerate(ligand_rows):
                if not isinstance(ligand, Mapping):
                    continue
                for field in ("name", "common_name", "systematic_name"):
                    add(
                        text_terms, ligand.get(field), str(system_id),
                        f"ligands[{ligand_index}].{field}",
                    )
                for field in ("smarts", "smiles"):
                    target = smarts_terms if field == "smarts" else smiles_terms
                    add(
                        target, ligand.get(field), str(system_id),
                        f"ligands[{ligand_index}].{field}",
                    )

    def dedupe(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[tuple[str, str, str]] = set()
        output = []
        for item in items:
            key = (item["system_id"], item["field"], item["value"])
            if key not in seen:
                seen.add(key)
                output.append(item)
        return output

    return dedupe(text_terms), dedupe(smarts_terms), dedupe(smiles_terms)


def _smarts_from_source_smiles(smiles: str) -> tuple[str | None, str | None]:
    """Convert only source-backed SMILES; never build a graph from an empirical formula."""
    try:
        from rdkit import Chem
    except ImportError:
        return None, "RDKit is unavailable; source SMILES was not converted to SMARTS"
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        return None, "RDKit could not parse the source-backed SMILES"
    return Chem.MolToSmarts(molecule), None


def _coordination_neighbourhood(atoms: Any) -> dict[str, Any]:
    """Generic periodic distance descriptors; no donor or bond assignments are made."""
    symbols = list(atoms.get_chemical_symbols())
    sites = []
    for site_index, symbol in enumerate(symbols):
        if symbol not in {"Cu", "Sn"}:
            continue
        try:
            distances = atoms.get_distances(site_index, list(range(len(atoms))), mic=True)
        except Exception as exc:
            sites.append({
                "site_index": site_index,
                "element": symbol,
                "status": "DISTANCE_EVALUATION_FAILED",
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        neighbours = []
        for other_index, distance in enumerate(distances):
            if other_index == site_index:
                continue
            value = float(distance)
            if math.isfinite(value):
                neighbours.append({
                    "site_index": other_index,
                    "element": symbols[other_index],
                    "distance_angstrom": value,
                })
        neighbours.sort(key=lambda item: item["distance_angstrom"])
        oxygen = [
            item["distance_angstrom"] for item in neighbours
            if item["element"] == "O"
        ]
        counts = {
            f"within_{radius:g}_angstrom": {
                element: sum(
                    1 for item in neighbours
                    if item["element"] == element and item["distance_angstrom"] <= radius
                )
                for element in sorted({item["element"] for item in neighbours})
            }
            for radius in (2.5, 3.2, 4.0)
        }
        sites.append({
            "site_index": site_index,
            "element": symbol,
            "nearest_neighbours": neighbours[:8],
            "element_counts_within_radii": counts,
            "nearest_oxygen_distance_angstrom": min(oxygen) if oxygen else None,
            "minimum_image_periodic_distances": True,
        })
    return {
        "descriptor_kind": "GENERIC_METAL_NEIGHBOUR_DISTANCE_SCREEN",
        "coordination_bonds_inferred": False,
        "donor_atoms_assigned": False,
        "oxidation_states_assigned": False,
        "radii_angstrom": [2.5, 3.2, 4.0],
        "metal_sites": sites,
    }


def _classify_discovery_candidate(
    target: Mapping[str, Any],
    parsed: Mapping[str, Any],
    neighbourhood: Mapping[str, Any],
    cif_sha256: str,
) -> tuple[str, str]:
    reference_sha = target.get("reference_cif_sha256")
    if (
        isinstance(reference_sha, str)
        and _SHA256_RE.fullmatch(reference_sha)
        and reference_sha.lower() == cif_sha256.lower()
    ):
        return "exact_structure_match", "Raw CIF SHA-256 equals an explicit target reference CIF SHA-256."
    formula_consistency = parsed.get("formula_consistency") or {}
    formula_status = formula_consistency.get("status")
    if formula_status in {"MISMATCH", "UNPARSEABLE"}:
        return (
            "rejected_candidate",
            "CIF formula-tag/ASE occupancy composition consistency is "
            f"{formula_status}: {formula_consistency.get('reason')}",
        )
    expected = target.get("motif_composition") or {}
    candidate = parsed.get("composition") or {}
    if _same_stoichiometry(candidate, expected):
        return (
            "composition_only_candidate",
            "Normalized elemental stoichiometry matches the support motif; reference graph and topology are not established.",
        )
    target_metals = sorted(set(expected) & {"Cu", "Sn"})
    candidate_elements = set(parsed.get("element_set") or ())
    if not target_metals or not {"C", "O"}.issubset(candidate_elements):
        return "rejected_candidate", "Candidate lacks the target metal element set and/or C/O composition."
    sites = [
        item for item in (neighbourhood.get("metal_sites") or [])
        if item.get("element") in target_metals and item.get("status") is None
    ]
    represented = {item["element"] for item in sites}
    local_oxygen = represented.issuperset(target_metals) and all(
        any(
            item.get("nearest_oxygen_distance_angstrom") is not None
            and item["nearest_oxygen_distance_angstrom"] <= 3.2
            for item in sites if item.get("element") == metal
        )
        for metal in target_metals
    )
    if local_oxygen:
        return (
            "chemically_related_analogue",
            "Target metal elements, C/O composition and generic nearby-O distance screen are present; no donor or topology assignment is implied.",
        )
    return (
        "rejected_candidate",
        "Parsed structure does not satisfy the generic target-metal/local-oxygen screening rule.",
    )


def search_corr_v41_discovery(
    client: CODClient | None = None,
    *,
    profile_path: str | Path | None = None,
    max_results_per_query: int = 40,
    max_cif_retrievals: int = 20,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run bounded broad-element and source-backed text/SMARTS searches for CORR v4.1."""
    if max_results_per_query < 1 or max_results_per_query > 1000:
        raise ValueError("max_results_per_query must be between 1 and 1000")
    if max_cif_retrievals < 0 or max_cif_retrievals > 100:
        raise ValueError("max_cif_retrievals must be between 0 and 100")
    base_client = client or CODClient()
    discovery_client = CODDiscoveryClient(base_client)
    if profile_path is None:
        profile_path = (
            Path(__file__).resolve().parents[3]
            / "projects" / "corr_dft_v4_1" / "project_profile.json"
        )
    profile_file = Path(profile_path).expanduser().resolve(strict=True)
    profile_bytes = profile_file.read_bytes()
    profile_sha = hashlib.sha256(profile_bytes).hexdigest()
    profile = json.loads(profile_bytes.decode("utf-8"))
    targets = _profile_targets(profile_file)
    source_locator = "projects/corr_dft_v4_1/project_profile.json#systems.*.support_motif"

    # Cu-only discovery excludes Sn; the heterometal search explicitly requires Sn.
    specs: list[CODQuerySpec] = [
        CODQuerySpec(
            query_id="cu_c_o_no_h_excluding_sn",
            query_kind="required_elements",
            required_elements=("Cu", "C", "O"),
            excluded_elements=("Sn",),
            min_distinct_elements=3,
            max_distinct_elements=3,
            source_evidence_locator=source_locator,
            source_evidence_sha256=profile_sha,
        ),
        CODQuerySpec(
            query_id="cu_c_o_h_excluding_sn",
            query_kind="required_elements",
            required_elements=("Cu", "C", "O", "H"),
            excluded_elements=("Sn",),
            min_distinct_elements=4,
            max_distinct_elements=4,
            source_evidence_locator=source_locator,
            source_evidence_sha256=profile_sha,
        ),
        CODQuerySpec(
            query_id="cu_sn_c_o_no_h",
            query_kind="required_elements",
            required_elements=("Cu", "Sn", "C", "O"),
            min_distinct_elements=4,
            max_distinct_elements=4,
            source_evidence_locator=source_locator,
            source_evidence_sha256=profile_sha,
        ),
        CODQuerySpec(
            query_id="cu_sn_c_o_h",
            query_kind="required_elements",
            required_elements=("Cu", "Sn", "C", "O", "H"),
            min_distinct_elements=5,
            max_distinct_elements=5,
            source_evidence_locator=source_locator,
            source_evidence_sha256=profile_sha,
        ),
    ]

    text_terms, explicit_smarts, source_smiles = _profile_source_terms(profile)
    text_branch: dict[str, Any] = {
        "status": "READY" if text_terms else "BLOCKED_NOT_ENOUGH_SOURCE_EVIDENCE",
        "source_terms": text_terms,
    }
    if not text_terms:
        text_branch["reason"] = (
            "No independently sourced ligand/common/systematic name exists in the frozen project profile."
        )
    smarts_branch: dict[str, Any] = {
        "status": "READY" if (explicit_smarts or source_smiles) else "BLOCKED_NOT_ENOUGH_SOURCE_EVIDENCE",
        "explicit_smarts_terms": explicit_smarts,
        "source_smiles_terms": source_smiles,
    }
    if not explicit_smarts and not source_smiles:
        smarts_branch["reason"] = (
            "No independently sourced ligand graph, SMILES or SMARTS exists in the frozen project profile; "
            "no aromatic polyoxygenated pattern is inferred from a formula."
        )

    for index, item in enumerate(text_terms, 1):
        specs.append(CODQuerySpec(
            query_id=f"text_{item['system_id'].lower().replace('-', '_')}_{index}",
            query_kind="source_backed_free_text",
            free_text=item["value"],
            source_evidence_locator=(
                f"projects/corr_dft_v4_1/project_profile.json#systems.{item['system_id']}.{item['field']}"
            ),
            source_evidence_sha256=profile_sha,
        ))

    smarts_terms = list(explicit_smarts)
    smiles_conversion_notes = []
    for item in source_smiles:
        converted, error = _smarts_from_source_smiles(item["value"])
        if converted:
            smarts_terms.append({
                **item,
                "value": converted,
                "source_smiles": item["value"],
                "conversion": "RDKit MolFromSmiles + MolToSmarts from source-backed SMILES",
            })
        else:
            smiles_conversion_notes.append({
                **item,
                "status": "BLOCKED_SOURCE_SMILES_CONVERSION_UNAVAILABLE",
                "reason": error,
            })
    for index, item in enumerate(smarts_terms, 1):
        specs.append(CODQuerySpec(
            query_id=f"smarts_{item['system_id'].lower().replace('-', '_')}_{index}",
            query_kind="source_backed_ligand_smarts",
            smarts=item["value"],
            source_evidence_locator=(
                f"projects/corr_dft_v4_1/project_profile.json#systems.{item['system_id']}.{item['field']}"
            ),
            source_evidence_sha256=profile_sha,
        ))
    if not smarts_terms and source_smiles:
        smarts_branch["status"] = "BLOCKED_SOURCE_SMILES_CONVERSION_UNAVAILABLE"
    smarts_branch["smiles_conversion_notes"] = smiles_conversion_notes
    smarts_branch["executed_query_count"] = len(smarts_terms)
    text_branch["executed_query_count"] = len(text_terms)

    query_records: list[dict[str, Any]] = []
    unique_hits: dict[str, dict[str, Any]] = {}
    for spec in specs:
        record: dict[str, Any] = {
            "query_id": spec.query_id,
            "query_kind": spec.query_kind,
            "parameters": spec.as_dict(),
            "query_url": discovery_client.build_query_url(spec),
            "requested_at_utc": None,
            "completed_at_utc": None,
            "http_status": None,
            "response_bytes": None,
            "cod_result_count": None,
            "returned_count": 0,
            "truncated": False,
            "status": "NOT_STARTED",
            "hits": [],
        }
        try:
            record["requested_at_utc"] = _now_utc()
            result = discovery_client.search(spec, max_results=max_results_per_query)
            record.update({
                "query_url": result.query_url,
                "requested_at_utc": result.requested_at_utc,
                "completed_at_utc": result.completed_at_utc,
                "http_status": result.http_status,
                "response_url": result.response_url,
                "response_bytes": result.response_bytes,
                "cod_result_count": result.total_records,
                "returned_count": result.returned_count,
                "truncated": result.truncated,
                "status": (
                    "TRUNCATED_WITH_HITS" if result.truncated and result.records else
                    "TRUNCATED" if result.truncated else
                    "HITS_FOUND" if result.records else "NO_MATCH_FOUND"
                ),
            })
            for raw_row in result.records:
                cod_id = _record_cod_id(raw_row)
                if not cod_id:
                    continue
                metadata_row = dict(raw_row)
                metadata_row["_cod_query_url"] = result.query_url
                record["hits"].append({"cod_id": cod_id, "metadata": metadata_row})
                hit = unique_hits.setdefault(cod_id, {
                    "cod_id": cod_id,
                    "metadata": metadata_row,
                    "query_contexts": [],
                })
                hit["query_contexts"].append({
                    "query_id": spec.query_id,
                    "query_kind": spec.query_kind,
                    "query_parameters": spec.as_dict(),
                    "query_url": result.query_url,
                })
        except CODResponseTruncatedError as exc:
            record.update({
                "completed_at_utc": _now_utc(),
                "http_status": exc.status,
                "status": "TRUNCATED",
                "truncation_reason": "RESPONSE_BYTE_CAP",
                "error": f"{type(exc).__name__}: {exc}",
            })
        except CODNetworkError as exc:
            record.update({
                "completed_at_utc": _now_utc(),
                "status": "NETWORK_BLOCKED",
                "error": f"{type(exc).__name__}: {exc}",
            })
        except CODHTTPError as exc:
            record.update({
                "completed_at_utc": _now_utc(),
                "http_status": exc.status,
                "status": "HTTP_ERROR",
                "error": f"{type(exc).__name__}: {exc}",
            })
        except Exception as exc:
            record.update({
                "completed_at_utc": _now_utc(),
                "status": "QUERY_FAILED",
                "error": f"{type(exc).__name__}: {exc}",
            })
        query_records.append(record)

    entries: list[dict[str, Any]] = []
    for hit_index, (cod_id, hit) in enumerate(unique_hits.items()):
        if hit_index >= max_cif_retrievals:
            hit["cif_retrieval_status"] = "NOT_FETCHED_RETRIEVAL_LIMIT"
            entries.append(hit)
            continue
        try:
            hit["cif_retrieval_started_at_utc"] = _now_utc()
            entry = base_client.fetch_entry(
                cod_id,
                metadata_row=hit["metadata"],
                output_dir=output_dir,
            )
            parsed = dict(entry.record["parsed_structure"])
            neighbourhood = _coordination_neighbourhood(entry.atoms)
            assessments = []
            for context in hit["query_contexts"]:
                query_id = context["query_id"]
                selected_targets = (
                    [target for target in targets if target["system_id"] == "SnCu-20"]
                    if query_id.startswith("cu_sn") or "sncu" in query_id
                    else [target for target in targets if target["system_id"] == "Cu-20"]
                )
                if not selected_targets:
                    selected_targets = targets
                for target in selected_targets:
                    match_class, reason = _classify_discovery_candidate(
                        target,
                        parsed,
                        neighbourhood,
                        entry.record["raw_cif_artifact"]["sha256"],
                    )
                    assessments.append({
                        "system_id": target["system_id"],
                        "match_class": match_class,
                        "reason": reason,
                    })
            classes = [item["match_class"] for item in assessments]
            match_class = (
                "exact_structure_match" if "exact_structure_match" in classes else
                "chemically_related_analogue" if "chemically_related_analogue" in classes else
                "composition_only_candidate" if "composition_only_candidate" in classes else
                "rejected_candidate"
            )
            hit.update({
                "cif_retrieval_status": "FETCHED_AND_PARSED",
                "source_record": entry.as_record(),
                "parsed_structure": parsed,
                "coordination_neighbourhood_descriptors": neighbourhood,
                "target_assessments": assessments,
                "match_class": match_class,
                "decision_required_before_substitution": match_class != "exact_structure_match",
                "rejection_reasons": [
                    item["reason"] for item in assessments
                    if item["match_class"] == "rejected_candidate"
                ],
            })
        except CODNetworkError as exc:
            hit["cif_retrieval_completed_at_utc"] = _now_utc()
            hit["cif_retrieval_status"] = "NETWORK_BLOCKED"
            hit["cif_retrieval_error"] = f"{type(exc).__name__}: {exc}"
        except CODHTTPError as exc:
            hit["cif_retrieval_completed_at_utc"] = _now_utc()
            hit["cif_retrieval_status"] = "HTTP_ERROR"
            hit["cif_retrieval_http_status"] = exc.status
            hit["cif_retrieval_error"] = f"{type(exc).__name__}: {exc}"
        except Exception as exc:
            hit["cif_retrieval_completed_at_utc"] = _now_utc()
            hit["cif_retrieval_status"] = "FETCH_OR_PARSE_FAILED"
            hit["cif_retrieval_error"] = f"{type(exc).__name__}: {exc}"
            raw_artifact = getattr(exc, "raw_cif_artifact", None)
            if isinstance(raw_artifact, Mapping):
                hit["raw_cif_artifact"] = dict(raw_artifact)
        entries.append(hit)

    query_hits = any(item["hits"] for item in query_records)
    any_truncated = any(item["truncated"] or item["status"] == "TRUNCATED" for item in query_records)
    any_network = any(item["status"] == "NETWORK_BLOCKED" for item in query_records)
    any_failure = any(item["status"] in {"HTTP_ERROR", "QUERY_FAILED"} for item in query_records)
    class_names = (
        "exact_structure_match",
        "chemically_related_analogue",
        "composition_only_candidate",
        "rejected_candidate",
    )
    class_counts = {
        name: sum(1 for item in entries if item.get("match_class") == name)
        for name in class_names
    }
    reviewable = any(
        item.get("cif_retrieval_status") == "FETCHED_AND_PARSED"
        and item.get("match_class") in set(class_names[:-1])
        for item in entries
    )
    overall = (
        "HITS_FOUND_BUT_REVIEW_REQUIRED" if query_hits else
        "TRUNCATED_NO_COMPLETE_NO_MATCH_CLAIM" if any_truncated else
        "NETWORK_BLOCKED" if any_network else
        "PARTIAL_QUERY_FAILURE" if any_failure else
        "NO_MATCH_FOUND"
    )
    return {
        "schema_version": "2.0.0",
        "evidence_class": "HOSTED_ACTIONS_EVIDENCE",
        "project_id": "corr_dft_v4_1",
        "source_database": "Crystallography Open Database",
        "official_api_documentation": "https://wiki.crystallography.net/RESTful_API/",
        "generated_at_utc": _now_utc(),
        "source_profile": {
            "locator": "projects/corr_dft_v4_1/project_profile.json",
            "sha256": profile_sha,
            "systems": [
                {
                    "system_id": target["system_id"],
                    "support_motif": target["support_motif"],
                    "motif_formula": target["motif_formula"],
                }
                for target in targets
            ],
        },
        "search_strategy": {
            "exact_formula_queries_repeated": False,
            "max_results_per_query": max_results_per_query,
            "max_cif_retrievals": max_cif_retrievals,
            "server_pagination": "NOT_DOCUMENTED; one endpoint response per query with explicit truncation",
            "typed_queries": [spec.as_dict() for spec in specs],
        },
        "queries": query_records,
        "text_search": text_branch,
        "ligand_substructure_search": smarts_branch,
        "entries": entries,
        "candidate_classification_counts": class_counts,
        "conclusion": {
            "status": "HUMAN_REVIEW_CANDIDATE_FOUND" if reviewable else "NO_PARSED_CANDIDATE_YET",
            "human_scientific_review_merited": reviewable,
            "basis": (
                "At least one downloaded CIF parsed and met a non-rejected discovery class; expert review is warranted."
                if reviewable else
                "No downloaded, parsed COD entry currently meets a non-rejected class. This is not a claim of database absence unless all searches completed untruncated."
            ),
            "topology_equivalence_established": False,
            "scientific_approval_granted": False,
        },
        "overall_status": overall,
        "safety": {
            "analogue_substitution_authorized": False,
            "scientific_approval_granted": False,
            "synthetic_coordinates_created": False,
            "donor_atoms_assigned": False,
            "oxidation_states_assigned": False,
            "coordination_topology_equivalence_asserted": False,
            "csd_accessed": False,
        },
    }


__all__ = [
    "CODQuerySpec",
    "CODDiscoveryClient",
    "CODDiscoverySearchResult",
    "search_corr_v41_discovery",
]
