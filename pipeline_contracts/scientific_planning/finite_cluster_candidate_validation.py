"""Independent validation bundle for registered finite-cluster Builder candidates.

Generic across every registered finite-cluster family: the exact candidate
definition is reconstructed from the reviewed ModelRecipe construction step and
the registered candidate bytes, the public geometry validator is re-run against
those bytes, and the declared (possibly empty) connectivity is checked against
the immutable definition. No scientific conclusion or energy is inferred here.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_FINITE_CLUSTER_FAMILIES = {"FINITE_CLUSTER", "FINITE_METAL_CLUSTER", "CLUSTER"}
# Registered finite-cluster structure-construction operations. A recipe also
# carries planning-only steps (enumeration/prepare); only the Builder step
# materialises the candidate bytes that this validator re-opens.
_FINITE_CLUSTER_BUILDER_OPERATIONS = {
    "build_finite_metal_cluster",
    "build_selected_finite_cluster_candidate",
}


def _jsonable(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "tolist"):
        return _jsonable(value.tolist())
    return str(value)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_immutable_json(path: Path, value: Mapping[str, Any]) -> None:
    from .structure_validators import canonical_json

    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (canonical_json(value) + "\n").encode("utf-8")
    if path.is_symlink():
        raise ValueError("candidate-definition path must not be a symlink")
    if path.exists():
        if path.read_bytes() != payload:
            raise FileExistsError(f"refusing to overwrite a different immutable candidate definition: {path}")
    else:
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_bytes(payload)
        temporary.replace(path)
        try:
            path.chmod(0o444)
        except OSError:
            pass


def _cluster_step(recipe: Mapping[str, Any]) -> Mapping[str, Any]:
    matches = []
    for step in recipe.get("construction_steps") or []:
        if not isinstance(step, Mapping):
            continue
        operation = str(step.get("operation_id") or step.get("operation") or "")
        if operation in _FINITE_CLUSTER_BUILDER_OPERATIONS:
            matches.append(step)
    if len(matches) != 1:
        raise ValueError(
            "exactly one registered finite-cluster Builder construction step is required"
        )
    step = matches[0]
    if not isinstance(step.get("parameters"), Mapping) or not step.get("parameters"):
        raise ValueError("finite-cluster construction-step parameters are missing")
    return step


def _source_refs(
    candidate_result: Mapping[str, Any],
    supplied_refs: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[dict[str, str]], list[str]]:
    raw_refs = list(supplied_refs or candidate_result.get("source_artifact_refs") or [])
    raw_ids = candidate_result.get("source_artifact_ids")
    expected_ids = sorted({str(value) for value in (raw_ids or []) if isinstance(value, str) and value})
    refs: dict[str, dict[str, str]] = {}
    for raw in raw_refs:
        if not isinstance(raw, Mapping):
            raise ValueError("source Artifact provenance entries must be objects")
        artifact_id = str(raw.get("artifact_id") or raw.get("object_id") or "").strip()
        digest = str(raw.get("sha256") or raw.get("artifact_sha256") or "").lower()
        if not artifact_id or not _SHA256.fullmatch(digest):
            raise ValueError("each source Artifact reference must carry a non-empty ID and verified SHA-256")
        previous = refs.get(artifact_id)
        record = {"artifact_id": artifact_id, "sha256": digest}
        if previous is not None and previous != record:
            raise ValueError(f"conflicting SHA-256 values were supplied for parent Artifact {artifact_id}")
        refs[artifact_id] = record
    if expected_ids and expected_ids != sorted(refs):
        raise ValueError("source Artifact IDs differ from their SHA-pinned parent references")
    if not refs:
        raise ValueError("at least one registered source Artifact parent is required for independent validation")
    return [refs[key] for key in sorted(refs)], sorted(refs)


def validate_finite_cluster_candidate(
    *,
    model_recipe: Mapping[str, Any],
    candidate_result: Mapping[str, Any],
    source_artifact_refs: Sequence[Mapping[str, Any]] | None,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Create and persist an exact candidate definition plus two independent PASS reports.

    Raises on any missing input, identity mismatch, malformed provenance, or
    validator non-PASS result. The caller keeps MODEL_VALIDATE blocked on error.
    """
    family = str(model_recipe.get("model_type") or "").upper().replace("-", "_").replace(" ", "_")
    if family not in _FINITE_CLUSTER_FAMILIES:
        raise ValueError("finite-cluster candidate validator only accepts a registered finite-cluster family")
    step = _cluster_step(model_recipe)
    parameters = step.get("parameters")
    if not isinstance(parameters, Mapping) or not parameters:
        raise ValueError("finite-cluster construction-step parameters are missing")

    from ase.io import read as ase_read
    from .structure_validators import (
        _persist,
        _report,
        canonical_sha256,
        validate_candidate_geometry,
    )

    structure_path = Path(str(candidate_result.get("structure_path") or "")).expanduser()
    if structure_path.is_symlink():
        raise ValueError("registered candidate structure path must not be a symlink")
    structure_path = structure_path.resolve(strict=True)
    if not structure_path.is_file():
        raise FileNotFoundError("registered candidate structure bytes are unavailable")
    structure_sha256 = _sha256_file(structure_path)
    expected_structure_sha = str(candidate_result.get("structure_sha256") or "").lower()
    if not _SHA256.fullmatch(expected_structure_sha) or structure_sha256 != expected_structure_sha:
        raise ValueError("registered candidate structure SHA-256 differs from its Data_analysis Artifact")

    candidate_id = str(candidate_result.get("candidate_id") or "").strip()
    if not candidate_id:
        raise ValueError("candidate_id is required")
    recipe_sha = str(candidate_result.get("model_recipe_sha256") or "").lower()
    if not _SHA256.fullmatch(recipe_sha):
        raise ValueError("registered ModelRecipe SHA-256 is missing or malformed")

    source_refs, source_ids = _source_refs(candidate_result, source_artifact_refs)
    atoms = ase_read(str(structure_path), index=0)
    stable_ids = atoms.arrays.get("atom_id")
    if stable_ids is None:
        raise ValueError("registered structure does not contain the stable atom_id array")
    stable_atom_ids = [str(item) for item in stable_ids.tolist()]
    if len(set(stable_atom_ids)) != len(stable_atom_ids) or any(not value for value in stable_atom_ids):
        raise ValueError("registered structure stable atom IDs are missing or duplicated")
    symbols = [str(item) for item in atoms.get_chemical_symbols()]
    positions = atoms.get_positions()
    if any(not math.isfinite(float(value)) for row in positions for value in row):
        raise ValueError("registered structure has non-finite Cartesian coordinates")

    composition = candidate_result.get("composition")
    if not isinstance(composition, Mapping) or not composition:
        raise ValueError("registered candidate composition is missing")
    normalized_composition = {
        str(element): int(count) for element, count in composition.items()
        if isinstance(count, int) and not isinstance(count, bool) and count > 0
    }
    observed_composition: dict[str, int] = {}
    for symbol in symbols:
        observed_composition[symbol] = observed_composition.get(symbol, 0) + 1
    if normalized_composition != observed_composition:
        raise ValueError("registered structure stoichiometry differs from the candidate composition")
    atom_count = candidate_result.get("atom_count")
    if atom_count != len(symbols) or isinstance(atom_count, bool):
        raise ValueError("registered candidate atom count differs from the structure")

    parameter_sources = _jsonable(step.get("parameter_sources") or [])
    if not isinstance(parameter_sources, list) or not parameter_sources:
        raise ValueError("source-backed construction-parameter provenance is required")
    recipe_topology = model_recipe.get("topology")
    declared_bonds = []
    if isinstance(recipe_topology, Mapping) and isinstance(recipe_topology.get("bonds"), list):
        declared_bonds = _jsonable(recipe_topology["bonds"])
    internal_bonds = []
    by_id = {row["atom_id"]: row for row in (
        {"atom_id": atom_id, "atom_index": index, "element": symbol}
        for index, (atom_id, symbol) in enumerate(zip(stable_atom_ids, symbols))
    )}
    for bond in declared_bonds:
        if not isinstance(bond, Mapping):
            raise ValueError("declared topology bond entries must be objects")
        left = str(bond.get("atom1") or bond.get("atom1_id") or "")
        right = str(bond.get("atom2") or bond.get("atom2_id") or "")
        if left not in by_id or right not in by_id or left == right:
            raise ValueError("declared topology bond refers to an unknown atom_id")
        internal_bonds.append({
            "atom1_id": left,
            "atom2_id": right,
            "bond_order_status": "UNKNOWN",
            "provenance": {"source_artifact_ids": source_ids},
        })

    # Bind the exact Builder request to immutable inputs; no value is invented.
    request_identity = {
        "schema_version": "finite-cluster-builder-request-identity/1.0.0",
        "model_recipe_sha256": recipe_sha,
        "candidate_id": candidate_id,
        "step_id": step.get("step_id"),
        "operation_id": step.get("operation_id"),
        "parameters": _jsonable(parameters),
        "structure_sha256": structure_sha256,
    }
    builder_request_id = canonical_sha256(request_identity)
    cell_angstrom = _jsonable(atoms.cell.array.tolist())
    pbc = [bool(item) for item in atoms.pbc.tolist()]
    definition: dict[str, Any] = {
        "schema_version": "FiniteClusterCandidateDefinition/1.0.0",
        "candidate_id": candidate_id,
        "model_family": family,
        "model_recipe": {"recipe_id": model_recipe.get("recipe_id"), "sha256": recipe_sha},
        "target_id": model_recipe.get("target_id"),
        "cluster_identity": {
            "composition": normalized_composition,
            "atom_count": len(symbols),
            "construction_parameters": _jsonable(parameters),
            "operation_id": step.get("operation_id"),
            "step_id": step.get("step_id"),
        },
        "atoms": [
            {"atom_index": index, "atom_id": atom_id, "element": symbol}
            for index, (atom_id, symbol) in enumerate(zip(stable_atom_ids, symbols))
        ],
        "internal_bonds": internal_bonds,
        "source_artifact_refs": source_refs,
        "source_evidence_refs": _jsonable(model_recipe.get("source_evidence_refs") or []),
        "parameter_sources": parameter_sources,
        "builder": {
            "builder_id": candidate_result.get("builder_id"),
            "builder_version": candidate_result.get("builder_version"),
            "request_identity_sha256": builder_request_id,
        },
        "expected_geometry": {
            "coordinate_unit": "angstrom",
            "cell_angstrom": cell_angstrom,
            "pbc": pbc,
        },
    }
    candidate_sha256 = canonical_sha256({
        key: value for key, value in definition.items()
        if key not in {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    })
    definition["candidate_sha256"] = candidate_sha256
    definition["builder_request"] = {
        "request_id": builder_request_id,
        "request_identity": _jsonable(request_identity),
    }
    root = Path(output_dir).expanduser().resolve()
    definition_path = root / "candidate_definition.json"
    _write_immutable_json(definition_path, definition)
    persisted_definition = json.loads(definition_path.read_text(encoding="utf-8"))
    persisted_digest = canonical_sha256({
        key: value for key, value in persisted_definition.items()
        if key not in {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    })
    if persisted_digest != candidate_sha256:
        raise ValueError("persisted candidate-definition bytes do not reproduce candidate_definition_sha256")

    validation_contract = model_recipe.get("validation_contract")
    validation_contract = validation_contract if isinstance(validation_contract, Mapping) else {}
    minimum_distance = validation_contract.get("min_interatomic_distance_angstrom", 0.75)
    geometry_policy = {
        "policy_id": "finite_cluster.geometry.structural_integrity",
        "version": "1.0.0",
        "coordinate_unit": "angstrom",
        "pbc": pbc,
        "cell_angstrom": cell_angstrom,
        "minimum_separations": [],
        "min_interatomic_distance_angstrom": minimum_distance,
        "exempt_declared_bonded_pairs": True,
        "scope": "finite-cluster Cartesian integrity, stable atom identity, stoichiometry, cell and PBC only",
    }
    topology_policy = {
        "policy_id": "finite_cluster.topology.declared_connectivity",
        "version": "1.0.0",
        "graph_source": "reviewed ModelRecipe construction step parameters and declared topology",
        "scope": "declared connectivity and source provenance; no bonds are inferred for a bare cluster",
    }
    shared = {
        "candidate": definition,
        "candidate_id": candidate_id,
        "builder_request_id": builder_request_id,
        "structure_path": str(structure_path),
        "expected_structure_sha256": structure_sha256,
    }
    geometry_report = validate_candidate_geometry(
        {
            **shared,
            "expected_output_atom_ids": stable_atom_ids,
            "expected_output_elements": symbols,
            "expected_geometry": {"cell_angstrom": cell_angstrom, "pbc": pbc},
            "geometry_policy": geometry_policy,
        },
        output_dir=root / "geometry",
    )
    topology_checks: list[dict[str, Any]] = []
    topology_violations: list[dict[str, Any]] = []
    topology_blockers: list[dict[str, Any]] = []
    if not isinstance(definition.get("internal_bonds"), list):
        topology_blockers.append({"code": "CONNECTIVITY_NOT_DECLARED", "message": "candidate internal_bonds is not a list"})
    else:
        observed_edges = set()
        for bond in definition["internal_bonds"]:
            if not isinstance(bond, Mapping):
                topology_violations.append({"code": "BOND_ENTRY_MALFORMED", "message": "bond entry is not an object"})
                continue
            left = str(bond.get("atom1_id") or "")
            right = str(bond.get("atom2_id") or "")
            if left not in by_id or right not in by_id or left == right:
                topology_violations.append({"code": "BOND_ATOM_UNKNOWN", "message": "bond references an unknown atom_id"})
                continue
            edge = frozenset((left, right))
            if edge in observed_edges:
                topology_violations.append({"code": "BOND_DUPLICATED", "message": "duplicate declared bond"})
            observed_edges.add(edge)
        topology_checks.append({
            "check_id": "declared_connectivity_integrity",
            "status": "PASS" if not topology_violations else "FAIL",
            "message": "Declared connectivity was checked without inferring bonds from prose or geometry.",
            "observed": {"bond_count": len(observed_edges), "atom_count": len(by_id)},
            "expected": {"bond_count": len(declared_bonds), "atom_count": len(symbols)},
        })
    topology_checks.append({
        "check_id": "candidate_definition_integrity",
        "status": "PASS",
        "message": "Candidate definition SHA-256 was recomputed from the immutable persisted bytes.",
        "observed": persisted_digest,
        "expected": candidate_sha256,
    })
    topology_report = _persist(
        _report(
            "validate_candidate_topology",
            shared,
            topology_checks,
            topology_violations,
            topology_blockers,
            [],
            input_sha256s={"candidate": candidate_sha256},
            output_sha256s={"builder_structure": structure_sha256},
            candidate_id=candidate_id,
            builder_request_id=builder_request_id,
            source_artifact_ids=source_ids,
            policy=topology_policy,
        ),
        root / "topology",
    )

    reports = [geometry_report, topology_report]
    for expected_id, report in zip(
        ("validate_candidate_geometry", "validate_candidate_topology"), reports,
    ):
        if (
            not isinstance(report, Mapping)
            or report.get("status") != "PASS"
            or report.get("validator_id") != expected_id
            or report.get("builder_request_id") != builder_request_id
            or (report.get("input_sha256s") or {}).get("candidate") != candidate_sha256
            or (report.get("output_sha256s") or {}).get("builder_structure") != structure_sha256
            or (report.get("input_ids") or {}).get("source_artifact_ids") != source_ids
        ):
            diagnostics = {
                "status": report.get("status"),
                "violations": report.get("violations") or [],
                "blockers": report.get("blockers") or [],
                "input_sha256s": report.get("input_sha256s") or {},
            }
            raise ValueError(
                f"{expected_id} did not persist a matching independent PASS receipt: "
                + json.dumps(diagnostics, ensure_ascii=False, sort_keys=True)
            )
    return {
        "candidate_sha256": candidate_sha256,
        "candidate_definition_sha256": candidate_sha256,
        "candidate_definition_path": str(definition_path.resolve()),
        "builder_request_id": builder_request_id,
        "builder_request": _jsonable(definition["builder_request"]),
        "independent_validation_reports": [_jsonable(dict(report)) for report in reports],
        "validation_provenance": {
            "candidate_definition_sha256": candidate_sha256,
            "candidate_definition_path": str(definition_path.resolve()),
            "builder_request_id": builder_request_id,
            "source_artifact_ids": source_ids,
            "validator_report_paths": [str(report.get("report_path")) for report in reports],
            "validator_report_file_sha256s": [str(report.get("report_file_sha256")) for report in reports],
            "scope": "Finite-cluster structural integrity and declared connectivity; no scientific approval or energy validation",
        },
    }
