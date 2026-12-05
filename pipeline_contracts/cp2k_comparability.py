"""CP2K system classification and cross-task energy comparability contracts.

The module is deliberately self-contained: the rules are declarative JSON and
this API only classifies, resolves and checks contracts. It never edits CP2K
inputs, chooses a scientific state, submits a job or mutates caller data.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

RULES_PATH = (
    Path(__file__).resolve().parent
    / "scientific_planning"
    / "dft_profiles"
    / "cp2k_physics_hpc_rules.json"
)

_STATUS_PASS = "PASS"
_STATUS_TRADEOFF = "SCIENTIFIC_TRADEOFF_CONFLICT"
_STATUS_LOCKED = "LOCKED_FIELD_MISMATCH"

# Transition metals and common metallic elements used only as a conservative
# classification hint. An explicit is_metal/system_type flag takes priority.
_METALLIC_ELEMENTS = frozenset(
    "Li Be Na Mg Al K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Rb Sr Y Zr Nb Mo Tc "
    "Ru Rh Pd Ag Cd Cs Ba La Hf Ta W Re Os Ir Pt Au Hg Fr Ra Ac Th Pa U "
    "Ga In Sn Tl Pb Bi Po".split()
)

_ALIAS_PATHS = {
    "functional": "xc.functional",
    "xc_functional": "xc.functional",
    "exchange_correlation": "xc.functional",
    "dispersion": "dispersion.model",
    "dispersion_model": "dispersion.model",
    "basis_set": "basis.by_element",
    "basis_sets": "basis.by_element",
    "basis_by_element": "basis.by_element",
    "pseudopotential": "potential.by_element",
    "pseudopotentials": "potential.by_element",
    "potential_by_element": "potential.by_element",
    "cutoff": "numerics.cutoff_ry",
    "cutoff_ry": "numerics.cutoff_ry",
    "rel_cutoff": "numerics.rel_cutoff_ry",
    "rel_cutoff_ry": "numerics.rel_cutoff_ry",
    "ngrids": "numerics.ngrids",
    "eps_default": "numerics.eps_default",
    "eps_scf": "scf.eps_scf",
    "scf_method": "scf.method",
    "scf_solver": "scf.method",
    "solver": "scf.method",
    "smearing_enabled": "scf.smearing.enabled",
    "smearing_method": "scf.smearing.method",
    "electronic_temperature_k": "scf.smearing.temperature_k",
    "spin_treatment": "electronic_state.spin_treatment",
    "periodic": "electrostatics.periodic",
    "pbc": "electrostatics.periodic",
    "psolver": "electrostatics.psolver",
    "poisson_solver": "electrostatics.psolver",
    "dipole_correction": "electrostatics.dipole_correction",
    "kmesh": "kpoints.mesh",
    "k_mesh": "kpoints.mesh",
    "kpoints_mesh": "kpoints.mesh",
    "cell_lattice_angstrom": "geometry.periodic_supercell_lattice_angstrom",
    "geometry.cell_lattice_angstrom": "geometry.periodic_supercell_lattice_angstrom",
    "geometry.periodic_supercell_angstrom": "geometry.periodic_supercell_lattice_angstrom",
    "periodic_supercell_angstrom": "geometry.periodic_supercell_lattice_angstrom",
    "relative_permittivity": "sccs.relative_permittivity",
    "dielectric_constant": "sccs.relative_permittivity",
    "sccs_enabled": "sccs.enabled",
    "sccs_method": "sccs.method",
    "sccs_alpha": "sccs.alpha",
    "sccs_beta": "sccs.beta",
    "sccs_gamma": "sccs.gamma",
    "sccs_delta_rho": "sccs.delta_rho",
    "sccs_derivative_method": "sccs.derivative_method",
    "sccs_core_fill": "sccs.core_fill",
    "vib_displacement_angstrom": "vib.displacement_angstrom",
    "displacement_angstrom": "vib.displacement_angstrom",
    "temperature_k": "thermochemistry.temperature_k",
    "pressure_pa": "thermochemistry.pressure_pa",
    "frozen_atom_policy": "vib.frozen_atom_policy",
    "reference_electronic_method": "energy.reference_electronic_method",
    "reference_geometry_policy": "energy.reference_geometry_policy",
    "energy_quantity": "energy.quantity",
}

_CONTEXT_PREFIXES = (
    "cp2k_input.", "cp2k.", "input.", "parameters.", "physics.",
    "dft.", "method_parameters.",
)


def load_cp2k_physics_rules() -> dict[str, Any]:
    """Return a fresh copy of the checked-in declarative CP2K ruleset."""
    with RULES_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _as_bool_pbc(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        value = value.strip().upper()
        if value in {"NONE", "NO", "FALSE", "OFF", "0", "ISOLATED"}:
            return False
        if value in {"XYZ", "XY", "XZ", "YZ", "X", "Y", "Z", "YES", "TRUE", "ON"}:
            return True
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(bool(item) for item in value)
    return None


def _elements_from_spec(spec: Mapping[str, Any]) -> set[str]:
    raw = spec.get("elements", spec.get("symbols"))
    if raw is None and isinstance(spec.get("composition"), Mapping):
        raw = list(spec["composition"].keys())
    if raw is None and isinstance(spec.get("atoms"), Sequence):
        raw = [
            atom.get("element", atom.get("symbol")) if isinstance(atom, Mapping) else atom
            for atom in spec["atoms"]
        ]
    if isinstance(raw, Mapping):
        raw = list(raw.keys())
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return set()
    return {str(item).strip().capitalize() for item in raw if item}


def _count_atoms(spec: Mapping[str, Any]) -> int | None:
    for key in ("atom_count", "natoms", "number_of_atoms"):
        value = spec.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
            return int(value)
    atoms = spec.get("atoms")
    if isinstance(atoms, Sequence) and not isinstance(atoms, (str, bytes)):
        return len(atoms)
    composition = spec.get("composition")
    if isinstance(composition, Mapping):
        try:
            return sum(int(count) for count in composition.values())
        except (TypeError, ValueError):
            return None
    return None


def _explicit_open_shell(spec: Mapping[str, Any]) -> bool:
    for key in ("is_open_shell", "open_shell", "spin_polarized", "unpaired"):
        value = spec.get(key)
        if isinstance(value, bool) and value:
            return True
    for key in ("unpaired_electrons", "n_unpaired_electrons"):
        value = spec.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return True
    multiplicity = spec.get("multiplicity")
    if multiplicity is None and isinstance(spec.get("electronic_state"), Mapping):
        multiplicity = spec["electronic_state"].get("multiplicity")
    try:
        if multiplicity is not None and int(multiplicity) > 1:
            return True
    except (TypeError, ValueError):
        pass
    return False


def classify_cp2k_system(system_spec: Mapping[str, Any]) -> dict[str, Any]:
    """Classify a CP2K system and return SCF/electrostatic starting guidance.

    Explicit ``system_type``, ``is_metal``, periodicity and spin metadata take
    precedence over conservative composition-based hints. Unknown inputs are
    returned as ``unknown`` rather than silently guessed.
    """
    if not isinstance(system_spec, Mapping):
        raise TypeError("system_spec must be a mapping")

    rules = load_cp2k_physics_rules()
    known_types = rules["system_classification"]
    explicit_type = system_spec.get("system_type") or system_spec.get("system_family")
    if explicit_type in known_types:
        system_type = str(explicit_type)
        evidence = ["explicit system_type/system_family"]
    else:
        evidence: list[str] = []
        system_kind = str(
            system_spec.get("system_kind", system_spec.get("geometry_kind", ""))
        ).strip().lower()
        periodic_value = system_spec.get("periodic")
        if periodic_value is None:
            periodic_value = system_spec.get("pbc", system_spec.get("periodicity"))
        periodic = _as_bool_pbc(periodic_value)
        if periodic is None:
            periodic = system_kind in {"periodic", "bulk", "slab", "surface", "periodic_bulk", "periodic_slab"}
        if periodic:
            evidence.append("periodic boundary metadata")

        elements = _elements_from_spec(system_spec)
        is_metal = system_spec.get("is_metal")
        if not isinstance(is_metal, bool):
            is_metal = bool(elements & _METALLIC_ELEMENTS)
            if is_metal:
                evidence.append("metallic element in composition")
        elif is_metal:
            evidence.append("explicit is_metal=true")

        open_shell = _explicit_open_shell(system_spec)
        if open_shell:
            evidence.append("explicit open-shell/spin metadata")

        dimensionality = str(system_spec.get("dimensionality", "")).strip().lower()
        is_slab = (
            system_kind in {"slab", "surface", "periodic_slab", "2d"}
            or dimensionality in {"2", "2d", "two-dimensional", "surface", "slab"}
            or bool(system_spec.get("is_slab", False))
        )
        atom_count = _count_atoms(system_spec)
        is_cluster = bool(system_spec.get("is_cluster", False)) or system_kind in {
            "cluster", "finite_cluster", "nanoparticle"
        }
        is_explicit_molecule = system_kind in {"molecule", "isolated_molecule", "isolated"}
        if periodic:
            if is_slab and is_metal:
                system_type = "periodic_slab_metal"
                evidence.append("two-dimensional slab/surface geometry")
            elif is_metal:
                system_type = "periodic_bulk_metal"
            else:
                system_type = "periodic_bulk_insulator"
                evidence.append("periodic non-metallic/gapped default; verify band gap")
        elif is_metal and (is_cluster or (not is_explicit_molecule and atom_count is not None and atom_count > 1)):
            system_type = "isolated_cluster_metal"
            evidence.append("finite metal cluster")
        elif open_shell:
            system_type = "isolated_molecule_open_shell"
        elif is_metal:
            system_type = "unknown"
            evidence.append("metal-bearing finite target needs an explicit molecule/cluster family; do not infer a metal cluster from composition alone")
        elif is_explicit_molecule:
            system_type = "isolated_molecule_closed_shell"
            evidence.append("explicit isolated-molecule geometry; closed-shell only if charge/spin evidence agrees")
        else:
            system_type = "unknown"
            evidence.append("composition alone does not distinguish a molecule, cluster or periodic solid")

    if system_type == "unknown":
        return {
            "status": "UNRESOLVED",
            "system_type": "unknown",
            "evidence": evidence,
            "scf": {"method": "REQUIRES_EXPLICIT_DECISION"},
            "electrostatics": {"periodic": "REQUIRES_EXPLICIT_DECISION", "psolver_candidates": []},
            "warning": "Do not infer molecule/metal/periodicity from an incomplete target description.",
        }

    profile = json.loads(json.dumps(known_types[system_type]))
    return {
        "status": "CLASSIFIED",
        "system_type": system_type,
        "evidence": evidence,
        "description": profile.get("description", ""),
        "scf": profile.get("scf", {}),
        "electrostatics": profile.get("electrostatics", {}),
        "vacuum_box_rule": profile.get("vacuum_box_rule", rules["parameter_boundaries"].get("vacuum_box_rule")),
        "notes": profile.get("notes", []),
    }


@dataclass(frozen=True)
class ComparisonGroupContract:
    """Immutable, resolved policy for one cross-task energy comparison group."""

    group_type: str
    group_id: str
    description: str
    required_roles: tuple[str, ...]
    role_aliases: Mapping[str, tuple[str, ...]]
    group_locked_fields: tuple[str, ...]
    target_adaptive_fields: tuple[str, ...]
    tradeoff_fields: tuple[str, ...]
    required_fields_by_role: Mapping[str, tuple[str, ...]]
    role_switches: Mapping[str, Mapping[str, Any]]
    scf_policy: Mapping[str, Any]
    vacuum_box_rule: Mapping[str, Any]
    ruleset_version: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_type": self.group_type,
            "group_id": self.group_id,
            "description": self.description,
            "required_roles": list(self.required_roles),
            "role_aliases": {key: list(value) for key, value in self.role_aliases.items()},
            "group_locked_fields": list(self.group_locked_fields),
            "target_adaptive_fields": list(self.target_adaptive_fields),
            "tradeoff_fields": list(self.tradeoff_fields),
            "required_fields_by_role": {key: list(value) for key, value in self.required_fields_by_role.items()},
            "role_switches": {key: dict(value) for key, value in self.role_switches.items()},
            "scf_policy": dict(self.scf_policy),
            "vacuum_box_rule": dict(self.vacuum_box_rule),
            "ruleset_version": self.ruleset_version,
        }


def _flatten_mapping(value: Mapping[str, Any], prefix: str = "") -> dict[str, Any]:
    flattened: dict[str, Any] = {}
    for key, item in value.items():
        path = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(item, Mapping):
            flattened.update(_flatten_mapping(item, path))
        else:
            flattened[path] = item
    return flattened


def _canonical_path(path: str) -> str:
    normalized = str(path).strip().lower().replace("-", "_")
    changed = True
    while changed:
        changed = False
        for prefix in _CONTEXT_PREFIXES:
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix):]
                changed = True
                break
    return _ALIAS_PATHS.get(normalized, normalized)


def _normalise_target_spec(spec: Mapping[str, Any], index: int) -> dict[str, Any]:
    flat: dict[str, Any] = {}
    canonical: dict[str, Any] = {}
    for key, value in spec.items():
        if key in {"basis", "potential"} and isinstance(value, Mapping):
            element_values = value.get("by_element", value)
            canonical[f"{key}.by_element"] = dict(element_values) if isinstance(element_values, Mapping) else element_values
        elif key == "sccs" and isinstance(value, Mapping):
            for preserved_mapping in ("method_parameters", "core_fill_kind"):
                if preserved_mapping in value:
                    canonical[f"sccs.{preserved_mapping}"] = value[preserved_mapping]
            nested = _flatten_mapping(value, "sccs")
            flat.update({path: item for path, item in nested.items()
                         if path not in {f"sccs.{name}" for name in ("method_parameters", "core_fill_kind")}})
        elif key == "transition_state" and isinstance(value, Mapping):
            if "path_parameters" in value:
                canonical["transition_state.path_parameters"] = value["path_parameters"]
            nested = _flatten_mapping(value, "transition_state")
            flat.update({path: item for path, item in nested.items()
                         if path != "transition_state.path_parameters" and not path.startswith("transition_state.path_parameters.")})
        elif (
            key in {"periodic", "pbc", "periodicity"}
            and isinstance(spec.get("electrostatics"), Mapping)
            and "periodic" in spec["electrostatics"]
        ):
            # The nested electrostatics.periodic declaration is canonical and
            # wins over redundant top-level PBC aliases; raw metadata remains
            # available for target classification above.
            continue
        elif key in {"basis.by_element", "potential.by_element", "basis_set", "basis_sets", "pseudopotential", "pseudopotentials"} and isinstance(value, Mapping):
            canonical[_canonical_path(str(key))] = dict(value)
        elif isinstance(value, Mapping):
            nested = _flatten_mapping(value, str(key))
            flat.update(nested)
        elif key not in {"target_id", "id", "role", "target_role", "kind", "system_type", "system_family"}:
            flat[str(key)] = value
    for path, value in flat.items():
        path_l = path.lower().replace("-", "_")
        # An explicit boolean/simple smearing declaration is normalized without
        # conflating it with a dictionary carrying METHOD/TEMPERATURE fields.
        if path_l in {"smearing", "scf.smearing"} and not isinstance(value, Mapping):
            canonical["scf.smearing.enabled"] = bool(value)
            continue
        candidate = _canonical_path(path_l)
        canonical[candidate] = value

    # Normalize selected compact field representations to their canonical paths.
    if "xc" in spec and not isinstance(spec["xc"], Mapping):
        canonical["xc.functional"] = spec["xc"]
    if "smearing" in spec and isinstance(spec["smearing"], Mapping):
        for key, value in spec["smearing"].items():
            canonical[_canonical_path(f"scf.smearing.{key}")] = value
    scf = spec.get("scf")
    if isinstance(scf, Mapping) and isinstance(scf.get("smearing"), Mapping):
        for key, value in scf["smearing"].items():
            canonical[_canonical_path(f"scf.smearing.{key}")] = value

    role_value = spec.get("role", spec.get("target_role", spec.get("kind", "")))
    system_spec: dict[str, Any] = dict(spec)
    if "system_type" not in system_spec and "system_family" not in system_spec:
        if "system.type" in canonical:
            system_spec["system_type"] = canonical["system.type"]
    classification = spec.get("classification")
    if isinstance(classification, Mapping):
        system_spec.setdefault("system_type", classification.get("system_type"))
        system_spec.setdefault("is_metal", classification.get("is_metal"))
        system_spec.setdefault("is_open_shell", classification.get("is_open_shell"))
    system_type = system_spec.get("system_type", system_spec.get("system_family"))
    if system_type:
        system_spec["system_type"] = system_type
    else:
        classified = classify_cp2k_system(system_spec)
        system_type = classified.get("system_type")
    return {
        "target_id": str(spec.get("target_id", spec.get("id", f"target-{index + 1}"))),
        "role_raw": str(role_value or ""),
        "system_type": str(system_type or "unknown"),
        "classification": classification if isinstance(classification, Mapping) else None,
        "fields": canonical,
        "raw": spec,
    }


def _normalise_role(raw_role: str, aliases: Mapping[str, Sequence[str]]) -> str:
    role = raw_role.strip().lower().replace("_", "-").replace(" ", "-")
    role_compact = role.replace("-", "_")
    for canonical, values in aliases.items():
        names = {str(canonical).lower(), *(str(item).lower() for item in values)}
        names.update(item.replace("_", "-") for item in tuple(names))
        if role in names or role_compact in names:
            return canonical
    return role_compact


def resolve_comparison_group_policy(
    group_type: str,
    target_specs: Sequence[Mapping[str, Any]] | None = None,
    group_id: str | None = None,
) -> ComparisonGroupContract:
    """Resolve a named comparison group into its locked/adaptive field contract."""
    rules = load_cp2k_physics_rules()
    templates = rules["comparison_groups"]
    if group_type not in templates:
        choices = ", ".join(sorted(templates))
        raise ValueError(f"unknown CP2K comparison group {group_type!r}; expected one of: {choices}")
    template = templates[group_type]
    boundary = rules["parameter_boundaries"]

    common_locked = [item["path"] for item in boundary["group_locked_fields"]]
    additional_locked = [
        item["path"] if isinstance(item, Mapping) else str(item)
        for item in template.get("locked_fields", [])
    ]
    if group_type == "standalone_single_target":
        locked = []
        common_locked = []
    else:
        locked = list(dict.fromkeys(common_locked + additional_locked))

    role_aliases = {
        str(key): tuple(str(value) for value in values)
        for key, values in template.get("role_aliases", {}).items()
    }
    required_by_role = {
        str(key): tuple(str(value) for value in values)
        for key, values in template.get("required_by_role", {}).items()
    }

    resolved_scf_policy: dict[str, Any] = dict(template.get("scf_policy", {}))
    normalized_targets = [
        _normalise_target_spec(spec, index)
        for index, spec in enumerate(target_specs or [])
        if isinstance(spec, Mapping)
    ]
    if group_type in {"adsorption_cycle", "transition_state_pathway"}:
        metal_or_open_shell = False
        for target in normalized_targets:
            target_type = target["system_type"]
            raw = target["raw"]
            if target_type in {"isolated_cluster_metal", "periodic_slab_metal", "periodic_bulk_metal", "isolated_molecule_open_shell"}:
                metal_or_open_shell = True
            elif raw.get("is_metal") is True or _explicit_open_shell(raw):
                metal_or_open_shell = True
        if metal_or_open_shell:
            resolved_scf_policy["resolved_group_default"] = "DIAGONALIZATION_WITH_UNIFORM_SMEAR"
            resolved_scf_policy["uniform_method"] = "DIAGONALIZATION"
            resolved_scf_policy["uniform_smearing"] = {
                "enabled": True,
                "method": "FERMI_DIRAC",
                "temperature_k": 300.0,
            }
            resolved_scf_policy["reason"] = "At least one group member is metallic or open-shell; apply one SCF/occupation convention to every member, including gas references."
        else:
            resolved_scf_policy["resolved_group_default"] = "SYSTEM_CLASS_DEFAULTS_WITHIN_ONE_LOCKED_GROUP"
            resolved_scf_policy["reason"] = "No metallic/open-shell member was identified; still lock the selected SCF route across all group members."

    return ComparisonGroupContract(
        group_type=group_type,
        group_id=str(group_id or group_type),
        description=str(template.get("description", "")),
        required_roles=tuple(str(item) for item in template.get("required_roles", [])),
        role_aliases=role_aliases,
        group_locked_fields=tuple(locked),
        target_adaptive_fields=tuple(item["path"] for item in boundary.get("target_adaptive_fields", [])),
        tradeoff_fields=tuple(str(item) for item in boundary.get("tradeoff_fields", [])),
        required_fields_by_role=required_by_role,
        role_switches={
            str(role): dict(fields)
            for role, fields in template.get("role_switches", {}).items()
        },
        scf_policy=resolved_scf_policy,
        vacuum_box_rule=dict(boundary.get("vacuum_box_rule", {})),
        ruleset_version=str(rules.get("ruleset_version", "unknown")),
    )


def _coerce_contract(contract: ComparisonGroupContract | Mapping[str, Any]) -> ComparisonGroupContract:
    if isinstance(contract, ComparisonGroupContract):
        return contract
    if not isinstance(contract, Mapping):
        raise TypeError("group_contract must be a ComparisonGroupContract or mapping")
    aliases = contract.get("role_aliases", {})
    requirements = contract.get("required_fields_by_role", {})
    return ComparisonGroupContract(
        group_type=str(contract.get("group_type", "")),
        group_id=str(contract.get("group_id", contract.get("group_type", ""))),
        description=str(contract.get("description", "")),
        required_roles=tuple(contract.get("required_roles", ())),
        role_aliases={str(key): tuple(value) for key, value in aliases.items()},
        group_locked_fields=tuple(contract.get("group_locked_fields", ())),
        target_adaptive_fields=tuple(contract.get("target_adaptive_fields", ())),
        tradeoff_fields=tuple(contract.get("tradeoff_fields", ())),
        required_fields_by_role={str(key): tuple(value) for key, value in requirements.items()},
        role_switches={str(key): dict(value) for key, value in contract.get("role_switches", {}).items()},
        scf_policy=dict(contract.get("scf_policy", {})),
        vacuum_box_rule=dict(contract.get("vacuum_box_rule", {})),
        ruleset_version=str(contract.get("ruleset_version", "unknown")),
    )


def _get_nested(mapping: Mapping[str, Any], dotted_path: str) -> Any:
    current: Any = mapping
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return current


def _comparable(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _box_lengths(value: Any) -> list[float] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    try:
        if len(value) == 3 and all(isinstance(item, (int, float)) for item in value):
            return [float(item) for item in value]
        if len(value) == 3 and all(isinstance(row, Sequence) and len(row) == 3 for row in value):
            return [math.sqrt(sum(float(x) ** 2 for x in row)) for row in value]
    except (TypeError, ValueError):
        return None
    return None


def _field_conflict(
    *, field: str, kind: str, values: list[dict[str, Any]], reason: str, suggestion: str
) -> dict[str, Any]:
    return {
        "field": field,
        "kind": kind,
        "values": values,
        "reason": reason,
        "suggestion": suggestion,
    }


def check_group_comparability(
    group_contract: ComparisonGroupContract | Mapping[str, Any],
    target_specs: Sequence[Mapping[str, Any]] | Mapping[str, Any],
) -> dict[str, Any]:
    """Check same-group energy comparability without changing target specs.

    The report separates scientific-method trade-offs from literal locked-field
    mismatches and includes target-specific suggestions and required validation.
    """
    contract = _coerce_contract(group_contract)
    if isinstance(target_specs, Mapping):
        if isinstance(target_specs.get("targets"), Sequence):
            raw_targets = list(target_specs["targets"])
        elif "target_id" in target_specs or "id" in target_specs:
            raw_targets = [target_specs]
        else:
            raw_targets = [value for value in target_specs.values() if isinstance(value, Mapping)]
    elif isinstance(target_specs, Sequence) and not isinstance(target_specs, (str, bytes)):
        raw_targets = list(target_specs)
    else:
        raise TypeError("target_specs must be a sequence of target mappings")

    targets = [
        _normalise_target_spec(spec, index)
        for index, spec in enumerate(raw_targets)
        if isinstance(spec, Mapping)
    ]
    if len(targets) != len(raw_targets):
        raise TypeError("every target_specs entry must be a mapping")

    for target in targets:
        target["role"] = _normalise_role(target["role_raw"], contract.role_aliases) if target["role_raw"] else ""

    # A small, explicitly closed-shell isolated molecule can use variational-
    # equivalent OT inside a metal-containing energy cycle when the Hamiltonian
    # remains locked. This is target-scoped; strict_diagonalization opts out.
    strict_group_solver = contract.scf_policy.get("strict_diagonalization") is True
    molecular_ot_targets: set[str] = set()
    if contract.group_type in {"adsorption_cycle", "transition_state_pathway"} and not strict_group_solver:
        for target in targets:
            raw = target["raw"]
            atom_count = _count_atoms(raw)
            pbc = raw.get("periodic", raw.get("pbc", raw.get("periodicity")))
            if pbc is None:
                pbc = target["fields"].get("electrostatics.periodic", "NONE")
            periodic = _as_bool_pbc(pbc)
            gap = raw.get("band_gap_ev", raw.get("band_gap"))
            try:
                gap_is_narrow = gap is not None and float(gap) <= 0.5
            except (TypeError, ValueError):
                gap_is_narrow = True
            if (
                target["system_type"] == "isolated_molecule_closed_shell"
                and not _explicit_open_shell(raw)
                and raw.get("is_metal") is not True
                and periodic is not True
                and (atom_count is None or atom_count <= 20)
                and not gap_is_narrow
                and raw.get("strict_diagonalization") is not True
            ):
                molecular_ot_targets.add(target["target_id"])

    conflicts: list[dict[str, Any]] = []
    tradeoffs: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    validation_requirements: list[dict[str, Any]] = []
    adaptive_fields = list(contract.target_adaptive_fields)

    if not targets:
        conflicts.append(_field_conflict(
            field="targets", kind="MISSING_TARGETS", values=[],
            reason="A comparison group must contain at least one target specification.",
            suggestion="Provide the exact member targets, roles and canonical CP2K method parameters.",
        ))

    if contract.group_type == "standalone_single_target":
        if len(targets) != 1:
            tradeoffs.append(_field_conflict(
                field="targets", kind="STANDALONE_REQUIRES_ONE_TARGET",
                values=[{"target_id": item["target_id"]} for item in targets],
                reason="standalone_single_target is an independent single-target calculation, not a cross-task energy-difference group.",
                suggestion="Create one standalone contract per independent target or choose a cross-task comparison group.",
            ))
        status = _STATUS_TRADEOFF if tradeoffs else _STATUS_PASS
        return {
            "status": status,
            "group_id": contract.group_id,
            "group_type": contract.group_type,
            "ruleset_version": contract.ruleset_version,
            "target_count": len(targets),
            "target_roles": {item["target_id"]: item["role"] for item in targets},
            "group_locked_fields": [],
            "target_adaptive_fields": adaptive_fields,
            "conflicts": [],
            "scientific_tradeoffs": tradeoffs,
            "warnings": [{"code": "NO_CROSS_TASK_ENERGY_CONSTRAINT", "message": "No cross-task energy-difference constraint is imposed."}],
            "validation_requirements": [],
            "recommendations": ["Apply the per-system classification and ordinary single-target convergence checks."],
        }

    # Required semantic roles prevent a partial group from being misrepresented
    # as a complete adsorption, pathway, solvation or thermochemistry cycle.
    present_roles = {item["role"] for item in targets if item["role"]}
    for required_role in contract.required_roles:
        if required_role not in present_roles:
            conflicts.append(_field_conflict(
                field="roles." + required_role,
                kind="MISSING_REQUIRED_ROLE",
                values=[{"present_roles": sorted(present_roles)}],
                reason=f"The {contract.group_type} contract requires role {required_role!r}.",
                suggestion=f"Add the missing {required_role} target and keep it in the same declared comparison group.",
            ))

    # Check all required baseline fields on all members. The geometry lattice is
    # conditional: it is locked for periodic systems, while isolated finite-box
    # dimensions are target-adaptive subject to the Poisson-density criterion.
    rules = load_cp2k_physics_rules()
    common_defs = rules["parameter_boundaries"]["group_locked_fields"]
    required_common_paths = [item["path"] for item in common_defs if item.get("required", False)]
    for target in targets:
        periodic_value = target["fields"].get("electrostatics.periodic")
        periodic_flag = _as_bool_pbc(periodic_value)
        if periodic_flag is None:
            periodic_flag = periodic_value not in (None, "NONE", "none", "OFF", False)
        if periodic_flag and "geometry.periodic_supercell_lattice_angstrom" not in required_common_paths:
            required_common_paths.append("geometry.periodic_supercell_lattice_angstrom")

    # Literal lock checking, with method-family differences classified separately.
    all_locked_fields = list(dict.fromkeys(contract.group_locked_fields))
    for field in all_locked_fields:
        applicable = targets
        if field == "geometry.periodic_supercell_lattice_angstrom":
            applicable = [
                item for item in targets
                if _as_bool_pbc(item["fields"].get("electrostatics.periodic")) is True
            ]
        if field == "scf.method" or field.startswith("scf.smearing."):
            applicable = [item for item in applicable if item["target_id"] not in molecular_ot_targets]
        if contract.group_type == "implicit_solvation" and field.startswith("sccs."):
            applicable = [item for item in targets if item["role"] == "solvated_target"]
        elif contract.group_type == "transition_state_pathway" and field.startswith("transition_state."):
            applicable = [item for item in targets if item["role"] == "path_method" or field in item["fields"]]
        elif contract.group_type == "thermochemistry_vib" and field.startswith(("vib.", "thermochemistry.")):
            applicable = [item for item in targets if field in item["fields"]]
        values = [
            {"target_id": item["target_id"], "value": item["fields"].get(field)}
            for item in applicable if field in item["fields"]
        ]
        is_required = field in required_common_paths
        if not values:
            if is_required and applicable:
                conflicts.append(_field_conflict(
                    field=field, kind="MISSING_LOCKED_FIELD", values=[],
                    reason="A required energy-comparability field is not declared by any applicable target.",
                    suggestion=f"Declare {field} explicitly for every member; do not rely on CP2K defaults for an energy-difference group.",
                ))
            continue
        missing_targets = [item["target_id"] for item in applicable if field not in item["fields"]]
        if is_required and missing_targets:
            conflicts.append(_field_conflict(
                field=field, kind="MISSING_LOCKED_FIELD",
                values=values + [{"target_id": target_id, "value": "<MISSING>"} for target_id in missing_targets],
                reason="A required group-locked field is absent from one or more targets.",
                suggestion=f"Set the same explicit {field} value on all applicable members.",
            ))
            continue
        if field in {"basis.by_element", "potential.by_element"}:
            for target in applicable:
                declared = target["fields"].get(field)
                elements_used = _elements_from_spec(target["raw"])
                if isinstance(declared, Mapping) and elements_used:
                    missing_elements = sorted(elements_used - {str(item) for item in declared.keys()})
                    if missing_elements:
                        conflicts.append(_field_conflict(
                            field=field, kind="MISSING_ELEMENT_RESOURCE",
                            values=[{"target_id": target["target_id"], "missing_elements": missing_elements}],
                            reason="A target does not declare a basis/pseudopotential for every element in its composition.",
                            suggestion="Declare an explicit resource for every element actually present in this target.",
                        ))
            element_values: dict[str, list[dict[str, Any]]] = {}
            scalar_values = []
            for entry in values:
                current = entry["value"]
                if isinstance(current, Mapping):
                    for element, element_value in current.items():
                        element_values.setdefault(str(element), []).append({
                            "target_id": entry["target_id"], "value": element_value,
                        })
                else:
                    scalar_values.append(entry)
            element_conflicts = []
            for element, entries in sorted(element_values.items()):
                if len({_comparable(item["value"]) for item in entries}) > 1:
                    element_conflicts.append({"element": element, "occurrences": entries})
            if element_conflicts or (scalar_values and len({_comparable(item["value"]) for item in scalar_values}) > 1):
                conflicts.append(_field_conflict(
                    field=field, kind="ELEMENT_SPECIFIC_VALUE_DIFFERENCE",
                    values=element_conflicts or scalar_values,
                    reason="The same element is assigned different basis/pseudopotential values across group members.",
                    suggestion="Keep each element's basis and pseudopotential identical wherever that element occurs; different elements need not share one basis label.",
                ))
            continue
        distinct = {_comparable(value["value"]) for value in values}
        if len(distinct) > 1:
            item = _field_conflict(
                field=field, kind="LOCKED_VALUE_DIFFERENCE", values=values,
                reason="Members of one energy-comparability group use different values for a locked field.",
                suggestion=f"Reconcile {field} across the group before comparing total energies.",
            )
            if field == "scf.method":
                item["kind"] = "MIXED_SCF_SOLVERS"
                item["suggestion"] = "Use one SCF route for every member. For metal/open-shell adsorption or pathway groups, use DIAGONALIZATION plus one identical SMEAR setup; never mix direct &OT and &DIAGONALIZATION silently."
                tradeoffs.append(item)
            elif field.startswith("scf.smearing."):
                item["kind"] = "MIXED_SMEARING_POLICY"
                item["suggestion"] = "Use the same smearing enabled flag, distribution and electronic temperature for every group member."
                tradeoffs.append(item)
            else:
                conflicts.append(item)

    # Required fields scoped to a semantic role (e.g. SCCS parameters only on
    # solvated members; DX/temperature/pressure only on the frequency member).
    for role, fields in contract.required_fields_by_role.items():
        role_targets = [item for item in targets if item["role"] == role]
        for field in fields:
            for target in role_targets:
                if field not in target["fields"]:
                    conflicts.append(_field_conflict(
                        field=field, kind="MISSING_ROLE_FIELD",
                        values=[{"target_id": target["target_id"], "role": role, "value": "<MISSING>"}],
                        reason=f"Role {role!r} must explicitly declare this physics/thermochemistry setting.",
                        suggestion=f"Add {field} to the {role} target and retain the same declared value across all members of that role.",
                    ))

    # Pathway algorithms do not share the same control set: CI-NEB needs
    # image/spring/endpoint settings, while DIMER requires its own declared
    # parameter mapping. Never demand NEB-only fields from a DIMER calculation.
    if contract.group_type == "transition_state_pathway":
        for target in (item for item in targets if item["role"] == "path_method"):
            method = str(target["fields"].get("transition_state.path_method", "")).strip().upper().replace("_", "-")
            if method == "CI-NEB":
                method_fields = (
                    "transition_state.image_count",
                    "transition_state.spring_constant",
                    "transition_state.endpoint_constraints",
                )
                for field in method_fields:
                    if field not in target["fields"]:
                        conflicts.append(_field_conflict(
                            field=field, kind="MISSING_PATH_METHOD_FIELD",
                            values=[{"target_id": target["target_id"], "value": "<MISSING>"}],
                            reason="CI-NEB comparability requires explicit image count, spring convention and endpoint constraints.",
                            suggestion=f"Declare {field} for the CI-NEB pathway and keep it identical across pathway replicas.",
                        ))
            elif method == "DIMER":
                parameters = target["fields"].get("transition_state.path_parameters")
                if not isinstance(parameters, Mapping) or not parameters:
                    conflicts.append(_field_conflict(
                        field="transition_state.path_parameters", kind="MISSING_PATH_METHOD_FIELD",
                        values=[{"target_id": target["target_id"], "value": parameters}],
                        reason="DIMER settings are algorithm-specific and must be explicitly recorded rather than borrowing CI-NEB image/spring defaults.",
                        suggestion="Provide the exact DIMER control mapping used by the selected optimizer and executable version.",
                    ))
            else:
                conflicts.append(_field_conflict(
                    field="transition_state.path_method", kind="UNSUPPORTED_PATH_METHOD",
                    values=[{"target_id": target["target_id"], "value": method or None}],
                    reason="The pathway contract currently recognizes CI-NEB and DIMER only.",
                    suggestion="Select CI-NEB or DIMER, or add a separately reviewed method-specific contract before comparing barriers.",
                ))

    # SCCS is intentionally OFF for the gas reference and ON for solvent members.
    for role, expected in contract.role_switches.items():
        for target in (item for item in targets if item["role"] == role):
            for field, expected_value in expected.items():
                actual = target["fields"].get(field)
                if actual is None or _comparable(actual) != _comparable(expected_value):
                    conflicts.append(_field_conflict(
                        field=field, kind="ROLE_SPECIFIC_SWITCH_MISMATCH",
                        values=[{"target_id": target["target_id"], "role": role, "value": actual}, {"expected": expected_value}],
                        reason=f"The {role!r} role requires {field}={expected_value!r}.",
                        suggestion="Keep SCCS disabled for the gas reference and enabled for solvated members; do not change the underlying electronic-structure baseline.",
                    ))

    # For adsorption and transition-state groups, metal/open-shell character
    # selects one common metallic-safe SCF route for every target, including gas.
    metal_or_open_shell = any(
        item["system_type"] in {
            "isolated_cluster_metal", "periodic_slab_metal", "periodic_bulk_metal",
            "isolated_molecule_open_shell",
        }
        or item["raw"].get("is_metal") is True
        or _explicit_open_shell(item["raw"])
        for item in targets
    )
    if contract.group_type in {"adsorption_cycle", "transition_state_pathway"} and metal_or_open_shell:
        scf_enforced_targets = [item for item in targets if item["target_id"] not in molecular_ot_targets]
        methods = [item["fields"].get("scf.method") for item in scf_enforced_targets]
        normalized_methods = {str(value).strip().upper() for value in methods if value is not None}
        controlled_ot_all = all(
            str(item["fields"].get("scf.method", "")).upper() == "OT"
            and item["fields"].get("scf.controlled_ot_acceleration") is True
            for item in scf_enforced_targets
        )
        if "OT" in normalized_methods and not controlled_ot_all:
            if not any(item.get("field") == "scf.method" for item in tradeoffs):
                tradeoffs.append(_field_conflict(
                    field="scf.method", kind="METAL_GROUP_OT_NOT_CONTROLLED",
                    values=[{"target_id": item["target_id"], "value": item["fields"].get("scf.method"), "controlled_ot_acceleration": item["fields"].get("scf.controlled_ot_acceleration", False)} for item in targets],
                    reason="A metal/open-shell adsorption or pathway group must default to one DIAGONALIZATION+SMEAR policy; direct OT is not an implicit substitute.",
                    suggestion="Switch every member, including the gas reference, to the same DIAGONALIZATION/SMEAR setup, or explicitly authorize controlled OT for all members and run single-point equivalence checks.",
                ))
        elif controlled_ot_all:
            validation_requirements.append({
                "code": "SINGLE_POINT_ENERGY_EQUIVALENCE",
                "scope": "all group members",
                "required": True,
                "description": "Run controlled OT and the conventional DIAGONALIZATION+SMEAR reference on identical frozen geometries; compare the declared energy quantity, electron count, occupations, spin moments and force/energy tolerances before accepting the OT path.",
            })
            warnings.append({
                "code": "CONTROLLED_OT_ACCELERATION",
                "message": "Controlled OT was explicitly enabled. This is not silently considered equivalent to DIAGONALIZATION+SMEAR; the single-point equivalence receipt is required.",
            })
        else:
            not_diagonalized = [item for item in scf_enforced_targets if str(item["fields"].get("scf.method", "")).upper() != "DIAGONALIZATION"]
            if not_diagonalized:
                tradeoffs.append(_field_conflict(
                    field="scf.method", kind="METAL_GROUP_REQUIRES_DIAGONALIZATION",
                    values=[{"target_id": item["target_id"], "value": item["fields"].get("scf.method")} for item in not_diagonalized],
                    reason="A metal/open-shell adsorption or pathway group has not selected the group-wide default SCF route.",
                    suggestion="Set scf.method=DIAGONALIZATION for every member and provide identical SMEAR settings.",
                ))
            unsmeared = [item for item in scf_enforced_targets if item["fields"].get("scf.smearing.enabled") is not True]
            if unsmeared:
                tradeoffs.append(_field_conflict(
                    field="scf.smearing.enabled", kind="METAL_GROUP_REQUIRES_SMEARING",
                    values=[{"target_id": item["target_id"], "value": item["fields"].get("scf.smearing.enabled")} for item in unsmeared],
                    reason="A metal/open-shell group requires the same explicit smearing policy across all targets by default.",
                    suggestion="Enable SMEAR for every group member with the same distribution and electronic temperature, then converge the smearing width.",
                ))

    if molecular_ot_targets:
        warnings.append({
            "code": "VARIATIONAL_EQUIVALENT_CLOSED_SHELL_OT",
            "target_ids": sorted(molecular_ot_targets),
            "message": "Closed-shell large-gap isolated molecules use variational-equivalent OT (DIIS/FULL_ALL + OUTER_SCF) while the same-group Hamiltonian fields remain locked; set strict_diagonalization=true to force DIAGONALIZATION.",
        })

    # Periodic cells are shared/locked. Isolated finite boxes are explicitly
    # target-adaptive but MT/WAVELET must still contain the electronic density.
    for target in targets:
        psolver = str(target["fields"].get("electrostatics.psolver", "")).upper()
        periodic_value = target["fields"].get("electrostatics.periodic")
        periodic_flag = _as_bool_pbc(periodic_value)
        if periodic_flag is None:
            periodic_flag = periodic_value not in (None, "NONE", "none", "OFF", False)
        if periodic_flag:
            continue
        if psolver in set(contract.vacuum_box_rule.get("applicable_psolvers", ["MT", "WAVELET"])):
            raw = target["raw"]
            fields = target["fields"]
            lengths = _box_lengths(fields.get("cell.box_lengths_angstrom", raw.get("box_lengths_angstrom")))
            diameter = fields.get("cell.effective_diameter_angstrom", raw.get("effective_diameter_angstrom", raw.get("D_eff")))
            margin = fields.get("cell.vacuum_margin_angstrom", raw.get("vacuum_margin_angstrom", contract.vacuum_box_rule.get("default_margin_angstrom", 6.0)))
            if lengths is None or diameter is None:
                conflicts.append(_field_conflict(
                    field="cell.box_lengths_angstrom", kind="VACUUM_CONVERGENCE_EVIDENCE_MISSING",
                    values=[{"target_id": target["target_id"], "psolver": psolver, "box_lengths_angstrom": lengths, "effective_diameter_angstrom": diameter}],
                    reason="For an isolated MT/WAVELET target, compact vacuum-box sizing must be justified against the electronic-density extent.",
                    suggestion="Provide three box lengths, D_eff and margin, then verify density decay/MT image decoupling; use the smallest box that passes convergence.",
                ))
                continue
            try:
                lower_bound = max(
                    float(contract.vacuum_box_rule.get("minimum_length_angstrom", 12.0)),
                    2.0 * float(diameter) + float(margin),
                )
            except (TypeError, ValueError):
                lower_bound = math.inf
            failing = [length for length in lengths if length < lower_bound]
            if failing:
                tradeoffs.append(_field_conflict(
                    field="cell.box_lengths_angstrom", kind="VACUUM_BOX_BELOW_DENSITY_BOUND",
                    values=[{"target_id": target["target_id"], "box_lengths_angstrom": lengths, "required_minimum_angstrom": lower_bound, "D_eff_angstrom": diameter, "margin_angstrom": margin}],
                    reason="The isolated box violates L >= max(12.0 Å, 2 D_eff + margin) for the selected MT/WAVELET boundary treatment.",
                    suggestion="Increase only this target's box lengths until every relevant direction satisfies the bound and confirm density decay/energy convergence; this field may differ between group members.",
                ))

    # Role-scoped TS/SCCS/vibrational values must agree within their own scope.
    scoped_fields: list[tuple[str, set[str]]] = []
    if contract.group_type == "transition_state_pathway":
        scoped_fields = [(field, {"path_method"}) for field in (
            "transition_state.path_method", "transition_state.image_count",
            "transition_state.spring_constant", "transition_state.endpoint_constraints",
        )]
    elif contract.group_type == "implicit_solvation":
        scoped_fields = [(field, {"solvated_target"}) for field in (
            "sccs.relative_permittivity", "sccs.method", "sccs.alpha", "sccs.beta",
            "sccs.gamma", "sccs.delta_rho", "sccs.derivative_method", "sccs.core_fill",
        )]
    elif contract.group_type == "thermochemistry_vib":
        scoped_fields = [(field, {"vibrational_analysis"}) for field in (
            "vib.displacement_angstrom", "thermochemistry.temperature_k",
            "thermochemistry.pressure_pa", "vib.frozen_atom_policy",
            "energy.reference_electronic_method", "energy.reference_geometry_policy",
        )]
    for field, roles in scoped_fields:
        scoped = [item for item in targets if item["role"] in roles and field in item["fields"]]
        values = [{"target_id": item["target_id"], "value": item["fields"][field]} for item in scoped]
        if len({_comparable(item["value"]) for item in values}) > 1:
            conflicts.append(_field_conflict(
                field=field, kind="ROLE_SCOPED_LOCKED_VALUE_DIFFERENCE", values=values,
                reason="Targets in the same semantic role use different specialized method parameters.",
                suggestion=f"Use one declared {field} convention for all members in this role.",
            ))

    if tradeoffs:
        status = _STATUS_TRADEOFF
    elif conflicts:
        status = _STATUS_LOCKED
    else:
        status = _STATUS_PASS

    recommendations = [
        "Use the same XC functional, dispersion, element-wise basis/potential, CUTOFF/REL_CUTOFF/NGRIDS, EPS_DEFAULT/EPS_SCF, spin treatment, SCF route and occupation convention within the group.",
        "Use one electrostatic boundary/PSOLVER/dipole convention and lock periodic supercell plus k-point mesh for periodic members.",
        "Tune MPI ranks, nodes, memory, preconditioners, mixing and initial guesses independently only after preserving the locked electronic-structure baseline.",
    ]
    if contract.group_type == "adsorption_cycle":
        recommendations.append("Evaluate the adsorption cycle from a consistent reference set: E(adsorbed complex) - E(substrate/cluster) - E(gas adsorbate), with matched energy definitions and convergence.")
    elif contract.group_type == "transition_state_pathway":
        recommendations.append("Keep IS, FS, pathway images and TS on one grid/cell/k-point/electronic baseline; validate the TS stationary point and one imaginary mode independently.")
    elif contract.group_type == "implicit_solvation":
        recommendations.append("Keep the gas and solvated electronic-structure baseline identical; only the role-specific SCCS activation and one fixed solvent/cavity parameterization may differ.")
    elif contract.group_type == "thermochemistry_vib":
        recommendations.append("Tie the ZPE/Gibbs correction to the exact optimized-geometry electronic reference and one explicit DX, frozen-atom policy, temperature and pressure convention.")

    return {
        "status": status,
        "group_id": contract.group_id,
        "group_type": contract.group_type,
        "ruleset_version": contract.ruleset_version,
        "target_count": len(targets),
        "target_roles": {item["target_id"]: item["role"] for item in targets},
        "system_types": {item["target_id"]: item["system_type"] for item in targets},
        "group_locked_fields": list(contract.group_locked_fields),
        "target_adaptive_fields": adaptive_fields,
        "conflicts": conflicts,
        "scientific_tradeoffs": tradeoffs,
        "warnings": warnings,
        "validation_requirements": validation_requirements,
        "recommendations": recommendations,
    }


__all__ = [
    "ComparisonGroupContract",
    "RULES_PATH",
    "check_group_comparability",
    "classify_cp2k_system",
    "load_cp2k_physics_rules",
    "resolve_comparison_group_policy",
]
