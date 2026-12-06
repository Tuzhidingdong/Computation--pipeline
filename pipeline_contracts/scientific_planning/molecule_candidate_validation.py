"""Molecule-specific candidate-definition and independent validation handoff.

This adapter is used by the Project Pipeline after the generated structure and
its source Artifact parents have been registered. It constructs a content-addressed
molecular graph from the exact reviewed ModelRecipe SMILES, then runs the public
independent Geometry and Topology validators against the registered structure
bytes. A PASS here is structural/provenance validation, not scientific approval.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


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


def _canonical_sha256(value: Any) -> str:
    from .structure_validators import canonical_json
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _molecule_step(recipe: Mapping[str, Any]) -> Mapping[str, Any]:
    matches = []
    for step in recipe.get("construction_steps") or []:
        if not isinstance(step, Mapping):
            continue
        operation = step.get("operation_id") or step.get("operation")
        if operation == "build_molecule_conformer_from_smiles":
            matches.append(step)
    if len(matches) != 1:
        raise ValueError("a single explicit build_molecule_conformer_from_smiles step is required")
    return matches[0]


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


def _build_atom_and_bond_graph(smiles: str, stable_atom_ids: list[str]):
    try:
        from rdkit import Chem
    except ImportError as exc:
        raise RuntimeError("RDKit is required to independently reconstruct a molecular topology") from exc
    molecule = Chem.MolFromSmiles(smiles)
    if molecule is None:
        raise ValueError("the reviewed ModelRecipe SMILES cannot be parsed by RDKit")
    molecule = Chem.AddHs(molecule)
    if len(stable_atom_ids) != molecule.GetNumAtoms():
        raise ValueError("ASE structure atom count differs from the explicit-H RDKit molecular graph")
    canonical_smiles = Chem.MolToSmiles(Chem.RemoveHs(molecule), canonical=True, isomericSmiles=True)
    atoms = []
    for index, atom in enumerate(molecule.GetAtoms()):
        atoms.append({
            "atom_index": index,
            "atom_id": stable_atom_ids[index],
            "element": atom.GetSymbol(),
            "formal_charge": int(atom.GetFormalCharge()),
            "isotope": int(atom.GetIsotope()),
            "aromatic": bool(atom.GetIsAromatic()),
            "chiral_tag": str(atom.GetChiralTag()),
        })
    bonds = []
    internal_bonds = []
    for bond in molecule.GetBonds():
        first_index = int(bond.GetBeginAtomIdx())
        second_index = int(bond.GetEndAtomIdx())
        first_id = stable_atom_ids[first_index]
        second_id = stable_atom_ids[second_index]
        row = {
            "atom1_id": first_id,
            "atom2_id": second_id,
            "atom1_index": first_index,
            "atom2_index": second_index,
            "bond_order": float(bond.GetBondTypeAsDouble()),
            "bond_type": str(bond.GetBondType()),
            "aromatic": bool(bond.GetIsAromatic()),
            "stereo": str(bond.GetStereo()),
        }
        bonds.append(row)
        internal_bonds.append({
            "atom1_id": first_id,
            "atom2_id": second_id,
            "bond_order": float(bond.GetBondTypeAsDouble()),
            "bond_type": str(bond.GetBondType()),
            "aromatic": bool(bond.GetIsAromatic()),
            "stereo": str(bond.GetStereo()),
        })
    return molecule, canonical_smiles, atoms, bonds, internal_bonds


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


def validate_molecule_candidate(
    *,
    model_recipe: Mapping[str, Any],
    candidate_result: Mapping[str, Any],
    source_artifact_refs: Sequence[Mapping[str, Any]] | None,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Create and persist an exact candidate definition plus two independent PASS reports.

    Raises on any missing input, identity mismatch, malformed provenance, or
    validator non-PASS result. The caller must keep MODEL_VALIDATE blocked.
    """
    if str(model_recipe.get("model_type") or "").upper() != "MOLECULE":
        raise ValueError("molecule candidate validator only accepts ModelRecipe.model_type=MOLECULE")
    step = _molecule_step(model_recipe)
    parameters = step.get("parameters")
    if not isinstance(parameters, Mapping):
        raise ValueError("molecule construction-step parameters are missing")
    smiles = parameters.get("smiles")
    if not isinstance(smiles, str) or not smiles.strip():
        raise ValueError("the explicit source-backed SMILES parameter is missing")

    from ase.io import read as ase_read
    from .structure_validators import (
        canonical_sha256,
        validate_candidate_geometry,
        validate_candidate_topology,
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
    builder_request = candidate_result.get("builder_request")
    if not isinstance(builder_request, Mapping):
        raise ValueError("the Builder adapter did not preserve its exact request identity")
    builder_request_id = str(builder_request.get("request_id") or "").lower()
    request_identity = builder_request.get("request_identity")
    if not _SHA256.fullmatch(builder_request_id) or not isinstance(request_identity, Mapping):
        raise ValueError("builder_request_id/request_identity is missing or malformed")
    if canonical_sha256(dict(request_identity)) != builder_request_id:
        raise ValueError("builder_request_id does not match the canonical Builder request identity")
    if (
        str(request_identity.get("model_recipe_sha256") or "").lower()
        != str(candidate_result.get("model_recipe_sha256") or "").lower()
        or str(request_identity.get("step_id") or "") != str(step.get("step_id") or "")
        or str(request_identity.get("operation_id") or "") != "build_molecule_conformer_from_smiles"
    ):
        raise ValueError("Builder request identity does not match this ModelRecipe construction step")

    source_refs, source_ids = _source_refs(candidate_result, source_artifact_refs)
    atoms = ase_read(str(structure_path), index=0)
    stable_ids = atoms.arrays.get("atom_id")
    if stable_ids is None:
        raise ValueError("registered structure does not contain the stable atom_id array")
    stable_atom_ids = [str(item) for item in stable_ids.tolist()]
    if len(set(stable_atom_ids)) != len(stable_atom_ids) or any(not value for value in stable_atom_ids):
        raise ValueError("registered structure stable atom IDs are missing or duplicated")
    symbols = [str(item) for item in atoms.get_chemical_symbols()]
    molecule, canonical_smiles, atom_rows, bond_rows, internal_bonds = _build_atom_and_bond_graph(
        smiles, stable_atom_ids,
    )
    expected_symbols = [row["element"] for row in atom_rows]
    if symbols != expected_symbols:
        raise ValueError("registered structure atom element/order map differs from the reviewed SMILES graph")
    import math
    if any(not math.isfinite(float(value)) for row in atoms.get_positions() for value in row):
        raise ValueError("registered structure has non-finite Cartesian coordinates")

    recipe_sha = str(candidate_result.get("model_recipe_sha256") or "").lower()
    if not _SHA256.fullmatch(recipe_sha):
        raise ValueError("registered ModelRecipe SHA-256 is missing or malformed")
    recipe_evidence = _jsonable(model_recipe.get("source_evidence_refs") or [])
    parameter_sources = _jsonable(step.get("parameter_sources") or [])
    if not isinstance(parameter_sources, list) or not parameter_sources:
        raise ValueError("source-backed SMILES parameter provenance is required")
    has_smiles_source = any(
        isinstance(row, Mapping)
        and str(row.get("parameter_path") or "") == "smiles"
        and isinstance(row.get("source_kind"), str)
        and bool(row.get("source_kind"))
        for row in parameter_sources
    )
    if not has_smiles_source:
        raise ValueError("ModelRecipe does not preserve a source row for its SMILES identity")

    expected_cell = [[0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]]
    expected_pbc = [False, False, False]
    definition: dict[str, Any] = {
        "schema_version": "MoleculeCandidateDefinition/1.0.0",
        "candidate_id": candidate_id,
        "model_family": "MOLECULE",
        "model_recipe": {"recipe_id": model_recipe.get("recipe_id"), "sha256": recipe_sha},
        "target_id": model_recipe.get("target_id"),
        "molecular_identity": {
            "input_smiles": smiles,
            "canonical_smiles": canonical_smiles,
            "explicit_hydrogens": True,
            "atoms": atom_rows,
            "bonds": bond_rows,
            "formal_charge": int(sum(atom.GetFormalCharge() for atom in molecule.GetAtoms())),
        },
        "atoms": atom_rows,
        "internal_bonds": internal_bonds,
        "source_artifact_refs": source_refs,
        "source_evidence_refs": recipe_evidence,
        "parameter_sources": parameter_sources,
        "builder": {
            "builder_id": candidate_result.get("builder_id"),
            "builder_version": candidate_result.get("builder_version"),
            "request_identity_sha256": builder_request_id,
        },
        "expected_geometry": {
            "coordinate_unit": "angstrom",
            "cell_angstrom": expected_cell,
            "pbc": expected_pbc,
        },
    }
    candidate_sha256 = canonical_sha256({
        key: value for key, value in definition.items()
        if key not in {"candidate_id", "candidate_sha256", "status", "approval", "builder_request"}
    })
    definition["candidate_sha256"] = candidate_sha256
    definition["builder_request"] = {
        "request_id": builder_request_id,
        "request_identity": _jsonable(dict(request_identity)),
    }
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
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
    minimum_distance = validation_contract.get(
        "min_interatomic_distance_angstrom", 0.75
    )
    geometry_policy = {
        "policy_id": "molecule.geometry.structural_integrity",
        "version": "1.0.0",
        "coordinate_unit": "angstrom",
        "pbc": expected_pbc,
        "cell_angstrom": expected_cell,
        "minimum_separations": [],
        "exempt_declared_bonded_pairs": True,
        "min_interatomic_distance_angstrom": minimum_distance,
        "scope": "finite-molecule Cartesian integrity, stable atom identity, cell and PBC only",
    }
    topology_policy = {
        "policy_id": "molecule.topology.source_smiles_graph",
        "version": "1.0.0",
        "graph_source": "reviewed ModelRecipe construction_steps.parameters.smiles",
        "hydrogen_policy": "explicit",
        "scope": "RDKit molecular graph identity and atom/bond correspondence; not an energy or scientific-approval test",
    }
    expected_atom_ids = [row["atom_id"] for row in atom_rows]
    expected_elements = [row["element"] for row in atom_rows]
    shared = {
        "candidate": persisted_definition,
        "candidate_id": candidate_id,
        "builder_request_id": builder_request_id,
        "structure_path": str(structure_path),
        "expected_structure_sha256": structure_sha256,
    }
    geometry_report = validate_candidate_geometry(
        {
            **shared,
            "expected_output_atom_ids": expected_atom_ids,
            "expected_output_elements": expected_elements,
            "expected_geometry": {"cell_angstrom": expected_cell, "pbc": expected_pbc},
            "geometry_policy": geometry_policy,
        },
        output_dir=root / "geometry",
    )
    topology_report = validate_candidate_topology(
        {
            **shared,
            "topology_policy": topology_policy,
        },
        output_dir=root / "topology",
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
        ):
            details = {
                "status": report.get("status") if isinstance(report, Mapping) else None,
                "violations": report.get("violations") if isinstance(report, Mapping) else None,
                "blockers": report.get("blockers") if isinstance(report, Mapping) else None,
                "minimum_interatomic_distance": next(
                    (
                        item for item in report.get("checks", [])
                        if isinstance(item, Mapping)
                        and item.get("check_id") == "minimum_interatomic_distance"
                    ),
                    None,
                ) if isinstance(report, Mapping) else None,
                "builder_request_id_matches": (
                    report.get("builder_request_id") == builder_request_id
                    if isinstance(report, Mapping) else False
                ),
            }
            raise ValueError(
                f"{expected_id} did not persist a matching independent PASS receipt; "
                f"diagnostics={details}"
            )

    return {
        "candidate_sha256": candidate_sha256,
        "candidate_definition_sha256": candidate_sha256,
        "candidate_definition_path": str(definition_path.resolve()),
        "builder_request_id": builder_request_id,
        "builder_request": _jsonable(dict(builder_request)),
        "independent_validation_reports": [_jsonable(dict(report)) for report in reports],
        "validation_provenance": {
            "candidate_definition_sha256": candidate_sha256,
            "candidate_definition_path": str(definition_path.resolve()),
            "builder_request_id": builder_request_id,
            "source_artifact_ids": source_ids,
            "validator_report_paths": [str(report.get("report_path")) for report in reports],
            "validator_report_file_sha256s": [str(report.get("report_file_sha256")) for report in reports],
            "scope": "Molecule structural integrity and SMILES-derived topology; no scientific approval or energy validation",
        },
    }
