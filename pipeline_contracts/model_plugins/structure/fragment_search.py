"""Reusable source-backed fragment assembly and constrained ASE global search.

The adapter delegates molecular construction to STK and global exploration/local
relaxation to ASE. It does not implement a parallel molecular mechanics or
electronic-energy model. Candidates remain review-only and unapproved.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import json
import math
import re
import shutil
import threading
from pathlib import Path
from typing import Any, Mapping

from .core import (
    artifact_record,
    decision_result,
    failed_result,
    jsonable,
    read_ase_source,
    sha256_file,
    validate_source_spec,
    write_json,
)

PLUGIN_SCHEMA_VERSION = "1.0.0"
STK_SUPPORTED_VERSION = "2026.10.25.0"
STK_WHEEL_SHA256 = "a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201"
_ASE_RUN_LOCK = threading.Lock()
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


class FragmentRecipeError(ValueError):
    """A source, fragment, topology, or search contract is incomplete."""


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(
        jsonable(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _vector(value: Any, field: str) -> tuple[float, float, float]:
    try:
        result = tuple(float(item) for item in value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise FragmentRecipeError(f"{field} must be a finite 3-vector") from exc
    if len(result) != 3 or not all(math.isfinite(item) for item in result):
        raise FragmentRecipeError(f"{field} must be a finite 3-vector")
    return result


def _positive_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FragmentRecipeError(f"{field} must be a positive finite number")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise FragmentRecipeError(f"{field} must be a positive finite number")
    return number


def _safe_fragment_id(value: Any) -> str:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise FragmentRecipeError(
            "fragment_id must be a safe filename component "
            "(letters, digits, dot, underscore, hyphen)"
        )
    return value


def _load_stk():
    try:
        import stk
    except ImportError as exc:
        raise RuntimeError("STK is required; install requirements-fragment-search.txt") from exc
    installed = importlib.metadata.version("stk")
    if installed != STK_SUPPORTED_VERSION:
        raise RuntimeError(
            f"this adapter is validated against stk=={STK_SUPPORTED_VERSION}; found {installed}"
        )
    return stk, installed


def _source_evidence(fragment: Mapping[str, Any], expected_sha: str) -> dict[str, Any]:
    evidence = fragment.get("evidence_ref")
    if not isinstance(evidence, Mapping):
        raise FragmentRecipeError(
            f"{fragment.get('fragment_id')}: evidence_ref must be a source EvidenceRef object"
        )
    evidence_id = evidence.get("evidence_id", evidence.get("id"))
    uri = evidence.get("uri", evidence.get("source_uri"))
    evidence_sha = evidence.get("sha256", evidence.get("source_sha256"))
    if not isinstance(evidence_id, str) or not evidence_id.strip():
        raise FragmentRecipeError("evidence_ref.evidence_id must be non-empty")
    if not isinstance(uri, str) or not uri.strip():
        raise FragmentRecipeError("evidence_ref.uri must be non-empty")
    if isinstance(evidence.get("derived_artifact_sha256"), str):
        # An audited source conversion has two different immutable byte streams:
        # source_sha256 identifies the original EvidenceRef; derived_artifact_sha256
        # identifies the exact MOL/SDF bytes opened by STK. Never conflate them.
        parent_sha = evidence.get("source_sha256")
        derived_sha = evidence.get("derived_artifact_sha256")
        if (
            not isinstance(parent_sha, str)
            or len(parent_sha) != 64
            or not isinstance(derived_sha, str)
            or derived_sha.lower() != expected_sha.lower()
            or not evidence.get("derived_from_source_artifact_id")
        ):
            raise FragmentRecipeError(
                f"{fragment.get('fragment_id')}: derived EvidenceRef must preserve a parent SHA and match the derived MOL/SDF SHA"
            )
    elif not isinstance(evidence_sha, str) or evidence_sha.lower() != expected_sha.lower():
        raise FragmentRecipeError(
            f"{fragment.get('fragment_id')}: EvidenceRef SHA-256 must match source bytes"
        )
    return jsonable(evidence)


def _validate_recipe(recipe: Mapping[str, Any], stk):
    if not isinstance(recipe, Mapping):
        raise FragmentRecipeError("recipe must be a Mapping")
    fragments_raw = recipe.get("fragments")
    if not isinstance(fragments_raw, list) or len(fragments_raw) < 2:
        raise FragmentRecipeError("recipe.fragments must contain at least two source-backed fragments")
    random_seed = recipe.get("random_seed")
    if isinstance(random_seed, bool) or not isinstance(random_seed, int) or random_seed < 0:
        raise FragmentRecipeError("recipe.random_seed must be an explicit non-negative integer")
    internal_bond_tolerance = _positive_number(
        recipe.get("internal_bond_distance_tolerance_angstrom"),
        "internal_bond_distance_tolerance_angstrom",
    )

    prepared = []
    by_id: dict[str, dict[str, Any]] = {}
    for position, raw in enumerate(fragments_raw):
        if not isinstance(raw, Mapping):
            raise FragmentRecipeError(f"fragments[{position}] must be an object")
        fragment_id = _safe_fragment_id(raw.get("fragment_id"))
        if fragment_id in by_id:
            raise FragmentRecipeError(f"duplicate fragment_id: {fragment_id}")
        role = raw.get("role")
        if role not in {"metal", "ligand"}:
            raise FragmentRecipeError(f"{fragment_id}: role must be metal or ligand")
        site = _vector(raw.get("site_position_angstrom"), f"{fragment_id}.site_position_angstrom")
        source = raw.get("source")
        source_path, source_sha, source_issues = validate_source_spec(
            source, f"fragments[{position}].source"
        )
        if source_issues:
            raise FragmentRecipeError("; ".join(source_issues))
        if source_path.suffix.lower() not in {".mol", ".sdf"}:
            raise FragmentRecipeError(
                f"{fragment_id}: STK source loading is restricted to MDL V3000 .mol/.sdf; "
                "convert other formats with an audited reader and preserve the conversion map"
            )
        evidence_ref = _source_evidence(raw, source_sha)
        atom_ids = raw.get("atom_ids")
        if (
            not isinstance(atom_ids, list)
            or not atom_ids
            or any(not isinstance(atom_id, str) or not atom_id.strip() for atom_id in atom_ids)
            or len(atom_ids) != len(set(atom_ids))
        ):
            raise FragmentRecipeError(
                f"{fragment_id}.atom_ids must be one non-empty unique source ID per file atom, in file order"
            )
        base = stk.BuildingBlock.init_from_file(str(source_path))
        source_atoms = tuple(base.get_atoms())
        if len(source_atoms) != len(atom_ids):
            raise FragmentRecipeError(
                f"{fragment_id}: atom_ids count {len(atom_ids)} does not match source file atom count {len(source_atoms)}"
            )
        if [int(atom.get_id()) for atom in source_atoms] != list(range(len(source_atoms))):
            raise FragmentRecipeError(f"{fragment_id}: STK source atom IDs are not contiguous from zero")
        source_atom_by_id = dict(zip(atom_ids, source_atoms))
        record: dict[str, Any] = {
            "fragment_id": fragment_id,
            "role": role,
            "site_position_angstrom": list(site),
            "source_path": source_path,
            "source_sha256": source_sha,
            "source_size_bytes": source_path.stat().st_size,
            "source_atom_ids": list(atom_ids),
            "source_atom_by_id": source_atom_by_id,
            "base_block": base,
            "evidence_ref": evidence_ref,
            "source_spec": dict(source),
            "internal_bond_distance_tolerance_angstrom": internal_bond_tolerance,
        }
        if role == "metal":
            anchor = raw.get("metal_anchor_atom_id")
            if not isinstance(anchor, str) or anchor not in source_atom_by_id:
                raise FragmentRecipeError(
                    f"{fragment_id}.metal_anchor_atom_id must identify one source atom"
                )
            record["metal_anchor_atom_id"] = anchor
        else:
            donors = raw.get("donor_atom_ids")
            if (
                not isinstance(donors, list)
                or len(donors) not in {1, 2}
                or len(donors) != len(set(donors))
                or any(not isinstance(donor, str) or donor not in source_atom_by_id for donor in donors)
            ):
                raise FragmentRecipeError(
                    f"{fragment_id}.donor_atom_ids must explicitly list one or two unique source atom IDs"
                )
            record["donor_atom_ids"] = list(donors)
        prepared.append(record)
        by_id[fragment_id] = record

    metal_fragments = [item for item in prepared if item["role"] == "metal"]
    ligand_fragments = [item for item in prepared if item["role"] == "ligand"]
    if not metal_fragments or not ligand_fragments:
        raise FragmentRecipeError("at least one metal fragment and one ligand fragment are required")

    edges_raw = recipe.get("coordination_edges")
    if not isinstance(edges_raw, list) or not edges_raw:
        raise FragmentRecipeError("coordination_edges must explicitly connect metal and ligand donors")
    edge_by_ligand_donor: dict[tuple[str, str], dict[str, Any]] = {}
    edge_records = []
    for index, raw_edge in enumerate(edges_raw):
        if not isinstance(raw_edge, Mapping):
            raise FragmentRecipeError(f"coordination_edges[{index}] must be an object")
        metal_id = raw_edge.get("metal_fragment_id")
        ligand_id = raw_edge.get("ligand_fragment_id")
        metal_atom_id = raw_edge.get("metal_atom_id")
        ligand_atom_id = raw_edge.get("ligand_atom_id")
        metal = by_id.get(str(metal_id))
        ligand = by_id.get(str(ligand_id))
        if metal is None or metal["role"] != "metal":
            raise FragmentRecipeError(f"coordination_edges[{index}] references an unknown metal fragment")
        if ligand is None or ligand["role"] != "ligand":
            raise FragmentRecipeError(f"coordination_edges[{index}] references an unknown ligand fragment")
        if metal_atom_id != metal["metal_anchor_atom_id"]:
            raise FragmentRecipeError(
                f"coordination_edges[{index}] metal_atom_id must equal the fragment's explicit metal anchor"
            )
        if ligand_atom_id not in ligand["donor_atom_ids"]:
            raise FragmentRecipeError(
                f"coordination_edges[{index}] ligand_atom_id is not a declared donor"
            )
        key = (str(ligand_id), str(ligand_atom_id))
        if key in edge_by_ligand_donor:
            raise FragmentRecipeError(f"ligand donor is mapped more than once: {key}")
        distance_range = raw_edge.get("distance_range_angstrom")
        if not isinstance(distance_range, list) or len(distance_range) != 2:
            raise FragmentRecipeError(
                f"coordination_edges[{index}].distance_range_angstrom must contain [min, max]"
            )
        lower = _positive_number(distance_range[0], "coordination distance lower bound")
        upper = _positive_number(distance_range[1], "coordination distance upper bound")
        if upper <= lower:
            raise FragmentRecipeError("coordination distance upper bound must exceed lower bound")
        edge = {
            "metal_fragment_id": str(metal_id),
            "ligand_fragment_id": str(ligand_id),
            "metal_source_atom_id": str(metal_atom_id),
            "ligand_source_atom_id": str(ligand_atom_id),
            "distance_range_angstrom": [lower, upper],
        }
        edge_by_ligand_donor[key] = edge
        edge_records.append(edge)

    expected_donors = {
        (fragment["fragment_id"], donor)
        for fragment in ligand_fragments
        for donor in fragment["donor_atom_ids"]
    }
    if set(edge_by_ligand_donor) != expected_donors:
        missing = sorted(expected_donors - set(edge_by_ligand_donor))
        extra = sorted(set(edge_by_ligand_donor) - expected_donors)
        raise FragmentRecipeError(
            f"every declared ligand donor must map to exactly one metal edge; missing={missing}, extra={extra}"
        )
    return prepared, by_id, metal_fragments, ligand_fragments, edge_records, edge_by_ligand_donor


def assemble_source_backed_fragments(
    recipe: Mapping[str, Any],
    output_dir: str | Path,
) -> dict[str, Any]:
    """Assemble source-backed MOL/SDF fragments using STK's public topology API.

    The recipe requires explicit fragment atom IDs, anchor/donor atom IDs,
    topology edges, site positions, EvidenceRefs and a random seed. The output
    is an unapproved initial candidate, not a chemically validated structure.
    """
    plugin = "stk_source_backed_fragment_assembly"
    root = Path(output_dir).expanduser().resolve()
    if root.exists():
        return decision_result("output_dir already exists; no files are overwritten", plugin=plugin)
    try:
        stk, stk_version = _load_stk()
        import numpy as np
        (
            fragments,
            by_id,
            metal_fragments,
            ligand_fragments,
            edge_records,
            edge_by_ligand_donor,
        ) = _validate_recipe(recipe, stk)
        recipe_sha = _canonical_sha256(recipe)

        metal_vertices = {}
        ligand_vertices = {}
        metal_blocks = {}
        ligand_blocks = {}
        block_records = {}

        class SourceDrivenBiDentateLigandVertex(
            stk.metal_complex.BiDentateLigandVertex
        ):
            """Place a bidentate ligand without STK's zero-vector rotation edge case."""

            @staticmethod
            def _rotation_between(start, target):
                """Stable column-vector Rodrigues rotation, including parallel cases."""
                start = np.asarray(start, dtype=float)
                target = np.asarray(target, dtype=float)
                start_norm = float(np.linalg.norm(start))
                target_norm = float(np.linalg.norm(target))
                if (
                    not np.isfinite(start_norm)
                    or not np.isfinite(target_norm)
                    or start_norm <= 1e-12
                    or target_norm <= 1e-12
                ):
                    raise FragmentRecipeError(
                        "bidentate placement rotation vectors must be finite and non-zero"
                    )
                u = start / start_norm
                v = target / target_norm
                cosine = float(np.clip(np.dot(u, v), -1.0, 1.0))
                if cosine >= 1.0 - 1e-12:
                    return np.eye(3)
                if cosine <= -1.0 + 1e-12:
                    basis = np.eye(3)[int(np.argmin(np.abs(u)))]
                    axis = np.cross(u, basis)
                    axis /= np.linalg.norm(axis)
                    return 2.0 * np.outer(axis, axis) - np.eye(3)
                cross = np.cross(u, v)
                skew = np.asarray([
                    [0.0, -cross[2], cross[1]],
                    [cross[2], 0.0, -cross[0]],
                    [-cross[1], cross[0], 0.0],
                ])
                return (
                    np.eye(3)
                    + skew
                    + (skew @ skew) / (1.0 + cosine)
                )

            @classmethod
            def _rotate_about(cls, molecule, start, target, origin):
                rotation = cls._rotation_between(start, target)
                position_matrix = molecule.get_position_matrix()
                origin = np.asarray(origin, dtype=float)
                rotated = (position_matrix - origin) @ rotation.T + origin
                return molecule.with_position_matrix(rotated)

            def place_building_block(self, building_block, edges):
                centered = building_block.with_centroid(
                    position=self._position,
                    atom_ids=building_block.get_placer_ids(),
                )
                functional_groups = tuple(centered.get_functional_groups())
                if len(functional_groups) != 2:
                    raise FragmentRecipeError(
                        "bidentate STK building block must expose exactly two functional groups"
                    )
                if len(edges) != 2:
                    raise FragmentRecipeError(
                        "bidentate STK placement requires exactly two explicit topology edges"
                    )

                fg0, fg1 = functional_groups
                fg0_position = centered.get_centroid(fg0.get_placer_ids())
                fg1_position = centered.get_centroid(fg1.get_placer_ids())
                edge_positions = [
                    np.asarray(edge.get_position(), dtype=float)
                    for edge in edges
                ]
                donor_axis = fg1_position - fg0_position
                target_axis = edge_positions[1] - edge_positions[0]
                donor_norm = float(np.linalg.norm(donor_axis))
                target_norm = float(np.linalg.norm(target_axis))
                if donor_norm <= 1e-10 or target_norm <= 1e-10:
                    raise FragmentRecipeError(
                        "bidentate placement has a zero-length donor or metal-edge axis"
                    )

                # Align the two donor positions with the two explicit topology
                # edges. Unlike STK's normalize-before-zero-check helper, this
                # rotation handles parallel and antiparallel axes explicitly.
                origin = centered.get_centroid()
                aligned = self._rotate_about(
                    centered,
                    donor_axis,
                    target_axis,
                    origin,
                )

                placer_centroid = aligned.get_centroid(
                    atom_ids=aligned.get_placer_ids(),
                )
                core_centroid = aligned.get_centroid(
                    atom_ids=aligned.get_core_atom_ids(),
                )
                core_to_placer = placer_centroid - core_centroid
                aligned_fg0, aligned_fg1 = tuple(
                    aligned.get_centroid(fg.get_placer_ids())
                    for fg in aligned.get_functional_groups()
                )
                fg_vector = aligned_fg1 - aligned_fg0
                fg_norm = float(np.linalg.norm(fg_vector))
                if fg_norm <= 1e-10:
                    raise FragmentRecipeError(
                        "bidentate donor positions collapse to one coordinate"
                    )
                donor_unit = fg_vector / fg_norm

                # The roll adjustment is restricted to the plane normal to the
                # donor axis, so both donor atoms remain on their mapped metal
                # positions. A deterministic perpendicular is used when a
                # symmetric ligand has no source-derived radial vector.
                radial = core_to_placer - donor_unit * float(
                    np.dot(core_to_placer, donor_unit)
                )
                radial_norm = float(np.linalg.norm(radial))
                if radial_norm <= 1e-10:
                    basis = np.eye(3)[int(np.argmin(np.abs(donor_unit)))]
                    radial = np.cross(donor_unit, basis)
                    radial_norm = float(np.linalg.norm(radial))
                if radial_norm <= 1e-10 or not np.isfinite(radial_norm):
                    raise FragmentRecipeError(
                        "could not construct a finite perpendicular bidentate orientation"
                    )
                radial /= radial_norm

                edge_centroid = sum(edge_positions) / 2.0
                target = edge_centroid - np.asarray(self._position, dtype=float)
                target -= donor_unit * float(np.dot(target, donor_unit))
                target_norm = float(np.linalg.norm(target))
                if target_norm > 1e-10:
                    aligned = self._rotate_about(
                        aligned,
                        radial,
                        target,
                        aligned.get_centroid(),
                    )
                return aligned.with_centroid(
                    position=self._position,
                    atom_ids=aligned.get_placer_ids(),
                ).get_position_matrix()

            def map_functional_groups_to_edges(self, building_block, edges):
                # Reuse STK's standard nearest-edge mapping; only placement is
                # specialized to eliminate degenerate zero-vector rotations.
                return super().map_functional_groups_to_edges(
                    building_block,
                    edges,
                )

        for slot, fragment in enumerate(metal_fragments):
            base = fragment["base_block"]
            anchor_atom = fragment["source_atom_by_id"][fragment["metal_anchor_atom_id"]]
            degree = sum(edge["metal_fragment_id"] == fragment["fragment_id"] for edge in edge_records)
            if degree < 1:
                raise FragmentRecipeError(
                    f"{fragment['fragment_id']}: metal anchor has no declared coordination edges"
                )
            functional_groups = tuple(stk.SingleAtom(anchor_atom) for _ in range(degree))
            block = base.with_functional_groups(functional_groups)
            metal_blocks[fragment["fragment_id"]] = block
            metal_vertices[fragment["fragment_id"]] = stk.metal_complex.MetalVertex(
                slot, fragment["site_position_angstrom"]
            )
            block_records[id(block)] = fragment

        for slot, fragment in enumerate(ligand_fragments):
            base = fragment["base_block"]
            donors = [
                fragment["source_atom_by_id"][donor_id]
                for donor_id in fragment["donor_atom_ids"]
            ]
            functional_groups = tuple(
                stk.GenericFunctionalGroup(
                    atoms=(atom,),
                    bonders=(atom,),
                    deleters=(),
                    placers=(atom,),
                )
                for atom in donors
            )
            block = base.with_functional_groups(functional_groups)
            ligand_blocks[fragment["fragment_id"]] = block
            vertex_id = len(metal_fragments) + slot
            if len(donors) == 1:
                vertex = stk.metal_complex.MonoDentateLigandVertex(
                    vertex_id, fragment["site_position_angstrom"]
                )
            else:
                vertex = SourceDrivenBiDentateLigandVertex(
                    vertex_id, fragment["site_position_angstrom"]
                )
            ligand_vertices[fragment["fragment_id"]] = vertex
            block_records[id(block)] = fragment

        edge_prototypes = []
        edge_id = 0
        for fragment in ligand_fragments:
            for donor_id in fragment["donor_atom_ids"]:
                declared_edge = edge_by_ligand_donor[(fragment["fragment_id"], donor_id)]
                edge_prototypes.append(
                    stk.Edge(
                        edge_id,
                        metal_vertices[declared_edge["metal_fragment_id"]],
                        ligand_vertices[fragment["fragment_id"]],
                    )
                )
                edge_id += 1

        class SourceDrivenFragmentMetalComplex(stk.metal_complex.MetalComplex):
            _metal_vertex_prototypes = tuple(
                metal_vertices[fragment["fragment_id"]] for fragment in metal_fragments
            )
            _ligand_vertex_prototypes = tuple(
                ligand_vertices[fragment["fragment_id"]] for fragment in ligand_fragments
            )
            _edge_prototypes = tuple(edge_prototypes)

        metal_mapping = {
            metal_blocks[fragment["fragment_id"]]: (slot,)
            for slot, fragment in enumerate(metal_fragments)
        }
        ligand_mapping = {
            ligand_blocks[fragment["fragment_id"]]: (slot,)
            for slot, fragment in enumerate(ligand_fragments)
        }
        reaction_factory = stk.DativeReactionFactory(
            stk.GenericReactionFactory(
                bond_orders={
                    frozenset({stk.GenericFunctionalGroup, stk.SingleAtom}): 9,
                }
            )
        )
        topology_graph = SourceDrivenFragmentMetalComplex(
            metals=metal_mapping,
            ligands=ligand_mapping,
            reaction_factory=reaction_factory,
            num_processes=1,
        )
        constructed = stk.ConstructedMolecule(topology_graph=topology_graph)
        constructed_atoms = tuple(constructed.get_atoms())
        atom_infos = tuple(constructed.get_atom_infos())
        if not constructed_atoms or len(constructed_atoms) != len(atom_infos):
            raise RuntimeError("STK did not return exactly one AtomInfo per constructed atom")

        info_by_atom_id = {
            int(info.get_atom().get_id()): info for info in atom_infos
        }
        if len(info_by_atom_id) != len(constructed_atoms):
            raise RuntimeError("STK output atom IDs are not unique")
        import numpy as np
        from ase import Atoms
        from ase.data import chemical_symbols
        from ase.io import read as ase_read, write as ase_write

        atom_map = {}
        source_fragment_by_output_index = {}
        symbols = []
        positions = []
        source_block_indices = []
        source_local_indices = []
        output_atom_ids = []
        fragment_ids = []
        source_atom_ids = []
        fragment_roles = []
        for atom in constructed_atoms:
            output_index = int(atom.get_id())
            info = info_by_atom_id[output_index]
            source_block = info.get_building_block()
            source_atom = info.get_building_block_atom()
            fragment = block_records.get(id(source_block))
            if fragment is None or source_atom is None:
                raise RuntimeError(
                    f"constructed atom {output_index} has no declared source BuildingBlock/atom"
                )
            local_index = int(source_atom.get_id())
            if not 0 <= local_index < len(fragment["source_atom_ids"]):
                raise RuntimeError("STK returned a source-local atom index outside the declared source map")
            source_atom_id = fragment["source_atom_ids"][local_index]
            output_atom_id = f"{fragment['fragment_id']}/{source_atom_id}"
            if output_atom_id in atom_map:
                raise RuntimeError(f"duplicate output atom identity: {output_atom_id}")
            element = chemical_symbols[int(atom.get_atomic_number())]
            record = {
                "atom_id": output_atom_id,
                "output_atom_index": output_index,
                "fragment_id": fragment["fragment_id"],
                "fragment_role": fragment["role"],
                "source_atom_id": source_atom_id,
                "source_local_atom_index": local_index,
                "element": element,
                "formal_charge": int(atom.get_charge()),
                "position_angstrom": [
                    float(value)
                    for value in constructed.get_position_matrix()[output_index]
                ],
            }
            atom_map[output_atom_id] = record
            source_fragment_by_output_index[output_index] = fragment["fragment_id"]
            symbols.append(element)
            positions.append(record["position_angstrom"])
            source_block_indices.append(int(info.get_building_block_id()))
            source_local_indices.append(local_index)
            output_atom_ids.append(output_atom_id)
            fragment_ids.append(fragment["fragment_id"])
            source_atom_ids.append(source_atom_id)
            fragment_roles.append(fragment["role"])

        expected_atom_count = sum(len(fragment["source_atom_ids"]) for fragment in fragments)
        if len(atom_map) != expected_atom_count:
            raise RuntimeError(
                f"constructed atom mapping is incomplete: {len(atom_map)} mapped / {expected_atom_count} source atoms"
            )

        # Every source-fragment bond must survive construction with its bond order.
        expected_internal_bonds = {}
        for fragment in fragments:
            base = fragment["base_block"]
            for bond in base.get_bonds():
                local1 = int(bond.get_atom1().get_id())
                local2 = int(bond.get_atom2().get_id())
                user1 = fragment["source_atom_ids"][local1]
                user2 = fragment["source_atom_ids"][local2]
                pair = tuple(sorted((
                    f"{fragment['fragment_id']}/{user1}",
                    f"{fragment['fragment_id']}/{user2}",
                )))
                source_positions = np.asarray(fragment["base_block"].get_position_matrix(), dtype=float)
                source_distance = float(np.linalg.norm(source_positions[local1] - source_positions[local2]))
                tolerance = fragment["internal_bond_distance_tolerance_angstrom"]
                lower = source_distance - tolerance
                upper = source_distance + tolerance
                if lower <= 0:
                    raise FragmentRecipeError(
                        f"{fragment['fragment_id']}: internal bond tolerance is too large for source bond {user1}--{user2}"
                    )
                expected_internal_bonds[pair] = {
                    "order": float(bond.get_order()),
                    "source_distance_angstrom": source_distance,
                    "distance_range_angstrom": [lower, upper],
                }

        output_id_by_index = {
            int(record["output_atom_index"]): atom_id
            for atom_id, record in atom_map.items()
        }
        actual_internal_bonds = {}
        actual_coordination_pairs = set()
        for bond in constructed.get_bonds():
            index1 = int(bond.get_atom1().get_id())
            index2 = int(bond.get_atom2().get_id())
            pair = tuple(sorted((
                output_id_by_index[index1],
                output_id_by_index[index2],
            )))
            order = float(bond.get_order())
            if math.isclose(order, 9.0, abs_tol=1e-8):
                actual_coordination_pairs.add(pair)
            else:
                if source_fragment_by_output_index[index1] != source_fragment_by_output_index[index2]:
                    raise RuntimeError("STK created an undeclared inter-fragment non-dative bond")
                actual_internal_bonds[pair] = order
        if set(actual_internal_bonds) != set(expected_internal_bonds):
            raise RuntimeError("STK construction changed the source-fragment connectivity")
        output_index_by_id = {
            atom_id: int(record["output_atom_index"])
            for atom_id, record in atom_map.items()
        }
        internal_bond_checks = []
        for pair, metadata in expected_internal_bonds.items():
            if not math.isclose(actual_internal_bonds[pair], metadata["order"], abs_tol=1e-8):
                raise RuntimeError(f"STK changed source bond order for {pair}")
            distance = float(np.linalg.norm(
                np.asarray(atom_map[pair[0]]["position_angstrom"], dtype=float)
                - np.asarray(atom_map[pair[1]]["position_angstrom"], dtype=float)
            ))
            lower, upper = metadata["distance_range_angstrom"]
            within = lower <= distance <= upper
            internal_bond_checks.append({
                "atom1_id": pair[0],
                "atom2_id": pair[1],
                "bond_order": metadata["order"],
                "source_distance_angstrom": metadata["source_distance_angstrom"],
                "observed_distance_angstrom": distance,
                "distance_range_angstrom": [lower, upper],
                "within_declared_range": within,
            })
            if not within:
                raise RuntimeError(
                    f"STK initial placement changed fragment-internal bond {pair} outside its declared distance tolerance"
                )

        coordination_edges = []
        expected_coordination_pairs = set()
        for edge in edge_records:
            metal_output_id = f"{edge['metal_fragment_id']}/{edge['metal_source_atom_id']}"
            ligand_output_id = f"{edge['ligand_fragment_id']}/{edge['ligand_source_atom_id']}"
            pair = tuple(sorted((metal_output_id, ligand_output_id)))
            expected_coordination_pairs.add(pair)
            if pair not in actual_coordination_pairs:
                raise RuntimeError(f"STK did not create declared coordination edge {pair}")
            metal_position = np.asarray(atom_map[metal_output_id]["position_angstrom"], dtype=float)
            ligand_position = np.asarray(atom_map[ligand_output_id]["position_angstrom"], dtype=float)
            observed_distance = float(np.linalg.norm(metal_position - ligand_position))
            lower, upper = edge["distance_range_angstrom"]
            within_range = lower <= observed_distance <= upper
            coordination_edges.append({
                **edge,
                "metal_atom_id": metal_output_id,
                "ligand_atom_id": ligand_output_id,
                "observed_distance_angstrom": observed_distance,
                "within_declared_range": within_range,
            })
        if actual_coordination_pairs != expected_coordination_pairs:
            raise RuntimeError("STK created missing or undeclared coordination edges")
        if not all(edge["within_declared_range"] for edge in coordination_edges):
            invalid = [
                edge for edge in coordination_edges
                if not edge["within_declared_range"]
            ]
            raise RuntimeError(
                "STK initial placement violates declared coordination distance intervals: "
                + json.dumps(invalid, ensure_ascii=False)
            )

        bonds = []
        for pair, order in sorted(actual_internal_bonds.items()):
            bonds.append({
                "atom1_id": pair[0],
                "atom2_id": pair[1],
                "kind": "fragment_internal",
                "bond_order": order,
                "source_distance_angstrom": expected_internal_bonds[pair]["source_distance_angstrom"],
                "observed_distance_angstrom": float(np.linalg.norm(
                    np.asarray(atom_map[pair[0]]["position_angstrom"], dtype=float)
                    - np.asarray(atom_map[pair[1]]["position_angstrom"], dtype=float)
                )),
                "distance_range_angstrom": expected_internal_bonds[pair]["distance_range_angstrom"],
            })
        for edge in coordination_edges:
            bonds.append({
                "atom1_id": edge["metal_atom_id"],
                "atom2_id": edge["ligand_atom_id"],
                "kind": "coordination",
                "bond_order": 9,
                "distance_range_angstrom": edge["distance_range_angstrom"],
            })

        root.mkdir(parents=True, exist_ok=False)
        input_root = root / "inputs"
        input_root.mkdir()
        copied_sources = {}
        for fragment in fragments:
            destination = input_root / f"{fragment['fragment_id']}{fragment['source_path'].suffix.lower()}"
            shutil.copy2(fragment["source_path"], destination)
            copied_sha = sha256_file(destination)
            if copied_sha != fragment["source_sha256"]:
                raise IOError(f"source-copy SHA-256 mismatch for {fragment['fragment_id']}")
            copied_sources[fragment["fragment_id"]] = {
                "original_path": str(fragment["source_path"]),
                "archived_path": destination.relative_to(root).as_posix(),
                "sha256": copied_sha,
                "size_bytes": destination.stat().st_size,
                "evidence_ref": fragment["evidence_ref"],
            }

        ase_atoms = Atoms(symbols=symbols, positions=positions, pbc=False)
        ase_atoms.new_array("atom_id", np.asarray(output_atom_ids, dtype=str))
        ase_atoms.new_array("fragment_id", np.asarray(fragment_ids, dtype=str))
        ase_atoms.new_array("source_atom_id", np.asarray(source_atom_ids, dtype=str))
        ase_atoms.new_array("fragment_role", np.asarray(fragment_roles, dtype=str))
        ase_atoms.new_array("source_building_block_index", np.asarray(source_block_indices, dtype=np.int64))
        ase_atoms.new_array("source_local_atom_index", np.asarray(source_local_indices, dtype=np.int64))

        structure_path = root / "assembled.extxyz"
        ase_write(str(structure_path), ase_atoms, format="extxyz")
        readback = ase_read(str(structure_path), format="extxyz")
        for array_name in (
            "atom_id", "fragment_id", "source_atom_id", "fragment_role",
            "source_building_block_index", "source_local_atom_index",
        ):
            if not np.array_equal(readback.arrays[array_name], ase_atoms.arrays[array_name]):
                raise RuntimeError(f"ASE extxyz read-back lost {array_name}")
        max_delta = float(np.max(np.abs(readback.positions - ase_atoms.positions)))
        if len(readback) != len(ase_atoms) or max_delta > 1e-7:
            raise RuntimeError("ASE extxyz read-back changed atom count or coordinates")

        fragment_records = []
        for fragment in fragments:
            atom_ids_for_fragment = [
                atom_id for atom_id, record in atom_map.items()
                if record["fragment_id"] == fragment["fragment_id"]
            ]
            record = {
                "fragment_id": fragment["fragment_id"],
                "role": fragment["role"],
                "atom_ids": atom_ids_for_fragment,
                "source_atom_ids": list(fragment["source_atom_ids"]),
                "site_position_angstrom": fragment["site_position_angstrom"],
                "source": copied_sources[fragment["fragment_id"]],
            }
            if fragment["role"] == "metal":
                record["metal_anchor_atom_id"] = (
                    f"{fragment['fragment_id']}/{fragment['metal_anchor_atom_id']}"
                )
            else:
                record["donor_atom_ids"] = [
                    f"{fragment['fragment_id']}/{donor}"
                    for donor in fragment["donor_atom_ids"]
                ]
                record["source_donor_atom_ids"] = list(fragment["donor_atom_ids"])
            fragment_records.append(record)

        topology = {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "classification": "SYNTHETIC_OR_SOURCE_BACKED_UNAPPROVED_CANDIDATE",
            "recipe_sha256": recipe_sha,
            "random_seed": int(recipe["random_seed"]),
            "atoms": list(atom_map.values()),
            "bonds": bonds,
            "fragments": fragment_records,
            "coordination_edges": coordination_edges,
            "source_evidence_refs": [
                copied_sources[fragment["fragment_id"]]["evidence_ref"]
                for fragment in fragments
            ],
            "assembly_provenance": {
                "provider": "stk",
                "version": stk_version,
                "upstream_git_commit": "40224afeb9ecabfcbb4c420235d5171cd2b2e086",
                "wheel_sha256": STK_WHEEL_SHA256,
                "license": "MIT",
                "topology_api": "custom stk.metal_complex.MetalComplex subclass, MetalVertex, MonoDentateLigandVertex/BiDentateLigandVertex, Edge",
                "reaction": "DativeReactionFactory + GenericReactionFactory; dative bond order 9",
                "positioning": "explicit recipe site positions and STK building-block placement; deterministic perpendicular fallback for degenerate bidentate source frames; no physical optimization",
                "source_atom_mapping": "STK AtomInfo.get_building_block/get_building_block_atom mapped to user-declared source atom IDs",
            },
            "geometry_check": {
                "coordination_edge_count": len(coordination_edges),
                "internal_bonds_within_declared_distance_range": len(internal_bond_checks),
                "edges_within_declared_distance_range": sum(
                    bool(edge["within_declared_range"]) for edge in coordination_edges
                ),
                "all_coordination_edges_within_declared_range": all(
                    edge["within_declared_range"] for edge in coordination_edges
                ),
                "extxyz_readback_max_position_delta_angstrom": max_delta,
            },
            "approval": {
                "production_ready": False,
                "scientific_approval": False,
                "artifact_registered": False,
                "state": "UNAPPROVED_REVIEW_ONLY",
            },
        }
        topology_path = root / "topology.json"
        write_json(topology_path, topology)
        result = {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "ASSEMBLED_REVIEW_ONLY",
            "structure": {
                "path": str(structure_path),
                "sha256": sha256_file(structure_path),
                "atom_count": len(ase_atoms),
                "formula": ase_atoms.get_chemical_formula(mode="hill"),
            },
            "topology_path": str(topology_path),
            "topology_sha256": sha256_file(topology_path),
            "recipe_sha256": recipe_sha,
            "geometry_check": topology["geometry_check"],
            "provenance": topology["assembly_provenance"],
            "approval": topology["approval"],
            "artifacts": [
                artifact_record(structure_path, root),
                artifact_record(topology_path, root),
                *[
                    artifact_record(path, root)
                    for path in sorted(input_root.iterdir())
                ],
            ],
            "output_dir": str(root),
        }
        write_json(root / "assembly_result.json", result)
        result["result_manifest_sha256"] = sha256_file(root / "assembly_result.json")
        return result
    except (FragmentRecipeError, RuntimeError, ValueError, TypeError, OSError, ImportError) as exc:
        if root.exists():
            return failed_result(
                f"{type(exc).__name__}: {exc}",
                plugin=plugin,
                output_dir=root,
            )
        return decision_result(f"{type(exc).__name__}: {exc}", plugin=plugin)


def _topology_index(atoms, topology: Mapping[str, Any]):
    records = topology.get("atoms")
    if not isinstance(records, list) or len(records) != len(atoms):
        raise FragmentRecipeError("topology.atoms must map every source structure atom in file order")
    atom_ids = [record.get("atom_id") for record in records if isinstance(record, Mapping)]
    if len(atom_ids) != len(atoms) or any(not isinstance(value, str) or not value for value in atom_ids):
        raise FragmentRecipeError("topology atom_id values must be non-empty strings")
    if len(atom_ids) != len(set(atom_ids)):
        raise FragmentRecipeError("topology atom_id values must be unique")
    if "atom_id" not in atoms.arrays:
        raise FragmentRecipeError("source structure must carry the atom_id ASE array")
    import numpy as np
    if not np.array_equal(atoms.arrays["atom_id"].astype(str), np.asarray(atom_ids, dtype=str)):
        raise FragmentRecipeError("source structure atom_id array differs from topology sidecar order")
    if "fragment_id" in atoms.arrays:
        declared_fragments = [record.get("fragment_id") for record in records]
        if not np.array_equal(
            atoms.arrays["fragment_id"].astype(str),
            np.asarray(declared_fragments, dtype=str),
        ):
            raise FragmentRecipeError("source structure fragment_id array differs from topology sidecar")
    return {atom_id: index for index, atom_id in enumerate(atom_ids)}, records


def _topology_bonds(topology: Mapping[str, Any], atom_index: Mapping[str, int]):
    bonds = topology.get("bonds")
    if not isinstance(bonds, list) or not bonds:
        raise FragmentRecipeError("topology.bonds must contain all internal and coordination edges")
    validated = []
    seen = set()
    for index, bond in enumerate(bonds):
        if not isinstance(bond, Mapping):
            raise FragmentRecipeError(f"topology.bonds[{index}] must be an object")
        atom1 = bond.get("atom1_id")
        atom2 = bond.get("atom2_id")
        if atom1 not in atom_index or atom2 not in atom_index or atom1 == atom2:
            raise FragmentRecipeError(f"topology.bonds[{index}] references invalid atom IDs")
        pair = tuple(sorted((str(atom1), str(atom2))))
        if pair in seen:
            raise FragmentRecipeError(f"duplicate topology bond: {pair}")
        seen.add(pair)
        distance_range = bond.get("distance_range_angstrom")
        if not isinstance(distance_range, list) or len(distance_range) != 2:
            raise FragmentRecipeError(f"topology.bonds[{index}] requires [min, max] distance")
        lower = _positive_number(distance_range[0], "bond distance lower bound")
        upper = _positive_number(distance_range[1], "bond distance upper bound")
        if upper <= lower:
            raise FragmentRecipeError("bond distance upper bound must exceed lower bound")
        validated.append({
            **dict(bond),
            "atom1_id": str(atom1),
            "atom2_id": str(atom2),
            "distance_range_angstrom": [lower, upper],
            "index_pair": (
                int(atom_index[str(atom1)]),
                int(atom_index[str(atom2)]),
            ),
        })
    return validated


def _nonbonded_clashes(atoms, topology_atoms, bonds, cutoff: float):
    """Return nonbonded atom pairs closer than cutoff using ASE's neighbor list."""
    from ase.neighborlist import neighbor_list

    bonded = {
        tuple(sorted((int(bond["index_pair"][0]), int(bond["index_pair"][1]))))
        for bond in bonds
    }
    left, right, distances = neighbor_list(
        "ijd", atoms, cutoff, self_interaction=False
    )
    clashes = []
    for i, j, distance in zip(left, right, distances):
        if int(i) >= int(j):
            continue
        if (int(i), int(j)) in bonded:
            continue
        clashes.append({
            "atom1_id": topology_atoms[int(i)]["atom_id"],
            "atom2_id": topology_atoms[int(j)]["atom_id"],
            "distance_angstrom": float(distance),
        })
    return clashes


def _aligned_rmsd(left_positions, right_positions) -> float:
    """Kabsch-aligned RMSD for the fixed source atom identity mapping."""
    import numpy as np

    left = np.asarray(left_positions, dtype=float)
    right = np.asarray(right_positions, dtype=float)
    if left.shape != right.shape or left.ndim != 2 or left.shape[1] != 3:
        raise ValueError("RMSD arrays must have matching N x 3 shapes")
    left_center = left.mean(axis=0)
    right_center = right.mean(axis=0)
    left_zero = left - left_center
    right_zero = right - right_center
    covariance = left_zero.T @ right_zero
    u, _, vt = np.linalg.svd(covariance)
    correction = np.eye(3)
    correction[2, 2] = 1.0 if np.linalg.det(u @ vt) >= 0 else -1.0
    rotation = u @ correction @ vt
    aligned = left_zero @ rotation + right_center
    return float(np.sqrt(np.mean(np.sum((aligned - right) ** 2, axis=1))))


def generate_rigid_body_placement_seeds(
    structure_source: Mapping[str, Any],
    topology: Mapping[str, Any],
    output_dir: str | Path,
    *,
    placement_count: int,
    random_seed: int,
    minimum_nonbonded_distance_angstrom: float,
) -> dict[str, Any]:
    """Generate a bounded ensemble by rotating whole ligand fragments around declared donor axes.

    The torsion-like rigid-body rotations leave the mapped donor atoms fixed,
    preserving all declared coordination distances and all internal fragment
    geometry. A seed is retained only when the inter-fragment overlap gate passes.
    """
    plugin = "stk_fragment_rigid_body_placement_seeds"
    root = Path(output_dir).expanduser().resolve()
    if root.exists():
        return decision_result("output_dir already exists; no files are overwritten", plugin=plugin)
    try:
        if isinstance(placement_count, bool) or not isinstance(placement_count, int) or not 1 <= placement_count <= 50:
            raise FragmentRecipeError("placement_count must be an integer from 1 to 50")
        if isinstance(random_seed, bool) or not isinstance(random_seed, int) or random_seed < 0:
            raise FragmentRecipeError("random_seed must be an explicit non-negative integer")
        minimum_distance = _positive_number(
            minimum_nonbonded_distance_angstrom,
            "minimum_nonbonded_distance_angstrom",
        )
        source_path, source_sha, issues = validate_source_spec(
            structure_source, "structure_source"
        )
        if issues:
            raise FragmentRecipeError("; ".join(issues))
        from ase.io import read as ase_read, write as ase_write
        import numpy as np

        atoms, source_record = read_ase_source(structure_source, "structure_source")
        atom_index, atom_records = _topology_index(atoms, topology)
        bonds = _topology_bonds(topology, atom_index)
        fragments = topology.get("fragments")
        if not isinstance(fragments, list) or not fragments:
            raise FragmentRecipeError("topology.fragments must preserve the fragment map")
        ligand_fragments = [
            fragment for fragment in fragments if fragment.get("role") == "ligand"
        ]
        if not ligand_fragments:
            raise FragmentRecipeError("topology must contain at least one ligand fragment")
        edge_by_ligand = {}
        for edge in topology.get("coordination_edges", []):
            edge_by_ligand.setdefault(edge.get("ligand_fragment_id"), []).append(edge)
        for fragment in ligand_fragments:
            donor_ids = fragment.get("donor_atom_ids")
            if not isinstance(donor_ids, list) or len(donor_ids) not in {1, 2}:
                raise FragmentRecipeError(
                    f"{fragment.get('fragment_id')}: one or two mapped donor atom IDs are required"
                )
            if any(donor_id not in atom_index for donor_id in donor_ids):
                raise FragmentRecipeError("ligand donor output atom IDs do not map to the assembled structure")
        source_clashes = _nonbonded_clashes(
            atoms, atom_records, bonds, minimum_distance
        )
        if source_clashes:
            raise FragmentRecipeError(
                "assembled seed violates the declared inter-fragment nonbonded distance gate: "
                + json.dumps(source_clashes[:5], ensure_ascii=False)
            )

        rng = np.random.default_rng(random_seed)
        target_count = placement_count
        max_attempts = max(placement_count * 50, 50)
        accepted = []
        rejected_overlap_count = 0
        duplicate_count = 0
        for attempt in range(max_attempts):
            if len(accepted) >= target_count:
                break
            image = atoms.copy()
            transforms = []
            for fragment in ligand_fragments:
                fragment_id = fragment["fragment_id"]
                fragment_atom_ids = fragment.get("atom_ids", [])
                indices = [atom_index[atom_id] for atom_id in fragment_atom_ids]
                donor_ids = fragment["donor_atom_ids"]
                donor_indices = [atom_index[atom_id] for atom_id in donor_ids]
                if len(donor_indices) == 2:
                    origin = image.positions[donor_indices[0]].copy()
                    axis = image.positions[donor_indices[1]] - origin
                else:
                    matching_edges = edge_by_ligand.get(fragment_id, [])
                    if len(matching_edges) != 1:
                        raise FragmentRecipeError(
                            f"{fragment_id}: monodentate placement requires exactly one coordination edge"
                        )
                    metal_output_id = matching_edges[0].get("metal_atom_id")
                    if metal_output_id not in atom_index:
                        raise FragmentRecipeError("coordination edge lacks a mapped metal output atom ID")
                    metal_index = atom_index[metal_output_id]
                    origin = image.positions[donor_indices[0]].copy()
                    axis = origin - image.positions[metal_index]
                norm = float(np.linalg.norm(axis))
                if norm <= 1e-12:
                    raise FragmentRecipeError(f"{fragment_id}: donor rotation axis has zero length")
                axis = axis / norm
                angle_degrees = 0.0 if attempt == 0 else float(rng.uniform(20.0, 340.0))
                angle = math.radians(angle_degrees)
                ux, uy, uz = axis
                c, s = math.cos(angle), math.sin(angle)
                rotation = np.asarray([
                    [c + ux * ux * (1 - c), ux * uy * (1 - c) - uz * s, ux * uz * (1 - c) + uy * s],
                    [uy * ux * (1 - c) + uz * s, c + uy * uy * (1 - c), uy * uz * (1 - c) - ux * s],
                    [uz * ux * (1 - c) - uy * s, uz * uy * (1 - c) + ux * s, c + uz * uz * (1 - c)],
                ])
                for atom_index_value in indices:
                    relative = image.positions[atom_index_value] - origin
                    image.positions[atom_index_value] = relative @ rotation.T + origin
                transforms.append({
                    "fragment_id": fragment_id,
                    "axis_origin_angstrom": origin.tolist(),
                    "axis_unit_vector": axis.tolist(),
                    "rotation_degrees": angle_degrees,
                    "rotation_method": "rigid-body Rodrigues rotation around explicit donor axis",
                })

            clashes = _nonbonded_clashes(
                image, atom_records, bonds, minimum_distance
            )
            if clashes:
                rejected_overlap_count += 1
                continue
            # Check every topology edge after placement. Donors lie on the rotation axis.
            distances = []
            for bond in bonds:
                i, j = bond["index_pair"]
                distance = float(np.linalg.norm(image.positions[i] - image.positions[j]))
                lower, upper = bond["distance_range_angstrom"]
                if distance < lower - 1e-7 or distance > upper + 1e-7:
                    raise FragmentRecipeError(
                        f"placement changed declared topology distance for {bond['atom1_id']}--{bond['atom2_id']}"
                    )
                distances.append(distance)
            if any(
                _aligned_rmsd(candidate["atoms"].positions, image.positions) < 1e-5
                for candidate in accepted
            ):
                duplicate_count += 1
                continue
            accepted.append({
                "atoms": image,
                "transforms": transforms,
                "topology_bond_distances_angstrom": distances,
            })

        root.mkdir(parents=True, exist_ok=False)
        seed_records = []
        for index, item in enumerate(accepted):
            seed_path = root / f"seed-{index:03d}.extxyz"
            ase_write(str(seed_path), item["atoms"], format="extxyz")
            readback = ase_read(str(seed_path), format="extxyz")
            if not np.array_equal(readback.arrays["atom_id"], atoms.arrays["atom_id"]):
                raise RuntimeError(f"seed {index} read-back changed atom IDs")
            if not np.allclose(readback.positions, item["atoms"].positions, atol=1e-7, rtol=0.0):
                raise RuntimeError(f"seed {index} read-back changed coordinates")
            seed_records.append({
                "seed_id": f"seed-{index:03d}",
                "path": seed_path.name,
                "sha256": sha256_file(seed_path),
                "transforms": item["transforms"],
                "all_topology_bonds_in_range": True,
            })
        manifest = {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "PLACEMENT_SEEDS_READY_FOR_REVIEW",
            "source_structure": source_record,
            "source_structure_sha256": source_sha,
            "recipe_sha256": topology.get("recipe_sha256"),
            "random_seed": random_seed,
            "requested_placement_count": target_count,
            "accepted_placement_count": len(seed_records),
            "rejected_overlap_count": rejected_overlap_count,
            "duplicate_placement_count": duplicate_count,
            "seed_records": seed_records,
            "optimizer": "not run during rigid-body placement",
            "approval": {
                "production_ready": False,
                "scientific_approval": False,
                "artifact_registered": False,
                "state": "UNAPPROVED_REVIEW_ONLY",
            },
        }
        manifest_path = root / "seeds.json"
        manifest["artifacts"] = [
            artifact_record(root / record["path"], root) for record in seed_records
        ]
        manifest["output_dir"] = str(root)
        write_json(manifest_path, manifest)
        manifest["manifest_sha256"] = sha256_file(manifest_path)
        return manifest
    except (FragmentRecipeError, RuntimeError, ValueError, TypeError, OSError, ImportError) as exc:
        if root.exists():
            return failed_result(
                f"{type(exc).__name__}: {exc}",
                plugin=plugin,
                output_dir=root,
            )
        return decision_result(f"{type(exc).__name__}: {exc}", plugin=plugin)


def run_constrained_minima_hopping(
    structure_source: Mapping[str, Any],
    topology: Mapping[str, Any],
    config: Mapping[str, Any],
    output_dir: str | Path,
    *,
    calculator: Any,
    calculator_provenance: Mapping[str, Any],
) -> dict[str, Any]:
    """Run ASE MinimaHopping with explicit topology Hookean constraints.

    An ASE-compatible scientific calculator is mandatory and must be injected
    by the caller. The function never substitutes a geometric placement score.
    The run stores raw minima, trajectories, logs, energy, force convergence,
    topology checks, identity-mapped graph fingerprint and aligned RMSD clusters.
    """
    plugin = "ase_constrained_minima_hopping"
    root = Path(output_dir).expanduser().resolve()
    if root.exists():
        return decision_result("output_dir already exists; no files are overwritten", plugin=plugin)
    try:
        if not isinstance(config, Mapping):
            raise FragmentRecipeError("config must be a Mapping")
        steps = config.get("total_steps")
        if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= 100:
            raise FragmentRecipeError("total_steps must be an explicit integer from 1 to 100")
        random_seed = config.get("random_seed")
        if isinstance(random_seed, bool) or not isinstance(random_seed, int) or random_seed < 0:
            raise FragmentRecipeError("random_seed must be an explicit non-negative integer")
        temperature = _positive_number(config.get("T0_kelvin"), "T0_kelvin")
        energy_window = _positive_number(config.get("Ediff0_ev"), "Ediff0_ev")
        mdmin = config.get("mdmin")
        if isinstance(mdmin, bool) or not isinstance(mdmin, int) or mdmin < 1:
            raise FragmentRecipeError("mdmin must be an explicit positive integer")
        fmax = _positive_number(config.get("fmax_ev_per_angstrom"), "fmax_ev_per_angstrom")
        minima_threshold = _positive_number(
            config.get("minima_threshold_angstrom"), "minima_threshold_angstrom"
        )
        hookean_k = _positive_number(
            config.get("hookean_force_constant_ev_per_angstrom2"),
            "hookean_force_constant_ev_per_angstrom2",
        )
        min_nonbonded = _positive_number(
            config.get("minimum_nonbonded_distance_angstrom"),
            "minimum_nonbonded_distance_angstrom",
        )
        cluster_rmsd = _positive_number(
            config.get("cluster_rmsd_threshold_angstrom"),
            "cluster_rmsd_threshold_angstrom",
        )

        source_path, source_sha, source_issues = validate_source_spec(
            structure_source, "structure_source"
        )
        if source_issues:
            raise FragmentRecipeError("; ".join(source_issues))
        atoms, source_record = read_ase_source(structure_source, "structure_source")
        import numpy as np
        atom_index, atom_records = _topology_index(atoms, topology)
        bonds = _topology_bonds(topology, atom_index)
        fixed_ids = config.get("fixed_atom_ids")
        if (
            not isinstance(fixed_ids, list)
            or len(fixed_ids) != len(set(fixed_ids))
            or any(atom_id not in atom_index for atom_id in fixed_ids)
        ):
            raise FragmentRecipeError("fixed_atom_ids must list unique mapped topology atom IDs")
        plane_bounds = config.get("plane_upper_bounds", [])
        if not isinstance(plane_bounds, list):
            raise FragmentRecipeError("plane_upper_bounds must be a list")
        for index, plane in enumerate(plane_bounds):
            if not isinstance(plane, Mapping) or plane.get("atom_id") not in atom_index:
                raise FragmentRecipeError(f"plane_upper_bounds[{index}] requires a mapped atom_id")
            coefficients = plane.get("plane")
            if not isinstance(coefficients, list) or len(coefficients) != 4:
                raise FragmentRecipeError(f"plane_upper_bounds[{index}].plane must have four coefficients")
            values = [float(value) for value in coefficients]
            if not all(math.isfinite(value) for value in values) or math.sqrt(sum(x*x for x in values[:3])) <= 0:
                raise FragmentRecipeError("plane coefficients must be finite with a non-zero normal")
        if calculator is None or not hasattr(calculator, "calculate"):
            raise FragmentRecipeError("a real ASE Calculator-compatible object must be injected")
        if not isinstance(calculator_provenance, Mapping):
            raise FragmentRecipeError("calculator_provenance must be an explicit object")
        calculator_name = calculator_provenance.get("name")
        calculator_version = calculator_provenance.get("version")
        calculator_parameters = calculator_provenance.get("parameters")
        parameters_sha = calculator_provenance.get("parameters_sha256")
        if not isinstance(calculator_name, str) or not calculator_name.strip():
            raise FragmentRecipeError("calculator_provenance.name is required")
        if not isinstance(calculator_version, str) or not calculator_version.strip():
            raise FragmentRecipeError("calculator_provenance.version is required")
        if not isinstance(calculator_parameters, Mapping):
            raise FragmentRecipeError("calculator_provenance.parameters must be a Mapping")
        expected_parameters_sha = _canonical_sha256(calculator_parameters)
        if not isinstance(parameters_sha, str) or parameters_sha.lower() != expected_parameters_sha:
            raise FragmentRecipeError("calculator_provenance.parameters_sha256 does not match parameters")

        # Preflight declared bond distances and severe nonbonded overlaps before
        # creating the output directory or invoking a global optimizer.
        initial_positions = atoms.get_positions().copy()
        for bond in bonds:
            i, j = bond["index_pair"]
            distance = float(np.linalg.norm(initial_positions[i] - initial_positions[j]))
            lower, upper = bond["distance_range_angstrom"]
            if not lower <= distance <= upper:
                raise FragmentRecipeError(
                    f"input structure violates declared bond distance: {bond['atom1_id']}--{bond['atom2_id']}={distance:.6f} Å"
                )
        clashes = _nonbonded_clashes(atoms, atom_records, bonds, min_nonbonded)
        if clashes:
            raise FragmentRecipeError(
                "input structure has nonbonded overlaps below the explicit threshold: "
                + json.dumps(clashes[:5], ensure_ascii=False)
            )

        from ase.constraints import FixAtoms, Hookean
        from ase.io import read as ase_read, write as ase_write
        from ase.optimize.minimahopping import MinimaHopping

        constraints = list(atoms.constraints)
        if fixed_ids:
            constraints.append(FixAtoms(indices=[atom_index[atom_id] for atom_id in fixed_ids]))
        for bond in bonds:
            i, j = bond["index_pair"]
            upper = bond["distance_range_angstrom"][1]
            constraints.append(Hookean(
                a1=int(i),
                a2=int(j),
                k=hookean_k,
                rt=float(upper),
            ))
        for plane in plane_bounds:
            plane_values = tuple(float(value) for value in plane["plane"])
            constraints.append(Hookean(
                a1=int(atom_index[plane["atom_id"]]),
                a2=plane_values,
                k=_positive_number(
                    plane.get("force_constant_ev_per_angstrom2", hookean_k),
                    "plane force constant",
                ),
            ))
        atoms.set_constraint(constraints)
        atoms.calc = calculator
        initial_energy = float(atoms.get_potential_energy())
        initial_forces = np.asarray(atoms.get_forces(), dtype=float)
        if not math.isfinite(initial_energy) or not np.isfinite(initial_forces).all():
            raise FragmentRecipeError("calculator returned a non-finite initial energy or force")

        topology_fingerprint = _canonical_sha256({
            "atoms": [
                {
                    "atom_id": record["atom_id"],
                    "fragment_id": record.get("fragment_id"),
                    "element": record.get("element"),
                    "role": record.get("fragment_role", record.get("role")),
                }
                for record in atom_records
            ],
            "bonds": [
                {
                    "atom1_id": bond["atom1_id"],
                    "atom2_id": bond["atom2_id"],
                    "kind": bond.get("kind"),
                    "bond_order": bond.get("bond_order"),
                }
                for bond in bonds
            ],
        })

        root.mkdir(parents=True, exist_ok=False)
        minima_dir = root / "minima"
        minima_dir.mkdir()
        # ASE MinimaHopping writes its per-hop MD/QuasiNewton trajectories to the
        # current directory. Serialize CWD changes and isolate them to this run.
        with _ASE_RUN_LOCK:
            with contextlib.chdir(root):
                hopping = MinimaHopping(
                    atoms,
                    T0=temperature,
                    Ediff0=energy_window,
                    mdmin=mdmin,
                    logfile="hop.log",
                    minima_traj="minima.traj",
                    minima_threshold=minima_threshold,
                    fmax=fmax,
                    rng=np.random.default_rng(random_seed),
                )
                hopping(totalsteps=steps)

        minima_path = root / "minima.traj"
        if not minima_path.is_file() or minima_path.stat().st_size == 0:
            raise RuntimeError("ASE MinimaHopping did not produce minima.traj")
        frames = ase_read(str(minima_path), index=":")
        if not isinstance(frames, list):
            frames = [frames]
        representatives = []
        minima_records = []
        source_identity_arrays = {
            name: atoms.arrays[name].copy()
            for name in (
                "atom_id", "fragment_id", "source_atom_id", "fragment_role",
                "source_building_block_index", "source_local_atom_index",
            )
            if name in atoms.arrays
        }
        expected_numbers = atoms.get_atomic_numbers().copy()
        for index, frame in enumerate(frames):
            if len(frame) != len(atoms) or not np.array_equal(
                frame.get_atomic_numbers(), expected_numbers
            ):
                raise RuntimeError(
                    f"ASE minima frame {index} changed atom count, elements, or atom-index order"
                )
            if not np.allclose(frame.cell.array, atoms.cell.array, atol=1e-8, rtol=0.0):
                raise RuntimeError(f"ASE minima frame {index} changed the source cell")
            if not np.array_equal(frame.pbc, atoms.pbc):
                raise RuntimeError(f"ASE minima frame {index} changed source periodic-boundary flags")
            identity_mapping_source = "verified_in_trajectory"
            for array_name, source_values in source_identity_arrays.items():
                if array_name in frame.arrays:
                    if not np.array_equal(frame.arrays[array_name], source_values):
                        raise RuntimeError(
                            f"ASE minima frame {index} changed source identity array {array_name}"
                        )
                else:
                    # ASE's .traj format does not serialize arbitrary custom
                    # arrays. Rebind only after proving the original atom-index
                    # order by count, element numbers, cell and PBC is unchanged.
                    frame.new_array(array_name, source_values.copy())
                    identity_mapping_source = "rebound_from_verified_input_atom_index_order"
            frame.calc = calculator
            energy = float(frame.get_potential_energy())
            forces = np.asarray(frame.get_forces(), dtype=float)
            max_force = float(np.max(np.linalg.norm(forces, axis=1)))
            fixed_max_delta = 0.0
            if fixed_ids:
                fixed_indices = [atom_index[atom_id] for atom_id in fixed_ids]
                fixed_max_delta = float(np.max(np.abs(
                    frame.positions[fixed_indices] - initial_positions[fixed_indices]
                )))
            bond_checks = []
            topology_ok = True
            for bond in bonds:
                i, j = bond["index_pair"]
                distance = float(np.linalg.norm(frame.positions[i] - frame.positions[j]))
                lower, upper = bond["distance_range_angstrom"]
                within = lower - 1e-5 <= distance <= upper + 1e-5
                topology_ok = topology_ok and within
                bond_checks.append({
                    "atom1_id": bond["atom1_id"],
                    "atom2_id": bond["atom2_id"],
                    "distance_angstrom": distance,
                    "declared_range_angstrom": [lower, upper],
                    "within_range": within,
                })
            overlap_checks = _nonbonded_clashes(
                frame, atom_records, bonds, min_nonbonded
            )
            converged = max_force <= fmax + 1e-6
            fixed_ok = fixed_max_delta <= 1e-7
            accepted_for_review = topology_ok and converged and fixed_ok and not overlap_checks
            raw_path = minima_dir / f"minimum-{index:03d}.extxyz"
            ase_write(str(raw_path), frame, format="extxyz")
            if not np.isfinite(frame.positions).all() or not math.isfinite(energy):
                accepted_for_review = False
            rmsd_to_cluster = None
            cluster_id = None
            duplicate_of = None
            for representative in representatives:
                rmsd = _aligned_rmsd(
                    representative["positions"],
                    frame.positions,
                )
                if rmsd <= cluster_rmsd:
                    cluster_id = representative["cluster_id"]
                    duplicate_of = representative["minimum_id"]
                    rmsd_to_cluster = rmsd
                    break
            if cluster_id is None:
                cluster_id = f"cluster-{len(representatives):03d}"
                representatives.append({
                    "cluster_id": cluster_id,
                    "minimum_id": f"minimum-{index:03d}",
                    "positions": frame.positions.copy(),
                    "energy_ev": energy,
                })
                rmsd_to_cluster = 0.0
            reasons = []
            if not topology_ok:
                reasons.append("declared bond distance outside range")
            if not converged:
                reasons.append("maximum force above fmax")
            if not fixed_ok:
                reasons.append("fixed atom coordinates changed")
            if overlap_checks:
                reasons.append("nonbonded overlap threshold violated")
            minima_records.append({
                "minimum_id": f"minimum-{index:03d}",
                "path": raw_path.relative_to(root).as_posix(),
                "sha256": sha256_file(raw_path),
                "energy_ev": energy,
                "max_force_ev_per_angstrom": max_force,
                "converged": converged,
                "fixed_atoms_max_delta_angstrom": fixed_max_delta,
                "fixed_atoms_preserved": fixed_ok,
                "topology_preserved": topology_ok,
                "bond_checks": bond_checks,
                "nonbonded_overlaps": overlap_checks,
                "cluster_id": cluster_id,
                "duplicate_of": duplicate_of,
                "aligned_rmsd_to_cluster_angstrom": rmsd_to_cluster,
                "atom_identity_mapping": identity_mapping_source,
                "status": "UNAPPROVED_REVIEW_ONLY" if accepted_for_review else "RETAINED_REJECTED_DIAGNOSTIC",
                "rejection_reasons": reasons,
            })

        search_report = {
            "schema_version": PLUGIN_SCHEMA_VERSION,
            "plugin": plugin,
            "status": "SEARCH_COMPLETED_REVIEW_ONLY",
            "source_structure": source_record,
            "source_structure_sha256": source_sha,
            "recipe_sha256": topology.get("recipe_sha256"),
            "topology_fingerprint_sha256": topology_fingerprint,
            "calculator": {
                "name": calculator_name,
                "version": calculator_version,
                "parameters": jsonable(calculator_parameters),
                "parameters_sha256": expected_parameters_sha,
                "energy_unit": "eV",
                "force_unit": "eV/angstrom",
                "injected_by_caller": True,
            },
            "optimizer": {
                "name": "ASE MinimaHopping",
                "ase_version": importlib.metadata.version("ase"),
                "local_optimizer": "ASE QuasiNewton (MinimaHopping default)",
                "temperature_kelvin": temperature,
                "initial_energy_window_ev": energy_window,
                "mdmin": mdmin,
                "total_steps": steps,
                "fmax_ev_per_angstrom": fmax,
                "minima_threshold_angstrom": minima_threshold,
                "random_seed": random_seed,
                "hookean_force_constant_ev_per_angstrom2": hookean_k,
                "fixed_atom_ids": fixed_ids,
                "plane_upper_bounds": jsonable(plane_bounds),
            },
            "initial_state": {
                "energy_ev": initial_energy,
                "maximum_force_ev_per_angstrom": float(np.max(np.linalg.norm(initial_forces, axis=1))),
            },
            "minima_count": len(minima_records),
            "distinct_topology_rmsd_clusters": len(representatives),
            "minima": minima_records,
            "candidate_policy": (
                "Every accepted ASE minimum is retained as an extxyz plus sidecar; "
                "topology/force/fixed-atom failures remain diagnostic records. "
                "RMSD clustering uses the fixed atom identity map and one topology fingerprint, "
                "not an exact graph-isomorphism claim."
            ),
            "source_evidence_refs": jsonable(topology.get("source_evidence_refs", [])),
            "approval": {
                "production_ready": False,
                "scientific_approval": False,
                "artifact_registered": False,
                "state": "UNAPPROVED_REVIEW_ONLY",
            },
        }
        report_path = root / "search_report.json"
        write_json(report_path, search_report)
        artifact_paths = [
            path for path in sorted(root.rglob("*"))
            if path.is_file()
        ]
        search_report["artifacts"] = [
            artifact_record(path, root) for path in artifact_paths
        ]
        search_report["output_dir"] = str(root)
        write_json(report_path, search_report)
        search_report["report_sha256"] = sha256_file(report_path)
        return search_report
    except (FragmentRecipeError, RuntimeError, ValueError, TypeError, OSError, ImportError) as exc:
        if root.exists():
            return failed_result(
                f"{type(exc).__name__}: {exc}",
                plugin=plugin,
                output_dir=root,
            )
        return decision_result(f"{type(exc).__name__}: {exc}", plugin=plugin)


__all__ = [
    "FragmentRecipeError",
    "assemble_source_backed_fragments",
    "generate_rigid_body_placement_seeds",
    "run_constrained_minima_hopping",
]
