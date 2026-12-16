"""Source-driven coordination-complex Builder using STK's public MetalComplex API.

This is an additive provider behind the existing structure-plugin registry. It
accepts an explicit operation recipe embedded in the existing ModelRecipe; it
does not infer connectivity, donor identity, charge, protonation, atom counts,
or coordinates and never registers a Data_analysis Artifact.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import importlib.metadata
import importlib.util
import json
import math
import traceback
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

from pipeline_contracts.interatomic_distance import (
    DEFAULT_MIN_INTERATOMIC_DISTANCE_ANGSTROM,
    minimum_interatomic_distance_report,
    format_interatomic_distance_violations,
    covalent_radii_for_species,
    geometry_health_report,
)

COORDINATION_RECIPE_SCHEMA_VERSION = "1.0.0"
BUILDER_OUTPUT_SCHEMA_VERSION = "1.0.0"
STK_VERSION = "2026.10.25.0"
STK_GIT_COMMIT = "40224afeb9ecabfcbb4c420235d5171cd2b2e086"
STK_WHEEL_SHA256 = "a7eb6c42debb72d21e3889dc8a8a759e6ff76c6b47ff67d9504e1fa2b8ab1201"
PLUGIN_ID = "stk_explicit_coordination_complex"


class EvidenceBinding(TypedDict):
    evidence_ref_ids: list[str]
    decision_record_ids: list[str]


class AtomIdentity(TypedDict):
    local_atom_id: int
    source_atom_id: str
    element: str
    formal_charge: int


class BuildingBlockSpec(TypedDict):
    building_block_id: str
    smiles: str
    formal_charge: int
    atoms: list[AtomIdentity]


class MetalPlacement(TypedDict):
    placement_id: str
    vertex_id: int
    element: str
    metal_atom_local_id: int
    building_block: BuildingBlockSpec
    position_angstrom: NotRequired[list[float]]
    seed_atom_ids: NotRequired[list[str]]
    evidence_binding: EvidenceBinding


class LigandPlacement(TypedDict):
    placement_id: str
    vertex_id: int
    role: Literal["equatorial", "axial"]
    denticity: Literal[1, 2]
    building_block: BuildingBlockSpec
    donor_atom_local_ids: list[int]
    protonation_state: str
    position_angstrom: NotRequired[list[float]]
    seed_atom_ids: NotRequired[list[str]]
    evidence_binding: EvidenceBinding
    target_metal_vertex_id: NotRequired[int]


class CoordinationTopology(TypedDict):
    edges: list[dict[str, Any]]
    evidence_binding: EvidenceBinding


class CoordinationGeometry(TypedDict, total=False):
    coordinate_unit: Literal["angstrom"]
    geometry_source: Literal["EXPLICIT_COORDINATES", "FRAGMENT_ASSEMBLY_SEED"]
    seed_structure: dict[str, str]
    evidence_binding: EvidenceBinding


class AtomInventory(TypedDict):
    atom_count: int
    element_counts: dict[str, int]
    evidence_binding: EvidenceBinding


class ElectronicState(TypedDict):
    total_formal_charge: int
    multiplicity: int
    evidence_binding: EvidenceBinding


class CoordinationComplexRecipe(TypedDict):
    schema_version: str
    recipe_id: str
    metals: list[MetalPlacement]
    ligands: list[LigandPlacement]
    topology: CoordinationTopology
    geometry: CoordinationGeometry
    atom_inventory: AtomInventory
    electronic_state: ElectronicState
    evidence_binding: EvidenceBinding


class StructureMapping(TypedDict, total=False):
    schema_version: str
    backend: str
    structure_type: str
    atom_count: int
    species: list[str]
    positions_angstrom: list[list[float]]
    cell_angstrom: list[list[float]]
    periodic_boundary_conditions: list[bool]
    arrays: dict[str, Any]
    constraints: list[dict[str, Any]]
    metadata: dict[str, Any]


class CoordinationComplexArtifact(TypedDict):
    path: str
    size_bytes: int
    sha256: str


class CoordinationComplexBuildValidation(TypedDict, total=False):
    status: Literal["PASS", "FAIL"]
    readback: Literal["PASS", "FAIL"]
    atom_inventory_match: bool
    formal_charge_match: bool
    coordination_graph_match: bool
    source_atom_mapping_complete: bool
    atom_provenance: list[dict[str, Any]]
    coordination_graph: dict[str, Any]
    source_evidence_bindings: dict[str, Any]
    input_recipe_sha256: str
    provider_structure_sha256: str
    topology_sidecar_sha256: str
    scientific_approval: Literal[False]
    artifact_registration: Literal["NOT_PERFORMED"]


class CoordinationComplexProviderProvenance(TypedDict, total=False):
    provider: str
    stk_version: str
    stk_git_commit: str
    stk_wheel_sha256: str
    stk_license: str
    builder_api: str
    input_recipe_id: str
    input_recipe_sha256: str
    geometry_source: str
    geometry_seed: dict[str, Any] | None
    derived_structure_sha256: str
    topology_sidecar_sha256: str
    atom_count: int
    element_counts: dict[str, int]
    total_formal_charge: int
    coordination_edge_count: int
    source_atom_mapping_count: int
    source_evidence_bindings: dict[str, Any]
    scientific_approval: Literal[False]
    artifact_registration: Literal["NOT_PERFORMED"]


class CoordinationComplexBuildResult(TypedDict, total=False):
    """Typed output envelope consumed by the existing T3 candidate adapter and #82 DAG."""
    schema_version: str
    plugin: str
    status: Literal["STRUCTURE_BUILT_FOR_REVIEW", "FAILED"]
    structure: StructureMapping
    artifacts: list[CoordinationComplexArtifact]
    validation: CoordinationComplexBuildValidation
    provenance: CoordinationComplexProviderProvenance
    errors: list[str]


class CoordinationComplexInputError(ValueError):
    """Explicit coordination-complex contract is incomplete or inconsistent."""


def _installed_stk_version() -> str:
    try:
        return importlib.metadata.version("stk")
    except importlib.metadata.PackageNotFoundError:
        return "not-installed"


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _finite_vector(value: Any, label: str) -> tuple[float, float, float]:
    try:
        values = tuple(float(item) for item in value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CoordinationComplexInputError(f"{label} must be a finite three-vector in angstrom") from exc
    if len(values) != 3 or not all(math.isfinite(item) for item in values):
        raise CoordinationComplexInputError(f"{label} must be a finite three-vector in angstrom")
    return values  # type: ignore[return-value]


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validated_evidence_context(
    source_evidence_refs: Any,
    decision_records: Any,
    recipe: dict[str, Any],
) -> tuple[dict[str, dict], dict[str, dict]]:
    from pipeline_contracts.scientific_planning.contracts import validate_object

    if not isinstance(source_evidence_refs, list) or not source_evidence_refs:
        raise CoordinationComplexInputError("ModelRecipe.source_evidence_refs must contain source-backed EvidenceRefs")
    evidence_by_id: dict[str, dict] = {}
    for raw in source_evidence_refs:
        if not isinstance(raw, dict) and not hasattr(raw, "items"):
            raise CoordinationComplexInputError("ModelRecipe source EvidenceRefs must be mappings")
        ref = dict(raw)
        try:
            validate_object(ref, "EvidenceRef")
        except (TypeError, ValueError) as exc:
            raise CoordinationComplexInputError(f"invalid source EvidenceRef: {exc}") from exc
        evidence_id = str(ref.get("evidence_id") or "")
        if not evidence_id or evidence_id in evidence_by_id:
            raise CoordinationComplexInputError("ModelRecipe source EvidenceRef IDs must be non-empty and unique")
        evidence_by_id[evidence_id] = ref

    if decision_records is None:
        decision_records = []
    if not isinstance(decision_records, list):
        raise CoordinationComplexInputError("ModelRecipe.decision_records must be a list")
    decisions_by_id: dict[str, dict] = {}
    for raw in decision_records:
        if not isinstance(raw, dict) and not hasattr(raw, "items"):
            raise CoordinationComplexInputError("ModelRecipe DecisionRecords must be mappings")
        record = dict(raw)
        identifier = str(record.get("decision_id") or "")
        if not identifier or identifier in decisions_by_id:
            raise CoordinationComplexInputError("ModelRecipe DecisionRecord IDs must be non-empty and unique")
        decisions_by_id[identifier] = record

    resolved: dict[str, dict] = {}

    def bind(label: str, binding: Any) -> None:
        if not isinstance(binding, dict) and not hasattr(binding, "items"):
            raise CoordinationComplexInputError(f"{label}.evidence_binding must be a mapping")
        binding = dict(binding)
        evidence_ids = binding.get("evidence_ref_ids", [])
        decision_ids = binding.get("decision_record_ids", [])
        if not isinstance(evidence_ids, list) or not isinstance(decision_ids, list):
            raise CoordinationComplexInputError(f"{label}.evidence_binding IDs must be lists")
        if not evidence_ids and not decision_ids:
            raise CoordinationComplexInputError(f"{label} has no source EvidenceRef or approved DecisionRecord reference")
        missing_evidence = [str(identifier) for identifier in evidence_ids if str(identifier) not in evidence_by_id]
        if missing_evidence:
            raise CoordinationComplexInputError(f"{label} references unknown ModelRecipe EvidenceRefs: {missing_evidence}")
        approved_records = []
        for identifier in decision_ids:
            record = decisions_by_id.get(str(identifier))
            if record is None:
                raise CoordinationComplexInputError(f"{label} references unknown DecisionRecord {identifier!r}")
            try:
                validate_object(record, "DecisionRecord")
            except (TypeError, ValueError) as exc:
                raise CoordinationComplexInputError(f"{label} references an invalid DecisionRecord: {exc}") from exc
            if (
                record.get("status") != "APPROVED_BY_USER"
                or not record.get("approval_ref")
                or record.get("selected_value") is None
            ):
                raise CoordinationComplexInputError(
                    f"{label} may use only APPROVED_BY_USER DecisionRecords with approval_ref and selected_value"
                )
            approved_records.append(record)
        resolved[label] = {
            "evidence_refs": [evidence_by_id[str(identifier)] for identifier in evidence_ids],
            "approved_decision_records": approved_records,
        }

    bind("recipe", recipe.get("evidence_binding"))
    bind("topology", recipe.get("topology", {}).get("evidence_binding"))
    bind("geometry", recipe.get("geometry", {}).get("evidence_binding"))
    bind("atom_inventory", recipe.get("atom_inventory", {}).get("evidence_binding"))
    bind("electronic_state", recipe.get("electronic_state", {}).get("evidence_binding"))
    for index, metal in enumerate(recipe.get("metals", [])):
        bind(f"metals[{index}]", metal.get("evidence_binding"))
    for index, ligand in enumerate(recipe.get("ligands", [])):
        bind(f"ligands[{index}]", ligand.get("evidence_binding"))
    return evidence_by_id, resolved


def validate_coordination_complex_recipe(
    recipe: Any,
    *,
    source_evidence_refs: Any,
    decision_records: Any,
    model_electronic_state: Any,
    model_composition: Any = None,
) -> dict[str, Any]:
    """Validate the typed operation input against schema, evidence, graph and inventory."""
    if not isinstance(recipe, dict) and not hasattr(recipe, "items"):
        raise CoordinationComplexInputError("coordination_complex_recipe must be a mapping")
    recipe = dict(recipe)
    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "coordination_complex_recipe.schema.json"
    if not schema_path.is_file():
        raise CoordinationComplexInputError(f"coordination-complex input schema is missing: {schema_path}")
    try:
        import jsonschema
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        errors = sorted(
            jsonschema.Draft202012Validator(schema).iter_errors(recipe),
            key=lambda error: (list(error.absolute_path), error.message),
        )
    except ImportError as exc:
        raise CoordinationComplexInputError("jsonschema is required to validate explicit coordination-complex inputs") from exc
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        raise CoordinationComplexInputError(f"could not load coordination-complex input schema: {exc}") from exc
    if errors:
        first = errors[0]
        location = ".".join(str(part) for part in first.absolute_path) or "$"
        raise CoordinationComplexInputError(f"{location}: {first.message}")

    _, resolved_bindings = _validated_evidence_context(source_evidence_refs, decision_records, recipe)

    geometry = recipe["geometry"]
    geometry_source = geometry["geometry_source"]
    if geometry_source == "EXPLICIT_COORDINATES" and "seed_structure" in geometry:
        raise CoordinationComplexInputError("EXPLICIT_COORDINATES cannot also declare a fragment seed structure")
    seed_atoms = None
    seed_source_record = None
    seed_atom_index_by_id: dict[str, int] = {}
    seed_symbols: list[str] = []
    seed_positions = None
    if geometry_source == "FRAGMENT_ASSEMBLY_SEED":
        from .core import read_ase_source
        try:
            seed_atoms, seed_source_record = read_ase_source(
                geometry["seed_structure"], "coordination_complex_seed"
            )
        except Exception as exc:
            raise CoordinationComplexInputError(f"fragment seed could not be read and SHA-verified: {exc}") from exc
        seed_ids_array = seed_atoms.arrays.get("atom_id")
        if seed_ids_array is None:
            raise CoordinationComplexInputError("fragment seed must expose a stable ASE atom_id array for explicit placement mapping")
        seed_ids = [
            item.decode("utf-8") if isinstance(item, bytes) else str(item)
            for item in seed_ids_array
        ]
        if (
            len(seed_ids) != len(seed_atoms)
            or any(not item for item in seed_ids)
            or len(set(seed_ids)) != len(seed_ids)
        ):
            raise CoordinationComplexInputError("fragment seed atom_id values must be non-empty and globally unique")
        seed_atom_index_by_id = {identifier: index for index, identifier in enumerate(seed_ids)}
        seed_symbols = seed_atoms.get_chemical_symbols()
        seed_positions = seed_atoms.get_positions()

    metals = recipe["metals"]
    ligands = recipe["ligands"]
    metal_by_vertex: dict[int, dict] = {}
    ligand_by_vertex: dict[int, dict] = {}
    placement_ids: set[str] = set()
    building_block_ids: set[str] = set()
    vertices: set[int] = set()
    declared_atom_count = 0
    declared_composition: Counter[str] = Counter()
    declared_charge = 0

    used_seed_atom_ids: set[str] = set()
    resolved_geometry_positions: dict[str, list[float]] = {}

    def resolve_placement_position(
        placement: dict, atom_map: dict[int, dict], label: str
    ) -> list[float]:
        if geometry_source == "EXPLICIT_COORDINATES":
            if "seed_atom_ids" in placement:
                raise CoordinationComplexInputError(f"{label} cannot mix explicit coordinates with fragment-seed atom IDs")
            position = list(_finite_vector(placement.get("position_angstrom"), f"{label}.position_angstrom"))
        elif geometry_source == "FRAGMENT_ASSEMBLY_SEED":
            if "position_angstrom" in placement:
                raise CoordinationComplexInputError(f"{label} cannot mix fragment-seed atom IDs with an independent position_angstrom")
            seed_ids = placement.get("seed_atom_ids")
            if not isinstance(seed_ids, list) or len(seed_ids) != len(atom_map):
                raise CoordinationComplexInputError(
                    f"{label}.seed_atom_ids must map every BuildingBlock local atom exactly once"
                )
            import numpy as np
            mapped_positions = []
            for local_id in sorted(atom_map):
                seed_id = seed_ids[local_id]
                seed_index = seed_atom_index_by_id.get(seed_id)
                if seed_index is None:
                    raise CoordinationComplexInputError(f"{label} references unknown fragment seed atom_id {seed_id!r}")
                if seed_id in used_seed_atom_ids:
                    raise CoordinationComplexInputError(f"fragment seed atom_id {seed_id!r} is mapped to more than one placement")
                identity = atom_map[local_id]
                if seed_symbols[seed_index] != identity["element"]:
                    raise CoordinationComplexInputError(
                        f"{label} seed atom {seed_id!r} element {seed_symbols[seed_index]} does not match source local atom {local_id} ({identity['element']})"
                    )
                used_seed_atom_ids.add(seed_id)
                mapped_positions.append(seed_positions[seed_index])
            if not mapped_positions:
                raise CoordinationComplexInputError(f"{label} has no fragment seed atoms to position its vertex")
            position = [float(value) for value in np.mean(np.asarray(mapped_positions, dtype=float), axis=0)]
            if not all(math.isfinite(value) for value in position):
                raise CoordinationComplexInputError(f"{label} fragment-seed anchor is non-finite")
        else:
            raise CoordinationComplexInputError(f"unsupported geometry_source {geometry_source!r}")
        resolved_geometry_positions[str(placement["placement_id"])] = position
        return position

    def validate_block(block: dict, label: str) -> dict[int, dict]:
        identifier = str(block.get("building_block_id") or "")
        if not identifier or identifier in building_block_ids:
            raise CoordinationComplexInputError(f"{label} building_block_id must be unique and non-empty")
        building_block_ids.add(identifier)
        atom_records = block.get("atoms")
        if not isinstance(atom_records, list) or not atom_records:
            raise CoordinationComplexInputError(f"{label}.atoms must explicitly map every source atom")
        atom_records = sorted(atom_records, key=lambda item: item.get("local_atom_id", -1))
        local_ids = [item.get("local_atom_id") for item in atom_records]
        if local_ids != list(range(len(atom_records))):
            raise CoordinationComplexInputError(f"{label}.atoms local_atom_id values must be contiguous from zero")
        result: dict[int, dict] = {}
        source_ids: set[str] = set()
        atom_charge = 0
        for atom in atom_records:
            local_id = atom["local_atom_id"]
            source_id = str(atom.get("source_atom_id") or "")
            element = str(atom.get("element") or "")
            if not source_id or source_id in source_ids:
                raise CoordinationComplexInputError(f"{label}.atoms source_atom_id values must be unique and non-empty")
            if not element or not element[0].isupper():
                raise CoordinationComplexInputError(f"{label}.atoms[{local_id}] has an invalid explicit element symbol")
            if not _is_int(atom.get("formal_charge")):
                raise CoordinationComplexInputError(f"{label}.atoms[{local_id}].formal_charge must be an integer")
            source_ids.add(source_id)
            atom_charge += atom["formal_charge"]
            declared_composition[element] += 1
            result[local_id] = dict(atom)
        if not _is_int(block.get("formal_charge")) or block["formal_charge"] != atom_charge:
            raise CoordinationComplexInputError(f"{label}.building_block formal_charge does not equal its explicit atom charges")
        return result

    for index, metal in enumerate(metals):
        vertex_id = metal["vertex_id"]
        if vertex_id in vertices:
            raise CoordinationComplexInputError(f"duplicate coordination vertex_id {vertex_id}")
        vertices.add(vertex_id)
        if metal["placement_id"] in placement_ids:
            raise CoordinationComplexInputError(f"duplicate placement_id {metal['placement_id']!r}")
        placement_ids.add(metal["placement_id"])
        atoms = validate_block(metal["building_block"], f"metals[{index}]")
        if len(atoms) != 1:
            raise CoordinationComplexInputError("the current STK MetalVertex adapter requires exactly one explicitly mapped metal atom per metal BuildingBlock")
        metal_local_id = metal["metal_atom_local_id"]
        if metal_local_id != 0:
            raise CoordinationComplexInputError("the STK single-atom metal BuildingBlock requires metal_atom_local_id=0")
        atom = atoms.get(metal_local_id)
        if atom is None or atom["element"] != metal["element"]:
            raise CoordinationComplexInputError(f"metals[{index}] metal_atom_local_id/element does not match its BuildingBlock atom map")
        if metal["building_block"]["smiles"] != _metal_smiles(metal["element"], atom["formal_charge"]):
            raise CoordinationComplexInputError(f"metals[{index}] BuildingBlock SMILES conflicts with the explicit element/formal charge")
        position = resolve_placement_position(metal, atoms, f"metals[{index}]")
        declared_atom_count += len(atoms)
        declared_charge += metal["building_block"]["formal_charge"]
        metal_by_vertex[vertex_id] = dict(metal, _atom_map=atoms, position_angstrom=position)

    for index, ligand in enumerate(ligands):
        vertex_id = ligand["vertex_id"]
        if vertex_id in vertices:
            raise CoordinationComplexInputError(f"duplicate coordination vertex_id {vertex_id}")
        vertices.add(vertex_id)
        if ligand["placement_id"] in placement_ids:
            raise CoordinationComplexInputError(f"duplicate placement_id {ligand['placement_id']!r}")
        placement_ids.add(ligand["placement_id"])
        atoms = validate_block(ligand["building_block"], f"ligands[{index}]")
        donor_ids = ligand["donor_atom_local_ids"]
        if len(donor_ids) != ligand["denticity"] or any(identifier not in atoms for identifier in donor_ids):
            raise CoordinationComplexInputError(f"ligands[{index}] donor IDs must explicitly match the declared denticity and atom map")
        if ligand["denticity"] == 1 and "target_metal_vertex_id" not in ligand:
            raise CoordinationComplexInputError(
                f"monodentate ligand {ligand['placement_id']} must declare target_metal_vertex_id"
            )
        if ligand["building_block"]["formal_charge"] != sum(item["formal_charge"] for item in atoms.values()):
            raise CoordinationComplexInputError(f"ligands[{index}] BuildingBlock formal charge is inconsistent")
        position = resolve_placement_position(ligand, atoms, f"ligands[{index}]")
        declared_atom_count += len(atoms)
        declared_charge += ligand["building_block"]["formal_charge"]
        ligand_by_vertex[vertex_id] = dict(ligand, _atom_map=atoms, position_angstrom=position)

    if not isinstance(model_electronic_state, dict) and not hasattr(model_electronic_state, "items"):
        raise CoordinationComplexInputError("the enclosing ModelRecipe.electronic_state is required")
    model_electronic_state = dict(model_electronic_state)
    if not _is_int(model_electronic_state.get("charge")) or not _is_int(model_electronic_state.get("multiplicity")):
        raise CoordinationComplexInputError("ModelRecipe.electronic_state must explicitly provide integer charge and multiplicity")
    electronic_state = recipe["electronic_state"]
    if electronic_state["total_formal_charge"] != declared_charge:
        raise CoordinationComplexInputError(
            f"declared total_formal_charge {electronic_state['total_formal_charge']} does not match BuildingBlock atom charges {declared_charge}"
        )
    if model_electronic_state["charge"] != electronic_state["total_formal_charge"]:
        raise CoordinationComplexInputError("ModelRecipe charge conflicts with the explicit coordination-complex total formal charge")
    if model_electronic_state["multiplicity"] != electronic_state["multiplicity"]:
        raise CoordinationComplexInputError("ModelRecipe multiplicity conflicts with the explicit coordination-complex multiplicity")

    inventory = recipe["atom_inventory"]
    expected_composition = {str(key): int(value) for key, value in inventory["element_counts"].items()}
    observed_composition = dict(sorted(declared_composition.items()))
    if declared_atom_count != inventory["atom_count"] or observed_composition != dict(sorted(expected_composition.items())):
        raise CoordinationComplexInputError(
            f"explicit atom_inventory does not match BuildingBlock atom maps; expected {inventory['atom_count']} / {expected_composition}, declared {declared_atom_count} / {observed_composition}"
        )
    if model_composition is not None:
        if not isinstance(model_composition, dict) and not hasattr(model_composition, "items"):
            raise CoordinationComplexInputError("ModelRecipe.composition must be an element/count mapping when supplied")
        normalized_model_composition = {str(key): int(value) for key, value in dict(model_composition).items()}
        if normalized_model_composition != observed_composition:
            raise CoordinationComplexInputError("ModelRecipe.composition conflicts with the explicit coordination-complex atom inventory")

    edges = recipe["topology"]["edges"]
    edge_ids: set[str] = set()
    donor_edges: set[tuple[int, int]] = set()
    metal_degrees: Counter[int] = Counter()
    ligand_degrees: Counter[int] = Counter()
    edge_records: list[dict] = []
    for edge in edges:
        if edge["edge_id"] in edge_ids:
            raise CoordinationComplexInputError(f"duplicate topology edge_id {edge['edge_id']!r}")
        edge_ids.add(edge["edge_id"])
        metal_vertex = edge["metal_vertex_id"]
        ligand_vertex = edge["ligand_vertex_id"]
        donor_id = edge["donor_atom_local_id"]
        if metal_vertex not in metal_by_vertex or ligand_vertex not in ligand_by_vertex:
            raise CoordinationComplexInputError(f"topology edge {edge['edge_id']} references an unknown metal or ligand vertex")
        ligand = ligand_by_vertex[ligand_vertex]
        if donor_id not in ligand["donor_atom_local_ids"]:
            raise CoordinationComplexInputError(f"topology edge {edge['edge_id']} references a non-donor ligand atom {donor_id}")
        donor_key = (ligand_vertex, donor_id)
        if donor_key in donor_edges:
            raise CoordinationComplexInputError(f"ligand donor atom {donor_id} is connected more than once")
        donor_edges.add(donor_key)
        metal_degrees[metal_vertex] += 1
        ligand_degrees[ligand_vertex] += 1
        edge_records.append(dict(edge))
    if any(metal_degrees[vertex] < 1 for vertex in metal_by_vertex):
        raise CoordinationComplexInputError("every declared metal vertex must have at least one explicit coordination edge")
    for vertex, ligand in ligand_by_vertex.items():
        if ligand_degrees[vertex] != ligand["denticity"]:
            raise CoordinationComplexInputError(f"ligand vertex {vertex} has {ligand_degrees[vertex]} edges but denticity {ligand['denticity']}")
        mapped_donors = {donor for ligand_vertex, donor in donor_edges if ligand_vertex == vertex}
        if mapped_donors != set(ligand["donor_atom_local_ids"]):
            raise CoordinationComplexInputError(f"ligand vertex {vertex} edges do not cover its explicit donor atom IDs")
        target = ligand.get("target_metal_vertex_id")
        if target is not None:
            target_edges = [edge for edge in edges if edge["ligand_vertex_id"] == vertex]
            if target not in metal_by_vertex or not target_edges or any(
                edge["metal_vertex_id"] != target for edge in target_edges
            ):
                raise CoordinationComplexInputError(
                    f"ligand {ligand['placement_id']} edges do not match its explicit target metal vertex"
                )
            target_position = _finite_vector(metal_by_vertex[target]["position_angstrom"], "target metal position")
            ligand_position = _finite_vector(ligand["position_angstrom"], "targeted ligand position")
            if sum((ligand_position[i] - target_position[i]) ** 2 for i in range(3)) <= 1e-16:
                raise CoordinationComplexInputError(f"ligand {ligand['placement_id']} is placed at its target metal coordinate")

    return {
        "recipe": recipe,
        "metals_by_vertex": metal_by_vertex,
        "ligands_by_vertex": ligand_by_vertex,
        "edge_records": edge_records,
        "metal_degrees": dict(metal_degrees),
        "resolved_evidence_bindings": resolved_bindings,
        "resolved_geometry": {
            "geometry_source": geometry_source,
            "seed_source": seed_source_record,
            "placement_positions_angstrom": resolved_geometry_positions,
            "placement_anchor_rule": (
                "Explicit per-placement position_angstrom values."
                if geometry_source == "EXPLICIT_COORDINATES"
                else "Arithmetic centroid of the explicitly mapped fragment-seed atoms for each BuildingBlock placement; no search or chemical inference."
            ),
        },
        "input_recipe_sha256": _canonical_sha256(recipe),
        "element_counts": observed_composition,
        "atom_count": declared_atom_count,
        "total_formal_charge": declared_charge,
    }


def _metal_smiles(element: str, formal_charge: int) -> str:
    if formal_charge == 0:
        suffix = ""
    elif formal_charge > 0:
        suffix = f"+{formal_charge}"
    else:
        suffix = str(formal_charge)
    return f"[{element}{suffix}]"


def _build_metal_block(stk: Any, metal: dict, coordination_number: int):
    block_spec = metal["building_block"]
    atom_type = getattr(stk, metal["element"], None)
    if atom_type is None:
        raise CoordinationComplexInputError(f"STK has no public atom class for element {metal['element']!r}")
    formal_charge = block_spec["formal_charge"]
    metal_atom = atom_type(metal["metal_atom_local_id"], charge=formal_charge)
    block = stk.BuildingBlock(
        smiles=block_spec["smiles"],
        functional_groups=(stk.SingleAtom(metal_atom) for _ in range(coordination_number)),
        position_matrix=[[0.0, 0.0, 0.0]],
    )
    return block


def _build_ligand_block(stk: Any, ligand: dict):
    block_spec = ligand["building_block"]
    source = stk.BuildingBlock(smiles=block_spec["smiles"])
    source_atoms = {int(atom.get_id()): atom for atom in source.get_atoms()}
    declared_atoms = {item["local_atom_id"]: item for item in block_spec["atoms"]}
    if set(source_atoms) != set(declared_atoms):
        raise CoordinationComplexInputError(
            f"ligand {ligand['placement_id']} BuildingBlock atom IDs differ from its explicit source atom map"
        )
    for local_id, atom in source_atoms.items():
        declared = declared_atoms[local_id]
        atomic_number = int(atom.get_atomic_number())
        try:
            from ase.data import chemical_symbols
            element = chemical_symbols[atomic_number]
        except Exception as exc:
            raise CoordinationComplexInputError(f"cannot resolve STK atom element for local atom {local_id}") from exc
        if element != declared["element"] or int(atom.get_charge()) != declared["formal_charge"]:
            raise CoordinationComplexInputError(
                f"ligand {ligand['placement_id']} source SMILES does not match declared element/formal-charge map at atom {local_id}"
            )
    groups = tuple(
        stk.GenericFunctionalGroup(
            atoms=(source_atoms[local_id],),
            bonders=(source_atoms[local_id],),
            deleters=(),
            placers=(source_atoms[local_id],),
        )
        for local_id in ligand["donor_atom_local_ids"]
    )
    block = stk.BuildingBlock.init_from_molecule(molecule=source, functional_groups=groups)
    if block.get_num_atoms() != len(declared_atoms):
        raise CoordinationComplexInputError(f"ligand {ligand['placement_id']} changed atom count during STK BuildingBlock initialization")
    return block


def _placement_clash_pairs(
    positions: Any,
    atom_provenance: list[dict],
    coordination_edges: list[dict],
    *,
    covalent_scale: float = 0.65,
) -> list[dict]:
    """Find covalent-radius clashes between distinct constructed placements."""
    import numpy as np

    coordinates = np.asarray(positions, dtype=float)
    radii = covalent_radii_for_species([item["element"] for item in atom_provenance])
    index_by_output_id = {item["output_atom_id"]: index for index, item in enumerate(atom_provenance)}
    bonded = set()
    for edge in coordination_edges:
        metal_id = f'{edge["metal_placement_id"]}:{edge["metal_atom_id"]}'
        donor_id = f'{edge["ligand_placement_id"]}:{edge["ligand_atom_id"]}'
        if metal_id in index_by_output_id and donor_id in index_by_output_id:
            bonded.add(tuple(sorted((index_by_output_id[metal_id], index_by_output_id[donor_id]))))
    clashes = []
    for left in range(len(atom_provenance)):
        for right in range(left + 1, len(atom_provenance)):
            if atom_provenance[left]["placement_id"] == atom_provenance[right]["placement_id"]:
                continue
            if (left, right) in bonded:
                continue
            distance = float(np.linalg.norm(coordinates[left] - coordinates[right]))
            threshold = float(covalent_scale) * float(radii[left] + radii[right])
            if distance < threshold:
                clashes.append({
                    "atom_indices": [left, right],
                    "atom_ids": [atom_provenance[left]["output_atom_id"], atom_provenance[right]["output_atom_id"]],
                    "elements": [atom_provenance[left]["element"], atom_provenance[right]["element"]],
                    "distance_angstrom": distance,
                    "minimum_angstrom": threshold,
                    "penetration_angstrom": threshold - distance,
                })
    return clashes


def _repair_placement_clashes(
    positions: Any,
    atom_provenance: list[dict],
    coordination_edges: list[dict],
    *,
    covalent_scale: float = 0.65,
    max_iterations: int = 120,
    maximum_atom_displacement_angstrom: float = 0.45,
) -> tuple[Any, dict]:
    """Repel only peripheral ligand atoms while freezing metal/donor core atoms."""
    import numpy as np

    initial = np.asarray(positions, dtype=float)
    adjusted = initial.copy()
    initial_clashes = _placement_clash_pairs(adjusted, atom_provenance, coordination_edges, covalent_scale=covalent_scale)
    if not initial_clashes:
        return adjusted, {
            "status": "PASS", "initial_clash_count": 0, "remaining_clash_count": 0,
            "iterations": 0, "maximum_atom_displacement_angstrom": 0.0, "method": "not_required",
        }

    fixed_ids = {item["output_atom_id"] for item in atom_provenance if item["role"] == "metal"}
    fixed_ids.update(f'{edge["ligand_placement_id"]}:{edge["ligand_atom_id"]}' for edge in coordination_edges)
    movable = np.asarray([item["output_atom_id"] not in fixed_ids for item in atom_provenance], dtype=bool)
    iterations = 0
    for iterations in range(1, max_iterations + 1):
        current = _placement_clash_pairs(adjusted, atom_provenance, coordination_edges, covalent_scale=covalent_scale)
        if not current:
            break
        if max(item["penetration_angstrom"] for item in current) > 0.7:
            break
        displacement = np.zeros_like(adjusted)
        contributions = np.zeros(len(adjusted), dtype=float)
        for clash in current:
            left, right = clash["atom_indices"]
            if not movable[left] and not movable[right]:
                continue
            vector = adjusted[left] - adjusted[right]
            norm = float(np.linalg.norm(vector))
            if norm <= 1.0e-10:
                vector = np.array([1.0, 0.0, 0.0]) if (left + right) % 2 == 0 else np.array([0.0, 1.0, 0.0])
                norm = 1.0
            direction = vector / norm
            step = min(0.04, 0.20 * float(clash["penetration_angstrom"]) + 0.004)
            if movable[left] and movable[right]:
                displacement[left] += direction * step
                displacement[right] -= direction * step
                contributions[left] += 1.0
                contributions[right] += 1.0
            elif movable[left]:
                displacement[left] += direction * (2.0 * step)
                contributions[left] += 1.0
            elif movable[right]:
                displacement[right] -= direction * (2.0 * step)
                contributions[right] += 1.0
        for index in range(len(adjusted)):
            if not movable[index] or contributions[index] == 0.0:
                continue
            move = displacement[index] / contributions[index]
            move_norm = float(np.linalg.norm(move))
            if move_norm > 0.08:
                move *= 0.08 / move_norm
            adjusted[index] += move
        if float(np.max(np.linalg.norm(adjusted - initial, axis=1))) > maximum_atom_displacement_angstrom:
            break

    remaining = _placement_clash_pairs(adjusted, atom_provenance, coordination_edges, covalent_scale=covalent_scale)
    max_displacement = float(np.max(np.linalg.norm(adjusted - initial, axis=1))) if len(adjusted) else 0.0
    report = {
        "status": "PASS" if not remaining else "FAIL",
        "initial_clash_count": len(initial_clashes),
        "remaining_clash_count": len(remaining),
        "iterations": iterations,
        "maximum_atom_displacement_angstrom": max_displacement,
        "method": "deterministic_pairwise_repulsion_frozen_metal_and_donor_atoms",
        "fixed_core_atom_ids": sorted(fixed_ids),
        "initial_clashes": initial_clashes,
        "remaining_clashes": remaining,
    }
    return adjusted, report


def _coordination_geometry_report(
    positions: Any,
    atom_provenance: list[dict],
    coordination_edges: list[dict],
) -> dict:
    """Check explicit metal-donor bond lengths and coordination angles."""
    import numpy as np

    coordinates = np.asarray(positions, dtype=float)
    radii = covalent_radii_for_species([item["element"] for item in atom_provenance])
    index_by_output_id = {item["output_atom_id"]: index for index, item in enumerate(atom_provenance)}
    bond_rows = []
    donors_by_metal: dict[str, list[int]] = {}
    for edge in coordination_edges:
        metal_id = f'{edge["metal_placement_id"]}:{edge["metal_atom_id"]}'
        donor_id = f'{edge["ligand_placement_id"]}:{edge["ligand_atom_id"]}'
        if metal_id not in index_by_output_id or donor_id not in index_by_output_id:
            continue
        metal_index, donor_index = index_by_output_id[metal_id], index_by_output_id[donor_id]
        distance = float(np.linalg.norm(coordinates[metal_index] - coordinates[donor_index]))
        reference = float(radii[metal_index] + radii[donor_index])
        lower, upper = 0.65 * reference, 1.8 * reference
        bond_rows.append({
            "metal_atom_id": metal_id, "donor_atom_id": donor_id,
            "distance_angstrom": distance, "covalent_radius_sum_angstrom": reference,
            "allowed_distance_range_angstrom": [lower, upper],
            "status": "PASS" if lower <= distance <= upper else "FAIL",
        })
        donors_by_metal.setdefault(metal_id, []).append(donor_index)

    angle_rows = []
    for metal_id, donor_indices in sorted(donors_by_metal.items()):
        metal_index = index_by_output_id[metal_id]
        unique_donors = sorted(set(donor_indices))
        for offset, left in enumerate(unique_donors):
            for right in unique_donors[offset + 1:]:
                first = coordinates[left] - coordinates[metal_index]
                second = coordinates[right] - coordinates[metal_index]
                denominator = float(np.linalg.norm(first) * np.linalg.norm(second))
                cosine = float(np.clip(np.dot(first, second) / denominator, -1.0, 1.0)) if denominator > 1.0e-12 else 1.0
                angle = math.degrees(math.acos(cosine))
                angle_rows.append({
                    "metal_atom_id": metal_id,
                    "donor_atom_ids": [atom_provenance[left]["output_atom_id"], atom_provenance[right]["output_atom_id"]],
                    "angle_degrees": angle,
                    "status": "FAIL" if angle < 20.0 else "PASS",
                })
    failed = any(row["status"] == "FAIL" for row in bond_rows + angle_rows)
    return {
        "status": "FAIL" if failed else "PASS",
        "metal_donor_bonds": bond_rows,
        "coordination_angles": angle_rows,
        "angle_warning_threshold_degrees": 20.0,
        "coordination_topology_source": "explicit_recipe_edges",
    }


def build_explicit_coordination_complex(
    arguments: Any,
    *,
    output_path: str | Path,
) -> CoordinationComplexBuildResult:
    """Construct one explicitly described coordination complex for review."""
    target = Path(output_path).expanduser().resolve()
    topology_path = target.with_name(target.stem + "_topology.json")
    temporary = target.with_name(f".{target.name}.stk-building")
    if target.exists() or topology_path.exists() or temporary.exists():
        return {
            "schema_version": BUILDER_OUTPUT_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "FAILED",
            "errors": ["Builder output path already exists; existing files are never overwritten"],
            "artifacts": [],
            "provenance": {},
        }
    if not isinstance(arguments, dict) and not hasattr(arguments, "items"):
        return {
            "schema_version": BUILDER_OUTPUT_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "FAILED",
            "errors": ["Builder arguments must be a mapping"],
            "artifacts": [],
            "provenance": {},
        }

    values = dict(arguments)
    min_distance = values.get("min_interatomic_distance_angstrom")
    if min_distance is not None:
        if isinstance(min_distance, bool) or not isinstance(min_distance, (int, float)) or not math.isfinite(float(min_distance)) or float(min_distance) <= 0:
            return {
                "schema_version": BUILDER_OUTPUT_SCHEMA_VERSION,
                "plugin": PLUGIN_ID,
                "status": "FAILED",
                "errors": ["min_interatomic_distance_angstrom must be a positive finite number when supplied"],
                "artifacts": [],
                "provenance": {},
            }
        min_distance = float(min_distance)
    coordination_recipe = values.get("coordination_recipe")
    try:
        validated = validate_coordination_complex_recipe(
            coordination_recipe,
            source_evidence_refs=values.get("source_evidence_refs"),
            decision_records=values.get("decision_records", []),
            model_electronic_state=values.get("model_electronic_state"),
            model_composition=values.get("model_composition"),
        )
    except Exception as exc:
        return {
            "schema_version": BUILDER_OUTPUT_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
            "artifacts": [],
            "provenance": {},
        }

    try:
        import numpy as np
        import stk
        from ase import Atoms
        from ase.io import read, write
        from ase.data import chemical_symbols
        from .core import artifact_record, ase_structure_mapping, dependency_version, sha256_file

        installed_version = importlib.metadata.version("stk")
        if installed_version != STK_VERSION:
            raise RuntimeError(f"requires stk=={STK_VERSION}; found {installed_version}")

        recipe = validated["recipe"]
        metal_blocks: dict[Any, tuple[int, ...]] = {}
        ligand_blocks: dict[Any, tuple[int, ...]] = {}
        block_placements: dict[int, dict] = {}
        metal_vertices = []
        ligand_vertices = []
        metal_index_by_vertex: dict[int, int] = {}
        ligand_index_by_vertex: dict[int, int] = {}

        for index, (vertex_id, metal) in enumerate(validated["metals_by_vertex"].items()):
            # STK's MetalComplex vertex mappings use ordered prototype indices.
            # Keep recipe/business vertex_id only in our sidecar/graph provenance.
            metal_vertex = stk.metal_complex.MetalVertex(index, metal["position_angstrom"])
            metal_vertices.append(metal_vertex)
            metal_index_by_vertex[vertex_id] = index
            block = _build_metal_block(stk, metal, validated["metal_degrees"][vertex_id])
            metal_blocks[block] = (index,)
            atom_map = metal["building_block"]["atoms"][0]
            block_placements[id(block)] = {
                "placement_id": metal["placement_id"],
                "building_block_id": metal["building_block"]["building_block_id"],
                "role": "metal",
                "vertex_id": vertex_id,
                "vertex_index": index,
                "atom_map": {atom_map["local_atom_id"]: atom_map},
            }

        for index, (vertex_id, ligand) in enumerate(validated["ligands_by_vertex"].items()):
            # STK ligand prototypes are indexed independently from metal
            # prototypes; the tuple position supplied in the BuildingBlock
            # mapping is the required internal ligand index.
            stk_ligand_vertex_id = len(metal_vertices) + index
            if ligand["denticity"] == 2:
                vertex = stk.metal_complex.BiDentateLigandVertex(stk_ligand_vertex_id, ligand["position_angstrom"])
            else:
                vertex = stk.metal_complex.MonoDentateLigandVertex(stk_ligand_vertex_id, ligand["position_angstrom"])
            ligand_vertices.append(vertex)
            ligand_index_by_vertex[vertex_id] = index
            block = _build_ligand_block(stk, ligand)
            ligand_blocks[block] = (index,)
            block_placements[id(block)] = {
                "placement_id": ligand["placement_id"],
                "building_block_id": ligand["building_block"]["building_block_id"],
                "role": ligand["role"],
                "vertex_id": vertex_id,
                "vertex_index": index,
                "atom_map": {item["local_atom_id"]: item for item in ligand["building_block"]["atoms"]},
                "protonation_state": ligand["protonation_state"],
            }

        # Edges arrive in recipe/business vertex IDs; map those IDs to
        # the corresponding STK objects whose internal IDs are positional.
        metal_vertex_objects = {
            vertex_id: vertex
            for (vertex_id, _), vertex in zip(validated["metals_by_vertex"].items(), metal_vertices)
        }
        ligand_vertex_objects = {
            vertex_id: vertex
            for (vertex_id, _), vertex in zip(validated["ligands_by_vertex"].items(), ligand_vertices)
        }
        edges = []
        for index, edge in enumerate(validated["edge_records"]):
            edges.append(stk.Edge(
                index,
                metal_vertex_objects[edge["metal_vertex_id"]],
                ligand_vertex_objects[edge["ligand_vertex_id"]],
            ))

        class SourceDrivenCoordinationComplex(stk.metal_complex.MetalComplex):
            _metal_vertex_prototypes = tuple(metal_vertices)
            _ligand_vertex_prototypes = tuple(ligand_vertices)
            _edge_prototypes = tuple(edges)

        topology = SourceDrivenCoordinationComplex(
            metals=metal_blocks,
            ligands=ligand_blocks,
            reaction_factory=stk.DativeReactionFactory(
                stk.GenericReactionFactory(
                    bond_orders={frozenset({stk.GenericFunctionalGroup, stk.SingleAtom}): 9}
                )
            ),
            num_processes=1,
        )
        constructed = stk.ConstructedMolecule(topology_graph=topology)
        atoms = sorted(tuple(constructed.get_atoms()), key=lambda atom: int(atom.get_id()))
        infos = tuple(constructed.get_atom_infos())
        if not atoms or len(atoms) != len(infos):
            raise CoordinationComplexInputError("STK did not return exactly one AtomInfo per constructed atom")
        info_by_atom = {int(info.get_atom().get_id()): info for info in infos}
        if len(info_by_atom) != len(atoms):
            raise CoordinationComplexInputError("STK output atom IDs are not unique")

        atom_provenance = []
        atom_provenance_by_output_index: dict[int, dict] = {}
        source_placement_by_output_atom: dict[int, dict] = {}
        numbers: list[int] = []
        positions: list[list[float]] = []
        building_block_indices: list[int] = []
        local_atom_indices: list[int] = []
        atom_ids: list[str] = []
        for atom in atoms:
            output_index = int(atom.get_id())
            info = info_by_atom[output_index]
            source_block = info.get_building_block()
            source_atom = info.get_building_block_atom()
            if source_block is None or source_atom is None:
                raise CoordinationComplexInputError(f"output atom {output_index} has no source BuildingBlock/atom identity")
            placement = block_placements.get(id(source_block))
            if placement is None:
                raise CoordinationComplexInputError(f"output atom {output_index} maps to an undeclared BuildingBlock placement")
            local_id = int(source_atom.get_id())
            atom_identity = placement["atom_map"].get(local_id)
            if atom_identity is None:
                raise CoordinationComplexInputError(f"output atom {output_index} has no explicit source local atom ID {local_id}")
            element = chemical_symbols[int(atom.get_atomic_number())]
            formal_charge = int(atom.get_charge())
            if element != atom_identity["element"] or formal_charge != atom_identity["formal_charge"]:
                raise CoordinationComplexInputError(f"output atom {output_index} differs from its declared source atom identity")
            output_atom_id = f"{placement['placement_id']}:{atom_identity['source_atom_id']}"
            if any(item["output_atom_id"] == output_atom_id for item in atom_provenance):
                raise CoordinationComplexInputError(f"duplicate output atom identity {output_atom_id}")
            record = {
                "output_atom_index": output_index,
                "output_atom_id": output_atom_id,
                "source_building_block_index": int(info.get_building_block_id()),
                "building_block_id": placement["building_block_id"],
                "placement_id": placement["placement_id"],
                "role": placement["role"],
                "vertex_id": placement["vertex_id"],
                "vertex_index": placement["vertex_index"],
                "source_local_atom_id": local_id,
                "source_atom_id": atom_identity["source_atom_id"],
                "element": element,
                "formal_charge": formal_charge,
            }
            atom_provenance.append(record)
            atom_provenance_by_output_index[output_index] = record
            source_placement_by_output_atom[output_index] = placement
            numbers.append(int(atom.get_atomic_number()))
            positions.append(np.asarray(constructed.get_position_matrix()[output_index], dtype=float).tolist())
            building_block_indices.append(int(info.get_building_block_id()))
            local_atom_indices.append(local_id)
            atom_ids.append(output_atom_id)

        if len(atom_provenance) != validated["atom_count"]:
            raise CoordinationComplexInputError(
                f"STK generated {len(atom_provenance)} atoms but the explicit atom inventory declares {validated['atom_count']}"
            )
        if not np.isfinite(np.asarray(positions, dtype=float)).all():
            raise CoordinationComplexInputError("STK returned non-finite Cartesian coordinates")
        actual_charge = sum(item["formal_charge"] for item in atom_provenance)
        if actual_charge != validated["total_formal_charge"]:
            raise CoordinationComplexInputError("STK constructed atom charges differ from the explicit total formal charge")

        expected_edges = {
            (
                edge["metal_vertex_id"],
                edge["ligand_vertex_id"],
                edge["donor_atom_local_id"],
            )
            for edge in validated["edge_records"]
        }
        observed_edges = set()
        actual_coordination_edges = []
        for bond in constructed.get_bonds():
            if int(bond.get_order()) != 9:
                continue
            left_id = int(bond.get_atom1().get_id())
            right_id = int(bond.get_atom2().get_id())
            left = atom_provenance_by_output_index[left_id]
            right = atom_provenance_by_output_index[right_id]
            if left["role"] == "metal" and right["role"] != "metal":
                metal_atom, ligand_atom = left, right
            elif right["role"] == "metal" and left["role"] != "metal":
                metal_atom, ligand_atom = right, left
            else:
                raise CoordinationComplexInputError("STK dative edge does not connect exactly one metal and one ligand")
            edge_tuple = (metal_atom["vertex_id"], ligand_atom["vertex_id"], ligand_atom["source_local_atom_id"])
            observed_edges.add(edge_tuple)
            actual_coordination_edges.append({
                "metal_vertex_id": metal_atom["vertex_id"],
                "metal_placement_id": metal_atom["placement_id"],
                "metal_atom_id": metal_atom["source_atom_id"],
                "ligand_vertex_id": ligand_atom["vertex_id"],
                "ligand_placement_id": ligand_atom["placement_id"],
                "ligand_atom_id": ligand_atom["source_atom_id"],
                "ligand_donor_local_atom_id": ligand_atom["source_local_atom_id"],
                "bond_order": 9,
            })
        if observed_edges != expected_edges or len(actual_coordination_edges) != len(expected_edges):
            raise CoordinationComplexInputError(
                f"STK constructed coordination edges {sorted(observed_edges)} differ from explicit recipe edges {sorted(expected_edges)}"
            )

        relaxed_positions, relaxation_report = _repair_placement_clashes(
            positions, atom_provenance, actual_coordination_edges, covalent_scale=0.65
        )
        positions = relaxed_positions.tolist()
        if relaxation_report["status"] != "PASS":
            raise CoordinationComplexInputError(
                "STK assembly contains unresolved inter-placement covalent-radius clashes: "
                + json.dumps(relaxation_report["remaining_clashes"], ensure_ascii=False, sort_keys=True)
            )
        coordination_geometry = _coordination_geometry_report(
            positions, atom_provenance, actual_coordination_edges
        )
        if coordination_geometry["status"] != "PASS":
            raise CoordinationComplexInputError(
                "STK coordination geometry is outside covalent-radius bond/angle bounds: "
                + json.dumps(coordination_geometry, ensure_ascii=False, sort_keys=True)
            )

        coordination_graph = {
            "kind": "stk_documented_custom_metal_complex_topology",
            "metal_vertices": [
                {
                    "vertex_id": item["vertex_id"],
                    "placement_id": item["placement_id"],
                    "building_block_id": item["building_block"]["building_block_id"],
                    "element": item["element"],
                    "position_angstrom": item["position_angstrom"],
                    "seed_atom_ids": item.get("seed_atom_ids"),
                }
                for item in validated["metals_by_vertex"].values()
            ],
            "ligand_vertices": [
                {
                    "vertex_id": item["vertex_id"],
                    "placement_id": item["placement_id"],
                    "building_block_id": item["building_block"]["building_block_id"],
                    "role": item["role"],
                    "denticity": item["denticity"],
                    "donor_atom_local_ids": item["donor_atom_local_ids"],
                    "protonation_state": item["protonation_state"],
                    "position_angstrom": item["position_angstrom"],
                    "seed_atom_ids": item.get("seed_atom_ids"),
                    "target_metal_vertex_id": item.get("target_metal_vertex_id"),
                }
                for item in validated["ligands_by_vertex"].values()
            ],
            "edges": actual_coordination_edges,
        }
        ase_atoms = Atoms(
            numbers=numbers,
            positions=np.asarray(positions, dtype=float),
            cell=np.zeros((3, 3)),
            pbc=False,
        )
        ase_atoms.set_array("atom_id", np.asarray(atom_ids, dtype=str))
        ase_atoms.set_array("output_atom_index", np.asarray([item["output_atom_index"] for item in atom_provenance], dtype=np.int64))
        ase_atoms.set_array("source_building_block_index", np.asarray(building_block_indices, dtype=np.int64))
        ase_atoms.set_array("source_local_atom_index", np.asarray(local_atom_indices, dtype=np.int64))

        target.parent.mkdir(parents=True, exist_ok=True)
        write(str(temporary), ase_atoms, format="extxyz")
        readback = read(str(temporary), format="extxyz")
        if (
            len(readback) != len(ase_atoms)
            or readback.get_chemical_symbols() != ase_atoms.get_chemical_symbols()
            or readback.arrays["atom_id"].tolist() != atom_ids
            or not np.array_equal(readback.arrays["output_atom_index"], ase_atoms.arrays["output_atom_index"])
            or not np.array_equal(readback.arrays["source_building_block_index"], ase_atoms.arrays["source_building_block_index"])
            or not np.array_equal(readback.arrays["source_local_atom_index"], ase_atoms.arrays["source_local_atom_index"])
            or readback.pbc.tolist() != [False, False, False]
            or not np.allclose(readback.cell.array, np.zeros((3, 3)), atol=0.0)
            or not np.isfinite(readback.positions).all()
            or not np.allclose(readback.positions, ase_atoms.positions, rtol=0.0, atol=1e-8)
        ):
            raise CoordinationComplexInputError("ASE extxyz read-back did not preserve atom IDs, source mapping, elements, coordinates, or non-periodic cell/PBC semantics")
        steric_report = minimum_interatomic_distance_report(
            readback.get_positions(),
            species=readback.get_chemical_symbols(),
            atom_ids=readback.arrays["atom_id"].tolist(),
            min_interatomic_distance_angstrom=min_distance,
            covalent_scale=0.65,
        )
        if steric_report["status"] != "PASS":
            raise CoordinationComplexInputError(
                "STK assembled structure failed the minimum interatomic distance gate: "
                + format_interatomic_distance_violations(steric_report)
            )
        atom_index_by_id = {item["output_atom_id"]: index for index, item in enumerate(atom_provenance)}
        coordination_bonds = [
            (
                atom_index_by_id[f'{edge["metal_placement_id"]}:{edge["metal_atom_id"]}'],
                atom_index_by_id[f'{edge["ligand_placement_id"]}:{edge["ligand_atom_id"]}'],
            )
            for edge in actual_coordination_edges
        ]
        physical_geometry_report = geometry_health_report(
            readback.get_positions(),
            species=readback.get_chemical_symbols(),
            atom_ids=readback.arrays["atom_id"].tolist(),
            covalent_scale=0.65,
            bonds=coordination_bonds,
            short_bond_scale=0.65,
            long_bond_scale=1.8,
            isolated_atom_cutoff_angstrom=4.0,
        )
        if physical_geometry_report["status"] != "PASS":
            raise CoordinationComplexInputError(
                "STK assembled structure failed covalent-radius geometry checks: "
                + format_interatomic_distance_violations(physical_geometry_report)
            )
        if physical_geometry_report["short_bonds"] or physical_geometry_report["long_bonds"]:
            raise CoordinationComplexInputError(
                "STK assembled coordination bonds are geometrically distorted: "
                + json.dumps({
                    "short_bonds": physical_geometry_report["short_bonds"],
                    "long_bonds": physical_geometry_report["long_bonds"],
                }, ensure_ascii=False, sort_keys=True)
            )

        repeated = stk.ConstructedMolecule(topology_graph=topology)
        repeated_positions = np.asarray(repeated.get_position_matrix(), dtype=float)
        first_positions = np.asarray(constructed.get_position_matrix(), dtype=float)
        repeat_delta = float(np.max(np.abs(repeated_positions - first_positions))) if first_positions.size else 0.0
        if not math.isfinite(repeat_delta) or repeat_delta > 1e-7:
            raise CoordinationComplexInputError(f"identical recipe/geometry inputs were not reproducible; maximum coordinate delta {repeat_delta}")

        temporary.replace(target)
        output_sha = sha256_file(target)
        recipe_sha = validated["input_recipe_sha256"]
        resolved_evidence = {
            label: {
                "evidence_refs": binding["evidence_refs"],
                "approved_decision_records": binding["approved_decision_records"],
            }
            for label, binding in validated["resolved_evidence_bindings"].items()
        }
        context = values.get("model_recipe_context", {})
        classification = (
            context.get("data_classification")
            if isinstance(context, dict) else None
        ) or "UNSPECIFIED"
        sidecar = {
            "classification": classification,
            "provider": {
                "name": "stk",
                "version": installed_version,
                "git_commit": STK_GIT_COMMIT,
                "wheel_sha256": STK_WHEEL_SHA256,
                "license": "MIT",
            },
            "input_recipe_id": recipe["recipe_id"],
            "input_recipe_sha256": recipe_sha,
            "coordination_graph": coordination_graph,
            "geometry": validated["resolved_geometry"],
            "atom_inventory": recipe["atom_inventory"],
            "electronic_state": recipe["electronic_state"],
            "source_evidence_bindings": resolved_evidence,
            "source_atom_mapping": atom_provenance,
            "derived_structure": {
                "file": target.name,
                "sha256": output_sha,
                "atom_count": len(readback),
                "element_counts": validated["element_counts"],
                "cell_angstrom": readback.cell.array.tolist(),
                "pbc": readback.pbc.tolist(),
                "readback_coordinate_tolerance_angstrom": 1e-8,
                "min_interatomic_distance_angstrom": min_distance,
                "minimum_interatomic_distance": steric_report,
                "geometry_health": physical_geometry_report,
                "coordination_geometry": coordination_geometry,
                "geometry_relaxation": relaxation_report,
                "repeatability_max_coordinate_delta_angstrom": repeat_delta,
            },
            "scientific_approval": False,
            "artifact_registration": "NOT_PERFORMED",
            "scientific_validity": "NOT_ASSESSED",
        }
        topology_path.write_text(json.dumps(sidecar, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        topology_sha = sha256_file(topology_path)
        structure_mapping = ase_structure_mapping(
            ase_atoms,
            structure_type="coordination_complex",
            metadata={
                "provider": PLUGIN_ID,
                "input_recipe_id": recipe["recipe_id"],
                "input_recipe_sha256": recipe_sha,
                "coordination_graph": coordination_graph,
                "source_atom_mapping": atom_provenance,
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
            },
        )
        return {
            "schema_version": BUILDER_OUTPUT_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "STRUCTURE_BUILT_FOR_REVIEW",
            "structure": structure_mapping,
            "artifacts": [
                artifact_record(target, target.parent),
                artifact_record(topology_path, target.parent),
            ],
            "validation": {
                "status": "PASS",
                "readback": "PASS",
                "atom_inventory_match": True,
                "formal_charge_match": True,
                "coordination_graph_match": True,
                "source_atom_mapping_complete": True,
                "min_interatomic_distance_angstrom": min_distance,
                "minimum_interatomic_distance": steric_report,
                "geometry_health": physical_geometry_report,
                "coordination_geometry": coordination_geometry,
                "geometry_relaxation": relaxation_report,
                "repeatability_max_coordinate_delta_angstrom": repeat_delta,
                "geometry_source": validated["resolved_geometry"]["geometry_source"],
                "geometry_seed": validated["resolved_geometry"]["seed_source"],
                "atom_provenance": atom_provenance,
                "coordination_graph": coordination_graph,
                "input_recipe_sha256": recipe_sha,
                "source_evidence_bindings": resolved_evidence,
                "provider_structure_sha256": output_sha,
                "topology_sidecar_sha256": topology_sha,
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
            },
            "provenance": {
                "provider": "STK documented custom MetalComplex topology API",
                "stk_version": installed_version,
                "stk_git_commit": STK_GIT_COMMIT,
                "stk_wheel_sha256": STK_WHEEL_SHA256,
                "stk_license": "MIT",
                "builder_api": "stk.metal_complex.MetalComplex subclass + MetalVertex/BiDentateLigandVertex/MonoDentateLigandVertex + stk.Edge",
                "input_recipe_id": recipe["recipe_id"],
                "input_recipe_sha256": recipe_sha,
                "geometry_source": validated["resolved_geometry"]["geometry_source"],
                "geometry_seed": validated["resolved_geometry"]["seed_source"],
                "derived_structure_sha256": output_sha,
                "topology_sidecar_sha256": topology_sha,
                "atom_count": len(readback),
                "element_counts": validated["element_counts"],
                "total_formal_charge": validated["total_formal_charge"],
                "coordination_edge_count": len(actual_coordination_edges),
                "source_atom_mapping_count": len(atom_provenance),
                "source_evidence_bindings": resolved_evidence,
                "scientific_approval": False,
                "artifact_registration": "NOT_PERFORMED",
            },
        }
    except Exception as exc:
        temporary.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        topology_path.unlink(missing_ok=True)
        return {
            "schema_version": BUILDER_OUTPUT_SCHEMA_VERSION,
            "plugin": PLUGIN_ID,
            "status": "FAILED",
            "errors": [f"{type(exc).__name__}: {exc}"],
            "diagnostics": {
                "traceback": traceback.format_exc(),
            },
            "artifacts": [],
            "provenance": {
                "stk_version": _installed_stk_version(),
            },
        }


__all__ = [
    "COORDINATION_RECIPE_SCHEMA_VERSION",
    "CoordinationComplexBuildResult",
    "CoordinationComplexInputError",
    "CoordinationComplexRecipe",
    "build_explicit_coordination_complex",
    "validate_coordination_complex_recipe",
]

