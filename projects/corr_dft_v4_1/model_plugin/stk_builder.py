"""Evidence-gated STK provider for explicit dinuclear Paddlewheel recipes.

The provider intentionally supports only the public STK Paddlewheel topology.
It does not infer topology from composition and does not construct axial ligands.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping
import hashlib
import json
import math

from .builder import ModelCandidate


STK_VERSION = "2026.10.25.0"
STK_GIT_TAG = "v2026.10.25.0"
STK_GIT_COMMIT = "40224afeb9ecabfcbb4c420235d5171cd2b2e086"
STK_WHEEL_SHA256 = "a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201"


class STKBuilderError(ValueError):
    """A target-specific, fail-closed STK recipe or construction error."""


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_sha256(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    try:
        int(value, 16)
    except ValueError:
        return False
    return True


def _validate_evidence_refs(refs: Any, *, synthetic: bool, label: str) -> list[dict]:
    if not isinstance(refs, list) or not refs:
        raise STKBuilderError(f"{label}: at least one source EvidenceRef is required")
    validated = []
    for index, item in enumerate(refs):
        if not isinstance(item, Mapping):
            raise STKBuilderError(f"{label}[{index}]: EvidenceRef must be an object")
        required = ("evidence_id", "source_type", "source_uri", "source_sha256", "locator", "scope")
        missing = [key for key in required if not item.get(key)]
        if missing:
            raise STKBuilderError(f"{label}[{index}]: EvidenceRef missing {', '.join(missing)}")
        if not _is_sha256(item["source_sha256"]):
            raise STKBuilderError(f"{label}[{index}]: source_sha256 must be a 64-character SHA-256")
        if not isinstance(item["locator"], Mapping) or not item["locator"].get("kind") or not item["locator"].get("value"):
            raise STKBuilderError(f"{label}[{index}]: locator.kind and locator.value are required")
        if synthetic != (str(item["source_type"]).casefold() == "synthetic_test"):
            raise STKBuilderError(
                f"{label}[{index}]: synthetic_test EvidenceRefs are allowed only in a "
                "synthetic_test_only recipe; real recipes require source-backed EvidenceRefs"
            )
        validated.append(dict(item))
    return validated


@dataclass(frozen=True)
class STKAssemblySpec:
    """Validated 2D/source-graph recipe; no caller-supplied 3D coordinates required."""

    schema_version: str
    project_id: str
    model_id: str
    expected: Mapping[str, Any]
    build_constraints: Mapping[str, Any]
    assembly_recipe: Mapping[str, Any]
    evidence: tuple[Mapping[str, Any], ...]
    synthetic_test_only: bool

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "STKAssemblySpec":
        if not isinstance(raw, Mapping) or raw.get("schema_version") != "1.0.0":
            raise STKBuilderError("STK recipe schema_version must be '1.0.0'")
        model_id = raw.get("model_id")
        project_id = raw.get("project_id")
        if not isinstance(project_id, str) or not project_id.strip():
            raise STKBuilderError("project_id is required")
        if not isinstance(model_id, str) or not model_id.strip() or model_id in {".", ".."}:
            raise STKBuilderError("model_id must be a non-empty safe component")
        if raw.get("builder_backend") != "stk":
            raise STKBuilderError("builder_backend must explicitly equal 'stk'")
        recipe = raw.get("assembly_recipe")
        if not isinstance(recipe, Mapping):
            raise STKBuilderError(
                "assembly_recipe is required; formula-only input cannot build a coordination structure"
            )
        recipe = dict(recipe)
        if recipe.get("topology") != "Paddlewheel":
            raise STKBuilderError("unsupported STK topology; this provider accepts only evidenced Paddlewheel")
        synthetic = raw.get("synthetic_test_only") is True
        if raw.get("synthetic_test_only") not in (True, False, None):
            raise STKBuilderError("synthetic_test_only must be boolean")

        topology_refs = recipe.get("topology_evidence_refs")
        decision = recipe.get("topology_decision_record")
        if topology_refs:
            topology_evidence = _validate_evidence_refs(
                topology_refs, synthetic=synthetic, label="assembly_recipe.topology_evidence_refs"
            )
        elif isinstance(decision, Mapping):
            if decision.get("status") != "APPROVED" or not decision.get("decision_record_id") or not _is_sha256(decision.get("sha256")):
                raise STKBuilderError(
                    "topology_decision_record must be an approved, hash-pinned DecisionRecord"
                )
            topology_evidence = []
        else:
            raise STKBuilderError(
                "Paddlewheel topology requires source EvidenceRefs or an approved DecisionRecord; "
                "composition is not topology evidence"
            )
        evidence_refs = _validate_evidence_refs(
            recipe.get("evidence_refs"), synthetic=synthetic,
            label="assembly_recipe.evidence_refs",
        )

        metals_def = recipe.get("metal_building_blocks")
        ligand_defs = recipe.get("ligand_building_blocks")
        metals = recipe.get("metals")
        ligands = recipe.get("ligands")
        if not isinstance(metals_def, Mapping) or not metals_def:
            raise STKBuilderError("metal_building_blocks with charge and oxidation metadata are required")
        if not isinstance(ligand_defs, Mapping) or not ligand_defs:
            raise STKBuilderError("ligand_building_blocks with explicit molecular graphs are required")
        if not isinstance(metals, list) or len(metals) != 2:
            raise STKBuilderError("Paddlewheel requires exactly two explicit metal vertex assignments")
        if not isinstance(ligands, list) or len(ligands) != 4:
            raise STKBuilderError("Paddlewheel requires exactly four explicit bidentate ligand assignments")

        metal_vertices, ligand_vertices, placements = set(), set(), set()
        for item in metals:
            if not isinstance(item, Mapping):
                raise STKBuilderError("each metal assignment must be an object")
            vertex = item.get("vertex_id")
            placement = item.get("placement_id")
            block_id = item.get("building_block_id")
            if vertex not in (0, 1) or vertex in metal_vertices:
                raise STKBuilderError("metal vertex_id assignments must cover Paddlewheel vertices 0 and 1 once")
            if not isinstance(placement, str) or not placement or placement in placements:
                raise STKBuilderError("metal placement_id values must be non-empty and unique")
            if block_id not in metals_def:
                raise STKBuilderError(f"{placement}: unknown metal building_block_id {block_id!r}")
            metal_vertices.add(vertex)
            placements.add(placement)
            definition = metals_def[block_id]
            if not isinstance(definition, Mapping):
                raise STKBuilderError(f"{block_id}: metal building block definition must be an object")
            for key in ("element", "atom_id", "formal_charge", "oxidation_state"):
                if key not in definition or definition[key] in (None, ""):
                    raise STKBuilderError(f"{block_id}: explicit metal {key} is required")
            if isinstance(definition["formal_charge"], bool) or not isinstance(definition["formal_charge"], int):
                raise STKBuilderError(f"{block_id}: formal_charge must be an integer")
            if isinstance(definition["oxidation_state"], bool) or not isinstance(definition["oxidation_state"], int):
                raise STKBuilderError(f"{block_id}: oxidation_state must be an integer")
            _validate_evidence_refs(
                definition.get("evidence_refs"), synthetic=synthetic,
                label=f"metal_building_blocks.{block_id}.evidence_refs",
            )
        if metal_vertices != {0, 1}:
            raise STKBuilderError("metal vertex assignments are incomplete")

        for item in ligands:
            if not isinstance(item, Mapping):
                raise STKBuilderError("each ligand assignment must be an object")
            vertex = item.get("vertex_id")
            placement = item.get("placement_id")
            block_id = item.get("building_block_id")
            if vertex not in (0, 1, 2, 3) or vertex in ligand_vertices:
                raise STKBuilderError("ligand vertex_id assignments must cover vertices 0, 1, 2 and 3 once")
            if not isinstance(placement, str) or not placement or placement in placements:
                raise STKBuilderError("all metal/ligand placement_id values must be non-empty and globally unique")
            if block_id not in ligand_defs:
                raise STKBuilderError(f"{placement}: unknown ligand building_block_id {block_id!r}")
            ligand_vertices.add(vertex)
            placements.add(placement)
            definition = ligand_defs[block_id]
            if not isinstance(definition, Mapping):
                raise STKBuilderError(f"{block_id}: ligand building block definition must be an object")
            for key in ("smiles", "atom_ids", "donor_atom_ids", "formal_charge",
                        "protonation_state", "bond_distance_ranges",
                        "coordination_distance_range_angstrom", "evidence_refs"):
                if key not in definition or definition[key] in (None, ""):
                    raise STKBuilderError(f"{block_id}: explicit ligand {key} is required")
            atom_ids = definition["atom_ids"]
            donors = definition["donor_atom_ids"]
            if not isinstance(atom_ids, list) or not atom_ids or any(not isinstance(x, str) or not x for x in atom_ids):
                raise STKBuilderError(f"{block_id}: atom_ids must explicitly map every STK building-block atom")
            if len(set(atom_ids)) != len(atom_ids):
                raise STKBuilderError(f"{block_id}: atom_ids must be unique")
            if not isinstance(donors, list) or len(donors) != 2 or len(set(donors)) != 2:
                raise STKBuilderError(f"{block_id}: exactly two unambiguous donor_atom_ids are required")
            if any(donor not in atom_ids for donor in donors):
                raise STKBuilderError(f"{block_id}: donor_atom_ids must resolve to explicit atom_ids")
            if isinstance(definition["formal_charge"], bool) or not isinstance(definition["formal_charge"], int):
                raise STKBuilderError(f"{block_id}: formal_charge must be an integer")
            if not isinstance(definition["protonation_state"], str) or not definition["protonation_state"].strip():
                raise STKBuilderError(f"{block_id}: explicit protonation_state is required")
            _validate_distance_range(
                definition["coordination_distance_range_angstrom"],
                f"{block_id}.coordination_distance_range_angstrom",
            )
            if not isinstance(definition["bond_distance_ranges"], list) or not definition["bond_distance_ranges"]:
                raise STKBuilderError(f"{block_id}: explicit distance ranges for every covalent bond are required")
            _validate_evidence_refs(
                definition["evidence_refs"], synthetic=synthetic,
                label=f"ligand_building_blocks.{block_id}.evidence_refs",
            )
        if ligand_vertices != {0, 1, 2, 3}:
            raise STKBuilderError("ligand vertex assignments are incomplete")

        if "axial_ligands" not in recipe or not isinstance(recipe["axial_ligands"], list):
            raise STKBuilderError("axial_ligands must be explicitly declared; omission is not equivalent to none")
        if recipe["axial_ligands"]:
            components = [str(item.get("component", "unknown")) for item in recipe["axial_ligands"] if isinstance(item, Mapping)]
            raise STKBuilderError(
                "STK_UNSUPPORTED_AXIAL_LIGAND: Paddlewheel provider cannot safely attach axial components "
                f"({', '.join(components) or 'unspecified'}); target remains blocked"
            )
        if recipe.get("required_axial_ligands"):
            required_names = [
                str(item.get("component", "unknown")) for item in recipe["required_axial_ligands"]
                if isinstance(item, Mapping)
            ]
            raise STKBuilderError(
                "STK_UNSUPPORTED_REQUIRED_AXIAL_LIGAND: " +
                (", ".join(required_names) or "required axial ligand") +
                "; no axial species may be dropped or assigned an inferred site"
            )

        expected = raw.get("expected")
        if not isinstance(expected, Mapping):
            raise STKBuilderError("expected atom_count/formula/composition/charge/multiplicity/candidate_count are required")
        for key in ("atom_count", "formula", "composition", "charge", "multiplicity", "candidate_count"):
            if key not in expected or expected[key] is None:
                raise STKBuilderError(f"expected.{key} must be explicit")
        if isinstance(expected["atom_count"], bool) or not isinstance(expected["atom_count"], int) or expected["atom_count"] < 1:
            raise STKBuilderError("expected.atom_count must be a positive integer")
        if not isinstance(expected["formula"], str) or not expected["formula"].strip():
            raise STKBuilderError("expected.formula must be explicit")
        if not isinstance(expected["composition"], Mapping) or not expected["composition"]:
            raise STKBuilderError("expected.composition must be explicit")
        if any(not isinstance(k, str) or not k or isinstance(v, bool) or not isinstance(v, int) or v < 1
               for k, v in expected["composition"].items()):
            raise STKBuilderError("expected.composition must contain positive integer element counts")
        if sum(expected["composition"].values()) != expected["atom_count"]:
            raise STKBuilderError("expected.atom_count does not match expected.composition")
        if isinstance(expected["charge"], bool) or not isinstance(expected["charge"], int):
            raise STKBuilderError("expected.charge must be an explicit integer")
        if isinstance(expected["multiplicity"], bool) or not isinstance(expected["multiplicity"], int) or expected["multiplicity"] < 1:
            raise STKBuilderError("expected.multiplicity must be an explicit positive integer")
        if isinstance(expected["candidate_count"], bool) or not isinstance(expected["candidate_count"], int) or expected["candidate_count"] < 1:
            raise STKBuilderError("expected.candidate_count must be a positive integer")

        constraints = raw.get("build_constraints")
        if not isinstance(constraints, Mapping):
            raise STKBuilderError("build_constraints.candidate_variants is required")
        constraints = dict(constraints)
        variants = constraints.get("candidate_variants")
        if not isinstance(variants, list) or len(variants) != expected["candidate_count"]:
            raise STKBuilderError("candidate_variants must explicitly contain exactly expected.candidate_count entries")
        seen = set()
        for index, variant in enumerate(variants):
            if not isinstance(variant, Mapping):
                raise STKBuilderError(f"candidate_variants[{index}] must be an object")
            candidate_id = variant.get("candidate_id")
            if not isinstance(candidate_id, str) or not candidate_id or candidate_id in seen or candidate_id in {".", ".."} or "/" in candidate_id or "\\" in candidate_id:
                raise STKBuilderError("candidate_id values must be unique safe path components")
            seen.add(candidate_id)
            unsupported = set(variant) - {"candidate_id", "scale_multiplier"}
            if unsupported:
                raise STKBuilderError(
                    f"{candidate_id}: unsupported STK transform fields {sorted(unsupported)}; "
                    "only an explicitly reviewed scale_multiplier is implemented"
                )
            scale = variant.get("scale_multiplier", 1.0)
            if isinstance(scale, bool) or not isinstance(scale, (int, float)) or not math.isfinite(float(scale)) or float(scale) <= 0:
                raise STKBuilderError(f"{candidate_id}: scale_multiplier must be finite and positive")
        raw_evidence = raw.get("evidence", [])
        if raw_evidence:
            _validate_evidence_refs(raw_evidence, synthetic=synthetic, label="evidence")
        if not synthetic and not raw_evidence:
            raise STKBuilderError("source-backed project recipes require top-level source EvidenceRefs")
        return cls(
            schema_version="1.0.0", project_id=project_id, model_id=model_id,
            expected=dict(expected), build_constraints=constraints, assembly_recipe=recipe,
            evidence=tuple(dict(x) for x in raw_evidence),
            synthetic_test_only=synthetic,
        )


def _validate_distance_range(value: Any, label: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise STKBuilderError(f"{label} must be [minimum, maximum] in angstrom")
    try:
        lower, upper = float(value[0]), float(value[1])
    except (TypeError, ValueError, OverflowError) as exc:
        raise STKBuilderError(f"{label} must contain numeric values") from exc
    if not math.isfinite(lower) or not math.isfinite(upper) or lower <= 0 or upper <= lower:
        raise STKBuilderError(f"{label} must be finite, positive and increasing")
    return [lower, upper]


def _load_stk():
    try:
        import stk
    except ImportError as exc:
        raise RuntimeError(
            f"optional STK provider requires stk=={STK_VERSION}; install requirements-corr-stk.txt"
        ) from exc
    from importlib import metadata
    installed = metadata.version("stk")
    if installed != STK_VERSION:
        raise RuntimeError(f"STK version mismatch: required {STK_VERSION}, found {installed}")
    return stk


def _build_metal_block(stk, definition: Mapping[str, Any]):
    element = str(definition["element"])
    charge = int(definition["formal_charge"])
    atom_class = getattr(stk, element, None)
    if atom_class is None:
        raise STKBuilderError(f"unsupported STK metal element class: {element}")
    if charge == 0:
        smiles = f"[{element}]"
    elif charge > 0:
        smiles = f"[{element}+{charge}]"
    else:
        smiles = f"[{element}-{abs(charge)}]"
    try:
        block = stk.BuildingBlock(
            smiles=smiles,
            functional_groups=(
                stk.SingleAtom(atom_class(0, charge=charge))
                for _ in range(4)
            ),
            position_matrix=[[0.0, 0.0, 0.0]],
        )
    except Exception as exc:
        raise STKBuilderError(f"metal {element}: STK BuildingBlock creation failed: {exc}") from exc
    if block.get_num_atoms() != 1 or block.get_num_functional_groups() != 4:
        raise STKBuilderError(f"metal {element}: expected one atom and four functional groups")
    if sum(atom.get_charge() for atom in block.get_atoms()) != charge:
        raise STKBuilderError(f"metal {element}: SMILES and formal_charge metadata disagree")
    return block


def _build_ligand_block(stk, definition: Mapping[str, Any]):
    try:
        source = stk.BuildingBlock(smiles=str(definition["smiles"]))
    except Exception as exc:
        raise STKBuilderError(f"ligand SMILES could not be parsed/embedded: {exc}") from exc
    source_atoms = tuple(source.get_atoms())
    atom_ids = list(definition["atom_ids"])
    if len(source_atoms) != len(atom_ids):
        raise STKBuilderError(
            f"ligand atom mapping is incomplete: SMILES expands to {len(source_atoms)} atoms "
            f"(including explicit hydrogens), but {len(atom_ids)} atom_ids were supplied"
        )
    index_by_id = {atom_id: index for index, atom_id in enumerate(atom_ids)}
    donor_ids = list(definition["donor_atom_ids"])
    donor_atoms = tuple(source_atoms[index_by_id[atom_id]] for atom_id in donor_ids)
    functional_groups = tuple(
        stk.GenericFunctionalGroup(
            atoms=(atom,), bonders=(atom,), deleters=(), placers=(atom,)
        )
        for atom in donor_atoms
    )
    try:
        block = stk.BuildingBlock.init_from_molecule(
            molecule=source, functional_groups=functional_groups
        )
    except Exception as exc:
        raise STKBuilderError(f"ligand functional-group construction failed: {exc}") from exc
    formal_charge = sum(atom.get_charge() for atom in source_atoms)
    if formal_charge != int(definition["formal_charge"]):
        raise STKBuilderError(
            f"ligand formal charge mismatch: graph has {formal_charge}, recipe declares {definition['formal_charge']}"
        )
    if block.get_num_functional_groups() != 2:
        raise STKBuilderError("each Paddlewheel ligand must expose exactly two explicit donor functional groups")

    declared_ranges = {}
    for index, item in enumerate(definition["bond_distance_ranges"]):
        if not isinstance(item, Mapping) or not item.get("atom1_id") or not item.get("atom2_id"):
            raise STKBuilderError(f"bond_distance_ranges[{index}] must identify atom1_id and atom2_id")
        atom1, atom2 = str(item["atom1_id"]), str(item["atom2_id"])
        if atom1 not in index_by_id or atom2 not in index_by_id or atom1 == atom2:
            raise STKBuilderError(f"bond_distance_ranges[{index}] references an unknown or identical atom")
        key = tuple(sorted((atom1, atom2)))
        if key in declared_ranges:
            raise STKBuilderError(f"duplicate ligand bond distance range for {key}")
        declared_ranges[key] = _validate_distance_range(
            item.get("distance_range_angstrom"), f"bond_distance_ranges[{index}].distance_range_angstrom"
        )
    actual_ranges = set()
    for bond in block.get_bonds():
        atom1 = atom_ids[bond.get_atom1().get_id()]
        atom2 = atom_ids[bond.get_atom2().get_id()]
        actual_ranges.add(tuple(sorted((atom1, atom2))))
    if set(declared_ranges) != actual_ranges:
        missing = sorted(actual_ranges - set(declared_ranges))
        extra = sorted(set(declared_ranges) - actual_ranges)
        raise STKBuilderError(
            f"ligand covalent graph/range mapping mismatch; missing ranges={missing}, extra ranges={extra}"
        )
    return block, index_by_id, declared_ranges


def build_stk_candidates(
    spec: STKAssemblySpec,
    output_dir: str | Path,
) -> list[ModelCandidate]:
    """Call the real STK Paddlewheel API and export provenance-complete ASE/extxyz candidates."""
    if not isinstance(spec, STKAssemblySpec):
        raise TypeError("build_stk_candidates requires a validated STKAssemblySpec")
    stk = _load_stk()
    try:
        import numpy as np
        from ase import Atoms
        from ase.data import chemical_symbols
        from ase.io import read, write
    except ImportError as exc:
        raise RuntimeError("ASE and NumPy are required for STK candidate export/read-back") from exc

    recipe = spec.assembly_recipe
    metal_defs = recipe["metal_building_blocks"]
    ligand_defs = recipe["ligand_building_blocks"]
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    candidates = []
    for variant in spec.build_constraints["candidate_variants"]:
        candidate_id = str(variant["candidate_id"])
        folder = root / candidate_id
        if folder.exists():
            raise FileExistsError(f"{candidate_id}: candidate output already exists; refusing to overwrite")
        metal_assignments = {}
        ligand_assignments = {}
        placement_records = {}
        ligand_mapping = {}
        for assignment in recipe["metals"]:
            definition = metal_defs[assignment["building_block_id"]]
            block = _build_metal_block(stk, definition)
            placement_id = str(assignment["placement_id"])
            metal_assignments[block] = (int(assignment["vertex_id"]),)
            placement_records[id(block)] = {
                "placement_id": placement_id, "building_block_id": str(assignment["building_block_id"]),
                "vertex_id": int(assignment["vertex_id"]), "kind": "metal",
                "atom_ids": [str(definition["atom_id"])], "definition": definition,
            }
        for assignment in recipe["ligands"]:
            block_id = str(assignment["building_block_id"])
            definition = ligand_defs[block_id]
            block, index_by_id, bond_ranges = _build_ligand_block(stk, definition)
            placement_id = str(assignment["placement_id"])
            ligand_assignments[block] = (int(assignment["vertex_id"]),)
            placement_records[id(block)] = {
                "placement_id": placement_id, "building_block_id": block_id,
                "vertex_id": int(assignment["vertex_id"]), "kind": "ligand",
                "atom_ids": [str(x) for x in definition["atom_ids"]],
                "definition": definition,
            }
            ligand_mapping[placement_id] = {
                "index_by_id": index_by_id, "bond_ranges": bond_ranges,
                "coordination_range": _validate_distance_range(
                    definition["coordination_distance_range_angstrom"],
                    f"{block_id}.coordination_distance_range_angstrom",
                ),
            }

        if len({id(x) for x in metal_assignments}) != 2 or len({id(x) for x in ligand_assignments}) != 4:
            raise STKBuilderError(f"{candidate_id}: every vertex must receive its own distinct BuildingBlock instance")

        # Public STK API: heterogeneous BuildingBlocks are assigned per Paddlewheel vertex.
        topology_graph = stk.metal_complex.Paddlewheel(
            metals=metal_assignments,
            ligands=ligand_assignments,
            reaction_factory=stk.DativeReactionFactory(
                stk.GenericReactionFactory(
                    bond_orders={
                        frozenset({stk.GenericFunctionalGroup, stk.SingleAtom}): 9,
                    },
                ),
            ),
            scale_multiplier=float(variant.get("scale_multiplier", 1.0)),
        )
        try:
            constructed = stk.ConstructedMolecule(topology_graph=topology_graph)
        except Exception as exc:
            raise STKBuilderError(f"{candidate_id}: real stk.metal_complex.Paddlewheel construction failed: {exc}") from exc

        atoms = tuple(constructed.get_atoms())
        atom_infos = tuple(constructed.get_atom_infos())
        if len(atoms) != len(atom_infos) or not atoms:
            raise STKBuilderError(f"{candidate_id}: STK atom/source-info cardinality mismatch")
        info_by_atom_id = {info.get_atom().get_id(): info for info in atom_infos}
        if len(info_by_atom_id) != len(atom_infos):
            raise STKBuilderError(f"{candidate_id}: STK returned duplicate constructed atom IDs")

        output_ids, source_ids, placement_ids, block_ids, vertices = [], [], [], [], []
        symbols, positions, formal_charges = [], [], []
        source_map = {}
        placement_atom_ids = {}
        for atom in atoms:
            info = info_by_atom_id.get(atom.get_id())
            if info is None:
                raise STKBuilderError(f"{candidate_id}: STK atom {atom.get_id()} has no AtomInfo")
            source_atom = info.get_building_block_atom()
            source_block = info.get_building_block()
            if source_atom is None or source_block is None:
                raise STKBuilderError(
                    f"{candidate_id}: STK added an atom without source BuildingBlock provenance; refusing incomplete mapping"
                )
            placement = placement_records.get(id(source_block))
            if placement is None:
                raise STKBuilderError(
                    f"{candidate_id}: cannot map an STK BuildingBlock back to its declared vertex assignment"
                )
            local_id = int(source_atom.get_id())
            atom_names = placement["atom_ids"]
            if local_id < 0 or local_id >= len(atom_names):
                raise STKBuilderError(f"{candidate_id}: source atom index {local_id} is outside explicit atom mapping")
            source_atom_id = atom_names[local_id]
            placement_id = placement["placement_id"]
            output_atom_id = f"{placement_id}:{source_atom_id}"
            if output_atom_id in output_ids:
                raise STKBuilderError(f"{candidate_id}: output atom identity collision: {output_atom_id}")
            output_ids.append(output_atom_id)
            source_ids.append(source_atom_id)
            placement_ids.append(placement_id)
            block_ids.append(placement["building_block_id"])
            vertices.append(str(placement["vertex_id"]))
            symbols.append(chemical_symbols[atom.get_atomic_number()])
            position = [float(value) for value in constructed.get_position_matrix()[atom.get_id()]]
            if len(position) != 3 or not all(math.isfinite(value) for value in position):
                raise STKBuilderError(f"{candidate_id}: STK returned non-finite coordinates")
            positions.append(position)
            formal_charges.append(int(atom.get_charge()))
            source_map[atom.get_id()] = {
                "atom_id": output_atom_id, "source_atom_id": source_atom_id,
                "placement_id": placement_id, "building_block_id": placement["building_block_id"],
                "vertex_id": int(placement["vertex_id"]),
                "building_block_id_stk": info.get_building_block_id(),
                "local_atom_id": local_id, "kind": placement["kind"],
            }
            placement_atom_ids.setdefault(placement_id, set()).add(source_atom_id)

        for placement in placement_records.values():
            if placement_atom_ids.get(placement["placement_id"], set()) != set(placement["atom_ids"]):
                raise STKBuilderError(
                    f"{candidate_id}: incomplete atom mapping for placement {placement['placement_id']}"
                )

        composition = dict(Counter(symbols))
        if len(atoms) != int(spec.expected["atom_count"]):
            raise STKBuilderError(
                f"{candidate_id}: atom-count mismatch; STK built {len(atoms)}, recipe expects {spec.expected['atom_count']}"
            )
        if composition != dict(spec.expected["composition"]):
            has_sn_metal = any(
                str(metal_defs[m["building_block_id"]]["element"]).casefold() == "sn"
                for m in recipe["metals"]
            )
            if has_sn_metal and "H" in spec.expected["composition"]:
                raise STKBuilderError(
                    f"{candidate_id}: STK_ASSEMBLY_COMPOSITION_MISMATCH; expected composition includes atoms not "
                    "provided by the declared building blocks. SnCu-20's H2O component cannot be omitted; "
                    "an evidenced axial-water extension is not supported by this provider."
                )
            raise STKBuilderError(
                f"{candidate_id}: element composition mismatch; STK built {composition}, expected {dict(spec.expected['composition'])}"
            )
        formula = Atoms(numbers=[atom.get_atomic_number() for atom in atoms]).get_chemical_formula(mode="hill")
        if formula != str(spec.expected["formula"]):
            raise STKBuilderError(
                f"{candidate_id}: formula mismatch; STK built {formula}, recipe expects {spec.expected['formula']}"
            )
        if sum(formal_charges) != int(spec.expected["charge"]):
            raise STKBuilderError(
                f"{candidate_id}: atom formal-charge sum {sum(formal_charges)} differs from expected charge {spec.expected['charge']}"
            )

        topology_bonds = []
        coordination_edges = []
        atom_id_by_stk_id = {source_id: data["atom_id"] for source_id, data in source_map.items()}
        for bond in constructed.get_bonds():
            source1, source2 = bond.get_atom1().get_id(), bond.get_atom2().get_id()
            if source1 not in source_map or source2 not in source_map:
                raise STKBuilderError(f"{candidate_id}: output bond references an unmapped STK atom")
            left, right = source_map[source1], source_map[source2]
            if int(bond.get_order()) == 9:
                ligand_side = left if left["kind"] == "ligand" else right if right["kind"] == "ligand" else None
                metal_side = left if left["kind"] == "metal" else right if right["kind"] == "metal" else None
                if ligand_side is None or metal_side is None:
                    raise STKBuilderError(f"{candidate_id}: STK dative bond is not a declared metal-ligand edge")
                distance_range = ligand_mapping[ligand_side["placement_id"]]["coordination_range"]
                edge = {
                    "atom1": metal_side["atom_id"], "atom2": ligand_side["atom_id"],
                    "metal_placement_id": metal_side["placement_id"],
                    "ligand_placement_id": ligand_side["placement_id"],
                    "donor_atom_id": ligand_side["atom_id"],
                    "distance_range_angstrom": distance_range,
                }
                coordination_edges.append(edge)
                kind = "coordination"
                order = 9
            else:
                if left["placement_id"] != right["placement_id"] or left["kind"] != "ligand":
                    raise STKBuilderError(f"{candidate_id}: unexpected non-dative bond between different BuildingBlocks")
                pair = tuple(sorted((left["source_atom_id"], right["source_atom_id"])))
                definition = next(
                    value["definition"] for value in placement_records.values()
                    if value["placement_id"] == left["placement_id"]
                )
                declared = {
                    tuple(sorted((str(item["atom1_id"]), str(item["atom2_id"])))):
                    _validate_distance_range(item["distance_range_angstrom"], "bond distance range")
                    for item in definition["bond_distance_ranges"]
                }
                if pair not in declared:
                    raise STKBuilderError(f"{candidate_id}: output covalent bond {pair} lacks an explicit distance range")
                distance_range = declared[pair]
                kind = "covalent"
                order = float(bond.get_order())
            topology_bonds.append({
                "atom1": left["atom_id"], "atom2": right["atom_id"],
                "kind": kind, "order": order,
                "distance_range_angstrom": distance_range,
            })
        if len(coordination_edges) != 8:
            raise STKBuilderError(
                f"{candidate_id}: Paddlewheel must yield eight metal-donor coordination edges; found {len(coordination_edges)}"
            )

        folder.mkdir(parents=True, exist_ok=False)
        structure_path = folder / "structure.extxyz"
        topology_path = folder / "topology.json"
        metadata_path = folder / "metadata.json"
        structure = Atoms(numbers=[atom.get_atomic_number() for atom in atoms],
                          positions=np.asarray(positions, dtype=float), pbc=False)
        for name, values in (
            ("atom_id", output_ids), ("source_atom_id", source_ids),
            ("placement_id", placement_ids), ("building_block_id", block_ids),
            ("vertex_id", vertices),
        ):
            structure.new_array(name, np.asarray(values, dtype=str))
        structure.info["charge"] = int(spec.expected["charge"])
        structure.info["multiplicity"] = int(spec.expected["multiplicity"])
        structure.info["structure_provider"] = "stk"
        structure.info["stk_version"] = STK_VERSION
        write(str(structure_path), structure, format="extxyz")

        readback = read(str(structure_path), index=0, format="extxyz")
        readback_ids = [str(value) for value in readback.arrays.get("atom_id", [])]
        if (len(readback) != len(atoms)
                or readback.get_chemical_symbols() != symbols
                or readback_ids != output_ids
                or not np.array_equal(readback.arrays.get("source_atom_id"), np.asarray(source_ids, dtype=str))
                or not np.array_equal(readback.arrays.get("placement_id"), np.asarray(placement_ids, dtype=str))
                or not np.array_equal(readback.arrays.get("building_block_id"), np.asarray(block_ids, dtype=str))
                or not np.array_equal(readback.arrays.get("vertex_id"), np.asarray(vertices, dtype=str))
                or readback.pbc.tolist() != [False, False, False]
                or not np.all(np.isfinite(readback.get_positions()))
                or not np.allclose(readback.get_positions(), np.asarray(positions), atol=1e-8, rtol=0)):
            raise STKBuilderError(f"{candidate_id}: extxyz read-back did not preserve identities, composition, coordinates or non-periodic cell semantics")

        topology_payload = {
            "schema_version": "1.0.0",
            "project_id": spec.project_id,
            "model_id": spec.model_id,
            "candidate_id": candidate_id,
            "atoms": [
                {
                    "atom_id": output_ids[i], "source_atom_id": source_ids[i],
                    "placement_id": placement_ids[i], "building_block_id": block_ids[i],
                    "vertex_id": int(vertices[i]), "element": symbols[i],
                    "formal_charge": formal_charges[i], "position": positions[i],
                    "source_local_atom_id": source_map[atoms[i].get_id()]["local_atom_id"],
                    "stk_building_block_id": source_map[atoms[i].get_id()]["building_block_id_stk"],
                }
                for i in range(len(atoms))
            ],
            "bonds": topology_bonds,
            "donor_atoms": [edge["donor_atom_id"] for edge in coordination_edges],
            "coordination_edges": coordination_edges,
            "coordination_graph": {
                "topology": "Paddlewheel",
                "metal_vertices": [0, 1], "ligand_vertices": [0, 1, 2, 3],
                "edge_count": len(coordination_edges),
            },
            "source_atom_mapping": source_map,
            "source_evidence_refs": _all_source_evidence_refs(spec, recipe),
            "formal_charge": int(spec.expected["charge"]),
            "multiplicity": int(spec.expected["multiplicity"]),
            "pbc": [False, False, False],
            "cell_angstrom": readback.cell.array.tolist(),
        }
        topology_path.write_text(
            json.dumps(topology_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        metadata = {
            "schema_version": "1.0.0",
            "project_id": spec.project_id, "model_id": spec.model_id,
            "candidate_id": candidate_id, "builder_backend": "stk",
            "provider": {
                "name": "stk", "version": STK_VERSION, "git_tag": STK_GIT_TAG,
                "git_tag_commit": STK_GIT_COMMIT, "wheel_sha256": STK_WHEEL_SHA256,
                "license": "MIT",
                "build_provenance": "NOT_PUBLISHED_BY_PYPI_FOR_THIS_RELEASE; wheel SHA-256 is a download-integrity checksum, not an attestation",
            },
            "topology": "Paddlewheel",
            "synthetic_test_only": spec.synthetic_test_only,
            "production_ready": False,
            "recipe_sha256": _canonical_sha256({
                "assembly_recipe": recipe, "expected": dict(spec.expected),
                "build_constraints": dict(spec.build_constraints),
            }),
            "source_evidence_refs": topology_payload["source_evidence_refs"],
            "topology_decision_record": dict(recipe["topology_decision_record"]) if isinstance(recipe.get("topology_decision_record"), Mapping) else None,
            "input_recipe": dict(recipe),
            "build_constraints": dict(spec.build_constraints),
            "expected": dict(spec.expected),
            "coordination_edge_count": len(coordination_edges),
            "atom_mapping_complete": True,
            "extxyz_readback_verified": True,
            "scale_multiplier": float(variant.get("scale_multiplier", 1.0)),
        }
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        digest = hashlib.sha256(structure_path.read_bytes()).hexdigest()
        candidates.append(ModelCandidate(
            candidate_id=candidate_id, structure_path=structure_path,
            topology_path=topology_path, metadata_path=metadata_path,
            sha256=digest, metadata=metadata,
        ))
    return candidates


def _all_source_evidence_refs(spec: STKAssemblySpec, recipe: Mapping[str, Any]) -> list[dict]:
    refs = [dict(item) for item in spec.evidence]
    refs.extend(dict(item) for item in recipe.get("evidence_refs", []))
    refs.extend(dict(item) for item in recipe.get("topology_evidence_refs", []))
    for definition in recipe["metal_building_blocks"].values():
        refs.extend(dict(item) for item in definition.get("evidence_refs", []))
    for definition in recipe["ligand_building_blocks"].values():
        refs.extend(dict(item) for item in definition.get("evidence_refs", []))
    decision = recipe.get("topology_decision_record")
    if isinstance(decision, Mapping):
        refs.append({
            "evidence_id": str(decision["decision_record_id"]),
            "source_type": "approved_decision_record",
            "source_uri": str(decision.get("source_uri", "")),
            "source_sha256": str(decision["sha256"]),
            "locator": {"kind": "decision_record", "value": str(decision["decision_record_id"])},
            "scope": "Paddlewheel topology approval",
            "status": decision["status"],
        })
    # Preserve each source record once while retaining different scopes/locators.
    unique = {}
    for item in refs:
        key = _canonical_sha256(item)
        unique[key] = item
    return list(unique.values())
