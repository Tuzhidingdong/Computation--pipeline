"""Independent, provenance-bound structure validators for ModelRecipe.

Validators re-open source Artifacts and Builder sidecars. Builder validation
flags are claims to compare against bytes, never independent validation results.
This module is dispatched by the existing ModelPluginRegistry.
"""
from __future__ import annotations

import hashlib
import importlib.metadata
import io
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from pipeline_contracts.interatomic_distance import (
    DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
    minimum_interatomic_distance_report,
)

VALIDATION_SCHEMA_VERSION = "StructureValidationReport/1.0.0"
VALIDATOR_VERSION = "1.0.0"
_SHA256 = re.compile(r"^[0-9a-fA-F]{64}$")


class _Blocked(Exception):
    """A required input, policy, or maintained optional dependency is absent."""


def canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    )


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _sha(value: Any) -> str | None:
    return value.lower() if isinstance(value, str) and _SHA256.fullmatch(value) else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _file_bytes(path: Path) -> tuple[bytes, str]:
    if not path.is_file():
        raise FileNotFoundError(f"required file does not exist: {path}")
    payload = path.read_bytes()
    return payload, hashlib.sha256(payload).hexdigest()


def _check(
    checks: list[dict[str, Any]], violations: list[dict[str, Any]],
    check_id: str, passed: bool, message: str, *,
    observed: Any = None, expected: Any = None,
) -> None:
    row = {
        "check_id": check_id,
        "status": "PASS" if passed else "FAIL",
        "message": message,
    }
    if observed is not None:
        row["observed"] = observed
    if expected is not None:
        row["expected"] = expected
    checks.append(row)
    if not passed:
        violations.append({
            "code": check_id.upper(), "message": message,
            "observed": observed, "expected": expected,
        })


def _report(
    validator_id: str,
    request: Mapping[str, Any],
    checks: list[dict[str, Any]],
    violations: list[dict[str, Any]],
    blockers: list[dict[str, Any]],
    warnings: list[str],
    *,
    input_sha256s: Mapping[str, Any] | None = None,
    output_sha256s: Mapping[str, Any] | None = None,
    candidate_id: str | None = None,
    builder_request_id: str | None = None,
    source_artifact_ids: Sequence[str] | None = None,
    policy: Mapping[str, Any] | None = None,
    parser_versions: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    status = "FAIL" if violations else (
        "BLOCKED" if blockers else ("PASS" if checks else "NOT_ASSESSED")
    )
    policy_value = dict(policy) if isinstance(policy, Mapping) else {}
    source_ids = sorted(set(str(item) for item in (source_artifact_ids or []) if item))
    body: dict[str, Any] = {
        "schema_version": VALIDATION_SCHEMA_VERSION,
        "validator_id": validator_id,
        "validator_version": VALIDATOR_VERSION,
        "operation_id": validator_id,
        "status": status,
        "candidate_id": candidate_id or request.get("candidate_id"),
        "builder_request_id": builder_request_id or request.get("builder_request_id"),
        "input_ids": {
            "source_artifact_ids": source_ids,
            "candidate_id": candidate_id or request.get("candidate_id"),
            "builder_request_id": builder_request_id or request.get("builder_request_id"),
        },
        "input_sha256s": dict(input_sha256s or {}),
        "output_sha256s": dict(output_sha256s or {}),
        "policy_ref": policy_value.get("policy_ref") or policy_value.get("policy_id"),
        "policy_sha256": canonical_sha256(policy_value) if policy_value else None,
        "parser_versions": dict(parser_versions or {}),
        "checks": checks,
        "violations": violations,
        "blockers": blockers,
        "warnings": warnings,
        "provenance": {
            "validator_id": validator_id,
            "validator_version": VALIDATOR_VERSION,
            "source_artifact_ids": source_ids,
            "candidate_id": candidate_id or request.get("candidate_id"),
            "builder_request_id": builder_request_id or request.get("builder_request_id"),
            "policy_sha256": canonical_sha256(policy_value) if policy_value else None,
        },
    }
    body["report_id"] = f"validation-report-{canonical_sha256(body)[:24]}"
    body["output_report_sha256"] = canonical_sha256(body)
    return body


def _persist(report: dict[str, Any], output_dir: str | Path | None) -> dict[str, Any]:
    if output_dir is None:
        return report
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{report['operation_id']}.json"
    payload = canonical_json(report).encode("utf-8")
    if path.exists():
        if path.read_bytes() != payload:
            raise FileExistsError(f"Refusing to overwrite a different immutable validator report: {path}")
    else:
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(payload)
        temporary.replace(path)
    report["report_path"] = str(path.resolve())
    report["report_file_sha256"] = hashlib.sha256(payload).hexdigest()
    return report


def _candidate(request: Mapping[str, Any]) -> Mapping[str, Any]:
    direct = request.get("candidate")
    if isinstance(direct, Mapping):
        return direct
    candidate_set = request.get("candidate_set")
    if isinstance(candidate_set, Mapping):
        rows = candidate_set.get("candidates")
        if isinstance(rows, list):
            wanted = request.get("candidate_id")
            matches = [
                item for item in rows
                if isinstance(item, Mapping) and (not wanted or item.get("candidate_id") == wanted)
            ]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise _Blocked("candidate_id is ambiguous in StructureCandidateSet")
    raise _Blocked("a typed StructureCandidateSet candidate is required")


def _candidate_sha(candidate: Mapping[str, Any]) -> str:
    # Exact content projection published by StructureCandidateSet/1.0.0.
    excluded = {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    return canonical_sha256({key: value for key, value in candidate.items() if key not in excluded})


def _fragment_graph_sha(fragment: Mapping[str, Any]) -> str:
    atoms, bonds = fragment.get("atoms"), fragment.get("bonds")
    if not isinstance(atoms, list) or not isinstance(bonds, list):
        raise _Blocked("FragmentRecord atoms and bonds are required to recompute its graph hash")
    graph = {
        "schema_version": fragment.get("schema_version"),
        "fragment_id": fragment.get("fragment_id"),
        "atom_ids": list(fragment.get("atom_ids") or []),
        "atoms": [
            {"source_atom_id": item.get("source_atom_id"), "element": item.get("element")}
            for item in atoms if isinstance(item, Mapping)
        ],
        "connectivity_status": fragment.get("connectivity_status"),
        "bonds": [
            {
                "atom1_source_atom_id": item.get("atom1_source_atom_id"),
                "atom2_source_atom_id": item.get("atom2_source_atom_id"),
                "bond_order": item.get("bond_order"),
                "provenance": dict(item.get("provenance") or {}),
            }
            for item in bonds if isinstance(item, Mapping)
        ],
        "donor_atom_ids": list(fragment.get("donor_atom_ids") or []),
    }
    return canonical_sha256(graph)


def _artifact_reader(request: Mapping[str, Any]):
    reader = request.get("artifact_reader")
    if callable(reader):
        return reader
    try:
        # The #104 adapter is the public Pipeline-side bridge to the official
        # Data_analysis Artifact API. It is imported lazily to avoid a parallel store.
        from .structure_sources.artifact_custody import read_verified_source_artifact
    except ImportError as exc:
        raise _Blocked(
            "Data_analysis Artifact custody adapter is absent; "
            "the #104 read_verified_source_artifact hook is required"
        ) from exc
    return read_verified_source_artifact


def _artifact_bytes(
    request: Mapping[str, Any], artifact_ref: Mapping[str, Any],
) -> tuple[bytes, str, str]:
    artifact_id = str(artifact_ref.get("artifact_id") or "").strip()
    expected = _sha(artifact_ref.get("sha256") or artifact_ref.get("source_sha256"))
    project_root = request.get("project_root") or artifact_ref.get("project_root")
    if not artifact_id or not expected:
        raise _Blocked("Artifact ID and expected raw-byte SHA-256 are required")
    if project_root is None:
        raise _Blocked(f"project_root is required to re-open Artifact {artifact_id!r} by ID")
    reader = _artifact_reader(request)
    # The public #104 API accepts expected_sha256; test doubles must expose the
    # same callable contract so TypeErrors inside the adapter are not masked.
    resolved = reader(project_root, artifact_id, expected_sha256=expected)
    returned_sha = None
    returned_size = None
    read_back_verified = None
    if isinstance(resolved, (bytes, bytearray, memoryview)):
        # Raw bytes are accepted only as an explicit injected test seam; the
        # production #104 adapter returns a typed Artifact result with identity.
        if not callable(request.get("artifact_reader")):
            raise _Blocked("production Artifact reader must return a typed verified Artifact result")
        payload, returned_id = bytes(resolved), artifact_id
    else:
        value = _mapping(resolved)
        returned_id = str(value.get("artifact_id") or getattr(resolved, "artifact_id", "") or "")
        returned_sha = value.get("sha256", getattr(resolved, "sha256", None))
        returned_size = value.get("byte_size", value.get("size_bytes", getattr(resolved, "byte_size", getattr(resolved, "size_bytes", None))))
        read_back_verified = value.get("read_back_verified", getattr(resolved, "read_back_verified", None))
        read_back_record = value.get("read_back_verification", getattr(resolved, "read_back_verification", None))
        raw = next(
            (value.get(key) for key in ("content_bytes", "raw_bytes", "bytes", "data", "content")
             if isinstance(value.get(key), (bytes, bytearray, memoryview, str))),
            None,
        )
        if raw is None:
            for key in ("content_bytes", "raw_bytes", "bytes", "data", "content"):
                candidate = getattr(resolved, key, None)
                if isinstance(candidate, (bytes, bytearray, memoryview, str)):
                    raw = candidate
                    break
        if raw is None:
            raise _Blocked("Artifact reader did not return re-opened raw bytes")
        payload = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
    digest = hashlib.sha256(payload).hexdigest()
    if not returned_id:
        raise _Blocked("Artifact reader did not return the Artifact ID it re-opened")
    if returned_id != artifact_id:
        raise ValueError(f"Artifact reader returned {returned_id!r} for requested Artifact {artifact_id!r}")
    if returned_sha is not None and _sha(returned_sha) != digest:
        raise ValueError(f"Artifact {artifact_id!r} reported SHA-256 differs from independently read bytes")
    if returned_size is not None and int(returned_size) != len(payload):
        raise ValueError(f"Artifact {artifact_id!r} reported byte size differs from independently read bytes")
    if read_back_verified is False:
        raise ValueError(f"Artifact {artifact_id!r} reader did not certify its registry read-back")
    if isinstance(read_back_record, Mapping) and read_back_record.get("verified") is not True:
        raise ValueError(f"Artifact {artifact_id!r} registry read-back record is not verified")
    if digest != expected:
        raise ValueError(f"Artifact {artifact_id!r} raw byte SHA-256 mismatch: {digest} != {expected}")
    expected_size = artifact_ref.get("byte_size", artifact_ref.get("size_bytes"))
    if expected_size is not None and int(expected_size) != len(payload):
        raise ValueError(f"Artifact {artifact_id!r} raw byte size differs from the source reference")
    return payload, digest, artifact_id


def _parse_source_atoms(payload: bytes, source_path: str, format_hint: str | None = None):
    suffix = (format_hint or Path(source_path).suffix.lstrip(".")).lower()
    if suffix in {"cif", "mmcif"}:
        try:
            # Reuse #83's existing parser: it retains original atom-site
            # loop rows, labels, occupancy/disorder and source row indices.
            from .structure_sources.cod import _parse_cif
            _, parsed, _ = _parse_cif(payload)
            version = str(_mapping(parsed.get("parser")).get("version") or importlib.metadata.version("ase"))
        except ImportError as exc:
            raise _Blocked("ASE is required to independently parse CIF atom-site identity") from exc
        except Exception as exc:
            raise ValueError(f"the existing COD/ASE source CIF parser rejected the source bytes: {exc}") from exc
        sites = parsed.get("occupancy_sites")
        if not isinstance(sites, list) or not sites:
            raise _Blocked("CIF parser did not preserve original source atom-site rows")
        source_ids = [str(item.get("site_id") or "") for item in sites if isinstance(item, Mapping)]
        if len(source_ids) != len(sites) or any(not item for item in source_ids):
            raise _Blocked("CIF source atom-site rows lack stable source IDs")
        if len(source_ids) != len(set(source_ids)):
            raise ValueError("CIF source atom-site labels are duplicated or ambiguous")
        return (
            [str(item["element"]) for item in sites],
            {"name": "ASE/COD source atom-site parser", "version": version, "license": "LGPL-2.1-or-later"},
            None,
            source_ids,
        )
    if suffix in {"sdf", "mol", "molfile"}:
        try:
            from rdkit import Chem
            version = importlib.metadata.version("rdkit")
        except (ImportError, importlib.metadata.PackageNotFoundError) as exc:
            raise _Blocked("RDKit is required to independently parse SDF/MOL source atom order") from exc
        molecule = Chem.MolFromMolBlock(
            payload.decode("utf-8"), sanitize=False, removeHs=False, strictParsing=True,
        )
        if molecule is None:
            raise ValueError("RDKit could not parse source SDF/MOL bytes")
        source_bonds = [
            (
                int(bond.GetBeginAtomIdx()),
                int(bond.GetEndAtomIdx()),
                float(bond.GetBondTypeAsDouble()),
            )
            for bond in molecule.GetBonds()
        ]
        return [atom.GetSymbol() for atom in molecule.GetAtoms()], {
            "name": "RDKit", "version": version, "license": "BSD-3-Clause",
        }, source_bonds, None
    raise _Blocked(
        f"source format {suffix or '<unknown>'!r} is not in the independently tested parser set; "
        "use RDKit for SDF/MOL or the existing COD/ASE parser for CIF"
    )


def _source_index(atom: Mapping[str, Any], fragment: Mapping[str, Any], position: int) -> int:
    for key in ("source_atom_index", "source_index", "atom_index"):
        value = atom.get(key)
        if isinstance(value, int) and value >= 0:
            return value
    extraction = _mapping(fragment.get("extraction"))
    atom_id = str(atom.get("source_atom_id") or "")
    by_id = extraction.get("source_atom_index_by_id")
    if isinstance(by_id, Mapping) and isinstance(by_id.get(atom_id), int):
        return int(by_id[atom_id])
    indices = extraction.get("source_atom_indices")
    if isinstance(indices, list) and len(indices) == len(fragment.get("atoms") or []):
        value = indices[position]
        if isinstance(value, int) and value >= 0:
            return value
    raise _Blocked(f"FragmentRecord atom {atom_id!r} lacks an explicit source atom index mapping")


def _fragment_list(request: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = request.get("fragment_records")
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise _Blocked("one or more source-backed FragmentRecord/1.0.0 records are required")
    rows = [item for item in raw if isinstance(item, Mapping)]
    if len(rows) != len(raw):
        raise _Blocked("fragment_records must contain only objects")
    return rows


def _source_records(request: Mapping[str, Any], fragments: Sequence[Mapping[str, Any]]):
    hashes: dict[str, str] = {}
    ids: list[str] = []
    parser_versions: dict[str, str] = {}
    parsed: dict[str, dict[str, Any]] = {}
    for fragment in fragments:
        source = _mapping(fragment.get("source"))
        payload, digest, artifact_id = _artifact_bytes(request, source)
        if source.get("artifact_id") != artifact_id:
            raise ValueError(f"FragmentRecord {fragment.get('fragment_id')!r} Artifact ID mismatch")
        if _sha(source.get("sha256")) != digest:
            raise ValueError(f"FragmentRecord {fragment.get('fragment_id')!r} source SHA mismatch")
        fragment_id = str(fragment.get("fragment_id") or "")
        if not fragment_id:
            raise _Blocked("FragmentRecord.fragment_id is required")
        hint = source.get("format_id") or source.get("format") or source.get("path") or ""
        if isinstance(hint, Mapping):
            hint = hint.get("extension") or hint.get("file_extension") or hint.get("format_id") or hint.get("mime_type") or ""
        if not isinstance(hint, str) or not hint or hint.lower() == "unknown":
            hint = Path(str(source.get("path") or "")).suffix.lstrip(".")
        hint = hint.lower().lstrip(".")
        if "/" in hint:
            mime_extensions = {
                "chemical/x-mdl-sdfile": "sdf",
                "chemical/x-mdl-molfile": "mol",
                "chemical/x-cif": "cif",
                "chemical/x-mmcif": "cif",
                "chemical/x-pdb": "pdb",
            }
            hint = mime_extensions.get(hint, Path(str(source.get("path") or "")).suffix.lstrip("."))
        symbols, parser, bonds, source_ids = _parse_source_atoms(payload, str(source.get("path") or ""), str(hint) or None)
        hashes[f"source:{artifact_id}"] = digest
        ids.append(artifact_id)
        parsed[fragment_id] = {
            "symbols": symbols, "bonds": bonds, "source_ids": source_ids,
            "parser_name": parser["name"],
        }
        parser_versions[parser["name"]] = parser["version"]
    return hashes, sorted(set(ids)), parsed, parser_versions


def _candidate_atom_index(candidate: Mapping[str, Any]):
    atoms = candidate.get("atoms")
    if not isinstance(atoms, list) or not atoms:
        raise _Blocked("candidate.atoms must be a non-empty list")
    by_id: dict[str, Mapping[str, Any]] = {}
    by_source: dict[tuple[str, str], Mapping[str, Any]] = {}
    for item in atoms:
        if not isinstance(item, Mapping):
            raise _Blocked("candidate atom entries must be objects")
        atom_id = str(item.get("atom_id") or "")
        source_atom_id = str(item.get("source_atom_id") or "")
        artifact_id = str(item.get("source_artifact_id") or "")
        if not atom_id or not source_atom_id or not artifact_id:
            raise _Blocked("candidate atoms require atom_id, source_artifact_id and source_atom_id")
        key = (artifact_id, source_atom_id)
        if atom_id in by_id or key in by_source:
            raise ValueError("candidate contains duplicate atom IDs or duplicate source atom mappings")
        by_id[atom_id] = item
        by_source[key] = item
    return by_id, by_source


def _builder_paths(request: Mapping[str, Any]):
    builder = _mapping(request.get("builder_output"))
    artifacts = builder.get("artifacts") if isinstance(builder.get("artifacts"), list) else []
    paths = [
        Path(str(item.get("path")))
        for item in artifacts if isinstance(item, Mapping) and item.get("path")
    ]
    structure = request.get("structure_path") or builder.get("structure_path")
    sidecar = request.get("sidecar_path") or builder.get("sidecar_path")
    if structure is None:
        structure = next((str(p) for p in paths if p.suffix.lower() in {".xyz", ".extxyz", ".cif", ".pdb"}), None)
    if sidecar is None:
        sidecar = next((str(p) for p in paths if p.suffix.lower() == ".json" and "topology" in p.name.lower()), None)
    return Path(str(structure)) if structure else None, Path(str(sidecar)) if sidecar else None, builder


def _builder_sidecar(request: Mapping[str, Any]):
    structure_path, sidecar_path, builder = _builder_paths(request)
    if structure_path is None or sidecar_path is None:
        raise _Blocked("Builder structure and topology sidecar paths are required")
    sidecar_bytes, sidecar_sha = _file_bytes(sidecar_path)
    try:
        sidecar = json.loads(sidecar_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("Builder topology sidecar is not valid UTF-8 JSON") from exc
    structure_bytes, structure_sha = _file_bytes(structure_path)
    declared_structure_sha = _sha(_mapping(sidecar.get("derived_structure")).get("sha256"))
    if declared_structure_sha != structure_sha:
        raise ValueError("Builder sidecar derived_structure.sha256 differs from independently re-read structure bytes")
    claimed_sidecar = request.get("expected_sidecar_sha256")
    if claimed_sidecar and _sha(claimed_sidecar) != sidecar_sha:
        raise ValueError("Builder topology sidecar SHA-256 differs from expected output SHA")
    expected_structure = request.get("expected_structure_sha256")
    if expected_structure and _sha(expected_structure) != structure_sha:
        raise ValueError("Builder structure SHA-256 differs from expected output SHA")
    # Builder.validation.status is intentionally never consulted.
    claimed_builder_sha = _mapping(builder.get("validation")).get("provider_structure_sha256")
    if claimed_builder_sha and _sha(claimed_builder_sha) != structure_sha:
        raise ValueError("Builder provider_structure_sha256 differs from output bytes")
    return structure_path, sidecar_path, sidecar, structure_sha, sidecar_sha, structure_bytes


def _validate_builder_mapping(request: Mapping[str, Any], candidate: Mapping[str, Any]):
    structure_path, sidecar_path, sidecar, structure_sha, sidecar_sha, _ = _builder_sidecar(request)
    mapping = sidecar.get("source_atom_mapping")
    if not isinstance(mapping, list):
        raise _Blocked("Builder sidecar source_atom_mapping is required")
    indices: list[int] = []
    output_ids: list[str] = []
    for item in mapping:
        if not isinstance(item, Mapping):
            raise ValueError("Builder source_atom_mapping entries must be objects")
        index, output_id, source_id = item.get("output_atom_index"), str(item.get("output_atom_id") or ""), str(item.get("source_atom_id") or "")
        if not isinstance(index, int) or index < 0 or not output_id or not source_id:
            raise ValueError("Builder source atom mapping requires output index, output atom ID and source atom ID")
        indices.append(index)
        output_ids.append(output_id)
    if sorted(indices) != list(range(len(mapping))) or len(output_ids) != len(set(output_ids)):
        raise ValueError("Builder output atom indices or output atom IDs are missing/duplicated")
    ordered = sorted(mapping, key=lambda item: item["output_atom_index"])
    try:
        from ase.io import read as ase_read
        atoms = ase_read(str(structure_path), index=0)
    except ImportError as exc:
        raise _Blocked("ASE is required to independently re-open Builder XYZ/EXTXYZ/CIF output") from exc
    except Exception as exc:
        raise ValueError(f"ASE could not re-open Builder structure: {exc}") from exc
    actual_ids = atoms.arrays.get("atom_id")
    if actual_ids is None:
        raise _Blocked("Builder structure lacks stable atom_id array")
    if [str(x) for x in actual_ids.tolist()] != [str(x.get("output_atom_id")) for x in ordered]:
        raise ValueError("Builder structure atom_id order differs from sidecar output_atom_index mapping")
    actual_elements = atoms.get_chemical_symbols()
    expected_elements = [str(item.get("element") or "") for item in ordered]
    if actual_elements != expected_elements:
        raise ValueError("Builder structure element sequence differs from its source atom mapping sidecar")
    by_id, _ = _candidate_atom_index(candidate)
    candidate_keys = {
        (str(atom.get("source_artifact_id")), str(atom.get("source_atom_id")))
        for atom in by_id.values()
    }
    source_key_rows: list[tuple[str, str] | None] = []
    for item in ordered:
        artifact_id, source_id = str(item.get("source_artifact_id") or ""), str(item.get("source_atom_id") or "")
        if not artifact_id:
            options = [key for key in candidate_keys if key[1] == source_id]
            if len(options) == 1:
                artifact_id = options[0][0]
        key = (artifact_id, source_id)
        source_key_rows.append(key if key in candidate_keys else None)
    mapped = [key for key in source_key_rows if key is not None]
    if len(mapped) != len(set(mapped)):
        raise ValueError("Builder output duplicates candidate source atom mappings")
    missing = candidate_keys - set(mapped)
    transformations = request.get("atom_transformations") or candidate.get("atom_transformations") or []
    transform_by_output = {
        str(item.get("output_atom_id")): item
        for item in transformations if isinstance(item, Mapping)
    }
    extras = [item for item, key in zip(ordered, source_key_rows) if key is None]
    for item in extras:
        transform = transform_by_output.get(str(item.get("output_atom_id")))
        if not isinstance(transform, Mapping) or transform.get("kind") not in {"ADD_ATOM", "EXPLICIT_HYDROGEN_ADDITION"}:
            raise ValueError("added Builder atom lacks an explicit transformation record")
        if not (transform.get("evidence_ref_ids") or transform.get("decision_record_ids")):
            raise ValueError("added Builder atom transformation lacks EvidenceRef/DecisionRecord provenance")
    if missing:
        raise ValueError(f"Builder output lost candidate source atoms: {sorted(missing)}")
    source_key_to_output_id: dict[tuple[str, str], str] = {}
    for item, key in zip(ordered, source_key_rows):
        if key is not None:
            source_key_to_output_id[key] = str(item.get("output_atom_id"))
    candidate_atom_to_output_atom: dict[str, str] = {}
    for candidate_atom_id, atom in by_id.items():
        key = (str(atom.get("source_artifact_id")), str(atom.get("source_atom_id")))
        if key not in source_key_to_output_id:
            raise ValueError(f"Builder mapping does not contain candidate atom {candidate_atom_id!r}")
        candidate_atom_to_output_atom[candidate_atom_id] = source_key_to_output_id[key]
    return {
        "sidecar": sidecar, "structure_path": str(structure_path.resolve()),
        "sidecar_path": str(sidecar_path.resolve()), "structure_sha256": structure_sha,
        "sidecar_sha256": sidecar_sha, "atom_count": len(mapping),
        "source_atom_ids": [str(item.get("source_atom_id")) for item in ordered],
        "mapping": ordered,
        "candidate_atom_to_output_atom": candidate_atom_to_output_atom,
        "output_atom_elements": [str(item.get("element") or "") for item in ordered],
        "output_atom_ids": [str(item.get("output_atom_id") or "") for item in ordered],
    }


def validate_source_structure_provenance(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    checks, violations, blockers = [], [], []
    hashes: dict[str, str] = {}
    ids: list[str] = []
    refs = request.get("source_artifact_refs") or request.get("artifacts")
    if isinstance(refs, Mapping):
        refs = [refs]
    if not isinstance(refs, list) or not refs:
        blockers.append({"code": "SOURCE_ARTIFACTS_MISSING", "message": "source_artifact_refs is required"})
    else:
        for ref in refs:
            if not isinstance(ref, Mapping):
                violations.append({"code": "SOURCE_ARTIFACT_REF_INVALID", "message": "Artifact reference must be an object"})
                continue
            try:
                _, digest, artifact_id = _artifact_bytes(request, ref)
                ids.append(artifact_id)
                hashes[f"source:{artifact_id}"] = digest
                _check(checks, violations, "source_artifact_sha256", True,
                       f"Artifact {artifact_id} was re-opened by ID and raw-byte SHA-256 recomputed.",
                       observed=digest, expected=_sha(ref.get("sha256") or ref.get("source_sha256")))
            except _Blocked as exc:
                blockers.append({"code": "ARTIFACT_READ_BLOCKED", "message": str(exc)})
            except Exception as exc:
                violations.append({"code": "SOURCE_ARTIFACT_INTEGRITY_FAILED", "message": str(exc)})
    return _persist(_report(
        "validate_source_structure_provenance", request, checks, violations, blockers, [],
        input_sha256s=hashes, source_artifact_ids=ids,
    ), output_dir)


def validate_fragment_atom_provenance(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    checks, violations, blockers = [], [], []
    hashes: dict[str, str] = {}
    parser_versions: dict[str, str] = {}
    artifact_ids: list[str] = []
    candidate_id = None
    builder_request_id = None
    try:
        fragments = _fragment_list(request)
        candidate = _candidate(request)
        candidate_id = str(candidate.get("candidate_id") or "")
        builder_request_id = str(_mapping(candidate.get("builder_request")).get("request_id") or "") or None
        if str(candidate.get("model_family") or "").upper() == "MOLECULE":
            warnings.append(
                "Geometry PASS covers finite Cartesian integrity, atom identity, cell and PBC only; "
                "no universal bond-length cutoff, force-field optimization, energy validation or scientific approval is implied."
            )
        digest = _candidate_sha(candidate)
        _check(checks, violations, "candidate_sha256_recomputed",
               _sha(candidate.get("candidate_sha256")) == digest,
               "Candidate SHA-256 was recomputed from the published v1.0.0 content projection.",
               observed=digest, expected=_sha(candidate.get("candidate_sha256")))
        hashes["candidate"] = digest
        source_hashes, artifact_ids, parsed, parser_versions = _source_records(request, fragments)
        hashes.update(source_hashes)
        candidate_atoms, _ = _candidate_atom_index(candidate)
        expected_order: list[tuple[str, str]] = []
        # The candidate engine sorts fragments by fragment_id before
        # materializing atoms; mirror that published deterministic ordering.
        for fragment in sorted(fragments, key=lambda item: str(item.get("fragment_id") or "")):
            if fragment.get("schema_version") != "fragment_record/1.0.0":
                raise _Blocked(f"FragmentRecord {fragment.get('fragment_id')!r} schema version is unsupported")
            fragment_id = str(fragment.get("fragment_id") or "")
            artifact_id = str(_mapping(fragment.get("source")).get("artifact_id") or "")
            atoms = fragment.get("atoms")
            atom_ids = fragment.get("atom_ids")
            if not isinstance(atoms, list) or not isinstance(atom_ids, list):
                raise _Blocked(f"FragmentRecord {fragment_id!r} atoms and atom_ids are required")
            record_ids = [str(item.get("source_atom_id") or "") for item in atoms if isinstance(item, Mapping)]
            if len(record_ids) != len(atoms) or record_ids != [str(item) for item in atom_ids]:
                raise ValueError(f"FragmentRecord {fragment_id!r} atom_ids do not exactly preserve atom record order")
            if len(record_ids) != len(set(record_ids)):
                raise ValueError(f"FragmentRecord {fragment_id!r} duplicates source atom IDs")
            source_record = parsed.get(fragment_id, {})
            source_symbols = source_record.get("symbols", [])
            source_bonds = source_record.get("bonds")
            source_ids = source_record.get("source_ids")
            source_index_by_id: dict[str, int] = {}
            for pos, atom in enumerate(atoms):
                if not isinstance(atom, Mapping):
                    raise _Blocked("FragmentRecord atom entries must be objects")
                source_index = _source_index(atom, fragment, pos)
                source_id = str(atom.get("source_atom_id") or "")
                if source_index >= len(source_symbols):
                    raise ValueError(f"FragmentRecord {fragment_id!r} source atom index {source_index} is outside the Artifact")
                if source_symbols[source_index] != atom.get("element"):
                    raise ValueError(f"FragmentRecord {fragment_id!r} element mismatch for {source_id}")
                if source_ids is not None and source_ids[source_index] != source_id:
                    raise ValueError(
                        f"FragmentRecord {fragment_id!r} source atom ID {source_id!r} "
                        f"does not match CIF source atom-site label {source_ids[source_index]!r} at row {source_index}"
                    )
                expected_order.append((artifact_id, source_id))
                source_index_by_id[source_id] = source_index
            if fragment.get("connectivity_status") == "EXPLICIT":
                if source_bonds is None:
                    if source_record.get("parser_name") != "ASE/COD source atom-site parser":
                        raise _Blocked(
                            f"FragmentRecord {fragment_id!r} format has no tested source-authoritative graph parser"
                        )
                    # CIF atom-site coordinates are not a bond graph. An
                    # explicit FragmentRecord graph is accepted only when each
                    # bond points to a supplied source EvidenceRef or an
                    # approved DecisionRecord; no distance-derived edge is used.
                    evidence_index: dict[str, Mapping[str, Any]] = {}
                    for evidence in (
                        request.get("source_evidence_refs")
                        or request.get("evidence_refs")
                        or candidate.get("source_evidence_refs")
                        or []
                    ):
                        if isinstance(evidence, Mapping) and evidence.get("evidence_id"):
                            evidence_index[str(evidence["evidence_id"])] = evidence
                    if isinstance(fragment.get("evidence_ref"), Mapping) and fragment["evidence_ref"].get("evidence_id"):
                        evidence_index.setdefault(str(fragment["evidence_ref"]["evidence_id"]), fragment["evidence_ref"])
                    decision_index = {
                        str(item.get("decision_id") or item.get("record_id")): item
                        for item in request.get("decision_records") or []
                        if isinstance(item, Mapping) and (item.get("decision_id") or item.get("record_id"))
                    }
                    for bond in fragment.get("bonds") or []:
                        if not isinstance(bond, Mapping):
                            raise _Blocked("CIF FragmentRecord bond entries must be objects")
                        provenance = _mapping(bond.get("provenance"))
                        evidence_ids = [str(item) for item in provenance.get("evidence_ref_ids") or []]
                        decision_ids = [str(item) for item in provenance.get("decision_record_ids") or []]
                        valid_evidence = [item for item in evidence_ids if item in evidence_index]
                        valid_decisions = [
                            item for item in decision_ids
                            if item in decision_index and decision_index[item].get("status") == "APPROVED_BY_USER"
                        ]
                        if not valid_evidence and not valid_decisions:
                            raise ValueError(
                                f"CIF FragmentRecord {fragment_id!r} bond lacks a supplied source EvidenceRef "
                                "or approved DecisionRecord; CIF distances are not connectivity evidence"
                            )
                        order = bond.get("bond_order")
                        if order is None:
                            raise ValueError("CIF explicit bond lacks a declared bond-order value")
                    hashes[f"source_graph_authority:{fragment_id}"] = canonical_sha256({
                        "bonds": list(fragment.get("bonds") or []),
                        "connectivity_status": fragment.get("connectivity_status"),
                    })
                    selected_source_edges = None
                else:
                    selected_source_edges = {
                    (
                        *sorted((left, right)),
                        order,
                    )
                    for left, right, order in source_bonds
                    for left_id, left_index in source_index_by_id.items()
                    if left_index == left
                    for right_id, right_index in source_index_by_id.items()
                    if right_index == right
                }
                declared_fragment_edges = set()
                for bond in fragment.get("bonds") or []:
                    if not isinstance(bond, Mapping):
                        raise _Blocked("FragmentRecord bond entries must be objects")
                    left_id = str(bond.get("atom1_source_atom_id") or "")
                    right_id = str(bond.get("atom2_source_atom_id") or "")
                    if left_id not in source_index_by_id or right_id not in source_index_by_id:
                        raise ValueError(f"FragmentRecord {fragment_id!r} bond refers to an unmapped source atom")
                    order = bond.get("bond_order")
                    if order is None:
                        raise _Blocked("source SDF connectivity requires an explicit FragmentRecord bond order")
                    declared_fragment_edges.add((
                        *sorted((source_index_by_id[left_id], source_index_by_id[right_id])),
                        float(order),
                    ))
                if selected_source_edges is not None and declared_fragment_edges != selected_source_edges:
                    raise ValueError(
                        f"FragmentRecord {fragment_id!r} internal edges/bond orders differ from the parsed source connection table"
                    )
            graph_sha = _fragment_graph_sha(fragment)
            declared = _sha(fragment.get("fragment_graph_sha256"))
            if declared and declared != graph_sha:
                raise ValueError(f"FragmentRecord {fragment_id!r} graph SHA-256 mismatch")
            hashes[f"fragment_graph:{fragment_id}"] = graph_sha
            _check(checks, violations, "fragment_source_atom_order", True,
                   f"FragmentRecord {fragment_id} atom IDs/elements match the re-opened source Artifact in declared source order.")
            _check(checks, violations, "fragment_graph_sha256_recomputed", True,
                   f"FragmentRecord {fragment_id} graph hash was recomputed.",
                   observed=graph_sha, expected=declared or graph_sha)
        candidate_order = [
            (str(atom.get("source_artifact_id")), str(atom.get("source_atom_id")))
            for atom in candidate_atoms.values()
        ]
        if candidate_order != expected_order:
            raise ValueError("candidate source atom order differs from the explicit FragmentRecord source order")
        if len(candidate_order) != len(set(candidate_order)):
            raise ValueError("candidate duplicates a source atom mapping")
        _check(checks, violations, "source_to_candidate_atom_bijection", True,
               "Every retained source atom maps to exactly one candidate atom in declared order.",
               observed=len(candidate_order), expected=len(expected_order))
        if request.get("builder_output") or request.get("structure_path") or request.get("sidecar_path"):
            mapped = _validate_builder_mapping(request, candidate)
            hashes["builder_structure"] = mapped["structure_sha256"]
            hashes["builder_topology_sidecar"] = mapped["sidecar_sha256"]
            _check(checks, violations, "candidate_to_builder_atom_bijection", True,
                   "Builder structure bytes and sidecar mapping preserve candidate source atoms exactly once.",
                   observed=mapped["atom_count"], expected=len(candidate_order))
    except _Blocked as exc:
        blockers.append({"code": "FRAGMENT_VALIDATION_BLOCKED", "message": str(exc)})
    except Exception as exc:
        violations.append({"code": "FRAGMENT_ATOM_PROVENANCE_FAILED", "message": str(exc)})
    return _persist(_report(
        "validate_fragment_atom_provenance", request, checks, violations, blockers, [],
        input_sha256s=hashes, candidate_id=candidate_id,
        builder_request_id=builder_request_id, source_artifact_ids=artifact_ids,
        parser_versions=parser_versions,
    ), output_dir)


def _provenance_ids(value: Any):
    prov = _mapping(value)
    return (
        sorted(set(str(item) for item in (prov.get("evidence_ref_ids") or []))),
        sorted(set(str(item) for item in (prov.get("decision_record_ids") or []))),
    )


def _validate_molecule_candidate_topology(
    request: Mapping[str, Any], candidate: Mapping[str, Any], *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Independently compare a molecular candidate definition with source SMILES and structure bytes."""
    checks, violations, blockers = [], [], []
    hashes: dict[str, str] = {}
    parser_versions: dict[str, str] = {}
    candidate_id = str(candidate.get("candidate_id") or "")
    builder_request_id = str(_mapping(candidate.get("builder_request")).get("request_id") or "")
    source_refs = candidate.get("source_artifact_refs")
    artifact_ids = sorted({
        str(item.get("artifact_id"))
        for item in source_refs or []
        if isinstance(item, Mapping) and item.get("artifact_id")
    })
    policy = _mapping(request.get("topology_policy"))
    try:
        if not policy or not policy.get("policy_id") or not policy.get("version"):
            raise _Blocked("an explicit versioned molecule topology_policy is required")
        if not builder_request_id or not _SHA256.fullmatch(builder_request_id):
            raise _Blocked("molecule candidate builder_request_id must be a 64-character SHA-256 identity")
        if not artifact_ids:
            raise _Blocked("molecule candidate must preserve at least one registered source Artifact ID")
        digest = _candidate_sha(candidate)
        if _sha(candidate.get("candidate_sha256")) != digest:
            raise ValueError("molecule candidate definition SHA-256 does not match its canonical content")
        hashes["candidate"] = digest

        identity = _mapping(candidate.get("molecular_identity"))
        input_smiles = identity.get("input_smiles")
        canonical_smiles = identity.get("canonical_smiles")
        if not isinstance(input_smiles, str) or not input_smiles.strip():
            raise _Blocked("molecular_identity.input_smiles is required to preserve the Builder atom-order contract")
        if not isinstance(canonical_smiles, str) or not canonical_smiles.strip():
            raise _Blocked("molecular_identity.canonical_smiles is required")
        try:
            from rdkit import Chem, rdBase
        except ImportError as exc:
            raise _Blocked("RDKit is required for independent molecular topology reconstruction") from exc
        # Rebuild atom indexes from the exact source SMILES passed to Builder.
        # Canonical SMILES is checked separately because canonicalization may
        # legitimately reorder atoms while preserving the same molecular graph.
        molecule = Chem.MolFromSmiles(input_smiles)
        if molecule is None:
            raise ValueError("RDKit could not reconstruct the candidate's source-backed input SMILES")
        molecule = Chem.AddHs(molecule)
        canonical = Chem.MolToSmiles(Chem.RemoveHs(molecule), canonical=True, isomericSmiles=True)
        if canonical != canonical_smiles:
            raise ValueError("molecular_identity.canonical_smiles does not match the canonicalized source input SMILES")
        parser_versions["RDKit"] = str(rdBase.rdkitVersion)

        atom_rows = candidate.get("atoms")
        if not isinstance(atom_rows, list) or len(atom_rows) != molecule.GetNumAtoms():
            raise ValueError("candidate atom inventory differs from the explicit-H source molecular graph")
        atom_ids = []
        for index, (atom, row) in enumerate(zip(molecule.GetAtoms(), atom_rows)):
            if not isinstance(row, Mapping):
                raise ValueError("candidate atom rows must be objects")
            atom_id = str(row.get("atom_id") or "")
            if not atom_id or row.get("atom_index") != index:
                raise ValueError("candidate atom IDs/indexes are missing, duplicated or reordered")
            expected = (
                atom.GetSymbol(), int(atom.GetFormalCharge()), int(atom.GetIsotope()),
                bool(atom.GetIsAromatic()), str(atom.GetChiralTag()),
            )
            observed = (
                str(row.get("element")), row.get("formal_charge"), row.get("isotope"),
                row.get("aromatic"), row.get("chiral_tag"),
            )
            if observed != expected:
                raise ValueError(f"candidate atom identity differs from RDKit source graph at index {index}")
            atom_ids.append(atom_id)
        if len(set(atom_ids)) != len(atom_ids):
            raise ValueError("candidate atom IDs are not unique")

        expected_bonds = []
        for bond in molecule.GetBonds():
            first, second = int(bond.GetBeginAtomIdx()), int(bond.GetEndAtomIdx())
            expected_bonds.append({
                "atom1_id": atom_ids[first],
                "atom2_id": atom_ids[second],
                "atom1_index": first,
                "atom2_index": second,
                "bond_order": float(bond.GetBondTypeAsDouble()),
                "bond_type": str(bond.GetBondType()),
                "aromatic": bool(bond.GetIsAromatic()),
                "stereo": str(bond.GetStereo()),
            })
        observed_graph_bonds = identity.get("bonds")
        if not isinstance(observed_graph_bonds, list) or observed_graph_bonds != expected_bonds:
            raise ValueError("molecular_identity.bonds differ from the graph reconstructed from canonical SMILES")
        expected_internal = [
            {key: value for key, value in bond.items()
             if key in {"atom1_id", "atom2_id", "bond_order", "bond_type", "aromatic", "stereo"}}
            for bond in expected_bonds
        ]
        if candidate.get("internal_bonds") != expected_internal:
            raise ValueError("candidate.internal_bonds differ from the independently reconstructed RDKit graph")
        _check(checks, violations, "source_smiles_graph_identity", True,
               "Canonical SMILES was independently parsed and its explicit-H atoms and bonds match the immutable candidate definition.",
               observed={"atoms": len(atom_rows), "bonds": len(expected_bonds), "canonical_smiles": canonical})

        structure_path = request.get("structure_path") or _mapping(request.get("output_record")).get("path")
        if not structure_path:
            raise _Blocked("registered candidate structure_path is required")
        path = Path(str(structure_path))
        _, actual_sha = _file_bytes(path)
        expected_sha = _sha(request.get("expected_structure_sha256"))
        if expected_sha is None:
            raise _Blocked("expected_structure_sha256 is required")
        hashes["builder_structure"] = actual_sha
        _check(checks, violations, "builder_structure_sha256", actual_sha == expected_sha,
               "Exact registered molecular structure bytes were re-opened and SHA-256 recomputed.",
               observed=actual_sha, expected=expected_sha)
        try:
            from ase.io import read as ase_read
            ase_version = importlib.metadata.version("ase")
            atoms = ase_read(str(path), index=0)
        except (ImportError, importlib.metadata.PackageNotFoundError) as exc:
            raise _Blocked("ASE is required to independently read the registered molecular structure") from exc
        except Exception as exc:
            raise ValueError(f"ASE could not parse the registered molecular structure: {exc}") from exc
        parser_versions["ASE"] = ase_version
        actual_ids = atoms.arrays.get("atom_id")
        if actual_ids is None:
            raise _Blocked("registered molecular structure lacks stable atom_id values")
        actual_ids = [str(item) for item in actual_ids.tolist()]
        actual_symbols = [str(item) for item in atoms.get_chemical_symbols()]
        expected_symbols = [str(row.get("element")) for row in atom_rows]
        if actual_ids != atom_ids or actual_symbols != expected_symbols:
            raise ValueError("registered structure atom IDs/elements differ from the independently reconstructed molecular graph")
        _check(checks, violations, "builder_structure_atom_graph_binding", True,
               "ASE read-back atom order and stable IDs bind the structure bytes to the source molecular graph.",
               observed={"atoms": len(actual_ids), "stable_atom_ids": actual_ids})
        hashes["molecular_graph"] = canonical_sha256({
            "input_smiles": input_smiles,
            "canonical_smiles": canonical,
            "atoms": atom_rows,
            "bonds": expected_bonds,
        })
    except _Blocked as exc:
        blockers.append({"code": "TOPOLOGY_VALIDATION_BLOCKED", "message": str(exc)})
    except Exception as exc:
        violations.append({"code": "MOLECULE_TOPOLOGY_FAILED", "message": str(exc)})
    report = _report(
        "validate_candidate_topology", request, checks, violations, blockers,
        ["Topology validation reconstructs the graph from reviewed SMILES; it does not establish energetic stability or scientific approval."],
        input_sha256s=hashes, output_sha256s={
            "builder_structure": hashes["builder_structure"]
        } if "builder_structure" in hashes else {},
        candidate_id=candidate_id, builder_request_id=builder_request_id,
        source_artifact_ids=artifact_ids, policy=policy, parser_versions=parser_versions,
    )
    return _persist(report, output_dir)


def _validate_topology(
    request: Mapping[str, Any], *, operation_id: str,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    checks, violations, blockers = [], [], []
    hashes: dict[str, str] = {}
    candidate_id = None
    builder_request_id = None
    artifact_ids: list[str] = []
    parser_versions: dict[str, str] = {}
    policy = _mapping(request.get("topology_policy"))
    try:
        candidate = _candidate(request)
        candidate_id = str(candidate.get("candidate_id") or "")
        builder_request_id = str(_mapping(candidate.get("builder_request")).get("request_id") or "") or None
        digest = _candidate_sha(candidate)
        if _sha(candidate.get("candidate_sha256")) != digest:
            raise ValueError("candidate content SHA-256 does not match recomputed canonical content")
        hashes["candidate"] = digest
        fragments = _fragment_list(request)
        source_hashes, artifact_ids, _, parser_versions = _source_records(request, fragments)
        hashes.update(source_hashes)
        by_id, _ = _candidate_atom_index(candidate)
        source_to_candidate = {
            (str(atom.get("fragment_id")), str(atom.get("source_atom_id"))): str(atom.get("atom_id"))
            for atom in by_id.values()
        }
        by_fragment = {str(item.get("fragment_id")): item for item in fragments}
        expected_bonds = {}
        for fragment_id, fragment in by_fragment.items():
            if fragment.get("connectivity_status") != "EXPLICIT":
                raise _Blocked(f"FragmentRecord {fragment_id!r} connectivity is unresolved")
            for bond in fragment.get("bonds") or []:
                if not isinstance(bond, Mapping):
                    raise _Blocked("FragmentRecord bond entries must be objects")
                left, right = str(bond.get("atom1_source_atom_id") or ""), str(bond.get("atom2_source_atom_id") or "")
                if not left or not right or left == right:
                    raise ValueError(f"FragmentRecord {fragment_id!r} contains an invalid internal edge")
                key = (fragment_id, *sorted((left, right)))
                expected_bonds[key] = (bond.get("bond_order"), _provenance_ids(bond.get("provenance")))
        observed_bonds = {}
        candidate_bonds = candidate.get("internal_bonds")
        if not isinstance(candidate_bonds, list):
            raise _Blocked("candidate.internal_bonds is required")
        for bond in candidate_bonds:
            if not isinstance(bond, Mapping):
                raise _Blocked("candidate internal_bonds entries must be objects")
            left_id, right_id = str(bond.get("atom1_id") or ""), str(bond.get("atom2_id") or "")
            if left_id not in by_id or right_id not in by_id:
                raise ValueError("candidate internal bond refers to unknown atom ID")
            left, right = by_id[left_id], by_id[right_id]
            if left.get("fragment_id") != right.get("fragment_id"):
                raise ValueError("candidate internal bond crosses fragments without an explicit connection record")
            status = str(bond.get("bond_order_status") or "").upper()
            order = bond.get("bond_order")
            if order is None and status not in {"UNKNOWN", "UNRESOLVED", "NOT_REPORTED"}:
                raise ValueError("unknown bond order must retain UNKNOWN/UNRESOLVED status")
            if order is not None and status not in {"EXPLICIT", "SOURCE_EXPLICIT", "CONFIRMED", "ESTABLISHED"}:
                raise ValueError("bond order lacks explicit/confirmed provenance status")
            provenance = _provenance_ids(bond.get("provenance"))
            if not provenance[0] and not provenance[1]:
                raise ValueError("candidate bond lacks EvidenceRef/DecisionRecord provenance")
            key = (str(left.get("fragment_id")), *sorted((
                str(left.get("source_atom_id")), str(right.get("source_atom_id")),
            )))
            if key in observed_bonds:
                raise ValueError("candidate duplicates an internal bond")
            observed_bonds[key] = (order, provenance)
        if observed_bonds != expected_bonds:
            raise ValueError("candidate internal connectivity/bond-order provenance differs from source FragmentRecords")
        _check(checks, violations, "internal_connectivity_and_bond_order", True,
               "Candidate internal edges and bond-order provenance match source FragmentRecords.",
               observed=len(observed_bonds), expected=len(expected_bonds))

        donor_ids = {
            (fragment_id, str(atom_id))
            for fragment_id, fragment in by_fragment.items()
            for atom_id in (fragment.get("donor_atom_ids") or [])
        }
        coordination = candidate.get("coordination_edges")
        if not isinstance(coordination, list):
            raise _Blocked("candidate.coordination_edges must be a list")
        expected_edges = []
        for edge in coordination:
            if not isinstance(edge, Mapping):
                raise _Blocked("candidate coordination edge entries must be objects")
            metal = (str(edge.get("metal_fragment_id")), str(edge.get("source_metal_atom_id")))
            donor = (str(edge.get("ligand_fragment_id")), str(edge.get("source_donor_atom_id")))
            if donor not in donor_ids:
                raise ValueError(f"coordination donor {donor} is not declared by its source FragmentRecord")
            if metal not in source_to_candidate or donor not in source_to_candidate:
                raise ValueError("coordination edge refers to atom absent from candidate")
            provenance = _provenance_ids(edge.get("provenance"))
            if not provenance[0] and not provenance[1]:
                raise ValueError("coordination edge lacks EvidenceRef/DecisionRecord provenance")
            expected_edges.append((metal[1], donor[1]))
        if len(expected_edges) != len(set(expected_edges)):
            raise ValueError("candidate coordination edges are duplicated")
        _check(checks, violations, "explicit_coordination_edges", True,
               "Metal–donor edges use only explicit candidate and source-declared donor identities.",
               observed=sorted(expected_edges))

        mapping_result = _validate_builder_mapping(request, candidate)
        hashes["builder_structure"] = mapping_result["structure_sha256"]
        hashes["builder_topology_sidecar"] = mapping_result["sidecar_sha256"]
        output_graph = _mapping(mapping_result["sidecar"].get("coordination_graph"))
        output_edges = output_graph.get("edges")
        if not isinstance(output_edges, list):
            raise _Blocked("Builder topology sidecar lacks coordination_graph.edges")
        actual_edges = []
        for edge in output_edges:
            if not isinstance(edge, Mapping):
                raise ValueError("Builder coordination graph edge is not an object")
            metal_id = str(edge.get("metal_atom_id") or edge.get("source_metal_atom_id") or "")
            donor_id = str(edge.get("ligand_atom_id") or edge.get("source_donor_atom_id") or "")
            if not metal_id or not donor_id:
                raise ValueError("Builder coordination edge lacks source atom IDs")
            actual_edges.append((metal_id, donor_id))
        if sorted(actual_edges) != sorted(expected_edges):
            raise ValueError("Builder-written metal–donor graph differs from explicit CandidateSet edges")
        _check(checks, violations, "builder_coordination_graph_identity", True,
               "Builder-written coordination edges match explicit CandidateSet edges.",
               observed=sorted(actual_edges), expected=sorted(expected_edges))
        _check(checks, violations, "builder_sidecar_reopened", True,
               "Builder structure and sidecar bytes were independently re-opened and SHA-256 recomputed.",
               observed={"structure_sha256": mapping_result["structure_sha256"],
                         "sidecar_sha256": mapping_result["sidecar_sha256"]})
        # Disconnected components and isolated reference atoms are permitted.
    except _Blocked as exc:
        blockers.append({"code": "TOPOLOGY_VALIDATION_BLOCKED", "message": str(exc)})
    except Exception as exc:
        violations.append({"code": "COORDINATION_TOPOLOGY_FAILED", "message": str(exc)})
    report = _report(
        operation_id, request, checks, violations, blockers,
        ["No geometry optimization, energy calculation, or scientific approval was performed."],
        input_sha256s=hashes, output_sha256s={
            key: value for key, value in hashes.items() if key.startswith("builder_")
        },
        candidate_id=candidate_id, builder_request_id=builder_request_id,
        source_artifact_ids=artifact_ids, policy=policy, parser_versions=parser_versions,
    )
    return _persist(report, output_dir)


def validate_coordination_topology(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    return _validate_topology(request, operation_id="validate_coordination_topology", output_dir=output_dir)


def validate_candidate_topology(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    # Molecular conformer candidates use a source-SMILES graph contract rather
    # than FragmentRecord assembly. Rebuild that graph independently; all other
    # candidate families retain the strict FragmentRecord/sidecar path below.
    try:
        candidate = _candidate(request)
    except _Blocked:
        candidate = {}
    if str(candidate.get("model_family") or "").upper() == "MOLECULE":
        return _validate_molecule_candidate_topology(request, candidate, output_dir=output_dir)
    # ModelRecipe DAG stage callable; its receipt is checked independently by
    # validate_topology_report_lineage.
    return _validate_topology(request, operation_id="validate_candidate_topology", output_dir=output_dir)


def validate_candidate_geometry(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    checks, violations, blockers, warnings = [], [], [], []
    hashes: dict[str, str] = {}
    candidate_id = None
    source_artifact_ids: list[str] = []
    policy = _mapping(request.get("geometry_policy"))
    parser_versions: dict[str, str] = {}
    builder_request_id = None
    try:
        if not policy or not policy.get("policy_id") or not policy.get("version"):
            raise _Blocked("an explicit versioned geometry_policy with policy_id and version is required")
        unit = str(policy.get("coordinate_unit") or "").lower()
        if unit not in {"angstrom", "angstroms", "å"}:
            raise _Blocked("geometry_policy.coordinate_unit must explicitly declare Angstrom")
        candidate = _candidate(request)
        candidate_id = str(candidate.get("candidate_id") or "")
        builder_request_id = str(_mapping(candidate.get("builder_request")).get("request_id") or "") or None
        source_artifact_ids = sorted({
            str(item.get("artifact_id"))
            for item in candidate.get("source_artifact_refs", [])
            if isinstance(item, Mapping) and item.get("artifact_id")
        })
        digest = _candidate_sha(candidate)
        if _sha(candidate.get("candidate_sha256")) != digest:
            raise ValueError("candidate content SHA-256 mismatch")
        hashes["candidate"] = digest
        output_record = _mapping(request.get("output_record") or request.get("record"))
        structure_path = request.get("structure_path") or output_record.get("path")
        if not structure_path:
            structure_path, _, _ = _builder_paths(request)
        if structure_path is None:
            raise _Blocked("Builder structure_path is required")
        path = Path(str(structure_path))
        payload, actual_sha = _file_bytes(path)
        expected_sha = _sha(request.get("expected_structure_sha256") or output_record.get("sha256"))
        if expected_sha is None:
            raise _Blocked("expected_structure_sha256 or output_record.sha256 is required")
        hashes["builder_structure"] = actual_sha
        _check(checks, violations, "builder_structure_sha256", actual_sha == expected_sha,
               "Builder structure raw bytes were re-opened and SHA-256 recomputed.",
               observed=actual_sha, expected=expected_sha)
        try:
            from ase.io import read as ase_read
            ase_version = importlib.metadata.version("ase")
            atoms = ase_read(str(path), index=0)
        except (ImportError, importlib.metadata.PackageNotFoundError) as exc:
            raise _Blocked("ASE is required for independent geometry read-back") from exc
        except Exception as exc:
            raise ValueError(f"ASE could not parse Builder structure: {exc}") from exc
        import numpy as np
        parser_versions["ASE"] = ase_version
        positions = atoms.get_positions()
        if not np.isfinite(positions).all():
            raise ValueError("Builder structure contains non-finite Cartesian coordinates")
        _check(checks, violations, "finite_coordinates", True, "All re-read Cartesian coordinates are finite.")
        expected_atoms = candidate.get("atoms") or []
        output_record = _mapping(request.get("output_record") or request.get("record"))
        sidecar_available = bool(
            request.get("sidecar_path") or
            _mapping(request.get("builder_output")).get("artifacts")
        )
        mapping_result = None
        if sidecar_available:
            mapping_result = _validate_builder_mapping(request, candidate)
            expected_ids = mapping_result["output_atom_ids"]
            expected_elements = mapping_result["output_atom_elements"]
            hashes["builder_topology_sidecar"] = mapping_result["sidecar_sha256"]
        else:
            expected_ids = request.get("expected_output_atom_ids")
            expected_elements = request.get("expected_output_elements")
            if not isinstance(expected_ids, list) or not isinstance(expected_elements, list):
                raise _Blocked(
                    "an independently verified Builder sidecar or explicit expected_output_atom_ids/"
                    "expected_output_elements map is required"
                )
        observed_ids = atoms.arrays.get("atom_id")
        if observed_ids is None:
            raise _Blocked("Builder structure lacks stable atom_id array")
        observed_ids = [str(item) for item in observed_ids.tolist()]
        symbols = atoms.get_chemical_symbols()
        if observed_ids != [str(item) for item in expected_ids]:
            raise ValueError("Builder stable atom IDs were lost, duplicated or reordered")
        if symbols != [str(item) for item in expected_elements]:
            raise ValueError("Builder atom count/composition/order differs from explicit expected atom map")
        _check(checks, violations, "atom_identity_and_inventory", True,
               "Atom count, element order and stable atom IDs match the explicit expected atom map.",
               observed=len(symbols), expected=len(expected_elements))
        minimum_distance = policy.get(
            "min_interatomic_distance_angstrom",
            DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
        )
        try:
            steric_report = minimum_interatomic_distance_report(
                positions,
                species=symbols,
                atom_ids=observed_ids,
                min_interatomic_distance_angstrom=minimum_distance,
            )
        except ValueError as exc:
            raise _Blocked(f"invalid min_interatomic_distance_angstrom policy: {exc}") from exc
        _check(
            checks, violations, "minimum_interatomic_distance",
            steric_report["status"] == "PASS",
            "Every atom pair must meet the configured minimum interatomic distance; no bonded-pair exemptions apply.",
            observed=steric_report,
            expected={"min_interatomic_distance_angstrom": float(minimum_distance)},
        )
        geometry = _mapping(request.get("expected_geometry"))
        expected_pbc = geometry.get("pbc", policy.get("pbc"))
        expected_cell = geometry.get("cell_angstrom", policy.get("cell_angstrom"))
        if not isinstance(expected_pbc, (list, tuple)) or len(expected_pbc) != 3:
            raise _Blocked("expected_geometry.pbc or geometry_policy.pbc must declare all three axes")
        if not isinstance(expected_cell, (list, tuple)) or len(expected_cell) != 3:
            raise _Blocked("expected_geometry.cell_angstrom or geometry_policy.cell_angstrom must declare the cell")
        actual_pbc = [bool(item) for item in atoms.pbc.tolist()]
        cell = np.asarray(atoms.cell.array, dtype=float)
        wanted_cell = np.asarray(expected_cell, dtype=float)
        if actual_pbc != [bool(item) for item in expected_pbc]:
            raise ValueError("Builder PBC flags differ from declared geometry contract")
        if cell.shape != (3, 3) or wanted_cell.shape != (3, 3) or not np.isfinite(cell).all() or not np.allclose(cell, wanted_cell, rtol=0.0, atol=1e-8):
            raise ValueError("Builder cell differs from declared Angstrom geometry contract")
        _check(checks, violations, "cell_and_pbc", True,
               "Cell and periodic boundary flags match the declared geometry contract.",
               observed={"cell_angstrom": cell.tolist(), "pbc": actual_pbc})
        minimum_rules = policy.get("minimum_separations") or []
        if not isinstance(minimum_rules, list):
            raise _Blocked("geometry_policy.minimum_separations must be a list")
        index = {str(item): i for i, item in enumerate(expected_ids)}
        if mapping_result is not None:
            candidate_to_output = mapping_result["candidate_atom_to_output_atom"]
        else:
            explicit_atom_map = request.get("candidate_atom_to_output_atom")
            if isinstance(explicit_atom_map, Mapping):
                candidate_to_output = {str(key): str(value) for key, value in explicit_atom_map.items()}
            else:
                identity_map = {str(item.get("atom_id")): str(item.get("atom_id")) for item in expected_atoms}
                candidate_ids = [str(item.get("atom_id")) for item in expected_atoms]
                if expected_ids != candidate_ids:
                    raise _Blocked(
                        "non-identity output atom IDs require a Builder sidecar or an explicit "
                        "candidate_atom_to_output_atom map"
                    )
                candidate_to_output = identity_map
        bonded_pairs: set[frozenset[int]] = set()
        for bond in candidate.get("internal_bonds") or []:
            if isinstance(bond, Mapping):
                left = candidate_to_output.get(str(bond.get("atom1_id")))
                right = candidate_to_output.get(str(bond.get("atom2_id")))
                if left in index and right in index:
                    bonded_pairs.add(frozenset((index[left], index[right])))
        for edge in candidate.get("coordination_edges") or []:
            if isinstance(edge, Mapping):
                left = candidate_to_output.get(str(edge.get("metal_atom_id")))
                right = candidate_to_output.get(str(edge.get("donor_atom_id")))
                if left in index and right in index:
                    bonded_pairs.add(frozenset((index[left], index[right])))
        exemptions = policy.get("exempt_declared_bonded_pairs", True)
        if not isinstance(exemptions, bool):
            raise _Blocked("geometry_policy.exempt_declared_bonded_pairs must be boolean")
        distances = []
        for rule in minimum_rules:
            if not isinstance(rule, Mapping):
                raise _Blocked("minimum_separations entries must be objects")
            elements = rule.get("elements")
            threshold = rule.get("minimum_distance_angstrom")
            if not isinstance(elements, list) or len(elements) != 2 or not isinstance(threshold, (int, float)) or not math.isfinite(float(threshold)) or float(threshold) <= 0:
                raise _Blocked("each minimum-separation rule requires two elements and a positive Angstrom threshold")
            for left in range(len(atoms)):
                for right in range(left + 1, len(atoms)):
                    if exemptions and frozenset((left, right)) in bonded_pairs:
                        continue
                    if frozenset((symbols[left], symbols[right])) != frozenset(str(x) for x in elements):
                        continue
                    distance = float(atoms.get_distance(left, right, mic=bool(any(actual_pbc))))
                    passed = distance >= float(threshold)
                    distances.append({
                        "atom_ids": [observed_ids[left], observed_ids[right]],
                        "distance_angstrom": distance,
                        "minimum_distance_angstrom": float(threshold),
                        "status": "PASS" if passed else "FAIL",
                    })
                    if not passed:
                        violations.append({
                            "code": "GEOMETRY_CLASH_POLICY_VIOLATION",
                            "message": "non-bonded pair violates explicitly supplied minimum-separation policy",
                            "observed": distance, "expected": float(threshold),
                            "atom_ids": [observed_ids[left], observed_ids[right]],
                        })
        checks.append({
            "check_id": "policy_minimum_separations",
            "status": "FAIL" if any(item["status"] == "FAIL" for item in distances) else "PASS",
            "message": "Only explicit versioned separation rules were applied; declared bonded/coordination pairs were exempted.",
            "observed": distances,
        })
        _check(checks, violations, "geometry_policy_applied", True,
               "The explicit geometry policy was applied without universal cutoffs.",
               observed={"policy_id": policy.get("policy_id"), "version": policy.get("version"),
                         "coordinate_unit": unit})
    except _Blocked as exc:
        blockers.append({"code": "GEOMETRY_VALIDATION_BLOCKED", "message": str(exc)})
    except Exception as exc:
        violations.append({"code": "CANDIDATE_GEOMETRY_FAILED", "message": str(exc)})
    result = _report(
        "validate_candidate_geometry", request, checks, violations, blockers, warnings,
        input_sha256s=hashes, output_sha256s={"builder_structure": hashes["builder_structure"]} if "builder_structure" in hashes else {},
        candidate_id=candidate_id, builder_request_id=builder_request_id,
        source_artifact_ids=source_artifact_ids, policy=policy, parser_versions=parser_versions,
    )
    return _persist(result, output_dir)


def _report_lineage(
    request: Mapping[str, Any], *, operation_id: str,
    expected_report_validator: str, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    checks, violations, blockers = [], [], []
    hashes: dict[str, str] = {}
    candidate_id = None
    builder_request_id = None
    source_ids: list[str] = []
    policy = _mapping(request.get("policy"))
    try:
        record = _mapping(request.get("output_record") or request.get("record"))
        path_value = request.get("report_path") or record.get("path")
        if not path_value:
            raise _Blocked("report_path or output_record.path is required for independent report re-read")
        raw, raw_sha = _file_bytes(Path(str(path_value)))
        expected_file_sha = _sha(record.get("sha256") or request.get("expected_report_file_sha256"))
        if expected_file_sha is None:
            raise _Blocked("output_record.sha256 or expected_report_file_sha256 is required")
        _check(checks, violations, "report_file_sha256", raw_sha == expected_file_sha,
               "Report raw bytes were re-opened and SHA-256 recomputed.",
               observed=raw_sha, expected=expected_file_sha)
        try:
            report = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("validation report is not valid UTF-8 JSON") from exc
        if not isinstance(report, Mapping):
            raise ValueError("validation report root must be an object")
        report_body = dict(report)
        declared_digest = _sha(report_body.pop("output_report_sha256", None))
        recomputed_digest = canonical_sha256(report_body)
        _check(checks, violations, "report_content_sha256", declared_digest == recomputed_digest,
               "Report canonical content SHA-256 was recomputed after re-reading.",
               observed=recomputed_digest, expected=declared_digest)
        if report.get("validator_id") != expected_report_validator:
            raise ValueError(f"report validator_id must be {expected_report_validator!r}")
        if report.get("status") != "PASS":
            raise ValueError(f"independent report status is {report.get('status')!r}, not PASS")
        candidate_id = str(report.get("candidate_id") or "")
        builder_request_id = str(report.get("builder_request_id") or "") or None
        source_ids = list(_mapping(report.get("input_ids")).get("source_artifact_ids") or [])
        provenance = _mapping(record.get("provenance"))
        expected_candidate = provenance.get("candidate_id") or request.get("candidate_id")
        if expected_candidate and candidate_id != expected_candidate:
            raise ValueError("report candidate ID differs from immutable output receipt lineage")
        expected_builder = provenance.get("builder_request_id") or request.get("builder_request_id")
        if expected_builder and builder_request_id != expected_builder:
            raise ValueError("report Builder request ID differs from immutable output receipt lineage")
        expected_sources = provenance.get("source_artifact_ids") or request.get("source_artifact_ids")
        if expected_sources is not None and sorted(source_ids) != sorted(str(x) for x in expected_sources):
            raise ValueError("report source Artifact IDs differ from immutable output receipt lineage")
        expected_inputs = provenance.get("input_sha256s") or request.get("input_sha256s")
        if isinstance(expected_inputs, Mapping):
            for name, digest in expected_inputs.items():
                if not _sha(digest) or _sha(_mapping(report.get("input_sha256s")).get(name)) != _sha(digest):
                    raise ValueError(f"report input SHA-256 lineage mismatch for {name!r}")
        expected_outputs = provenance.get("output_sha256s") or request.get("output_sha256s")
        if isinstance(expected_outputs, Mapping):
            for name, digest in expected_outputs.items():
                if not _sha(digest) or _sha(_mapping(report.get("output_sha256s")).get(name)) != _sha(digest):
                    raise ValueError(f"report output SHA-256 lineage mismatch for {name!r}")
        expected_policy = provenance.get("policy_sha256") or request.get("policy_sha256")
        if expected_policy and _sha(report.get("policy_sha256")) != _sha(expected_policy):
            raise ValueError("report policy SHA-256 differs from immutable receipt lineage")
        hashes.update({"validation_report_file": raw_sha, "validation_report_content": recomputed_digest})
        _check(checks, violations, "report_lineage", True,
               "Report is bound to its candidate, Builder request, source Artifacts, input SHA and policy.",
               observed={"candidate_id": candidate_id, "builder_request_id": builder_request_id,
                         "source_artifact_ids": sorted(source_ids), "policy_sha256": report.get("policy_sha256")})
    except _Blocked as exc:
        blockers.append({"code": "REPORT_LINEAGE_BLOCKED", "message": str(exc)})
    except Exception as exc:
        violations.append({"code": "REPORT_LINEAGE_FAILED", "message": str(exc)})
    return _persist(_report(
        operation_id, request, checks, violations, blockers, [],
        input_sha256s=hashes, candidate_id=candidate_id,
        builder_request_id=builder_request_id, source_artifact_ids=source_ids,
        policy=policy,
    ), output_dir)


def validate_geometry_report_lineage(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    return _report_lineage(
        request, operation_id="validate_geometry_report_lineage",
        expected_report_validator="validate_candidate_geometry", output_dir=output_dir,
    )


def validate_topology_report_lineage(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    return _report_lineage(
        request, operation_id="validate_topology_report_lineage",
        expected_report_validator="validate_candidate_topology", output_dir=output_dir,
    )




def validate_finite_cluster_build_readback(
    request: Mapping[str, Any], *, output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Independently validate generic finite-cluster bytes and Owner/Run lineage."""
    operation_id = "validate_finite_cluster_build_readback"
    checks: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    warnings: list[str] = []
    input_hashes: dict[str, str] = {}
    output_hashes: dict[str, str] = {}
    parser_versions: dict[str, str] = {}
    recipe = _mapping(request.get("model_recipe"))
    output_record = _mapping(request.get("output_record"))
    expected_composition = request.get("expected_composition", request.get("composition"))
    binding = {
        key: request.get(key, recipe.get(key))
        for key in ("project_id", "project_run_id", "target_id")
    }
    if not all(isinstance(value, str) and value.strip() for value in binding.values()):
        binding = {
            "project_id": recipe.get("project_id"),
            "project_run_id": recipe.get("project_run_id"),
            "target_id": recipe.get("target_id"),
        }
    owner_rows = [
        row for row in (recipe.get("decision_records") or request.get("owner_decision_records") or [])
        if isinstance(row, Mapping) and row.get("subject") == "model_recipe.construction_mode"
    ]
    owner_row = owner_rows[0] if len(owner_rows) == 1 else None
    approval = owner_row.get("approval_ref") if isinstance(owner_row, Mapping) else None
    approval_sha = _sha(approval.get("sha256")) if isinstance(approval, Mapping) else None
    try:
        if output_dir is None:
            raise _Blocked("output_dir is required to persist the independent validation receipt")
        if len(owner_rows) != 1 or not isinstance(owner_row, Mapping):
            raise _Blocked("exactly one Owner construction-mode DecisionRecord is required")
        if not (
            owner_row.get("status") == "APPROVED_BY_USER"
            and owner_row.get("selected_value") == "OWNER_APPROVED_BUILDER_GENERATION"
            and owner_row.get("project_id") == binding.get("project_id")
            and owner_row.get("project_run_id") == binding.get("project_run_id")
            and owner_row.get("target_id") == binding.get("target_id")
            and str(owner_row.get("owner_identity") or "").strip()
            and owner_row.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
            and isinstance(approval, Mapping)
            and approval.get("object_type") == "LifecycleOwnerDecisionRecord"
            and isinstance(approval.get("object_id"), str)
            and bool(approval.get("object_id").strip())
            and (
                owner_row.get("decision_record_id") is None
                or str(owner_row.get("decision_record_id")).strip() == approval.get("object_id")
            )
            and approval_sha is not None
        ):
            raise _Blocked("Owner construction decision is not approved and bound to this exact Project/Run/target with SHA-256 receipt")
        owner_provenance = {
            "decision_id": owner_row.get("decision_id"),
            "decision_record_id": approval.get("object_id"),
            "subject": owner_row.get("subject"),
            "decision_sha256": approval_sha,
            "approval_ref": dict(approval),
        }
        _check(
            checks, violations, "owner_construction_decision_binding", True,
            "A single Owner construction-mode record is approved and matches the exact Project/Run/target.",
            observed={"decision_id": owner_row.get("decision_id"), "approval_sha256": approval_sha},
        )

        if not all(isinstance(value, str) and value.strip() for value in binding.values()):
            raise _Blocked("Project, Project Run and target identity are required for finite-cluster validation")
        if not isinstance(expected_composition, Mapping) or not expected_composition:
            raise _Blocked("expected_composition must be an explicit non-empty element-count mapping")
        expected: dict[str, int] = {}
        for symbol, count in expected_composition.items():
            if (
                not isinstance(symbol, str) or not symbol.strip()
                or isinstance(count, bool) or not isinstance(count, int) or count < 1
            ):
                raise _Blocked("expected_composition must contain chemical symbols and positive integer counts")
            expected[symbol] = count
        try:
            from ase.data import atomic_numbers
            from ase.io import read as ase_read
            ase_version = importlib.metadata.version("ase")
        except Exception as exc:
            raise _Blocked(f"ASE is required for independent finite-cluster read-back: {type(exc).__name__}: {exc}") from exc
        unknown_symbols = sorted(symbol for symbol in expected if symbol not in atomic_numbers or atomic_numbers[symbol] <= 0)
        if unknown_symbols:
            raise _Blocked(f"expected_composition contains invalid ASE chemical symbols: {unknown_symbols}")

        output_path_value = output_record.get("path")
        if not isinstance(output_path_value, str) or not output_path_value.strip():
            raise _Blocked("output_record.path is required")
        structure_path = Path(output_path_value).expanduser()
        if not structure_path.is_absolute():
            root = request.get("output_root") or request.get("project_root")
            if not isinstance(root, str) or not root.strip():
                raise _Blocked("relative output_record.path requires output_root or project_root")
            structure_path = Path(root).expanduser() / structure_path
        structure_path = structure_path.resolve(strict=True)
        raw, actual_sha = _file_bytes(structure_path)
        declared_sha = _sha(output_record.get("sha256"))
        if declared_sha is None:
            raise _Blocked("output_record.sha256 must be a valid SHA-256")
        output_hashes["builder_structure"] = actual_sha
        input_hashes["owner_construction_decision"] = approval_sha
        _check(
            checks, violations, "builder_structure_sha256",
            actual_sha == declared_sha,
            "Exact Builder output bytes were reopened and SHA-256 recomputed.",
            observed=actual_sha, expected=declared_sha,
        )
        if not raw:
            raise _Blocked("Builder extxyz output is empty")
        declared_size = output_record.get("size_bytes")
        if isinstance(declared_size, bool) or not isinstance(declared_size, int) or declared_size != len(raw):
            raise _Blocked("output_record.size_bytes does not match the exact Builder bytes")
        format_id = output_record.get("format_id", output_record.get("format"))
        if format_id not in {"extxyz", "application/vnd.pipeline.structure-candidate+extxyz"}:
            raise _Blocked("finite-cluster Builder output must be extxyz")
        try:
            with structure_path.open("r", encoding="utf-8", newline="") as stream:
                atoms = ase_read(stream, index=0, format="extxyz")
        except Exception as exc:
            raise _Blocked(f"ASE could not independently parse exact extxyz bytes: {type(exc).__name__}: {exc}") from exc
        parser_versions["ASE"] = ase_version
        symbols = atoms.get_chemical_symbols()
        observed: dict[str, int] = {}
        for symbol in symbols:
            observed[symbol] = observed.get(symbol, 0) + 1
        observed = dict(sorted(observed.items()))
        expected = dict(sorted(expected.items()))
        _check(
            checks, violations, "exact_composition_readback",
            observed == expected,
            "Independent extxyz read-back exactly matches the approved element-count composition.",
            observed=observed, expected=expected,
        )
        import numpy as np
        positions = np.asarray(atoms.get_positions(), dtype=float)
        _check(
            checks, violations, "finite_cartesian_coordinates",
            positions.shape == (sum(expected.values()), 3) and bool(np.isfinite(positions).all()),
            "All returned Cartesian coordinates are finite and atom count matches the composition.",
            observed={"shape": list(positions.shape), "finite": bool(np.isfinite(positions).all()) if positions.size else False},
            expected={"atom_count": sum(expected.values())},
        )
        pbc = [bool(value) for value in atoms.pbc.tolist()]
        _check(
            checks, violations, "isolated_nonperiodic_cluster",
            pbc == [False, False, False],
            "The independent read-back confirms a non-periodic finite cluster.",
            observed=pbc, expected=[False, False, False],
        )
        cell = np.asarray(atoms.cell.array, dtype=float)
        _check(
            checks, violations, "finite_cell",
            cell.shape == (3, 3) and bool(np.isfinite(cell).all()),
            "The extxyz cell is a finite 3x3 matrix.",
            observed={"shape": list(cell.shape)},
        )
        embedded = atoms.info.get("pipeline_finite_cluster_build")
        embedded_metadata = None
        if isinstance(embedded, str):
            try:
                embedded_metadata = json.loads(embedded)
            except json.JSONDecodeError:
                embedded_metadata = None
        _check(
            checks, violations, "embedded_builder_parameters",
            isinstance(embedded_metadata, Mapping)
            and embedded_metadata.get("shape") == request.get("shape", embedded_metadata.get("shape"))
            and embedded_metadata.get("composition") == expected,
            "Embedded output metadata preserves the exact geometry and composition values.",
            observed=embedded_metadata if isinstance(embedded_metadata, Mapping) else None,
        )
        expected_embedded_owner = {
            "decision_id": owner_row.get("decision_id"),
            "decision_record_id": approval.get("object_id") if isinstance(approval, Mapping) else None,
            "subject": owner_row.get("subject"),
            "selected_value": owner_row.get("selected_value"),
            "applicable_scope": owner_row.get("applicable_scope"),
            "project_id": owner_row.get("project_id"),
            "project_run_id": owner_row.get("project_run_id"),
            "target_id": owner_row.get("target_id"),
            "owner_identity": owner_row.get("owner_identity"),
            "owner_authority": owner_row.get("owner_authority"),
            "requires_user_approval": owner_row.get("requires_user_approval"),
            "decision_sha256": approval_sha,
            "approval_ref": dict(approval) if isinstance(approval, Mapping) else None,
        }
        if isinstance(embedded_metadata, Mapping):
            observed_embedded_owner = embedded_metadata.get("owner_construction_decision")
            _check(
                checks, violations, "embedded_owner_decision_lineage",
                isinstance(observed_embedded_owner, Mapping)
                and dict(observed_embedded_owner) == expected_embedded_owner,
                "Builder bytes preserve the exact Owner DecisionRecord fields and Lifecycle SHA/approval reference.",
                observed=observed_embedded_owner,
                expected=expected_embedded_owner,
            )
        else:
            _check(
                checks, violations, "embedded_owner_decision_lineage", False,
                "Builder bytes contain parseable provenance with the Owner construction decision.",
            )

        construction_parameters = request.get("construction_parameters")
        construction_sources = request.get("construction_parameter_sources")
        if not isinstance(construction_parameters, Mapping) or not construction_parameters:
            raise _Blocked("exact construction_parameters mapping is required for independent parameter provenance validation")
        if not isinstance(construction_sources, list) or not construction_sources:
            raise _Blocked("construction_parameter_sources is required for independent parameter provenance validation")
        recipe_sha = canonical_sha256(dict(recipe))
        expected_recipe_sha = str(request.get("model_recipe_sha256") or "").lower()
        _check(
            checks, violations, "model_recipe_sha256_binding",
            bool(expected_recipe_sha)
            and expected_recipe_sha == recipe_sha
            and isinstance(embedded_metadata, Mapping)
            and embedded_metadata.get("model_recipe_sha256") == recipe_sha,
            "Embedded structure provenance is bound to the exact frozen ModelRecipe mapping.",
            observed=embedded_metadata.get("model_recipe_sha256") if isinstance(embedded_metadata, Mapping) else None,
            expected=recipe_sha,
        )
        parameters_sha = canonical_sha256(dict(construction_parameters))
        _check(
            checks, violations, "construction_parameters_sha256_binding",
            isinstance(embedded_metadata, Mapping)
            and embedded_metadata.get("construction_parameters_sha256") == parameters_sha,
            "Embedded structure provenance preserves the exact registered Builder parameter payload.",
            observed=embedded_metadata.get("construction_parameters_sha256") if isinstance(embedded_metadata, Mapping) else None,
            expected=parameters_sha,
        )
        sources_sha = canonical_sha256(construction_sources)
        _check(
            checks, violations, "construction_parameter_sources_sha256_binding",
            isinstance(embedded_metadata, Mapping)
            and embedded_metadata.get("construction_parameter_sources_sha256") == sources_sha
            and embedded_metadata.get("construction_parameter_sources") == construction_sources,
            "Embedded structure provenance preserves the exact parameter-source rows and their SHA-256.",
            observed=embedded_metadata.get("construction_parameter_sources_sha256") if isinstance(embedded_metadata, Mapping) else None,
            expected=sources_sha,
        )
        by_path: dict[str, Mapping[str, Any]] = {}
        for source_row in construction_sources:
            if not isinstance(source_row, Mapping):
                raise _Blocked("construction_parameter_sources entries must be objects")
            parameter_path = str(source_row.get("parameter_path") or "")
            if not parameter_path or parameter_path in by_path:
                raise _Blocked("construction_parameter_sources must contain unique parameter_path rows")
            by_path[parameter_path] = source_row
        # The typed DAG dispatcher adds internal execution context that is not
        # a scientific Builder parameter and never carries a source row.
        _internal_parameter_keys = {"model_recipe_context", "calculator", "calculator_provenance"}
        if set(by_path) != (set(construction_parameters) - _internal_parameter_keys):
            raise _Blocked("construction_parameter_sources must cover every and only exact construction parameters")
        decision_by_id: dict[str, list[Mapping[str, Any]]] = {}
        for decision in recipe.get("decision_records") or []:
            if isinstance(decision, Mapping) and decision.get("decision_id"):
                decision_by_id.setdefault(str(decision["decision_id"]), []).append(decision)
        same_run_evidence = {
            str(row.get("evidence_id")): dict(row)
            for row in (recipe.get("source_evidence_refs") or [])
            if isinstance(row, Mapping) and row.get("evidence_id")
        }
        provenance_results = []
        for parameter_path, source_row in by_path.items():
            if source_row.get("value_sha256") != canonical_sha256(construction_parameters[parameter_path]):
                raise _Blocked(f"construction parameter {parameter_path!r} source value SHA-256 does not match the exact value")
            source_kind = str(source_row.get("source_kind") or "").upper()
            if source_kind == "APPROVED_DECISION":
                decision_id = str(source_row.get("decision_id") or "")
                records = decision_by_id.get(decision_id) or []
                if len(records) != 1:
                    raise _Blocked(f"construction parameter {parameter_path!r} must resolve to exactly one Owner DecisionRecord")
                decision = records[0]
                decision_ref = decision.get("approval_ref")
                decision_sha = _sha(decision_ref.get("sha256")) if isinstance(decision_ref, Mapping) else None
                expected_subject = f"model_recipe.construction_steps.parameters.{parameter_path}"
                if not (
                    decision.get("subject") in ({expected_subject, "model_recipe.composition"} if parameter_path == "composition" else {expected_subject})
                    and decision.get("status") == "APPROVED_BY_USER"
                    and decision.get("selected_value") == construction_parameters[parameter_path]
                    and decision.get("project_id") == binding.get("project_id")
                    and decision.get("project_run_id") == binding.get("project_run_id")
                    and decision.get("target_id") == binding.get("target_id")
                    and str(decision.get("owner_identity") or "").strip()
                    and decision.get("owner_authority") in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
                    and decision.get("requires_user_approval") is False
                    and isinstance(decision_ref, Mapping)
                    and decision_ref.get("object_type") == "LifecycleOwnerDecisionRecord"
                    and isinstance(decision_ref.get("object_id"), str)
                    and bool(decision_ref.get("object_id").strip())
                    and (
                        decision.get("decision_record_id") is None
                        or str(decision.get("decision_record_id")).strip() == decision_ref.get("object_id")
                    )
                    and decision_sha == source_row.get("decision_record_sha256")
                    and dict(decision_ref) == source_row.get("decision_record_ref")
                ):
                    raise _Blocked(f"construction parameter {parameter_path!r} is not bound to its exact approved Owner DecisionRecord")
                provenance_results.append({
                    "parameter_path": parameter_path,
                    "source_kind": source_kind,
                    "decision_id": decision_id,
                    "decision_record_sha256": decision_sha,
                    "status": "PASS",
                })
            elif source_kind == "OPERATION_DEFAULT":
                if parameter_path != "vacuum_padding_per_side_angstrom":
                    raise _Blocked(f"construction parameter {parameter_path!r} cannot use an operation default")
                from pipeline_contracts.model_plugins.structure.operation_policy import (
                    load_operation_descriptor, operation_descriptor_ref as make_descriptor_ref,
                )
                descriptor_version = str(source_row.get("operation_descriptor_version") or "")
                descriptor = load_operation_descriptor("build_finite_metal_cluster", descriptor_version)
                descriptor_ref = make_descriptor_ref(descriptor)
                default = (descriptor.get("default_parameters") or {}).get(parameter_path)
                declared_ref = request.get("operation_descriptor_ref")
                if not isinstance(declared_ref, Mapping) or dict(declared_ref) != descriptor_ref:
                    raise _Blocked("operation default is not bound to the exact ModelRecipe operation_descriptor_ref")
                if (
                    source_row.get("operation_descriptor_id") != descriptor_ref.get("descriptor_id")
                    or source_row.get("operation_descriptor_version") != descriptor_ref.get("descriptor_version")
                    or source_row.get("operation_descriptor_sha256") != descriptor_ref.get("descriptor_sha256")
                    or not isinstance(default, Mapping)
                    or default.get("default_id") != source_row.get("default_id")
                    or default.get("provenance_class") != "OPERATION_DEFAULT"
                    or default.get("value") != construction_parameters[parameter_path]
                    or source_row.get("value_sha256") != canonical_sha256(construction_parameters[parameter_path])
                    or not isinstance(embedded_metadata, Mapping)
                    or embedded_metadata.get("operation_descriptor_ref") != descriptor_ref
                ):
                    raise _Blocked(f"construction parameter {parameter_path!r} operation default does not match the pinned descriptor and output provenance")
                provenance_results.append({
                    "parameter_path": parameter_path,
                    "source_kind": source_kind,
                    "operation_descriptor_ref": descriptor_ref,
                    "default_id": source_row.get("default_id"),
                    "status": "PASS",
                })
            elif source_kind in {"MANIFEST_EVIDENCE", "PROJECT_PROFILE", "ARTIFACT_METADATA"}:
                evidence_ids = source_row.get("evidence_ids")
                evidence_rows = source_row.get("evidence_refs")
                if not isinstance(evidence_ids, list) or not evidence_ids or not isinstance(evidence_rows, list):
                    raise _Blocked(f"construction parameter {parameter_path!r} lacks exact same-Run EvidenceRefs")
                refs_by_id = {
                    str(ref.get("evidence_id")): dict(ref)
                    for ref in evidence_rows if isinstance(ref, Mapping) and ref.get("evidence_id")
                }
                if set(refs_by_id) != {str(item) for item in evidence_ids}:
                    raise _Blocked(f"construction parameter {parameter_path!r} EvidenceRef IDs do not match their source row")
                for evidence_id, ref in refs_by_id.items():
                    if same_run_evidence.get(evidence_id) != ref:
                        raise _Blocked(f"construction parameter {parameter_path!r} references evidence outside this exact Project Run")
                provenance_results.append({
                    "parameter_path": parameter_path,
                    "source_kind": source_kind,
                    "evidence_ids": list(evidence_ids),
                    "status": "PASS",
                })
            else:
                raise _Blocked(f"construction parameter {parameter_path!r} uses unresolved or unsupported source_kind {source_kind!r}")
        _check(
            checks, violations, "all_construction_parameter_sources_verified",
            len(provenance_results) == len(
                set(construction_parameters) - _internal_parameter_keys
            ),
            "Every exact Builder parameter is traceable to a verified same-Run Owner DecisionRecord or EvidenceRef.",
            observed=provenance_results,
            expected={"parameter_paths": sorted(construction_parameters)},
        )
    except _Blocked as exc:
        blockers.append({"code": "FINITE_CLUSTER_READBACK_BLOCKED", "message": str(exc)})
    except Exception as exc:
        violations.append({"code": "FINITE_CLUSTER_READBACK_FAILED", "message": f"{type(exc).__name__}: {exc}"})

    report = _report(
        operation_id, request, checks, violations, blockers, warnings,
        input_sha256s=input_hashes, output_sha256s=output_hashes,
        policy={
            "expected_composition": expected_composition,
            "owner_construction_decision": (
                {
                    "decision_id": owner_row.get("decision_id"),
                    "approval_sha256": approval_sha,
                } if isinstance(owner_row, Mapping) else None
            ),
        },
        parser_versions=parser_versions,
    )
    report["provenance"].update({
        "project_id": binding.get("project_id"),
        "project_run_id": binding.get("project_run_id"),
        "target_id": binding.get("target_id"),
        "owner_construction_decision": owner_provenance if isinstance(owner_row, Mapping) else None,
        "expected_composition": dict(expected_composition) if isinstance(expected_composition, Mapping) else None,
        "model_recipe_sha256": (
            canonical_sha256(dict(recipe)) if isinstance(recipe, Mapping) else None
        ),
        "construction_parameters_sha256": (
            canonical_sha256(dict(request.get("construction_parameters")))
            if isinstance(request.get("construction_parameters"), Mapping) else None
        ),
        "construction_parameter_sources_sha256": (
            canonical_sha256(request.get("construction_parameter_sources"))
            if isinstance(request.get("construction_parameter_sources"), list) else None
        ),
    })
    report["report_id"] = f"validation-report-{canonical_sha256({key: value for key, value in report.items() if key not in {'report_id', 'output_report_sha256'}})[:24]}"
    report["output_report_sha256"] = canonical_sha256({
        key: value for key, value in report.items() if key != "output_report_sha256"
    })
    return _persist(report, output_dir)


def validate_valence_electron_spin_parity(
    request: Mapping[str, Any],
    *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Validate externally supplied electron counts, spin parity and pseudo labels."""
    if not isinstance(request, Mapping):
        raise TypeError("request must be a Mapping")
    checks: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    warnings: list[str] = []
    electron_count = None
    valence_electrons = None

    composition = request.get("composition")
    valence_map = request.get("valence_electron_map")
    pseudo_labels = request.get("pseudopotential_labels")
    required_labels = request.get("required_pseudopotential_labels", {})
    charge = request.get("charge")
    multiplicity = request.get("multiplicity")

    valid_composition = (
        isinstance(composition, Mapping) and bool(composition)
        and all(isinstance(element, str) and bool(element.strip())
                and isinstance(count, int) and not isinstance(count, bool) and count > 0
                for element, count in composition.items())
    )
    _check(checks, violations, "composition_valid", valid_composition,
           "composition must map element labels to positive integer counts")

    valid_valence_map = (
        isinstance(valence_map, Mapping) and bool(valence_map)
        and all(isinstance(element, str) and bool(element.strip())
                and isinstance(value, int) and not isinstance(value, bool) and value >= 0
                for element, value in valence_map.items())
    )
    _check(checks, violations, "valence_electron_map_valid", valid_valence_map,
           "valence_electron_map must map element labels to non-negative integer counts")

    if valid_composition and valid_valence_map:
        wanted = set(composition)
        available = set(valence_map)
        _check(checks, violations, "valence_map_complete", wanted.issubset(available),
               "every composition element requires an externally supplied valence count",
               observed=sorted(available), expected=sorted(wanted))
        if wanted.issubset(available):
            valence_electrons = sum(int(n) * int(valence_map[element])
                                    for element, n in composition.items())
            valid_charge = isinstance(charge, int) and not isinstance(charge, bool)
            _check(checks, violations, "charge_integer", valid_charge,
                   "charge must be an integer")
            valid_multiplicity = (
                isinstance(multiplicity, int) and not isinstance(multiplicity, bool)
                and multiplicity >= 1
            )
            _check(checks, violations, "multiplicity_valid", valid_multiplicity,
                   "multiplicity must be a positive integer")
            if valid_charge:
                electron_count = valence_electrons - int(charge)
                _check(checks, violations, "electron_count_positive", electron_count > 0,
                       "electron count after charge adjustment must be positive",
                       observed=electron_count)
                if valid_multiplicity and electron_count > 0:
                    parity_matches = (electron_count % 2) == ((multiplicity - 1) % 2)
                    _check(
                        checks, violations, "electron_spin_parity", parity_matches,
                        "electron-count parity must equal the parity of multiplicity minus one",
                        observed={"valence_electrons": valence_electrons, "charge": charge,
                                  "electron_count": electron_count, "multiplicity": multiplicity},
                        expected={"electron_count_parity": electron_count % 2,
                                  "multiplicity_minus_one_parity": (multiplicity - 1) % 2},
                    )

    valid_pseudo_labels = (
        isinstance(pseudo_labels, Mapping)
        and all(isinstance(element, str) and bool(element.strip())
                and isinstance(label, str) and bool(label.strip())
                for element, label in pseudo_labels.items())
    )
    _check(checks, violations, "pseudopotential_labels_valid", valid_pseudo_labels,
           "pseudopotential_labels must map elements to non-empty exact labels")
    if valid_composition and valid_pseudo_labels:
        wanted, actual = set(composition), set(pseudo_labels)
        _check(checks, violations, "pseudopotential_label_coverage", actual == wanted,
               "pseudopotential labels must match the composition element set exactly",
               observed=sorted(actual), expected=sorted(wanted))

    valid_required = (
        isinstance(required_labels, Mapping)
        and all(isinstance(element, str) and bool(element.strip())
                and isinstance(label, str) and bool(label.strip())
                for element, label in required_labels.items())
    )
    _check(checks, violations, "required_pseudopotential_labels_valid", valid_required,
           "required_pseudopotential_labels must be an element-to-exact-label mapping")
    if valid_required and valid_pseudo_labels:
        missing = set(required_labels) - set(pseudo_labels)
        _check(checks, violations, "required_pseudopotential_elements_present", not missing,
               "every required potential element must be present in pseudopotential_labels",
               observed=sorted(missing), expected=[])
        for element, expected_label in required_labels.items():
            _check(checks, violations, f"pseudopotential_label_exact_{element}",
                   pseudo_labels.get(element) == expected_label,
                   f"pseudopotential label for {element} must match exactly",
                   observed=pseudo_labels.get(element), expected=expected_label)

    report = _report(
        "validate_valence_electron_spin_parity", request, checks, violations,
        blockers, warnings,
        policy={
            "composition": dict(composition) if isinstance(composition, Mapping) else {},
            "valence_electron_map": dict(valence_map) if isinstance(valence_map, Mapping) else {},
            "charge": charge, "multiplicity": multiplicity,
            "pseudopotential_labels": dict(pseudo_labels) if isinstance(pseudo_labels, Mapping) else {},
            "required_pseudopotential_labels": dict(required_labels) if isinstance(required_labels, Mapping) else {},
        },
    )
    report["electronic_accounting"] = {
        "valence_electrons_before_charge": valence_electrons,
        "charge": charge,
        "electrons_after_charge": electron_count,
        "multiplicity": multiplicity,
        "parity_rule": "electrons % 2 == (multiplicity - 1) % 2",
    }
    report["report_id"] = f"validation-report-{canonical_sha256({key: value for key, value in report.items() if key not in {'report_id', 'output_report_sha256'}})[:24]}"
    report["output_report_sha256"] = canonical_sha256({
        key: value for key, value in report.items() if key != "output_report_sha256"
    })
    return _persist(report, output_dir)



def validate_coordination_complex_build(
    request: Mapping[str, Any],
    *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Independently validate one explicit STK coordination structure and its source custody.

    This validator reopens the extxyz and topology sidecar; checks same-Run source
    Artifact bytes and FragmentRecord atom lineage; verifies coordination edges,
    exact stoichiometry and formal charge; and recomputes the hard all-pairs
    minimum-distance gate. Builder-reported PASS flags are never trusted.
    """
    validator_id = "validate_coordination_complex_build"
    checks: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    warnings = ["Initial structure only: no energy calculation, geometry optimization or scientific approval is implied."]
    hashes: dict[str, Any] = {}
    source_ids: list[str] = []
    recipe = request.get("model_recipe")
    step = request.get("construction_step")
    output_record = request.get("output_record")
    input_records = request.get("input_records")
    if not isinstance(recipe, Mapping) or not isinstance(step, Mapping) or not isinstance(output_record, Mapping):
        return _persist(_report(
            validator_id, request, checks, violations,
            [{"code": "COORDINATION_VALIDATOR_INPUT_MISSING", "message": "ModelRecipe, exact construction step and typed output record are required."}],
            warnings,
        ), output_dir)
    parameters = step.get("parameters") if isinstance(step.get("parameters"), Mapping) else {}
    coordination_recipe = parameters.get("coordination_recipe")
    fragment_records = parameters.get("fragment_records")
    if not isinstance(coordination_recipe, Mapping) or not isinstance(fragment_records, list) or not fragment_records:
        blockers.append({"code": "COORDINATION_SOURCE_CONTRACT_MISSING", "message": "The executable step must retain its full coordination recipe and source FragmentRecords."})

    structure_path_value = request.get("structure_path") or output_record.get("path")
    topology_path_value = output_record.get("provenance", {}).get("topology_sidecar_path") if isinstance(output_record.get("provenance"), Mapping) else None
    topology_path_value = topology_path_value or request.get("topology_sidecar_path")
    expected_structure_sha = _sha(request.get("expected_structure_sha256") or output_record.get("sha256"))
    expected_topology_sha = _sha(
        output_record.get("provenance", {}).get("topology_sidecar_sha256")
        if isinstance(output_record.get("provenance"), Mapping) else None
    )
    if not structure_path_value or not topology_path_value or expected_structure_sha is None or expected_topology_sha is None:
        blockers.append({"code": "COORDINATION_BUILDER_OUTPUT_INCOMPLETE", "message": "Exact extxyz and topology sidecar paths/SHA-256 values are required."})

    structure_path = Path(str(structure_path_value or "")).expanduser()
    topology_path = Path(str(topology_path_value or "")).expanduser()
    if not blockers:
        try:
            if structure_path.is_symlink() or topology_path.is_symlink():
                raise ValueError("structure and topology sidecar must be regular non-symlink files")
            structure_bytes, structure_sha = _file_bytes(structure_path)
            topology_bytes, topology_sha = _file_bytes(topology_path)
            if structure_sha != expected_structure_sha:
                raise ValueError("extxyz structure bytes differ from the exact DAG output SHA-256")
            if topology_sha != expected_topology_sha:
                raise ValueError("topology sidecar bytes differ from the exact DAG output SHA-256")
            sidecar = json.loads(topology_bytes.decode("utf-8"))
            if not isinstance(sidecar, Mapping):
                raise ValueError("topology sidecar root must be a JSON object")
            derived = sidecar.get("derived_structure")
            if not isinstance(derived, Mapping) or derived.get("sha256") != structure_sha:
                raise ValueError("topology sidecar does not bind the exact extxyz bytes")
            hashes.update({"builder_structure": structure_sha, "topology_sidecar": topology_sha})
            _check(checks, violations, "structure_and_sidecar_sha256", True,
                   "extxyz and topology sidecar bytes were independently reopened and hashed.",
                   observed={"structure": structure_sha, "topology_sidecar": topology_sha})
        except Exception as exc:
            violations.append({"code": "COORDINATION_OUTPUT_READBACK_FAILED", "message": str(exc)})
            sidecar = {}
    else:
        sidecar = {}

    input_rows = input_records.get("source_artifact_refs") if isinstance(input_records, Mapping) else None
    if not isinstance(input_rows, list) or not input_rows:
        blockers.append({"code": "COORDINATION_SOURCE_ARTIFACT_INPUTS_MISSING", "message": "Every source FragmentRecord Artifact must be reopened through the DAG external-input resolver."})
        input_rows = []
    external_by_id: dict[str, Mapping[str, Any]] = {}
    for row in input_rows:
        if not isinstance(row, Mapping):
            violations.append({"code": "COORDINATION_SOURCE_ARTIFACT_INPUT_INVALID", "message": "Resolved source Artifact input is malformed."})
            continue
        artifact_id = str(row.get("artifact_id") or row.get("source_ref") or "")
        digest = _sha(row.get("sha256"))
        source_path = Path(str(row.get("path") or "")).expanduser()
        if not artifact_id or digest is None or row.get("source_kind") != "DATA_ANALYSIS_ARTIFACT":
            violations.append({"code": "COORDINATION_SOURCE_ARTIFACT_INPUT_INVALID", "message": "Source Artifact inputs require Artifact ID, exact SHA and Data_analysis source kind."})
            continue
        if source_path.is_symlink():
            violations.append({"code": "COORDINATION_SOURCE_ARTIFACT_SYMLINK", "message": f"Source Artifact {artifact_id!r} resolved to a symlink."})
            continue
        try:
            raw, actual = _file_bytes(source_path)
            if actual != digest:
                raise ValueError("resolved source Artifact bytes do not match the registered ObjectRef SHA-256")
        except Exception as exc:
            violations.append({"code": "COORDINATION_SOURCE_ARTIFACT_READBACK_FAILED", "message": f"{artifact_id}: {exc}"})
            continue
        external_by_id[artifact_id] = row
        source_ids.append(artifact_id)
        hashes[f"source:{artifact_id}"] = actual

    fragment_by_id: dict[str, Mapping[str, Any]] = {}
    fragment_artifact_ids: set[str] = set()
    evidence_by_id = {
        str(item.get("evidence_id")): dict(item)
        for item in (recipe.get("source_evidence_refs") or [])
        if isinstance(item, Mapping) and item.get("evidence_id")
    }
    for index, fragment in enumerate(fragment_records if isinstance(fragment_records, list) else []):
        if not isinstance(fragment, Mapping) or fragment.get("schema_version") != "fragment_record/1.0.0":
            violations.append({"code": "FRAGMENT_RECORD_SCHEMA_INVALID", "message": f"FragmentRecord[{index}] must use fragment_record/1.0.0."})
            continue
        fragment_id = str(fragment.get("fragment_id") or "")
        if not fragment_id or fragment_id in fragment_by_id:
            violations.append({"code": "FRAGMENT_RECORD_ID_INVALID", "message": f"FragmentRecord[{index}] has a missing or duplicate ID."})
            continue
        source = fragment.get("source_artifact_ref", fragment.get("source"))
        artifact_id = str(source.get("artifact_id") or source.get("object_id") or "") if isinstance(source, Mapping) else ""
        artifact_sha = _sha(source.get("sha256") or source.get("artifact_sha256")) if isinstance(source, Mapping) else None
        input_ref = external_by_id.get(artifact_id)
        if input_ref is None or input_ref.get("sha256") != artifact_sha:
            violations.append({"code": "FRAGMENT_RECORD_SOURCE_ARTIFACT_UNVERIFIED", "message": f"FragmentRecord {fragment_id!r} does not resolve unchanged to a reopened source Artifact."})
            continue
        evidence = fragment.get("evidence_ref")
        evidence_id = str(evidence.get("evidence_id") or "") if isinstance(evidence, Mapping) else ""
        if not evidence_id or evidence_by_id.get(evidence_id) != dict(evidence):
            violations.append({"code": "FRAGMENT_RECORD_EVIDENCE_UNVERIFIED", "message": f"FragmentRecord {fragment_id!r} EvidenceRef is not bound unchanged to the ModelRecipe."})
            continue
        atoms = fragment.get("atoms")
        atom_ids = fragment.get("atom_ids")
        declared_ids = [str(atom.get("source_atom_id") or "") for atom in atoms if isinstance(atom, Mapping)] if isinstance(atoms, list) else []
        if (
            not isinstance(atoms, list) or not isinstance(atom_ids, list)
            or not declared_ids or len(declared_ids) != len(atoms)
            or declared_ids != [str(value) for value in atom_ids]
            or len(set(declared_ids)) != len(declared_ids)
        ):
            violations.append({"code": "FRAGMENT_RECORD_ATOM_ORDER_INVALID", "message": f"FragmentRecord {fragment_id!r} atom IDs do not exactly preserve atom record order."})
            continue
        fragment_by_id[fragment_id] = fragment
        fragment_artifact_ids.add(artifact_id)

    builder_provenance = _mapping(sidecar.get("provider"))
    atom_map = sidecar.get("source_atom_mapping")
    if not isinstance(atom_map, list) or not atom_map:
        violations.append({"code": "COORDINATION_ATOM_MAPPING_MISSING", "message": "Topology sidecar has no source_atom_mapping array."})
        atom_map = []
    mapped_by_block: dict[str, dict[str, Mapping[str, Any]]] = {}
    for atom in atom_map:
        if not isinstance(atom, Mapping):
            violations.append({"code": "COORDINATION_ATOM_MAPPING_INVALID", "message": "Source atom mapping record must be an object."})
            continue
        block_id = str(atom.get("building_block_id") or "")
        source_atom_id = str(atom.get("source_atom_id") or "")
        output_atom_id = str(atom.get("output_atom_id") or "")
        if not block_id or not source_atom_id or not output_atom_id:
            violations.append({"code": "COORDINATION_ATOM_MAPPING_INVALID", "message": "Source atom mapping requires building block, source atom and output atom identities."})
            continue
        mapped_by_block.setdefault(block_id, {})[source_atom_id] = atom

    for fragment_id, fragment in fragment_by_id.items():
        rows = mapped_by_block.get(fragment_id, {})
        expected_atoms = {
            str(atom.get("source_atom_id")): str(atom.get("element") or "")
            for atom in fragment.get("atoms") or [] if isinstance(atom, Mapping)
        }
        observed_atoms = {
            source_id: str(item.get("element") or "")
            for source_id, item in rows.items()
        }
        if observed_atoms != expected_atoms:
            violations.append({"code": "COORDINATION_FRAGMENT_ATOM_LINEAGE_MISMATCH", "message": f"Built atom mapping for FragmentRecord {fragment_id!r} does not preserve every source atom and element."})
    if fragment_by_id:
        _check(checks, violations, "fragment_record_source_atom_lineage", not any(
            item.get("code") == "COORDINATION_FRAGMENT_ATOM_LINEAGE_MISMATCH" for item in violations
        ), "Every source FragmentRecord atom is mapped exactly once to the built atom identity.")

    topology = _mapping(sidecar.get("coordination_graph"))
    topology_edges = topology.get("edges")
    expected_topology = _mapping(coordination_recipe.get("topology"))
    expected_edges = expected_topology.get("edges")
    if not isinstance(topology_edges, list) or not isinstance(expected_edges, list) or not expected_edges:
        violations.append({"code": "COORDINATION_TOPOLOGY_MISSING", "message": "Both source recipe edges and Builder topology sidecar edges are required."})
    else:
        expected_edge_keys = {
            (
                int(item.get("metal_vertex_id")),
                int(item.get("ligand_vertex_id")),
                int(item.get("donor_atom_local_id")),
            )
            for item in expected_edges if isinstance(item, Mapping)
        }
        observed_edge_keys = {
            (
                int(item.get("metal_vertex_id")),
                int(item.get("ligand_vertex_id")),
                int(item.get("ligand_donor_local_atom_id")),
            )
            for item in topology_edges if isinstance(item, Mapping)
        }
        if len(expected_edge_keys) != len(expected_edges) or observed_edge_keys != expected_edge_keys:
            violations.append({"code": "COORDINATION_TOPOLOGY_MISMATCH", "message": "Independently reopened STK coordination edges differ from source recipe topology."})
        else:
            _check(checks, violations, "explicit_coordination_topology", True,
                   "Builder coordination graph exactly matches the source recipe coordination edges.",
                   observed=sorted(observed_edge_keys))

    symbols = []
    positions = None
    atom_ids = []
    try:
        from ase.io import read as ase_read
        atoms = ase_read(str(structure_path), format="extxyz", index=0)
        symbols = [str(value) for value in atoms.get_chemical_symbols()]
        positions = atoms.get_positions()
        atom_ids = [str(value) for value in atoms.arrays["atom_id"].tolist()]
        if len(atom_ids) != len(symbols) or len(set(atom_ids)) != len(atom_ids) or any(not value for value in atom_ids):
            raise ValueError("extxyz atom_id values are missing or duplicated")
        if not all(math.isfinite(float(value)) for row in positions for value in row):
            raise ValueError("extxyz coordinates contain non-finite values")
        if atoms.pbc.tolist() != [False, False, False]:
            raise ValueError("coordination-complex structure must retain PBC=false")
        if len(atom_ids) != len(atom_map):
            raise ValueError("extxyz atom count differs from sidecar source atom mapping length")
        observed_output_ids = {str(item.get("output_atom_id")) for item in atom_map if isinstance(item, Mapping)}
        if set(atom_ids) != observed_output_ids:
            raise ValueError("extxyz atom_id array differs from sidecar output atom IDs")
    except Exception as exc:
        violations.append({"code": "COORDINATION_EXTXYZ_READBACK_FAILED", "message": str(exc)})

    composition: dict[str, int] = {}
    for symbol in symbols:
        composition[symbol] = composition.get(symbol, 0) + 1
    composition = dict(sorted(composition.items()))
    expected_composition = recipe.get("composition")
    recipe_inventory = _mapping(coordination_recipe.get("atom_inventory"))
    recipe_composition = recipe_inventory.get("element_counts")
    if composition != dict(sorted((str(key), int(value)) for key, value in _mapping(expected_composition).items())):
        violations.append({"code": "COORDINATION_STOICHIOMETRY_MISMATCH", "message": "Independently reopened extxyz element counts differ from ModelRecipe composition."})
    if composition != dict(sorted((str(key), int(value)) for key, value in _mapping(recipe_composition).items())):
        violations.append({"code": "COORDINATION_RECIPE_INVENTORY_MISMATCH", "message": "Independently reopened extxyz element counts differ from coordination recipe AtomInventory."})
    if composition and not any(item.get("code") in {"COORDINATION_STOICHIOMETRY_MISMATCH", "COORDINATION_RECIPE_INVENTORY_MISMATCH"} for item in violations):
        _check(checks, violations, "exact_element_stoichiometry", True,
               "Reopened extxyz element inventory matches both independent ModelRecipe and coordination recipe inventories.",
               observed=composition)

    mapped_charge = sum(
        int(item.get("formal_charge", 0))
        for item in atom_map if isinstance(item, Mapping)
    )
    electronic = _mapping(recipe.get("electronic_state"))
    recipe_electronic = _mapping(coordination_recipe.get("electronic_state"))
    expected_charge = electronic.get("charge")
    recipe_charge = recipe_electronic.get("total_formal_charge")
    if (
        isinstance(expected_charge, bool) or not isinstance(expected_charge, int)
        or isinstance(recipe_charge, bool) or not isinstance(recipe_charge, int)
        or mapped_charge != expected_charge or mapped_charge != recipe_charge
    ):
        violations.append({"code": "COORDINATION_FORMAL_CHARGE_MISMATCH", "message": "Recomputed atom-map formal charge differs from both ModelRecipe and coordination recipe total charge."})
    else:
        _check(checks, violations, "formal_charge_recomputed", True,
               "Formal charge was recomputed from mapped atom records and matches both declared electronic-state contracts.",
               observed=mapped_charge, expected=expected_charge)

    min_distance = parameters.get("min_interatomic_distance_angstrom")
    if isinstance(min_distance, bool) or not isinstance(min_distance, (int, float)) or not math.isfinite(float(min_distance)) or float(min_distance) <= 0:
        blockers.append({"code": "COORDINATION_STERIC_POLICY_MISSING", "message": "A positive finite, descriptor-pinned minimum interatomic distance is required."})
    elif positions is not None and len(symbols) == len(positions):
        distance_report = minimum_interatomic_distance_report(
            positions, species=symbols, atom_ids=atom_ids,
            min_interatomic_distance_angstrom=float(min_distance),
        )
        _check(
            checks, violations, "minimum_interatomic_distance_gate",
            distance_report.get("status") == "PASS",
            "All-pairs interatomic distance is independently recomputed from reopened extxyz coordinates.",
            observed=distance_report, expected={"minimum_angstrom": float(min_distance)},
        )

    candidate_sha = canonical_sha256({
        "model_recipe_id": recipe.get("recipe_id"),
        "model_recipe_sha256": canonical_sha256(recipe),
        "coordination_recipe": coordination_recipe,
        "fragment_records": fragment_records,
        "structure_sha256": expected_structure_sha,
        "topology_sidecar_sha256": expected_topology_sha,
    })
    builder_request_id = canonical_sha256({
        "operation_id": "build_explicit_coordination_complex",
        "candidate_sha256": candidate_sha,
    })
    policy = {
        "policy_id": "pipeline.coordination_complex.independent_validation/1.0.0",
        "minimum_interatomic_distance_angstrom": min_distance,
        "must_match_recipe_coordination_edges": True,
        "must_reopen_source_fragment_artifacts": True,
        "must_recompute_charge_and_stoichiometry": True,
    }
    report = _report(
        validator_id, request, checks, violations, blockers, warnings,
        input_sha256s={"candidate": candidate_sha, **hashes},
        output_sha256s={"builder_structure": expected_structure_sha, "topology_sidecar": expected_topology_sha},
        candidate_id=str(output_record.get("candidate_id") or ""),
        builder_request_id=builder_request_id,
        source_artifact_ids=sorted(set(source_ids)),
        policy=policy,
    )
    report.update({
        "builder_structure_path": str(structure_path.resolve()) if structure_path.exists() else str(structure_path),
        "topology_sidecar_path": str(topology_path.resolve()) if topology_path.exists() else str(topology_path),
        "topology_sidecar_sha256": expected_topology_sha,
        "candidate_sha256": candidate_sha,
        "builder_request_id": builder_request_id,
        "atom_count": len(symbols),
        "composition": composition,
        "formal_charge": mapped_charge,
        "minimum_interatomic_distance_angstrom": min_distance,
        "coordination_edges": list(topology_edges) if isinstance(topology_edges, list) else [],
        "source_atom_mapping": list(atom_map) if isinstance(atom_map, list) else [],
        "scientific_approval": False,
        "artifact_registration": "NOT_PERFORMED",
    })
    report.pop("report_id", None)
    report.pop("output_report_sha256", None)
    report["report_id"] = f"validation-report-{canonical_sha256(report)[:24]}"
    report["output_report_sha256"] = canonical_sha256(report)
    return _persist(report, output_dir)

def validate_structure_operation_output(
    request: Mapping[str, Any],
    *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Independently reopen and verify one generic JSON operation-result envelope.

    This is a byte/contract validator only. It does not certify chemical
    validity, geometry, topology or scientific approval. Those remain separate
    validator operations declared by the provider descriptor.
    """
    if not isinstance(request, Mapping):
        raise TypeError("request must be a Mapping")
    output_record = request.get("output_record")
    output_record = output_record if isinstance(output_record, Mapping) else {}
    path_value = request.get("structure_path") or output_record.get("path")
    path = Path(str(path_value or "")).expanduser()
    expected_sha = _sha(
        request.get("expected_structure_sha256") or output_record.get("sha256")
    )
    provenance = output_record.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    expected_operation_id = (
        request.get("expected_operation_id")
        or provenance.get("operation_id")
    )

    checks: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    warnings: list[str] = []
    payload: Mapping[str, Any] = {}
    actual_sha = None

    valid_path = bool(path_value) and not path.is_symlink() and path.is_file()
    _check(
        checks, violations, "operation_output_file_exists", valid_path,
        "operation output must be an existing regular file and must not be a symlink",
        observed=str(path) if path_value else None,
    )
    if valid_path:
        try:
            raw_bytes = path.read_bytes()
            actual_sha = hashlib.sha256(raw_bytes).hexdigest()
            _check(
                checks, violations, "operation_output_sha256",
                expected_sha is not None and actual_sha == expected_sha,
                "operation output bytes must match the exact output-record SHA-256",
                observed=actual_sha, expected=expected_sha,
            )
            decoded = json.loads(raw_bytes.decode("utf-8"))
            valid_payload = isinstance(decoded, Mapping)
            _check(
                checks, violations, "operation_output_json_mapping",
                valid_payload,
                "operation output must be a UTF-8 JSON object",
            )
            if valid_payload:
                payload = decoded
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            _check(
                checks, violations, "operation_output_readable",
                False,
                f"operation output could not be reopened as UTF-8 JSON: {type(exc).__name__}",
            )
    else:
        _check(
            checks, violations, "operation_output_readable",
            False, "operation output cannot be reopened because its path is invalid",
        )

    _check(
        checks, violations, "operation_output_schema_version",
        payload.get("schema_version") == "1.0.0",
        "operation output envelope schema_version must be 1.0.0",
        observed=payload.get("schema_version"),
        expected="1.0.0",
    )
    _check(
        checks, violations, "operation_output_adapter_id",
        provenance.get("output_adapter_id") == "json_operation_result.v1",
        "output record must declare the generic json_operation_result.v1 adapter",
        observed=provenance.get("output_adapter_id"),
        expected="json_operation_result.v1",
    )
    payload_operation = payload.get("operation_id")
    _check(
        checks, violations, "operation_output_operation_id",
        isinstance(expected_operation_id, str)
        and bool(expected_operation_id)
        and payload_operation == expected_operation_id,
        "envelope operation_id must match the runtime-owned output provenance",
        observed=payload_operation,
        expected=expected_operation_id,
    )
    operation_status = str(payload.get("operation_status") or "").upper()
    _check(
        checks, violations, "operation_output_provider_status",
        bool(operation_status)
        and operation_status not in {"FAILED", "BLOCKED", "ERROR", "NEEDS_DECISION"},
        "provider result must not report FAILED/BLOCKED/ERROR/NEEDS_DECISION",
        observed=operation_status,
    )
    nested = payload.get("payload")
    _check(
        checks, violations, "operation_output_payload_mapping",
        isinstance(nested, Mapping),
        "operation output envelope payload must be a JSON object",
    )
    nested_approval = nested.get("approval") if isinstance(nested, Mapping) else None
    approval_claim = (
        nested_approval.get("scientific_approval")
        if isinstance(nested_approval, Mapping) else
        nested.get("scientific_approval") if isinstance(nested, Mapping) else None
    )
    _check(
        checks, violations, "operation_output_not_auto_approved",
        approval_claim is not True and payload.get("scientific_approval") is not True,
        "operation output must not claim scientific approval",
        observed=approval_claim,
        expected=False,
    )

    report = _report(
        "validate_structure_operation_output",
        request,
        checks,
        violations,
        blockers,
        warnings,
        input_sha256s={"operation_output": expected_sha} if expected_sha else {},
        output_sha256s={"reopened_operation_output": actual_sha} if actual_sha else {},
        policy={
            "output_adapter_id": "json_operation_result.v1",
            "expected_operation_id": expected_operation_id,
            "schema_version": "1.0.0",
            "scope": "technical JSON/SHA/lineage verification only",
        },
    )
    report["verified_operation_id"] = expected_operation_id
    report["verified_output_sha256"] = actual_sha
    return _persist(report, output_dir)


def _docking_input_json_record(record: Mapping[str, Any], label: str) -> tuple[dict[str, Any], str]:
    path_value = record.get("path")
    expected_sha = _sha(record.get("sha256"))
    path = Path(str(path_value or "")).expanduser()
    if not path_value or path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} input must resolve to an existing regular non-symlink file")
    raw = path.read_bytes()
    observed_sha = hashlib.sha256(raw).hexdigest()
    if expected_sha is None or observed_sha != expected_sha:
        raise ValueError(f"{label} input bytes do not match their SHA-256 receipt")
    if record.get("format_id") not in {"json", "application/json", "application/vnd.pipeline.structure+json", "application/vnd.pipeline.structure-candidate-set+json", "application/vnd.pipeline.explicit-topology-graph+json"}:
        raise ValueError(f"{label} input format must be a registered JSON structure mapping")
    value = json.loads(raw.decode("utf-8"))
    pointer = record.get("value_path", "")
    if not isinstance(pointer, str):
        raise ValueError(f"{label} input value_path must be an RFC 6901 JSON Pointer")
    if pointer:
        if not pointer.startswith("/"):
            raise ValueError(f"{label} input value_path must begin with '/'")
        for raw_part in pointer[1:].split("/"):
            part = raw_part.replace("~1", "/").replace("~0", "~")
            if isinstance(value, Mapping) and part in value:
                value = value[part]
            elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                raise ValueError(f"{label} input JSON Pointer segment {part!r} is absent")
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} JSON Pointer must resolve to a StructureMapping object")
    return dict(value), observed_sha


def _docking_normalize_source(value: Mapping[str, Any], label: str) -> dict[str, Any]:
    import numpy as np

    species = value.get("species")
    if not isinstance(species, list) or not species or any(not isinstance(item, str) or not item.strip() for item in species):
        raise ValueError(f"{label}.species must be a non-empty string list")
    positions = np.asarray(value.get("positions_angstrom"), dtype=float)
    if positions.shape != (len(species), 3) or not np.isfinite(positions).all():
        raise ValueError(f"{label}.positions_angstrom must be a finite N x 3 array")
    arrays = value.get("arrays") or {}
    if not isinstance(arrays, Mapping):
        raise ValueError(f"{label}.arrays must be an object")
    normalized_arrays: dict[str, list[Any]] = {}
    for name, items in arrays.items():
        if not isinstance(items, list) or len(items) != len(species):
            raise ValueError(f"{label}.arrays.{name} must be atom-aligned")
        normalized_arrays[str(name)] = list(items)
    fragment_ids = normalized_arrays.get("fragment_id")
    if fragment_ids is None or any(not isinstance(item, str) or not item.strip() for item in fragment_ids):
        raise ValueError(f"{label} requires explicit non-empty fragment_id values")
    atom_ids = normalized_arrays.get("atom_id")
    if atom_ids is None:
        atom_ids = [f"{label}:atom-{index:06d}" for index in range(len(species))]
    if (
        not isinstance(atom_ids, list)
        or len(atom_ids) != len(species)
        or any(not isinstance(item, str) or not item.strip() for item in atom_ids)
        or len(set(atom_ids)) != len(atom_ids)
    ):
        raise ValueError(f"{label}.arrays.atom_id must contain unique non-empty strings")
    normalized_arrays["atom_id"] = list(atom_ids)
    return {
        "species": list(species),
        "positions": positions,
        "arrays": normalized_arrays,
        "cell_angstrom": value.get("cell_angstrom"),
        "periodic_boundary_conditions": value.get("periodic_boundary_conditions"),
    }


def _docking_expected_arrays(
    support: Mapping[str, Any], cluster: Mapping[str, Any]
) -> dict[str, list[Any]]:
    left_count = len(support["species"])
    right_count = len(cluster["species"])
    left_arrays = support["arrays"]
    right_arrays = cluster["arrays"]
    combined: dict[str, list[Any]] = {}
    for name in sorted(set(left_arrays) | set(right_arrays)):
        left = left_arrays.get(name, [None] * left_count)
        right = right_arrays.get(name, [None] * right_count)
        combined[name] = list(left) + list(right)
    original_roles = combined.get("role")
    if original_roles is not None and any(item is not None for item in original_roles):
        combined["source_role"] = list(original_roles)
    combined["role"] = ["support"] * left_count + ["cluster"] * right_count
    atom_ids = combined["atom_id"]
    if any(item is None or not str(item).strip() for item in atom_ids) or len(set(map(str, atom_ids))) != len(atom_ids):
        raise ValueError("source atom_id values are missing or not globally unique")
    combined["atom_id"] = [str(item) for item in atom_ids]
    return combined


def _docking_selector_matches(
    selector: str, source: Mapping[str, Any], index: int, role: str
) -> bool:
    species = source["species"][index]
    arrays = source["arrays"]
    raw = selector.strip()
    if ":" in raw:
        field, expected = raw.split(":", 1)
    elif "=" in raw:
        field, expected = raw.split("=", 1)
    else:
        field, expected = "any", raw
    if field == "role":
        return role == expected
    if field in {"element", "species"}:
        return species == expected
    if field == "fragment_id":
        values = arrays.get("fragment_id", [])
        return index < len(values) and str(values[index]) == expected
    if field == "any":
        fragment = arrays.get("fragment_id", [])
        return expected in {species, role, str(fragment[index]) if index < len(fragment) else ""}
    values = arrays.get(field)
    if isinstance(values, list) and len(values) > index:
        return str(values[index]) == expected
    raise ValueError(f"unsupported atom-pair selector {selector!r}")


def validate_docked_candidate_set(
    request: Mapping[str, Any],
    *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Recompute rigid-docking output geometry against SHA-pinned source structures.

    This verifies rigid-body and explicit distance constraints only. It does not
    infer chemical bonds, assess adsorption chemistry, optimize structures or
    approve candidates.
    """
    import numpy as np

    if not isinstance(request, Mapping):
        raise TypeError("request must be a Mapping")
    output_record = request.get("output_record")
    output_record = output_record if isinstance(output_record, Mapping) else {}
    input_records = request.get("input_records")
    input_records = input_records if isinstance(input_records, Mapping) else {}
    checks: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    warnings: list[str] = []
    input_sha256s: dict[str, str] = {}
    output_sha256s: dict[str, str] = {}

    output_path_value = request.get("structure_path") or output_record.get("path")
    output_path = Path(str(output_path_value or "")).expanduser()
    expected_output_sha = _sha(
        request.get("expected_structure_sha256") or output_record.get("sha256")
    )
    output_payload: Mapping[str, Any] = {}
    actual_output_sha = None
    output_valid = bool(output_path_value) and not output_path.is_symlink() and output_path.is_file()
    _check(
        checks, violations, "docked_candidate_output_file",
        output_valid,
        "docked candidate set must be an existing regular non-symlink file",
    )
    if output_valid:
        raw = output_path.read_bytes()
        actual_output_sha = hashlib.sha256(raw).hexdigest()
        output_sha_ok = expected_output_sha is not None and actual_output_sha == expected_output_sha
        _check(
            checks, violations, "docked_candidate_output_sha256",
            output_sha_ok,
            "docked candidate output bytes must match the typed-output SHA receipt",
            observed=actual_output_sha,
            expected=expected_output_sha,
        )
        output_sha256s["docked_candidate_set"] = actual_output_sha
        try:
            decoded = json.loads(raw.decode("utf-8"))
            if isinstance(decoded, Mapping):
                output_payload = decoded
            else:
                raise ValueError("output envelope must be a JSON object")
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            _check(
                checks, violations, "docked_candidate_output_json",
                False,
                f"docked candidate output is not a valid JSON object: {type(exc).__name__}",
            )
    else:
        _check(checks, violations, "docked_candidate_output_json", False, "docked candidate output cannot be reopened")

    provenance = output_record.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    expected_adapter = provenance.get("output_adapter_id")
    _check(
        checks, violations, "docked_candidate_output_adapter",
        expected_adapter == "json_operation_result.v1"
        and output_payload.get("schema_version") == "1.0.0",
        "docked candidate output must use the versioned generic JSON output adapter",
    )
    _check(
        checks, violations, "docked_candidate_operation_identity",
        output_payload.get("operation_id") == "dock_finite_cluster_on_support"
        and provenance.get("operation_id") == "dock_finite_cluster_on_support",
        "output and runtime receipt must identify dock_finite_cluster_on_support",
        observed=output_payload.get("operation_id"),
        expected="dock_finite_cluster_on_support",
    )
    _check(
        checks, violations, "docked_candidate_operation_status",
        output_payload.get("operation_status") in {
            "CANDIDATES_READY_FOR_REVIEW", "PARTIAL_CANDIDATES",
        },
        "docking provider status must indicate a non-failed candidate set",
        observed=output_payload.get("operation_status"),
    )
    _check(
        checks, violations, "docked_candidate_not_approved",
        output_payload.get("scientific_approval") is False,
        "rigid docking output must remain explicitly unapproved",
    )
    nested_approval = (
        output_payload.get("payload", {}).get("approval")
        if isinstance(output_payload.get("payload"), Mapping) else None
    )
    _check(
        checks, violations, "docked_candidate_payload_not_approved",
        isinstance(nested_approval, Mapping)
        and nested_approval.get("scientific_approval") is False
        and nested_approval.get("production_ready") is False,
        "provider payload must retain the explicit review-only and no-approval state",
    )
    payload = output_payload.get("payload")
    if not isinstance(payload, Mapping):
        payload = {}
    _check(
        checks, violations, "docked_candidate_payload_mapping",
        isinstance(output_payload.get("payload"), Mapping),
        "docked candidate payload must be an object",
    )

    source_values: dict[str, dict[str, Any]] = {}
    for input_name in ("support_structure", "cluster_structure"):
        record = input_records.get(input_name)
        if not isinstance(record, Mapping):
            _check(
                checks, violations, f"docked_candidate_{input_name}_receipt",
                False,
                f"{input_name} must be supplied as a SHA-bound DAG input record",
            )
            continue
        try:
            mapping, digest = _docking_input_json_record(record, input_name)
            source_values[input_name] = _docking_normalize_source(mapping, input_name)
            input_sha256s[input_name] = digest
            _check(
                checks, violations, f"docked_candidate_{input_name}_sha256",
                True,
                f"{input_name} was reopened and matched its exact DAG input SHA",
                observed=digest,
            )
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
            _check(
                checks, violations, f"docked_candidate_{input_name}_readback",
                False,
                f"{input_name} could not be independently reopened: {type(exc).__name__}: {exc}",
            )

    source_input_sha_receipt = provenance.get("source_input_sha256s")
    source_input_sha_receipt = source_input_sha_receipt if isinstance(source_input_sha_receipt, Mapping) else {}
    for source_name in ("support_structure", "cluster_structure"):
        _check(
            checks, violations, f"docked_candidate_{source_name}_runtime_sha256",
            source_input_sha_receipt.get(source_name) == input_sha256s.get(source_name),
            f"runtime output receipt must bind the exact {source_name} input SHA",
            observed=source_input_sha_receipt.get(source_name),
            expected=input_sha256s.get(source_name),
        )

    expected_parameters = output_payload.get("expected_parameters")
    expected_parameters = expected_parameters if isinstance(expected_parameters, Mapping) else {}
    parameter_sha = _sha(provenance.get("verification_parameters_sha256"))
    expected_parameter_sha = hashlib.sha256(
        canonical_json(dict(expected_parameters)).encode("utf-8")
    ).hexdigest()
    _check(
        checks, violations, "docked_candidate_verification_parameters_sha256",
        parameter_sha is not None and parameter_sha == expected_parameter_sha,
        "operation verification parameters must match their runtime-owned SHA-256 receipt",
        observed=parameter_sha,
        expected=expected_parameter_sha,
    )
    expected_range = expected_parameters.get("distance_range_angstrom")
    rules = expected_parameters.get("forbidden_pair_min_distance") or []
    global_minimum = expected_parameters.get("minimum_interfragment_distance_angstrom", 0.8)
    requested_count = expected_parameters.get("n_candidates")
    payload_parameters = payload.get("parameters")
    payload_parameters = payload_parameters if isinstance(payload_parameters, Mapping) else {}

    for name in ("distance_range_angstrom", "forbidden_pair_min_distance", "minimum_interfragment_distance_angstrom", "random_seed"):
        if name in expected_parameters:
            _check(
                checks, violations, f"docked_candidate_parameter_{name}",
                payload_parameters.get(name) == expected_parameters[name],
                f"provider-reported {name} must equal the operation parameters dispatched by the DAG",
                observed=payload_parameters.get(name),
                expected=expected_parameters[name],
            )
    if "distance_range_angstrom" not in expected_parameters:
        expected_range = payload_parameters.get("distance_range_angstrom")
    if "forbidden_pair_min_distance" not in expected_parameters:
        rules = payload_parameters.get("forbidden_pair_min_distance") or []
    if "minimum_interfragment_distance_angstrom" not in expected_parameters:
        global_minimum = payload_parameters.get("minimum_interfragment_distance_angstrom", 0.8)
    if requested_count is None:
        requested_count = payload.get("requested_candidate_count")

    candidates = payload.get("candidates")
    if not isinstance(candidates, list):
        candidates = []
    candidate_ids = [
        item.get("candidate_id") for item in candidates if isinstance(item, Mapping)
    ]
    count_ok = (
        isinstance(payload.get("candidate_count"), int)
        and not isinstance(payload.get("candidate_count"), bool)
        and payload.get("candidate_count") == len(candidates)
        and len(candidate_ids) == len(candidates)
        and all(isinstance(item, str) and bool(item) for item in candidate_ids)
        and len(set(candidate_ids)) == len(candidate_ids)
    )
    _check(
        checks, violations, "docked_candidate_count_and_ids",
        count_ok,
        "candidate_count and unique candidate identifiers must match the candidates array",
    )
    if requested_count is not None:
        _check(
            checks, violations, "docked_candidate_requested_count",
            isinstance(requested_count, int)
            and not isinstance(requested_count, bool)
            and requested_count >= len(candidates)
            and len(candidates) > 0
            and payload.get("requested_candidate_count") == requested_count,
            "provider requested/accepted candidate counts must match the DAG parameters",
            observed={
                "requested": payload.get("requested_candidate_count"),
                "accepted": len(candidates),
            },
            expected={"requested": requested_count, "accepted_max": requested_count},
        )

    if set(source_values) == {"support_structure", "cluster_structure"}:
        support = source_values["support_structure"]
        cluster = source_values["cluster_structure"]
        expected_arrays = _docking_expected_arrays(support, cluster)
        support_count = len(support["species"])
        cluster_count = len(cluster["species"])
        expected_species = support["species"] + cluster["species"]
        support_positions = support["positions"]
        cluster_positions = cluster["positions"]
        source_internal = np.linalg.norm(
            cluster_positions[:, None, :] - cluster_positions[None, :, :], axis=2
        )
        candidate_checks = []
        for index, candidate in enumerate(candidates):
            valid_candidate = isinstance(candidate, Mapping) and isinstance(candidate.get("structure"), Mapping)
            if not valid_candidate:
                candidate_checks.append(False)
                continue
            structure = candidate["structure"]
            species = structure.get("species")
            arrays = structure.get("arrays")
            positions = np.asarray(structure.get("positions_angstrom"), dtype=float)
            expected_cell = support.get("cell_angstrom")
            if expected_cell is None:
                expected_cell = [[0.0, 0.0, 0.0] for _ in range(3)]
            observed_cell = structure.get("cell_angstrom")
            cell_ok = (
                observed_cell is not None
                and np.asarray(expected_cell, dtype=float).shape == (3, 3)
                and np.asarray(observed_cell, dtype=float).shape == (3, 3)
                and bool(np.allclose(
                    np.asarray(observed_cell, dtype=float),
                    np.asarray(expected_cell, dtype=float),
                    rtol=0.0, atol=1.0e-10,
                ))
            )
            pbc_ok = structure.get("periodic_boundary_conditions", [False, False, False]) == (
                support.get("periodic_boundary_conditions") or [False, False, False]
            )
            shape_ok = (
                isinstance(species, list)
                and species == expected_species
                and isinstance(arrays, Mapping)
                and structure.get("atom_count") == support_count + cluster_count
                and positions.shape == (support_count + cluster_count, 3)
                and bool(np.isfinite(positions).all())
                and cell_ok and pbc_ok
            )
            if not shape_ok:
                candidate_checks.append(False)
                continue
            arrays_ok = dict(arrays) == expected_arrays
            support_ok = bool(np.allclose(
                positions[:support_count], support_positions, rtol=0.0, atol=1.0e-8
            ))
            candidate_cluster = positions[support_count:]
            candidate_internal = np.linalg.norm(
                candidate_cluster[:, None, :] - candidate_cluster[None, :, :], axis=2
            )
            rigid_ok = bool(np.allclose(
                candidate_internal, source_internal, rtol=0.0, atol=1.0e-6
            ))
            separation = float(np.linalg.norm(
                positions[:support_count].mean(axis=0)
                - candidate_cluster.mean(axis=0)
            ))
            reported_separation = candidate.get("center_separation_angstrom")
            range_ok = (
                isinstance(expected_range, (list, tuple))
                and len(expected_range) == 2
                and all(isinstance(item, (int, float)) and not isinstance(item, bool) for item in expected_range)
                and float(expected_range[0]) < separation < float(expected_range[1]) + 1.0e-10
            )
            reported_ok = (
                isinstance(reported_separation, (int, float))
                and not isinstance(reported_separation, bool)
                and math.isfinite(float(reported_separation))
                and math.isclose(float(reported_separation), separation, rel_tol=0.0, abs_tol=1.0e-8)
            )
            pair_rules_ok = True
            try:
                global_threshold = float(global_minimum) if global_minimum is not None else None
                if global_threshold is not None and (
                    not math.isfinite(global_threshold) or global_threshold <= 0
                ):
                    raise ValueError("minimum interfragment distance must be finite and positive")
                support_roles = ["support"] * support_count
                cluster_roles = ["cluster"] * cluster_count
                for i in range(support_count):
                    for j in range(cluster_count):
                        distance = float(np.linalg.norm(support_positions[i] - candidate_cluster[j]))
                        if global_threshold is not None and distance < global_threshold - 1.0e-10:
                            pair_rules_ok = False
                        for rule in rules:
                            if not isinstance(rule, Mapping):
                                raise ValueError("forbidden pair rules must be objects")
                            group_a, group_b = rule.get("group_a"), rule.get("group_b")
                            minimum = rule.get("min_angstrom")
                            if (
                                not isinstance(group_a, str) or not isinstance(group_b, str)
                                or isinstance(minimum, bool) or not isinstance(minimum, (int, float))
                                or not math.isfinite(float(minimum)) or float(minimum) <= 0
                            ):
                                raise ValueError("forbidden pair rule is missing selectors or a positive minimum")
                            direct = (
                                _docking_selector_matches(group_a, support, i, "support")
                                and _docking_selector_matches(group_b, cluster, j, "cluster")
                            )
                            reverse = (
                                _docking_selector_matches(group_b, support, i, "support")
                                and _docking_selector_matches(group_a, cluster, j, "cluster")
                            )
                            if (direct or reverse) and distance < float(minimum) - 1.0e-10:
                                pair_rules_ok = False
            except (TypeError, ValueError):
                pair_rules_ok = False
            candidate_passes = (
                arrays_ok and support_ok and rigid_ok and range_ok
                and reported_ok and pair_rules_ok
                and candidate.get("forbidden_pair_constraints_passed") is True
                and candidate.get("energy_ev") is None
                and candidate.get("topology_preserved") is None
                and candidate.get("status") == "UNAPPROVED_REVIEW_ONLY"
            )
            candidate_checks.append(candidate_passes)
        _check(
            checks, violations, "docked_candidate_independent_geometry",
            len(candidate_checks) == len(candidates) and all(candidate_checks) and bool(candidates),
            "every candidate must preserve exact support bytes, source atom identity, rigid cluster geometry, requested separation and all forbidden-pair distances",
            observed=candidate_checks,
            expected=True,
        )
    else:
        _check(
            checks, violations, "docked_candidate_sources_available",
            False,
            "both source StructureMappings must be independently resolved before candidate geometry can be assessed",
        )

    report = _report(
        "validate_docked_candidate_set",
        request,
        checks,
        violations,
        blockers,
        warnings,
        input_sha256s=input_sha256s,
        output_sha256s=output_sha256s,
        policy={
            "validator_scope": "rigid-body placement, source identity, center separation and explicit interfragment distance constraints only",
            "bond_inference": "NOT_PERFORMED",
            "chemical_adsorption_validation": "NOT_PERFORMED",
            "scientific_approval": False,
        },
    )
    report["verified_candidate_count"] = len(candidates)
    report["scientific_approval"] = False
    return _persist(report, output_dir)


def _pre_relax_scope_mask(structure: Mapping[str, Any], scope: Any) -> list[bool]:
    count = len(structure["species"])
    if scope is None:
        return [True] * count
    if not isinstance(scope, Mapping):
        raise ValueError("topology.scope must be an object")
    mask = [True] * count
    for field in ("role", "fragment_id"):
        accepted = scope.get(field)
        if accepted is None:
            continue
        if not isinstance(accepted, list) or not accepted:
            raise ValueError(f"topology.scope.{field} must be a non-empty list")
        values = structure["arrays"].get(field)
        if not isinstance(values, list) or len(values) != count:
            raise ValueError(f"topology.scope requires atom-aligned arrays.{field}")
        allowed = {str(item) for item in accepted}
        mask = [keep and str(values[index]) in allowed for index, keep in enumerate(mask)]
    return mask


def _pre_relax_pair_cutoff(cutoffs: Mapping[str, Any], left: str, right: str) -> float | None:
    key = "-".join(sorted((left, right)))
    raw = cutoffs.get(key, cutoffs.get("default"))
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)) or float(raw) <= 0:
        raise ValueError(f"new_bond_cutoffs_angstrom.{key} must be finite and positive")
    return float(raw)


def _pre_relax_topology_report(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    topology: Mapping[str, Any],
    *,
    bond_stretch_factor: float,
    bond_tolerance_angstrom: float,
) -> dict[str, Any]:
    bonds = topology.get("bonds")
    cutoffs = topology.get("new_bond_cutoffs_angstrom")
    if not isinstance(bonds, list) or not isinstance(cutoffs, Mapping) or not cutoffs:
        raise ValueError("topology requires explicit bonds and non-empty new_bond_cutoffs_angstrom")
    before_ids = before["arrays"].get("atom_id")
    after_ids = after["arrays"].get("atom_id")
    if before_ids != after_ids:
        return {
            "topology_preserved": False,
            "reason": "atom_id order changed during relaxation",
            "broken_bonds": [],
            "unexpected_bonds": [],
        }
    import numpy as np
    before_positions = before["positions"]
    after_positions = after["positions"]
    ids = {str(atom_id): index for index, atom_id in enumerate(before_ids)}
    scope_mask = _pre_relax_scope_mask(before, topology.get("scope"))
    expected_pairs: set[tuple[int, int]] = set()
    broken: list[dict[str, Any]] = []
    for bond_index, bond in enumerate(bonds):
        if not isinstance(bond, Mapping):
            raise ValueError(f"topology.bonds[{bond_index}] must be an object")
        atom_a = bond.get("atom1_id")
        atom_b = bond.get("atom2_id")
        if atom_a not in ids or atom_b not in ids or atom_a == atom_b:
            raise ValueError(f"topology.bonds[{bond_index}] references unknown or identical atom IDs")
        left, right = ids[str(atom_a)], ids[str(atom_b)]
        if not (scope_mask[left] and scope_mask[right]):
            continue
        pair = tuple(sorted((left, right)))
        if pair in expected_pairs:
            raise ValueError(f"topology contains duplicate bond {atom_a!r}--{atom_b!r}")
        expected_pairs.add(pair)
        before_distance = float(np.linalg.norm(before_positions[left] - before_positions[right]))
        after_distance = float(np.linalg.norm(after_positions[left] - after_positions[right]))
        distance_range = bond.get("distance_range_angstrom")
        if distance_range is not None:
            if not isinstance(distance_range, list) or len(distance_range) != 2:
                raise ValueError(f"topology.bonds[{bond_index}].distance_range_angstrom must be [min, max]")
            lower, upper = distance_range
            if any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(float(item)) or float(item) <= 0 for item in (lower, upper)) or float(lower) > float(upper):
                raise ValueError(f"topology.bonds[{bond_index}].distance_range_angstrom is invalid")
            lower, upper = float(lower), float(upper)
        else:
            lower = max(0.1, before_distance / bond_stretch_factor - bond_tolerance_angstrom)
            upper = before_distance * bond_stretch_factor + bond_tolerance_angstrom
        if after_distance < lower or after_distance > upper:
            broken.append({
                "atom1_id": str(atom_a),
                "atom2_id": str(atom_b),
                "before_distance_angstrom": before_distance,
                "after_distance_angstrom": after_distance,
                "allowed_range_angstrom": [lower, upper],
            })
    unexpected: list[dict[str, Any]] = []
    species = before["species"]
    mobile_ids = {str(item) for item in topology.get("mobile_proton_atom_ids", [])}
    for left in range(len(species)):
        if not scope_mask[left]:
            continue
        for right in range(left + 1, len(species)):
            if not scope_mask[right] or (left, right) in expected_pairs:
                continue
            cutoff = _pre_relax_pair_cutoff(cutoffs, str(species[left]), str(species[right]))
            if cutoff is None:
                continue
            distance = float(np.linalg.norm(after_positions[left] - after_positions[right]))
            if distance < cutoff:
                unexpected.append({
                    "atom1_id": str(before_ids[left]),
                    "atom2_id": str(before_ids[right]),
                    "distance_angstrom": distance,
                    "new_bond_cutoff_angstrom": cutoff,
                    "proton_transfer_suspected": bool({str(before_ids[left]), str(before_ids[right])} & mobile_ids),
                })
    return {
        "topology_preserved": not broken and not unexpected,
        "expected_bond_count": len(expected_pairs),
        "broken_bonds": broken,
        "unexpected_bonds": unexpected,
        "proton_transfer_suspected": any(item["proton_transfer_suspected"] for item in unexpected),
        "new_bond_detection": "ELEMENT_PAIR_CUTOFFS",
    }


def _pre_relax_aligned_rmsd(left: Any, right: Any) -> float:
    import numpy as np
    a = np.asarray(left, dtype=float)
    b = np.asarray(right, dtype=float)
    if a.shape != b.shape or a.ndim != 2 or a.shape[1] != 3:
        return math.inf
    a0, b0 = a - a.mean(axis=0), b - b.mean(axis=0)
    u, _singular, vt = np.linalg.svd(a0.T @ b0)
    correction = np.eye(3)
    correction[2, 2] = 1.0 if np.linalg.det(u @ vt) >= 0 else -1.0
    delta = a0 @ (u @ correction @ vt) - b0
    return float(np.sqrt(np.mean(np.sum(delta * delta, axis=1))))


def _pre_relax_coordination_fingerprint(structure: Mapping[str, Any], cutoff: float) -> str:
    import numpy as np
    positions = structure["positions"]
    roles = structure["arrays"].get("role", [""] * len(positions))
    fragments = structure["arrays"].get("fragment_id", [""] * len(positions))
    grouped: dict[tuple[str, str, str, str], int] = {}
    for left in range(len(positions)):
        for right in range(left + 1, len(positions)):
            if str(roles[left]) == str(roles[right]):
                continue
            if float(np.linalg.norm(positions[left] - positions[right])) > cutoff:
                continue
            a, b = sorted(((str(roles[left]), str(fragments[left])), (str(roles[right]), str(fragments[right]))))
            key = (a[0], a[1], b[0], b[1])
            grouped[key] = grouped.get(key, 0) + 1
    return canonical_sha256([[*key, value] for key, value in sorted(grouped.items())])


def validate_topology_preservation_report(
    request: Mapping[str, Any],
    *,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Independently recompute topology and force gates for pre-relaxed candidates.

    The validator reopens the source candidate set and explicit topology graph,
    then re-evaluates every output candidate. It does not trust the provider's
    topology_preserved flags or report summaries, does not validate MLIP model
    weights/physics, and does not approve or register the structures.
    """
    import numpy as np
    if not isinstance(request, Mapping):
        raise TypeError("request must be a Mapping")
    output_record = request.get("output_record")
    output_record = output_record if isinstance(output_record, Mapping) else {}
    input_records = request.get("input_records")
    input_records = input_records if isinstance(input_records, Mapping) else {}
    checks: list[dict[str, Any]] = []
    violations: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    warnings: list[str] = []
    input_sha256s: dict[str, str] = {}
    output_sha256s: dict[str, str] = {}

    output_path_value = request.get("structure_path") or output_record.get("path")
    output_path = Path(str(output_path_value or "")).expanduser()
    expected_output_sha = _sha(request.get("expected_structure_sha256") or output_record.get("sha256"))
    output_absolute = Path(output_path.anchor) if output_path.anchor else Path()
    output_parts = output_path.parts[1:] if output_path.anchor else output_path.parts
    output_has_symlink = False
    for part in output_parts:
        output_absolute = output_absolute / part
        output_has_symlink = output_has_symlink or output_absolute.is_symlink()
    output_valid = bool(output_path_value) and not output_has_symlink and output_path.is_file()
    _check(checks, violations, "pre_relax_output_file", output_valid, "pre-relax result must be a regular non-symlink file")
    output_payload: Mapping[str, Any] = {}
    actual_output_sha = None
    if output_valid:
        raw = output_path.read_bytes()
        actual_output_sha = hashlib.sha256(raw).hexdigest()
        _check(
            checks, violations, "pre_relax_output_sha256",
            expected_output_sha is not None and actual_output_sha == expected_output_sha,
            "pre-relax result bytes must match the immutable typed-output SHA",
            observed=actual_output_sha, expected=expected_output_sha,
        )
        output_sha256s["filtered_candidate_set"] = actual_output_sha
        try:
            decoded = json.loads(raw.decode("utf-8"))
            if not isinstance(decoded, Mapping):
                raise ValueError("output envelope must be a JSON object")
            output_payload = decoded
        except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
            _check(checks, violations, "pre_relax_output_json", False, f"pre-relax output cannot be reopened: {type(exc).__name__}")
    else:
        _check(checks, violations, "pre_relax_output_json", False, "pre-relax result file cannot be reopened")

    provenance = output_record.get("provenance")
    provenance = provenance if isinstance(provenance, Mapping) else {}
    _check(
        checks, violations, "pre_relax_output_adapter",
        provenance.get("output_adapter_id") == "json_operation_result.v1"
        and output_payload.get("schema_version") == "1.0.0",
        "pre-relax result must use the versioned JSON result adapter",
    )
    _check(
        checks, violations, "pre_relax_operation_identity",
        output_payload.get("operation_id") == "pre_relax_and_filter_candidates"
        and provenance.get("operation_id") == "pre_relax_and_filter_candidates",
        "output and runtime receipt must identify pre_relax_and_filter_candidates",
    )
    operation_status = output_payload.get("operation_status")
    _check(
        checks, violations, "pre_relax_operation_status",
        operation_status in {"CANDIDATES_FILTERED_REVIEW_ONLY", "ALL_CANDIDATES_REJECTED", "NO_CANDIDATES"},
        "pre-relax provider status must be a recognized non-failed review status",
        observed=operation_status,
    )
    _check(
        checks, violations, "pre_relax_not_approved",
        output_payload.get("scientific_approval") is False,
        "pre-relax adapter must never claim scientific approval",
    )
    payload = output_payload.get("payload")
    if not isinstance(payload, Mapping):
        payload = {}
    _check(checks, violations, "pre_relax_payload_mapping", isinstance(output_payload.get("payload"), Mapping), "pre-relax payload must be an object")
    approval = payload.get("approval")
    _check(
        checks, violations, "pre_relax_payload_not_approved",
        isinstance(approval, Mapping)
        and approval.get("scientific_approval") is False
        and approval.get("production_ready") is False,
        "provider payload must remain explicitly review-only",
    )

    source_payloads: dict[str, Any] = {}
    for input_name in ("candidate_set", "topology"):
        record = input_records.get(input_name)
        if not isinstance(record, Mapping):
            _check(checks, violations, f"pre_relax_{input_name}_receipt", False, f"{input_name} requires a SHA-bound DAG source record")
            continue
        try:
            value, digest = _docking_input_json_record(record, input_name)
            source_payloads[input_name] = value
            input_sha256s[input_name] = digest
            _check(checks, violations, f"pre_relax_{input_name}_readback", True, f"{input_name} was reopened and matched its exact SHA")
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
            _check(checks, violations, f"pre_relax_{input_name}_readback", False, f"{input_name} could not be reopened: {type(exc).__name__}: {exc}")

    input_sha_receipt = provenance.get("source_input_sha256s")
    input_sha_receipt = input_sha_receipt if isinstance(input_sha_receipt, Mapping) else {}
    _check(
        checks, violations, "pre_relax_source_sha_inventory",
        set(input_sha_receipt) == {"candidate_set", "topology"},
        "runtime source SHA receipt must bind exactly the candidate-set and topology inputs",
        observed=sorted(input_sha_receipt),
        expected=["candidate_set", "topology"],
    )
    for name in ("candidate_set", "topology"):
        _check(
            checks, violations, f"pre_relax_{name}_runtime_sha256",
            input_sha_receipt.get(name) == input_sha256s.get(name),
            f"runtime receipt must bind the exact {name} source SHA",
            observed=input_sha_receipt.get(name), expected=input_sha256s.get(name),
        )

    expected_parameters = output_payload.get("expected_parameters")
    expected_parameters = expected_parameters if isinstance(expected_parameters, Mapping) else {}
    parameter_sha = _sha(provenance.get("verification_parameters_sha256"))
    expected_parameter_sha = hashlib.sha256(canonical_json(dict(expected_parameters)).encode("utf-8")).hexdigest()
    _check(
        checks, violations, "pre_relax_parameters_sha256",
        parameter_sha is not None and parameter_sha == expected_parameter_sha,
        "pre-relax verification parameters must match their runtime SHA receipt",
    )
    payload_parameters = payload.get("parameters")
    payload_parameters = payload_parameters if isinstance(payload_parameters, Mapping) else {}
    parameter_fields = {
        "fmax": "fmax_ev_per_angstrom",
        "max_steps": "max_steps",
        "n_keep": "n_keep",
        "minimum_selected_candidates": "minimum_selected_candidates",
        "selection_policy": "selection_policy",
        "rmsd_threshold_angstrom": "rmsd_threshold_angstrom",
        "coordination_fingerprint_cutoff_angstrom": "coordination_fingerprint_cutoff_angstrom",
        "topology_failure_policy": "topology_failure_policy",
        "bond_stretch_factor": "bond_stretch_factor",
        "bond_tolerance_angstrom": "bond_tolerance_angstrom",
    }
    for expected_name, output_name in parameter_fields.items():
        if expected_name in expected_parameters:
            _check(
                checks, violations, f"pre_relax_parameter_{expected_name}",
                payload_parameters.get(output_name) == expected_parameters[expected_name],
                f"provider-reported {output_name} must match the exact DAG parameter",
                observed=payload_parameters.get(output_name), expected=expected_parameters[expected_name],
            )

    candidate_source: dict[str, dict[str, Any]] = {}
    candidate_set = source_payloads.get("candidate_set")
    if not isinstance(candidate_set, Mapping) or not isinstance(candidate_set.get("candidates"), list):
        _check(checks, violations, "pre_relax_source_candidate_set", False, "candidate_set input must contain a candidates array")
    else:
        for index, raw_candidate in enumerate(candidate_set["candidates"]):
            if not isinstance(raw_candidate, Mapping) or not isinstance(raw_candidate.get("structure"), Mapping):
                _check(checks, violations, "pre_relax_source_candidate_shape", False, f"source candidate {index} is malformed")
                continue
            candidate_id = str(raw_candidate.get("candidate_id") or f"candidate-{index:03d}")
            if candidate_id in candidate_source:
                _check(checks, violations, "pre_relax_source_candidate_ids", False, "source candidate identifiers must be unique")
                continue
            try:
                candidate_source[candidate_id] = {
                    "raw": dict(raw_candidate),
                    "structure": _docking_normalize_source(raw_candidate["structure"], f"candidate-{candidate_id}"),
                }
            except (ValueError, TypeError) as exc:
                _check(checks, violations, "pre_relax_source_candidate_structure", False, f"source candidate {candidate_id!r} is malformed: {type(exc).__name__}")

    topology = source_payloads.get("topology")
    if not isinstance(topology, Mapping):
        _check(checks, violations, "pre_relax_topology_mapping", False, "explicit topology graph must be available")
        topology = {}
    bonds = topology.get("bonds")
    cutoffs = topology.get("new_bond_cutoffs_angstrom")
    _check(
        checks, violations, "pre_relax_topology_explicit",
        isinstance(bonds, list) and isinstance(cutoffs, Mapping) and bool(cutoffs),
        "topology must declare an explicit bond list and element-pair cutoff mapping",
    )

    relaxation_performed = payload.get("relaxation_performed") is True
    calculator_payload = payload.get("calculator")
    calculator_payload = calculator_payload if isinstance(calculator_payload, Mapping) else {}
    _check(
        checks, violations, "pre_relax_calculator_identity",
        isinstance(calculator_payload.get("name"), str)
        and bool(calculator_payload.get("name"))
        and provenance.get("calculator_identity") == calculator_payload.get("name")
        and (not relaxation_performed or calculator_payload.get("name") != "not-configured"),
        "runtime provenance must preserve the provider calculator identity and a performed relaxation must name a calculator",
        observed=provenance.get("calculator_identity"),
        expected=calculator_payload.get("name"),
    )
    fmax = expected_parameters.get("fmax", payload_parameters.get("fmax_ev_per_angstrom"))
    if isinstance(fmax, bool) or not isinstance(fmax, (int, float)) or not math.isfinite(float(fmax)) or float(fmax) <= 0:
        _check(checks, violations, "pre_relax_force_threshold", False, "fmax must be a finite positive value")
        fmax = math.inf
    else:
        fmax = float(fmax)
    stretch = expected_parameters.get("bond_stretch_factor", payload_parameters.get("bond_stretch_factor", 1.6))
    tolerance = expected_parameters.get("bond_tolerance_angstrom", payload_parameters.get("bond_tolerance_angstrom", 0.35))
    try:
        stretch = float(stretch)
        tolerance = float(tolerance)
        if not math.isfinite(stretch) or stretch <= 1.0 or not math.isfinite(tolerance) or tolerance <= 0:
            raise ValueError("topology distance tolerances are invalid")
    except (TypeError, ValueError):
        _check(checks, violations, "pre_relax_topology_tolerances", False, "bond stretch and tolerance must be finite positive values (stretch > 1)")
        stretch, tolerance = 1.6, 0.35

    selected = payload.get("selected_candidates")
    nonselected = payload.get("nonselected_candidates")
    rejected = payload.get("topology_rejected_candidates")
    selected = selected if isinstance(selected, list) else []
    nonselected = nonselected if isinstance(nonselected, list) else []
    rejected = rejected if isinstance(rejected, list) else []
    minimum_selected = expected_parameters.get(
        "minimum_selected_candidates",
        payload_parameters.get("minimum_selected_candidates", 1),
    )
    valid_minimum_selected = (
        isinstance(minimum_selected, int)
        and not isinstance(minimum_selected, bool)
        and minimum_selected >= 1
    )
    _check(
        checks, violations, "pre_relax_minimum_selected_candidates_valid",
        valid_minimum_selected,
        "minimum_selected_candidates must be a positive integer",
        observed=minimum_selected,
    )
    if valid_minimum_selected:
        _check(
            checks, violations, "pre_relax_minimum_selected_candidates",
            len(selected) >= minimum_selected,
            "the independently reopened output must retain at least the requested number of candidates",
            observed=len(selected), expected=minimum_selected,
        )
    maximum_selected = expected_parameters.get("n_keep", payload_parameters.get("n_keep"))
    valid_maximum_selected = (
        isinstance(maximum_selected, int)
        and not isinstance(maximum_selected, bool)
        and maximum_selected >= 1
    )
    _check(
        checks, violations, "pre_relax_maximum_selected_candidates_valid",
        valid_maximum_selected,
        "n_keep must be a positive integer",
        observed=maximum_selected,
    )
    if valid_maximum_selected:
        _check(
            checks, violations, "pre_relax_maximum_selected_candidates",
            len(selected) <= maximum_selected,
            "the independently reopened output must not exceed n_keep",
            observed=len(selected), expected=maximum_selected,
        )
    all_records = selected + nonselected + rejected
    output_ids = [str(item.get("candidate_id")) for item in all_records if isinstance(item, Mapping)]
    _check(
        checks, violations, "pre_relax_selected_candidate_count",
        payload.get("selected_candidate_count") == len(selected),
        "selected_candidate_count must match the selected_candidates array",
        observed=payload.get("selected_candidate_count"),
        expected=len(selected),
    )
    _check(
        checks, violations, "pre_relax_candidate_inventory",
        len(output_ids) == len(all_records)
        and len(output_ids) == len(set(output_ids))
        and set(output_ids) == set(candidate_source),
        "selected/nonselected/rejected output rows must partition the exact source candidate inventory",
        observed=sorted(output_ids), expected=sorted(candidate_source),
    )

    processed: list[dict[str, Any]] = []
    topology_rejected_ids: list[str] = []
    per_candidate_checks: dict[str, bool] = {}
    output_record_index = {
        str(record.get("candidate_id")): record
        for record in all_records
        if isinstance(record, Mapping)
    }
    for candidate_id, source in candidate_source.items():
        record = output_record_index.get(candidate_id)
        if not isinstance(record, Mapping) or not isinstance(record.get("structure"), Mapping):
            per_candidate_checks[candidate_id] = False
            topology_rejected_ids.append(candidate_id)
            continue
        try:
            before = source["structure"]
            after = _docking_normalize_source(record["structure"], f"output-{candidate_id}")
            metadata_ok = (
                before["species"] == after["species"]
                and before["arrays"].get("atom_id") == after["arrays"].get("atom_id")
                and before["arrays"].get("fragment_id") == after["arrays"].get("fragment_id")
                and before["arrays"].get("role") == after["arrays"].get("role")
                and before.get("cell_angstrom") == after.get("cell_angstrom")
                and before.get("periodic_boundary_conditions", [False, False, False])
                    == after.get("periodic_boundary_conditions", [False, False, False])
            )
            topology_report = _pre_relax_topology_report(
                before, after, topology,
                bond_stretch_factor=stretch,
                bond_tolerance_angstrom=tolerance,
            ) if isinstance(bonds, list) and isinstance(cutoffs, Mapping) and bool(cutoffs) else {
                "topology_preserved": False,
                "broken_bonds": [], "unexpected_bonds": [],
            }
            relaxation = record.get("relaxation")
            relaxation = relaxation if isinstance(relaxation, Mapping) else {}
            if relaxation_performed:
                max_force = record.get("max_force_ev_per_angstrom")
                force_ok = (
                    relaxation.get("requested") is True
                    and relaxation.get("performed") is True
                    and isinstance(max_force, (int, float))
                    and not isinstance(max_force, bool)
                    and math.isfinite(float(max_force))
                    and float(max_force) <= fmax
                    and relaxation.get("converged") is not False
                )
            else:
                force_ok = (
                    relaxation.get("requested") is False
                    and relaxation.get("performed") is False
                    and record.get("max_force_ev_per_angstrom") is None
                )
            actual_topology_ok = metadata_ok and topology_report.get("topology_preserved") is True
            pass_candidate = actual_topology_ok and force_ok
            claimed_topology_ok = record.get("topology_preserved") is pass_candidate
            reported_topology = record.get("topology_report")
            reported_topology_ok = (
                isinstance(reported_topology, Mapping)
                and reported_topology.get("topology_preserved") is pass_candidate
                and reported_topology.get("broken_bonds") == topology_report.get("broken_bonds")
                and reported_topology.get("unexpected_bonds") == topology_report.get("unexpected_bonds")
            )
            if pass_candidate:
                expected_record_status = "UNAPPROVED_REVIEW_ONLY"
            elif payload_parameters.get("topology_failure_policy") == "retain_diagnostic":
                expected_record_status = "DOWNGRADED_TOPOLOGY_NOT_PRESERVED"
            else:
                expected_record_status = "REJECTED_FORCE_GATE" if actual_topology_ok and not force_ok else "REJECTED_TOPOLOGY_CHANGE"
            per_candidate_checks[candidate_id] = (
                claimed_topology_ok and reported_topology_ok
                and reported_topology.get("force_gate_passed") is force_ok
                and record.get("status") == expected_record_status
            )
            if pass_candidate:
                processed.append({
                    "candidate_id": candidate_id,
                    "structure": after,
                    "energy_ev": record.get("energy_ev"),
                })
            else:
                topology_rejected_ids.append(candidate_id)
        except (OSError, ValueError, TypeError) as exc:
            per_candidate_checks[candidate_id] = False
            topology_rejected_ids.append(candidate_id)

    _check(
        checks, violations, "pre_relax_independent_topology_force_gates",
        all(per_candidate_checks.values()) and len(per_candidate_checks) == len(candidate_source),
        "each candidate topology, atom identity, force gate and provider report must match independently recomputed results",
        observed=per_candidate_checks, expected=True,
    )
    output_rejected_ids = [str(item.get("candidate_id")) for item in rejected if isinstance(item, Mapping)]
    _check(
        checks, violations, "pre_relax_rejected_inventory",
        output_rejected_ids == topology_rejected_ids,
        "topology/force-rejected candidates must exactly match the independently recomputed rejected set",
        observed=output_rejected_ids, expected=topology_rejected_ids,
    )

    invariants = payload.get("selection_invariants")
    invariants = invariants if isinstance(invariants, Mapping) else {}
    _check(
        checks, violations, "pre_relax_no_energy_ranking",
        invariants.get("energy_used_for_selection") is False
        and invariants.get("energy_sorting") == "PROHIBITED"
        and invariants.get("topology_preserved_required_for_selection") is True,
        "candidate selection must explicitly prohibit energy sorting and require topology preservation",
    )
    n_keep = expected_parameters.get("n_keep", payload_parameters.get("n_keep", len(selected)))
    rmsd_threshold = expected_parameters.get("rmsd_threshold_angstrom", payload_parameters.get("rmsd_threshold_angstrom", 0.15))
    fingerprint_cutoff = expected_parameters.get(
        "coordination_fingerprint_cutoff_angstrom",
        payload_parameters.get("coordination_fingerprint_cutoff_angstrom", 3.0),
    )
    try:
        n_keep = int(n_keep)
        rmsd_threshold = float(rmsd_threshold)
        fingerprint_cutoff = float(fingerprint_cutoff)
        if n_keep < 1 or not math.isfinite(rmsd_threshold) or rmsd_threshold <= 0 or not math.isfinite(fingerprint_cutoff) or fingerprint_cutoff <= 0:
            raise ValueError
    except (TypeError, ValueError):
        n_keep, rmsd_threshold, fingerprint_cutoff = max(1, len(selected)), 0.15, 3.0
        _check(checks, violations, "pre_relax_selection_parameters", False, "selection parameters are invalid")

    fingerprints = {
        item["candidate_id"]: _pre_relax_coordination_fingerprint(item["structure"], fingerprint_cutoff)
        for item in processed
    }
    expected_selected: list[dict[str, Any]] = []
    remaining = list(processed)
    if remaining:
        expected_selected.append(remaining.pop(0))
    while remaining and len(expected_selected) < min(n_keep, len(processed)):
        selected_fingerprints = {fingerprints[item["candidate_id"]] for item in expected_selected}
        scored = []
        for index, item in enumerate(remaining):
            new_fingerprint = fingerprints[item["candidate_id"]] not in selected_fingerprints
            nearest_rmsd = min(
                _pre_relax_aligned_rmsd(
                    item["structure"]["positions"],
                    chosen["structure"]["positions"],
                )
                for chosen in expected_selected
            )
            distinct_geometry = nearest_rmsd >= rmsd_threshold
            scored.append(((int(new_fingerprint), int(distinct_geometry), nearest_rmsd, -index), item))
        _score, chosen = max(scored, key=lambda pair: pair[0])
        expected_selected.append(chosen)
        remaining.remove(chosen)
    expected_selected_ids = [item["candidate_id"] for item in expected_selected]
    observed_selected_ids = [str(item.get("candidate_id")) for item in selected if isinstance(item, Mapping)]
    _check(
        checks, violations, "pre_relax_independent_diversity_selection",
        observed_selected_ids == expected_selected_ids,
        "selected candidates must match a replay of the deterministic diversity policy without using energies",
        observed=observed_selected_ids, expected=expected_selected_ids,
    )
    expected_nonselected_ids = [item["candidate_id"] for item in processed if item["candidate_id"] not in set(expected_selected_ids)]
    observed_nonselected_ids = [str(item.get("candidate_id")) for item in nonselected if isinstance(item, Mapping)]
    _check(
        checks, violations, "pre_relax_nonselected_inventory",
        observed_nonselected_ids == expected_nonselected_ids,
        "nonselected candidates must be the remaining topology-preserved records in stable source order",
        observed=observed_nonselected_ids, expected=expected_nonselected_ids,
    )
    downgraded = payload.get("downgraded_candidates")
    downgraded = downgraded if isinstance(downgraded, list) else []
    downgraded_ids = [str(item.get("candidate_id")) for item in downgraded if isinstance(item, Mapping)]
    if payload_parameters.get("topology_failure_policy") == "retain_diagnostic":
        expected_downgraded_ids = topology_rejected_ids
    else:
        expected_downgraded_ids = []
    _check(
        checks, violations, "pre_relax_downgraded_inventory",
        downgraded_ids == expected_downgraded_ids,
        "diagnostic-retained candidates must exactly match the rejected inventory and never enter selection",
        observed=downgraded_ids, expected=expected_downgraded_ids,
    )
    if output_payload.get("operation_status") == "CANDIDATES_FILTERED_REVIEW_ONLY":
        status_ok = bool(selected)
    elif output_payload.get("operation_status") == "ALL_CANDIDATES_REJECTED":
        status_ok = not selected and bool(rejected)
    else:
        status_ok = not candidate_source and not selected and not rejected
    _check(checks, violations, "pre_relax_status_consistency", status_ok, "provider review status must match independently checked candidate outcomes")

    report = _report(
        "validate_topology_preservation_report",
        request,
        checks,
        violations,
        blockers,
        warnings,
        input_sha256s=input_sha256s,
        output_sha256s=output_sha256s,
        policy={
            "validator_scope": "explicit topology preservation, atom metadata, fmax gate and deterministic geometry-diversity selection",
            "energy_sorting": "PROHIBITED",
            "chemical_topology_inference": "NOT_PERFORMED",
            "calculator_physics_validation": "NOT_PERFORMED",
            "scientific_approval": False,
        },
    )
    report["verified_candidate_count"] = len(candidate_source)
    report["scientific_approval"] = False
    return _persist(report, output_dir)



__all__ = [
    "VALIDATION_SCHEMA_VERSION", "VALIDATOR_VERSION", "canonical_json", "canonical_sha256",
    "validate_source_structure_provenance", "validate_fragment_atom_provenance",
    "validate_coordination_topology", "validate_candidate_geometry", "validate_candidate_topology",
    "validate_geometry_report_lineage", "validate_topology_report_lineage",
    "validate_finite_cluster_build_readback", "validate_valence_electron_spin_parity",
    "validate_structure_operation_output", "validate_docked_candidate_set",
    "validate_topology_preservation_report",
]
