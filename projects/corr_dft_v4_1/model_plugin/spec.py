"""Strict, versioned explicit atom-graph and candidate-transform contract."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Mapping
from collections import Counter
import math
import re


_SAFE_PATH_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")


def is_safe_path_component(value: Any) -> bool:
    """Return whether value is one safe, portable filename component."""
    return isinstance(value, str) and value not in {".", ".."} and _SAFE_PATH_COMPONENT.fullmatch(value) is not None


def validate_candidate_transforms(transforms: Any, expected_count: Any,
                                  fragments: Mapping[str, Any], atom_ids: set[str]) -> None:
    """Preflight all transforms before creating any output directory."""
    if (not isinstance(transforms, list) or isinstance(expected_count, bool)
            or not isinstance(expected_count, int) or expected_count < 1
            or len(transforms) != expected_count):
        raise ValueError("candidate_transforms must contain exactly expected.candidate_count entries")
    seen: set[str] = set()
    for index, transform in enumerate(transforms):
        if not isinstance(transform, Mapping):
            raise ValueError(f"candidate_transforms[{index}] must be an object")
        candidate_id = str(transform.get("candidate_id") or "")
        if not is_safe_path_component(candidate_id):
            raise ValueError(f"candidate_transforms[{index}].candidate_id must be a safe filename component")
        if candidate_id in seen:
            raise ValueError("candidate_id values must be unique")
        seen.add(candidate_id)
        fragment = fragments.get(str(transform.get("fragment_id") or ""))
        fragment_atoms = fragment.get("atom_ids") if isinstance(fragment, Mapping) else None
        if (not isinstance(fragment_atoms, list) or not fragment_atoms
                or len(fragment_atoms) != len(set(str(item) for item in fragment_atoms))
                or any(str(item) not in atom_ids for item in fragment_atoms)):
            raise ValueError(f"{candidate_id}: fragment atom mapping is missing or invalid")
        try:
            origin = [float(value) for value in transform["origin"]]
            axis = [float(value) for value in transform["axis"]]
            translation = [float(value) for value in transform.get("translation", [0.0, 0.0, 0.0])]
            angle = float(transform["angle_degrees"])
            if len(origin) != 3 or len(axis) != 3 or len(translation) != 3:
                raise ValueError("origin, axis and translation must be 3D")
            if not all(math.isfinite(value) for value in origin + axis + translation + [angle]):
                raise ValueError("all transform values must be finite")
            if sum(value * value for value in axis) <= 0:
                raise ValueError("rotation axis cannot be zero")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{candidate_id}: invalid explicit transform: {exc}") from exc


@dataclass(frozen=True)
class ModelSpec:
    schema_version: str
    project_id: str
    model_id: str
    atoms: tuple[Mapping[str, Any], ...]
    bonds: tuple[Mapping[str, Any], ...]
    fragments: Mapping[str, Any]
    expected: Mapping[str, Any]
    build_constraints: Mapping[str, Any]
    evidence: tuple[Mapping[str, Any], ...]

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "ModelSpec":
        if raw.get("schema_version") != "1.0.0":
            raise ValueError("model spec schema_version must be '1.0.0'")
        required = ("project_id", "model_id", "atoms", "bonds", "fragments", "expected", "build_constraints", "evidence")
        missing = [key for key in required if key not in raw]
        if missing:
            raise ValueError("model spec missing fields: " + ", ".join(missing))
        model_id = raw["model_id"]
        if not is_safe_path_component(model_id):
            raise ValueError("model_id must be a safe single filename component")
        expected = dict(raw["expected"])
        for key in ("atom_count", "charge", "multiplicity", "candidate_count", "formula", "composition"):
            if key not in expected:
                raise ValueError(f"expected.{key} must be explicit")
        if not isinstance(expected["formula"], str) or not expected["formula"].strip():
            raise ValueError("expected.formula must be a non-empty explicit string")
        if not isinstance(expected["composition"], Mapping) or not expected["composition"]:
            raise ValueError("expected.composition must be a non-empty explicit element-count mapping")
        atoms = tuple(dict(item) for item in raw["atoms"])
        bonds = tuple(dict(item) for item in raw["bonds"])
        if not atoms:
            raise ValueError("explicit atom graph is empty")
        ids = [str(atom.get("atom_id", "")) for atom in atoms]
        if any(not value for value in ids) or len(set(ids)) != len(ids):
            raise ValueError("atom_id values must be non-empty and unique")
        known = set(ids)
        for atom in atoms:
            if not atom.get("element"):
                raise ValueError(f"{atom.get('atom_id')}: element is required")
            if atom.get("position") is None:
                raise ValueError(f"{atom.get('atom_id')}: explicit 3D position is required")
            if len(atom["position"]) != 3:
                raise ValueError(f"{atom.get('atom_id')}: position must contain x,y,z")
            try:
                coordinates = [float(value) for value in atom["position"]]
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{atom.get('atom_id')}: position must be numeric") from exc
            if not all(math.isfinite(value) for value in coordinates):
                raise ValueError(f"{atom.get('atom_id')}: position must contain only finite values")
        for bond in bonds:
            if bond.get("atom1") not in known or bond.get("atom2") not in known:
                raise ValueError("bond references an unknown atom_id")
            if bond.get("atom1") == bond.get("atom2"):
                raise ValueError("self-bonds are invalid")
            if bond.get("kind") not in {"covalent", "coordination"}:
                raise ValueError("bond.kind must be covalent or coordination")
            if bond.get("kind") == "covalent" and bond.get("order") not in {1, 1.5, 2, 3}:
                raise ValueError("covalent bond.order must be 1, 1.5, 2 or 3")
            distance_range = bond.get("distance_range_angstrom")
            if not isinstance(distance_range, list) or len(distance_range) != 2:
                raise ValueError("every covalent/coordination bond requires distance_range_angstrom [min, max]")
            try:
                lower, upper = (float(value) for value in distance_range)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("bond distance range must be numeric") from exc
            if not math.isfinite(lower) or not math.isfinite(upper) or lower <= 0 or upper <= lower:
                raise ValueError("bond distance range must be finite, positive and increasing")
        if int(expected["atom_count"]) != len(atoms):
            raise ValueError("expected.atom_count differs from explicit atom graph")
        actual_composition = dict(Counter(str(atom["element"]) for atom in atoms))
        declared_composition = {}
        for element, count in expected["composition"].items():
            if (not isinstance(element, str) or not element or isinstance(count, bool)
                    or not isinstance(count, int) or count < 1):
                raise ValueError("expected.composition entries must be positive integer element counts")
            declared_composition[element] = count
        if declared_composition != actual_composition:
            raise ValueError("expected.composition differs from the explicit atom graph")
        if isinstance(expected["candidate_count"], bool) or not isinstance(expected["candidate_count"], int) or expected["candidate_count"] < 1:
            raise ValueError("expected.candidate_count must be an explicit positive integer")
        if not isinstance(raw["fragments"], Mapping):
            raise ValueError("fragments must be an explicit object")
        if not isinstance(raw["build_constraints"], Mapping):
            raise ValueError("build_constraints must be an object")
        constraints = dict(raw["build_constraints"])
        if not isinstance(constraints.get("candidate_transforms"), list):
            raise ValueError("build_constraints.candidate_transforms must be an explicit list")
        validate_candidate_transforms(constraints["candidate_transforms"], expected["candidate_count"], raw["fragments"], known)
        if "random_seed" not in constraints:
            raise ValueError("build_constraints.random_seed must be recorded (use null for deterministic non-random builds)")
        donor_atoms = constraints.get("donor_atoms")
        if not isinstance(donor_atoms, list) or any(item not in known for item in donor_atoms):
            raise ValueError("build_constraints.donor_atoms must list valid atom IDs (or an empty list)")
        for bond in bonds:
            if bond["kind"] == "coordination":
                if not (bond["atom1"] in donor_atoms or bond["atom2"] in donor_atoms):
                    raise ValueError("each coordination bond must reference an explicit donor atom")

        return cls("1.0.0", str(raw["project_id"]), str(model_id), atoms, bonds,
                   dict(raw["fragments"]), expected,
                   dict(raw["build_constraints"]), tuple(dict(x) for x in raw["evidence"]))
