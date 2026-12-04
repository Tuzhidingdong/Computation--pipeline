"""Run-scoped, fail-closed execution of the registered RDKit molecule conformer operation."""
from __future__ import annotations
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
import hashlib, json, os, re
from pathlib import Path
from typing import Any

OPERATION_ID = "build_molecule_conformer_from_smiles"
CAPABILITY_ID = "structure.molecule.rdkit_etkdg_conformer"
CAPABILITY_VERSION = "1.0.0"
OPERATION_VERSION = "1.0.0"
PLUGIN_ID = "rdkit_conformer"
PLUGIN_VERSION = "1.0.0"
OUTPUT_NAME = "conformer.extxyz"
MAX_OUTPUT_BYTES = 10 * 1024 * 1024
# A Run that never selected a Structure Inventory target (for example one opened
# directly from a natural-language request) executes at Run level. This is an
# explicit technical scope label, not an invented Structure target identity.
RUN_LEVEL_TARGET_ID = "run-level"
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_CONSTRAINT = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(value: Any) -> str:
    return hashlib.sha256(_json(value)).hexdigest()


def _win_long_path(path: str | Path) -> str | Path:
    """Windows MAX_PATH-safe spelling of an already validated absolute path."""
    if os.name != "nt":
        return path
    raw = os.path.abspath(str(path))
    if len(raw) >= 240 and not raw.startswith(("\\\\?\\", "\\\\.\\")):
        if raw.startswith("\\\\"):
            return "\\\\?\\UNC\\" + raw[2:]
        return "\\\\?\\" + raw
    return path


def _file_sha(path: Path) -> str:
    digest = hashlib.sha256()
    with open(_win_long_path(path), "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _result(status: str, code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {
        "status": status,
        "diagnostics": [{"code": code, "message": message}],
        "scientific_validity_status": "NOT_ASSESSED",
        "owner_approval_status": "NOT_REQUESTED",
        **extra,
    }


def _safe_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SAFE_ID.fullmatch(value):
        raise ValueError(f"{label} must be a safe non-empty identifier")
    return value


def _normal_composition(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping) or not value:
        raise ValueError("ModelRecipe.composition must be an exact element-count mapping")
    out = {}
    for symbol, count in value.items():
        if not isinstance(symbol, str) or not symbol.strip() or isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError("composition must contain element symbols and positive integer counts")
        out[symbol] = count
    return dict(sorted(out.items()))


def _validate_recipe(recipe: Mapping[str, Any]) -> None:
    from .contracts import validate_object
    validate_object(recipe, "ModelRecipe")


def _select_step(recipe: Mapping[str, Any]) -> Mapping[str, Any]:
    steps = recipe.get("construction_steps")
    if not isinstance(steps, list):
        raise ValueError("construction_steps must be a list")
    matches = [x for x in steps if isinstance(x, Mapping) and x.get("operation_id") == OPERATION_ID]
    if len(matches) != 1:
        raise ValueError(f"ModelRecipe must contain exactly one {OPERATION_ID} step")
    step = matches[0]
    if step.get("depends_on"):
        raise ValueError("molecule conformer step has unresolved DAG prerequisites")
    return step


def _confirm_identity(recipe: Mapping[str, Any], step: Mapping[str, Any], smiles: str, resolver: Any):
    from rdkit import Chem
    requested = Chem.MolFromSmiles(smiles)
    if requested is None:
        return _result("FAILED_VALIDATION", "SMILES_PARSE_FAILED", "RDKit could not parse the supplied SMILES.")
    canonical = Chem.MolToSmiles(requested, canonical=True, isomericSmiles=True)
    sources = step.get("parameter_sources") or []
    if not isinstance(sources, list):
        return _result("BLOCKED_PROVENANCE", "IDENTITY_PROVENANCE_INVALID", "parameter_sources must be a list.")
    rows = [x for x in sources if isinstance(x, Mapping) and x.get("parameter_path") in {"smiles", "parameters.smiles"}]
    if not rows:
        return _result("NEEDS_USER_DECISION", "MOLECULAR_IDENTITY_CONFIRMATION_REQUIRED",
            "The SMILES has no source-backed identity or explicit Owner approval; formula/LLM interpretation alone is insufficient.",
            clarification={
                "question_id": "confirm-molecular-connectivity",
                "field": "construction_steps.parameters.smiles",
                "question": "请提供或确认完整 SMILES（包含需区分的立体化学信息）；仅有分子式不足以确定连接关系。",
                "resume": "Add a scoped identity confirmation/provenance record, then resume this Project Run.",
            })
    evidence_index = {str(x.get("evidence_id")): x for x in (recipe.get("source_evidence_refs") or [])
                      if isinstance(x, Mapping) and x.get("evidence_id")}
    decisions = {str(x.get("decision_id")): x for x in (recipe.get("decision_records") or [])
                 if isinstance(x, Mapping) and x.get("decision_id")}
    evidence_receipts: list[dict[str, Any]] = []
    answer_receipts: list[dict[str, Any]] = []
    for row in rows:
        if row.get("value_sha256") != _sha(smiles):
            return _result("BLOCKED_PROVENANCE", "IDENTITY_VALUE_HASH_MISMATCH", "SMILES provenance hash does not match its exact value.")
        kind = row.get("source_kind")
        if kind == "APPROVED_DECISION":
            decision = decisions.get(str(row.get("decision_id") or ""))
            approval_ref = decision.get("approval_ref") if isinstance(decision, Mapping) else None
            decision_refs = [
                dict(item) for item in (decision.get("source_evidence_refs") or [])
                if isinstance(item, Mapping) and item.get("evidence_id")
            ] if isinstance(decision, Mapping) else []
            row_evidence_ids = row.get("evidence_ids") or []
            approval_sha = str((approval_ref or {}).get("sha256") or "") if isinstance(approval_ref, Mapping) else ""
            if (
                not isinstance(decision, Mapping)
                or decision.get("status") != "APPROVED_BY_USER"
                or decision.get("subject") != "model_recipe.construction_steps.parameters.smiles"
                or decision.get("selected_value") != smiles
                or decision.get("project_id") != recipe.get("project_id")
                or decision.get("project_run_id") != recipe.get("project_run_id")
                or decision.get("target_id") != recipe.get("target_id")
                or decision.get("owner_authority") not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}
                or not str(decision.get("owner_identity") or "").strip()
                or not isinstance(approval_ref, Mapping)
                or approval_ref.get("object_type") != "LifecycleOwnerDecisionRecord"
                or not all(isinstance(approval_ref.get(key), str) and approval_ref[key].strip()
                           for key in ("object_id", "schema_version", "sha256"))
                or len(approval_sha) != 64
                or any(char not in "0123456789abcdefABCDEF" for char in approval_sha)
                or not isinstance(row_evidence_ids, list)
                or row_evidence_ids != [str(item["evidence_id"]) for item in decision_refs]
            ):
                return _result("NEEDS_USER_DECISION", "IDENTITY_APPROVAL_SCOPE_MISMATCH",
                    "SMILES lacks a verified Owner DecisionRecord approval bound to this exact Project Run/target and parameter evidence.",
                    clarification={"question_id": "approve-molecular-connectivity",
                                   "field": "construction_steps.parameters.smiles",
                                   "question": "请在当前 Project Run 和 target 范围内明确批准该 SMILES，并通过 Owner 决策记录回读。"})
            for decision_ref in decision_refs:
                recipe_ref = evidence_index.get(str(decision_ref["evidence_id"]))
                if not isinstance(recipe_ref, Mapping) or _sha(dict(recipe_ref)) != _sha(decision_ref):
                    return _result("BLOCKED_PROVENANCE", "OWNER_DECISION_EVIDENCE_REF_MISMATCH",
                                   "Owner DecisionRecord EvidenceRefs do not match the exact ModelRecipe source records.")
        elif kind in {"MANIFEST_EVIDENCE", "PROJECT_PROFILE", "ARTIFACT_METADATA"}:
            ids = row.get("evidence_ids")
            if not isinstance(ids, list) or not ids:
                return _result("BLOCKED_PROVENANCE", "IDENTITY_EVIDENCE_IDS_MISSING", "MANIFEST_EVIDENCE requires evidence_ids.")
            if resolver is None:
                return _result("BLOCKED_PROVENANCE", "IDENTITY_RESOLVER_UNAVAILABLE", "A trusted evidence_resolver is required.")
            for evidence_id in ids:
                ref = evidence_index.get(str(evidence_id))
                if not isinstance(ref, Mapping):
                    return _result("BLOCKED_PROVENANCE", "IDENTITY_EVIDENCE_REF_MISSING", f"EvidenceRef {evidence_id!r} is absent.")
                try:
                    fn = resolver if callable(resolver) else getattr(resolver, "resolve", None)
                    if not callable(fn):
                        raise TypeError("resolver must be callable or expose resolve()")
                    resolved = fn(dict(ref))
                except Exception as exc:
                    return _result("BLOCKED_PROVENANCE", "IDENTITY_EVIDENCE_READBACK_FAILED", f"{type(exc).__name__}: {exc}")
                if (not isinstance(resolved, Mapping)
                    or resolved.get("status") != "VERIFIED"
                    or resolved.get("evidence_id") != ref.get("evidence_id")
                    or resolved.get("source_sha256") != ref.get("source_sha256")
                    or resolved.get("source_readback_sha256") != ref.get("source_sha256")
                    or dict(resolved.get("locator") or {}) != dict(ref.get("locator") or {})
                    or resolved.get("identity_type") != "SMILES"
                    or resolved.get("identity_status") != "UNAMBIGUOUS"
                    or not isinstance(resolved.get("identity_value"), str)):
                    return _result("NEEDS_USER_DECISION", "MOLECULAR_IDENTITY_AMBIGUOUS",
                        "Source bytes/locator did not resolve to one independently verified SMILES identity.",
                        clarification={"question_id": "resolve-molecular-identity",
                                       "field": "construction_steps.parameters.smiles",
                                       "question": "来源未能唯一确定分子连接/立体化学，请补充或确认 SMILES。",
                                       "evidence_id": ref.get("evidence_id")})
                source_mol = Chem.MolFromSmiles(resolved["identity_value"])
                if source_mol is None or Chem.MolToSmiles(source_mol, canonical=True, isomericSmiles=True) != canonical:
                    return _result("NEEDS_USER_DECISION", "MOLECULAR_IDENTITY_SOURCE_CONFLICT",
                        "Source identity conflicts with the ModelRecipe SMILES or stereochemistry.",
                        clarification={"question_id": "resolve-molecular-identity-conflict",
                                       "field": "construction_steps.parameters.smiles",
                                       "question": "来源结构与当前 SMILES 不一致，请明确选择正确分子身份。",
                                       "evidence_id": ref.get("evidence_id")})
                evidence_receipts.append({
                    "evidence_id": ref["evidence_id"], "source_sha256": ref["source_sha256"],
                    "locator": dict(ref["locator"]), "canonical_smiles_sha256": _sha(canonical),
                })
        elif kind == "UNRESOLVED":
            return _result(
                "NEEDS_USER_DECISION", "MOLECULAR_IDENTITY_CONFIRMATION_REQUIRED",
                "The Planner marked the SMILES parameter unresolved; no source-backed or Owner-approved identity is available.",
                clarification={
                    "question_id": "confirm-molecular-connectivity",
                    "field": "construction_steps.parameters.smiles",
                    "question": "请补充完整 SMILES，并明确确认分子连接关系及需要区分的立体化学信息。",
                    "resume": "Persist the answer as a Project Run-scoped Owner DecisionRecord or source EvidenceRef, then resume this Run.",
                },
            )
        elif kind == "USER_ANSWER":
            # #276: an ordinary USER_ANSWER may supply the SMILES, but it is
            # neither evidence nor an Owner approval. It is accepted only as
            # UNVERIFIED/UNCONFIRMED provenance with the exact verified
            # Context Store record identity carried by the Planner, and it is
            # recorded in the request identity as such.
            record_id = row.get("user_answer_record_id")
            record_sha = row.get("user_answer_record_sha256")
            original_answer = row.get("original_answer")
            normalized_answer = row.get("normalized_value")
            responder_id = row.get("responder_id")
            dependencies = row.get("dependencies")
            source_refs = row.get("source_refs")
            if (
                not isinstance(record_id, str) or not _SAFE_ID.fullmatch(record_id)
                or not isinstance(record_sha, str) or len(record_sha) != 64
                or any(char not in "0123456789abcdefABCDEF" for char in record_sha)
                or not isinstance(original_answer, str) or not original_answer.strip()
                or normalized_answer != smiles
                or row.get("responder_trust_level") != "UNVERIFIED"
                or row.get("confirmation_status") != "UNCONFIRMED"
                or responder_id is not None
                or row.get("unit") is not None
                or not isinstance(source_refs, list)
                or any(
                    not isinstance(source_ref, Mapping)
                    or source_ref.get("kind") != "clarification_question"
                    or not isinstance(source_ref.get("ref"), str)
                    or not source_ref.get("ref", "").strip()
                    for source_ref in source_refs
                )
                or not isinstance(dependencies, Mapping)
                or "target_id" not in dependencies
                or dependencies.get("target_id") != recipe.get("target_id")
            ):
                return _result("BLOCKED_PROVENANCE", "IDENTITY_USER_ANSWER_PROVENANCE_INVALID",
                    "A USER_ANSWER SMILES lacks its verified UNVERIFIED/UNCONFIRMED Context Store record identity; it is neither evidence nor Owner approval.",
                    clarification={"question_id": "confirm-molecular-connectivity",
                                   "field": "construction_steps.parameters.smiles",
                                   "question": "请通过当前 Project Run 内的官方 USER_ANSWER 记录提供 SMILES；未经核实的回答不能作为证据或批准。"})
            answer_receipts.append({
                "source_kind": "USER_ANSWER",
                "record_id": str(record_id),
                "record_sha256": str(record_sha),
                "trust_level": "UNVERIFIED",
                "confirmation_status": "UNCONFIRMED",
                "is_evidence": False,
                "is_owner_approval": False,
                "original_answer": str(original_answer),
                "normalized_value": str(normalized_answer),
                "clarification_refs": [dict(source_ref) for source_ref in source_refs],
                "original_answer_sha256": _sha(original_answer),
                "canonical_smiles_sha256": _sha(canonical),
                "dependency_target_id": dependencies.get("target_id"),
            })
        else:
            return _result("BLOCKED_PROVENANCE", "IDENTITY_SOURCE_KIND_UNSUPPORTED",
                           f"SMILES source_kind {kind!r} is not accepted.")
    return canonical, evidence_receipts, answer_receipts


def _identity(recipe: Mapping[str, Any], canonical_smiles: str, descriptor: Mapping[str, Any]) -> dict[str, Any]:
    from rdkit import Chem
    from rdkit.Chem import rdMolDescriptors
    mol = Chem.MolFromSmiles(canonical_smiles)
    if mol is None:
        raise ValueError("confirmed canonical SMILES cannot be parsed")
    explicit = Chem.AddHs(Chem.Mol(mol))
    composition = {}
    for atom in explicit.GetAtoms():
        composition[atom.GetSymbol()] = composition.get(atom.GetSymbol(), 0) + 1
    composition = dict(sorted(composition.items()))
    supported = set((descriptor.get("supported_elements") or {}).get("elements") or [])
    if set(composition) - supported:
        raise LookupError("unsupported molecular elements: " + ", ".join(sorted(set(composition) - supported)))
    if len(explicit.GetAtoms()) > int((descriptor.get("limits") or {}).get("max_atoms", 512)):
        raise ValueError("molecule exceeds the registered Builder atom-count limit")
    if _normal_composition(recipe.get("composition")) != composition:
        raise ValueError(f"SMILES composition {composition} does not match ModelRecipe composition")
    formal_charge = int(Chem.GetFormalCharge(mol))
    electronic_state = recipe.get("electronic_state") or {}
    charge = electronic_state.get("charge")
    if charge is not None and (isinstance(charge, bool) or not isinstance(charge, int) or charge != formal_charge):
        raise ValueError(f"SMILES formal charge {formal_charge} conflicts with ModelRecipe charge {charge!r}")
    multiplicity = electronic_state.get("multiplicity")
    spin_label = electronic_state.get("spin_label")
    if multiplicity is not None or (isinstance(spin_label, str) and spin_label.strip()):
        raise LookupError(
            "explicit spin multiplicity/spin_label requires a separately registered electronic-state validator; "
            "RDKit connectivity generation does not infer or approve spin states"
        )
    canonical = Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True)
    topology = recipe.get("topology")
    if topology not in (None, {}, []):
        if not isinstance(topology, Mapping):
            raise LookupError("non-empty ModelRecipe.topology requires an independently reviewed topology adapter")
        keys = set(topology)
        if not keys or not keys.issubset({"smiles", "canonical_smiles", "isomeric_smiles"}):
            raise LookupError(
                "declared topology fields cannot be independently compared by the molecule-conformer adapter"
            )
        from rdkit import Chem
        topology_smiles = topology.get("isomeric_smiles", topology.get("canonical_smiles", topology.get("smiles")))
        if not isinstance(topology_smiles, str) or not topology_smiles.strip():
            raise LookupError("declared topology has no independently checkable SMILES value")
        topology_mol = Chem.MolFromSmiles(topology_smiles)
        topology_canonical = (
            Chem.MolToSmiles(topology_mol, canonical=True, isomericSmiles=True)
            if topology_mol is not None else None
        )
        if topology_canonical != canonical:
            raise ValueError("ModelRecipe.topology SMILES conflicts with confirmed molecular identity")
    return {
        "canonical_smiles": canonical, "canonical_smiles_sha256": _sha(canonical),
        "molecular_graph_sha256": _sha({"canonical_isomeric_smiles": canonical,
                                        "formal_charge": formal_charge, "composition": composition}),
        "formal_charge": formal_charge, "formula": rdMolDescriptors.CalcMolFormula(mol),
        "composition": composition, "atom_count": len(explicit.GetAtoms()),
    }


def _constraints(recipe: Mapping[str, Any], identity: Mapping[str, Any]) -> None:
    for item in recipe.get("constraints") or []:
        if not isinstance(item, str):
            raise LookupError("non-string constraints require a dedicated independent validator")
        m = _CONSTRAINT.fullmatch(item)
        if not m:
            raise LookupError(f"constraint {item!r} is not a supported machine-checkable key=value constraint")
        key, value = m.group(1).casefold(), m.group(2)
        if key in {"formula", "molecular_formula"}:
            passed = value == identity["formula"]
        elif key in {"charge", "formal_charge"}:
            try: passed = int(value) == identity["formal_charge"]
            except ValueError: passed = False
        elif key in {"atom_count", "total_atom_count"}:
            try: passed = int(value) == identity["atom_count"]
            except ValueError: passed = False
        elif key in {"canonical_smiles", "isomeric_smiles"}:
            from rdkit import Chem
            value_mol = Chem.MolFromSmiles(value)
            canonical = Chem.MolToSmiles(value_mol, canonical=True, isomericSmiles=True) if value_mol is not None else None
            passed = canonical == identity["canonical_smiles"]
        else:
            raise LookupError(f"constraint key {key!r} requires a domain-specific independent validator")
        if not passed:
            raise ValueError(f"molecular identity does not satisfy constraint {item!r}")


def _capability(registry: Any, recipe: Mapping[str, Any], step: Mapping[str, Any]) -> dict[str, Any]:
    if str(recipe.get("model_type") or "").upper() != "MOLECULE":
        raise LookupError("only the MOLECULE model family is supported")
    if recipe.get("plugin_id") != PLUGIN_ID or recipe.get("plugin_version") != PLUGIN_VERSION:
        raise LookupError("ModelRecipe does not select rdkit_conformer 1.0.0")
    if step.get("operation_id") != OPERATION_ID or not callable(getattr(registry, "operation_descriptors", None)):
        raise LookupError("ModelRecipe does not select a discoverable registered molecule operation")
    rows = [x for x in registry.operation_descriptors("MOLECULE")
            if isinstance(x, Mapping) and x.get("capability_id") == CAPABILITY_ID
            and x.get("capability_version") == CAPABILITY_VERSION and x.get("operation_id") == OPERATION_ID
            and x.get("operation_version") == OPERATION_VERSION and x.get("provider_id") == "rdkit_etkdg_v3_ase_extxyz"]
    if len(rows) != 1:
        raise LookupError("exact molecule capability did not resolve exactly once in ModelPluginRegistry")
    descriptor = dict(rows[0])
    required = {
        "integration_status": "VERIFIED_FOR_SCOPE", "execution_status": "AVAILABLE",
        "applicability_status": "VERIFIED", "license_status": "VERIFIED",
        "geometry_applicability_status": "VERIFIED", "platform_applicability_status": "VERIFIED",
    }
    if any(descriptor.get(key) != value for key, value in required.items()):
        raise LookupError("molecule capability is not verified and executable on this platform")
    pin = step.get("capability_ref")
    if recipe.get("schema_version") == "1.1.0" and not isinstance(pin, Mapping):
        raise ValueError("ModelRecipe 1.1.0 must pin capability_ref")
    expected_pin = {"capability_id": CAPABILITY_ID, "capability_version": CAPABILITY_VERSION,
                    "operation_id": OPERATION_ID, "operation_version": OPERATION_VERSION,
                    "provider_id": "rdkit_etkdg_v3_ase_extxyz"}
    if isinstance(pin, Mapping) and any(pin.get(k) != v for k, v in expected_pin.items()):
        raise LookupError("ModelRecipe capability_ref is stale or conflicts with the selected Builder")
    builder_ref = step.get("builder_capability_ref")
    if builder_ref is not None:
        builder_expected = {
            "schema_version": "structure_builder_capability_ref/1.0.0",
            "plugin_id": PLUGIN_ID,
            "capability_id": CAPABILITY_ID,
            "capability_version": CAPABILITY_VERSION,
            "implementation_version": str(descriptor.get("implementation_version") or ""),
            "implementation_sha256": str(descriptor.get("implementation_sha256") or ""),
            "parameter_schema_sha256": str(descriptor.get("parameter_schema_sha256") or ""),
        }
        if not isinstance(builder_ref, Mapping) or any(builder_ref.get(key) != value for key, value in builder_expected.items()):
            raise LookupError("ModelRecipe builder_capability_ref is missing, stale or conflicts with the registered molecule Builder")
    schema = descriptor.get("parameter_schema")
    if not isinstance(schema, Mapping) or descriptor.get("parameter_schema_sha256") != _sha(schema):
        raise LookupError("registered parameter schema digest is invalid")
    from pipeline_contracts.model_plugins.structure import adapters
    if descriptor.get("implementation_sha256") != hashlib.sha256(Path(adapters.__file__).read_bytes()).hexdigest():
        raise LookupError("registered Builder implementation digest is stale")
    return descriptor


def _parameters(step: Mapping[str, Any], scope: Mapping[str, str], recipe_sha: str,
                identity: Mapping[str, Any], source_rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    values = step.get("parameters")
    if not isinstance(values, Mapping):
        raise ValueError("step parameters must be a Mapping")
    unknown = sorted(set(values) - {"smiles", "random_seed", "optimize", "force_field"})
    if unknown:
        raise ValueError("unrecognized molecule Builder parameters: " + ", ".join(unknown))
    optimize = values.get("optimize", False)
    force_field = values.get("force_field")
    if type(optimize) is not bool:
        raise ValueError("optimize must be a boolean")
    if optimize and force_field not in {"MMFF94", "UFF"}:
        raise ValueError("optimize=true requires explicit force_field MMFF94 or UFF")
    if not optimize and force_field is not None:
        raise ValueError("force_field is invalid unless optimize=true")
    supplied = values.get("random_seed")
    if supplied is not None and (isinstance(supplied, bool) or not isinstance(supplied, int) or not 1 <= supplied <= 2147483646):
        raise ValueError("random_seed must be a positive RDKit-compatible integer")
    args = {"smiles": values["smiles"], "optimize": optimize}
    if optimize: args["force_field"] = force_field
    if supplied is None:
        seed_input = {**scope, "recipe_sha256": recipe_sha,
                      "molecular_graph_sha256": identity["molecular_graph_sha256"],
                      "source_evidence": source_rows}
        digest = _sha(seed_input)
        seed = int(digest[:8], 16) % 2147483646 + 1
        derivation = {"algorithm": "SHA256_RUN_TARGET_RECIPE_MOLECULAR_GRAPH_V1",
                      "random_seed": seed, "input_sha256": digest}
    else:
        seed = supplied
        derivation = {"algorithm": "USER_SUPPLIED_POSITIVE_INT32", "random_seed": seed, "input_sha256": None}
    args["random_seed"] = seed
    return args, derivation


def _readback(path: Path, identity: Mapping[str, Any]) -> dict[str, Any]:
    import numpy as np
    from ase.io import read
    if not os.path.isfile(_win_long_path(path)) or os.path.islink(_win_long_path(path)):
        raise ValueError("Builder output must be a regular non-symlink file")
    size, digest = os.stat(_win_long_path(path)).st_size, _file_sha(path)
    if size <= 0 or size > MAX_OUTPUT_BYTES:
        raise ValueError("Builder output size is outside the registered limit")
    frames = read(str(_win_long_path(path)), index=":", format="extxyz")
    frames = frames if isinstance(frames, list) else [frames]
    if len(frames) != 1:
        raise ValueError(f"output must contain one frame, found {len(frames)}")
    atoms = frames[0]
    positions, cell, pbc = (np.asarray(atoms.get_positions(), dtype=float),
                            np.asarray(atoms.cell.array, dtype=float), np.asarray(atoms.pbc, dtype=bool))
    if len(atoms) != identity["atom_count"] or positions.shape != (len(atoms), 3):
        raise ValueError("independent read-back atom count/coordinate shape mismatch")
    if not np.isfinite(positions).all() or cell.shape != (3, 3) or not np.isfinite(cell).all():
        raise ValueError("independent read-back contains non-finite coordinates or cell values")
    if pbc.shape != (3,) or pbc.any():
        raise ValueError("molecular conformer must have non-periodic gas-phase boundary (pbc=false)")
    composition = {}
    for symbol in atoms.get_chemical_symbols():
        composition[symbol] = composition.get(symbol, 0) + 1
    composition = dict(sorted(composition.items()))
    if composition != identity["composition"]:
        raise ValueError(f"read-back composition mismatch: {composition} != {identity['composition']}")
    return {
        "status": "PASS", "validator_id": "molecule_conformer_execution.ase_exact_byte_readback",
        "validator_version": "1.0.0", "format": "extxyz", "sha256": digest, "size_bytes": size,
        "frame_count": 1, "atom_count": len(atoms), "composition": composition,
        "coordinates_finite": True, "non_periodic": True, "pbc": [bool(x) for x in pbc.tolist()],
        "molecular_graph_identity_sha256": identity["molecular_graph_sha256"],
        "connectivity_source": "CONFIRMED_ISOMERIC_SMILES",
        "connectivity_reconstructed_from_coordinates": False,
    }


def _write_immutable(path: Path, value: Mapping[str, Any]) -> None:
    target = _win_long_path(path)
    os.makedirs(_win_long_path(path.parent), exist_ok=True)
    payload = json.dumps(dict(value), ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8") + b"\n"
    if os.path.exists(target):
        if os.path.islink(target) or Path(target).read_bytes() != payload:
            raise ValueError(f"immutable receipt conflicts with {path.name}")
        return
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"): flags |= os.O_BINARY
    fd = os.open(target, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload); stream.flush(); os.fsync(stream.fileno())
    except Exception:
        try: os.unlink(target)
        except FileNotFoundError: pass
        raise


def _attempt_root(run_root: str | Path, scope: Mapping[str, str], request_sha: str) -> Path:
    supplied = Path(run_root).expanduser()
    if os.path.islink(_win_long_path(supplied)): raise ValueError("run_root must not be a symlink")
    os.makedirs(_win_long_path(supplied), exist_ok=True)
    root = supplied.resolve(strict=True)
    if not root.is_dir(): raise ValueError("run_root must be a directory")
    attempt = root / scope["project_id"] / scope["project_run_id"] / scope["target_id"] / "molecule_conformer" / request_sha
    current = root
    for part in attempt.relative_to(root).parts:
        current = current / part
        if os.path.islink(_win_long_path(current)): raise ValueError("attempt path cannot traverse symlinks")
    os.makedirs(_win_long_path(attempt), exist_ok=True)
    attempt.resolve(strict=True).relative_to(root)
    return attempt


def execute_molecule_conformer_step(
    *,
    project_id: str,
    project_run_id: str,
    target_id: str | None,
    model_recipe: Mapping[str, Any],
    run_root: str | Path,
    capability_registry: Any = None,
    operation_registry: Any = None,
    evidence_resolver: Any = None,
    artifact_registrar: Any = None,
    validator: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute one confirmed molecule step; reuse output only after exact byte read-back.

    evidence_resolver(ref) must reopen the cited source and return a mapping with
    status=VERIFIED, identical evidence_id/source_sha256/locator, source_readback_sha256,
    identity_type=SMILES, identity_status=UNAMBIGUOUS, and identity_value.
    """
    run_level = not (isinstance(target_id, str) and target_id.strip())
    try:
        scope = {"project_id": _safe_id(project_id, "project_id"),
                 "project_run_id": _safe_id(project_run_id, "project_run_id"),
                 "target_id": RUN_LEVEL_TARGET_ID if run_level else _safe_id(target_id, "target_id")}
        if not isinstance(model_recipe, Mapping): raise TypeError("model_recipe must be a Mapping")
        recipe = dict(model_recipe)
        _validate_recipe(recipe)
        recipe_target = recipe.get("target_id") if isinstance(recipe.get("target_id"), str) and recipe.get("target_id").strip() else None
    except Exception as exc:
        return _result("BLOCKED_RECIPE", "MODEL_RECIPE_INVALID", f"{type(exc).__name__}: {exc}")
    if recipe.get("project_id") != scope["project_id"] or recipe.get("project_run_id") != scope["project_run_id"]:
        return _result("BLOCKED_RECIPE", "MODEL_RECIPE_SCOPE_MISMATCH", "Project/Run/target does not exactly match ModelRecipe.")
    if run_level and recipe_target is not None:
        return _result("BLOCKED_RECIPE", "MODEL_RECIPE_SCOPE_MISMATCH",
                       "A Run-level execution cannot adopt a ModelRecipe that declares a different target.")
    if not run_level and recipe_target != scope["target_id"]:
        return _result("BLOCKED_RECIPE", "MODEL_RECIPE_SCOPE_MISMATCH", "Project/Run/target does not exactly match ModelRecipe.")
    if recipe.get("status") != "READY_FOR_REVIEW" or recipe.get("evidence_gaps"):
        return _result("BLOCKED_RECIPE", "MODEL_RECIPE_NOT_READY", "Only READY_FOR_REVIEW recipes without evidence gaps can execute.")
    if (recipe.get("target_definition") or {}).get("model_origin") not in {"GENERATED", "DESIGNED", "RECONSTRUCTED"}:
        return _result("BLOCKED_RECIPE", "MOLECULE_TARGET_NOT_GENERATED", "Target is not declared as generated/designed/reconstructed.")
    try:
        step = _select_step(recipe)
        if capability_registry is None or operation_registry is None:
            from .plugin_registry import MODEL_PLUGIN_REGISTRY
            capability_registry = capability_registry or MODEL_PLUGIN_REGISTRY
            operation_registry = operation_registry or MODEL_PLUGIN_REGISTRY
        descriptor = _capability(capability_registry, recipe, step)
    except Exception as exc:
        return _result("BLOCKED_CAPABILITY", "MOLECULE_CAPABILITY_UNAVAILABLE", f"{type(exc).__name__}: {exc}")
    values = step.get("parameters")
    if not isinstance(values, Mapping) or not isinstance(values.get("smiles"), str) or not values.get("smiles", "").strip():
        return _result("NEEDS_USER_DECISION", "MOLECULAR_IDENTITY_REQUIRED",
            "A complete SMILES is required before generation.",
            clarification={"question_id": "provide-molecular-identity",
                           "field": "construction_steps.parameters.smiles",
                           "question": "请提供完整 SMILES（包括需区分的立体化学信息）；不能仅凭分子式推断连接关系。"})
    identity_result = _confirm_identity(recipe, step, str(values["smiles"]), evidence_resolver)
    if isinstance(identity_result, Mapping): return dict(identity_result)
    canonical_smiles, resolved_evidence, user_answer_provenance = identity_result
    try:
        identity = _identity(recipe, canonical_smiles, descriptor)
        _constraints(recipe, identity)
    except LookupError as exc:
        return _result("BLOCKED_PROVENANCE", "MOLECULE_CONSTRAINT_VALIDATOR_REQUIRED", str(exc))
    except Exception as exc:
        return _result("FAILED_VALIDATION", "MOLECULE_IDENTITY_INVALID", f"{type(exc).__name__}: {exc}")
    recipe_sha = _sha(recipe)
    source_rows = sorted([{"evidence_id": x["evidence_id"], "source_sha256": x["source_sha256"], "locator": dict(x["locator"])}
                          for x in (recipe.get("source_evidence_refs") or [])
                          if isinstance(x, Mapping) and x.get("evidence_id")], key=lambda x: x["evidence_id"])
    try:
        builder_args, seed = _parameters(step, scope, recipe_sha, identity, source_rows)
        import jsonschema
        jsonschema.Draft202012Validator(descriptor["parameter_schema"]).validate(builder_args)
    except Exception as exc:
        return _result("BLOCKED_CAPABILITY", "MOLECULE_PARAMETERS_INVALID", f"{type(exc).__name__}: {exc}")
    request_identity = {
        **scope, "recipe_id": recipe.get("recipe_id"), "recipe_sha256": recipe_sha,
        "step_id": step.get("step_id"), "capability_id": CAPABILITY_ID,
        "capability_version": CAPABILITY_VERSION, "operation_id": OPERATION_ID,
        "operation_version": OPERATION_VERSION, "implementation_sha256": descriptor["implementation_sha256"],
        "parameter_schema_sha256": descriptor["parameter_schema_sha256"],
        "builder_parameters": builder_args, "molecular_graph_sha256": identity["molecular_graph_sha256"],
        "source_evidence": source_rows,
    }
    request_sha = _sha(request_identity)
    builder_request = {
        "request_id": request_sha,
        "request_identity": request_identity,
    }
    try: attempt = _attempt_root(run_root, scope, request_sha)
    except Exception as exc: return _result("BLOCKED_RECIPE", "MOLECULE_ATTEMPT_PATH_INVALID", f"{type(exc).__name__}: {exc}")
    out_dir, output = attempt / "outputs", attempt / "outputs" / OUTPUT_NAME
    generation_receipt, registration_receipt = attempt / "generation_receipt.json", attempt / "registration_receipt.json"
    if any(os.path.islink(_win_long_path(x)) for x in (generation_receipt, registration_receipt, output)):
        return _result("FAILED_VALIDATION", "MOLECULE_ATTEMPT_SYMLINK", "Attempt contains a symlink.")
    resumed = os.path.isfile(_win_long_path(generation_receipt))
    if resumed:
        try:
            receipt = json.loads(Path(_win_long_path(generation_receipt)).read_text(encoding="utf-8"))
            if (
                receipt.get("request_sha256") != request_sha
                or receipt.get("request_identity") != request_identity
                or receipt.get("builder_request_id") != request_sha
                or receipt.get("builder_request") != builder_request
            ):
                raise ValueError("receipt request identity mismatch")
            if not os.path.isfile(_win_long_path(output)) or _file_sha(output) != receipt.get("output_sha256") or os.stat(_win_long_path(output)).st_size != receipt.get("output_size_bytes"):
                raise ValueError("resumed output bytes/size differ from generation receipt")
            readback = _readback(output, identity)
            if readback["sha256"] != receipt.get("output_sha256"): raise ValueError("read-back digest mismatch")
            builder_provenance = dict(receipt.get("builder_provenance") or {})
        except Exception as exc:
            return _result("FAILED_VALIDATION", "MOLECULE_RESUME_READBACK_FAILED", f"{type(exc).__name__}: {exc}")
    else:
        if os.path.exists(_win_long_path(output)) or any(attempt.iterdir()):
            return _result("BLOCKED_RECIPE", "MOLECULE_STALE_ATTEMPT_EXISTS",
                           "Attempt has files but no matching generation receipt; refusing overwrite or silent rerun.")
        try:
            os.makedirs(_win_long_path(out_dir), exist_ok=False)
            if not callable(getattr(operation_registry, "invoke", None)):
                raise TypeError("operation_registry must expose invoke(operation, arguments, output_dir=...)")
            built = operation_registry.invoke(OPERATION_ID, builder_args, output_dir=out_dir)
            if not isinstance(built, Mapping) or built.get("status") != "STRUCTURE_BUILT_FOR_REVIEW":
                raise RuntimeError("registered Builder did not return STRUCTURE_BUILT_FOR_REVIEW")
            artifacts = built.get("artifacts")
            if not isinstance(artifacts, list) or len(artifacts) != 1 or not isinstance(artifacts[0], Mapping):
                raise ValueError("registered Builder must return exactly one output_record")
            record = artifacts[0]
            if record.get("path") != OUTPUT_NAME or not os.path.isfile(_win_long_path(output)):
                raise ValueError("Builder did not write the assigned conformer.extxyz")
            readback = _readback(output, identity)
            if record.get("sha256") != readback["sha256"] or record.get("size_bytes") != readback["size_bytes"]:
                raise ValueError("Builder output SHA/size differs from exact bytes")
            builder_provenance = dict(built.get("provenance") or {})
            if any(not isinstance(builder_provenance.get(k), str) or not builder_provenance[k] for k in ("rdkit_version", "ase_version")):
                raise ValueError("Builder provenance must identify RDKit and ASE versions")
            if builder_provenance.get("random_seed") != builder_args["random_seed"]:
                raise ValueError("Builder provenance does not preserve random_seed")
            if validator is not None:
                extra = validator({"phase": "POST_GENERATION", "model_recipe": recipe,
                                   "molecular_identity": identity, "output_path": str(output),
                                   "readback": readback, "builder_provenance": builder_provenance})
                if not isinstance(extra, Mapping) or extra.get("status") != "PASS":
                    raise ValueError("additional independent validator did not return PASS")
            generation = {
                "schema_version": "molecule_conformer_generation_receipt/1.0.0",
                "request_sha256": request_sha, "request_identity": request_identity,
                "builder_request_id": request_sha, "builder_request": builder_request,
                "created_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "state": "STRUCTURE_BUILT_FOR_REVIEW",
                "scientific_state": "IDEALIZED_UNRELAXED_NOT_APPROVED",
                **scope, "recipe_id": recipe["recipe_id"], "recipe_sha256": recipe_sha,
                "step_id": step["step_id"],
                "capability": {
                    "capability_id": CAPABILITY_ID, "capability_version": CAPABILITY_VERSION,
                    "operation_id": OPERATION_ID, "operation_version": OPERATION_VERSION,
                    "provider_id": descriptor["provider_id"], "plugin_id": PLUGIN_ID,
                    "plugin_version": PLUGIN_VERSION,
                    "implementation_sha256": descriptor["implementation_sha256"],
                    "parameter_schema_sha256": descriptor["parameter_schema_sha256"],
                },
                "source_evidence": source_rows, "resolved_identity_evidence": resolved_evidence,
                "user_answer_provenance": user_answer_provenance,
                "molecular_identity": identity, "seed_derivation": seed,
                "builder_parameters": builder_args, "builder_provenance": builder_provenance,
                "output_path": "outputs/" + OUTPUT_NAME, "output_sha256": readback["sha256"],
                "output_size_bytes": readback["size_bytes"], "independent_validation": readback,
                "artifact_registration": "NOT_REGISTERED",
            }
            _write_immutable(generation_receipt, generation)
        except Exception as exc:
            return _result("FAILED_VALIDATION", "MOLECULE_BUILDER_OR_VALIDATOR_FAILED",
                           f"{type(exc).__name__}: {exc}", builder_invocations=1 if output.exists() else 0,
                           attempt_path=str(attempt))
    if artifact_registrar is None:
        return _result("ARTIFACT_REGISTRATION_BLOCKED", "CANONICAL_ARTIFACT_REGISTRAR_UNAVAILABLE",
            "Verified structure is retained, but the official #258 registrar was not supplied; no local/mock registration is claimed.",
            builder_invocations=0 if resumed else 1, structure_path=str(output), structure_sha256=readback["sha256"],
            generation_receipt_path=str(generation_receipt), independent_validation=readback,
            builder_request_id=request_sha, builder_request=builder_request,
            attempt_path=str(attempt), scientific_state="IDEALIZED_UNRELAXED_NOT_APPROVED")
    try:
        from .structure_builder_handoff import write_pipeline_generated_structure_handoff
        from .structure_builder_runtime import register_structure_artifact
        handoff = write_pipeline_generated_structure_handoff(
            output, custody_root=attempt / "structure-custody",
            project_id=scope["project_id"], project_run_id=scope["project_run_id"],
            target_id=scope["target_id"], format_id="extxyz",
            expected_composition=identity["composition"],
            builder_provenance={
                "plugin_id": PLUGIN_ID, "capability_id": CAPABILITY_ID,
                "capability_version": CAPABILITY_VERSION,
                "implementation_sha256": descriptor["implementation_sha256"],
                "parameter_schema_sha256": descriptor["parameter_schema_sha256"],
                "recipe_id": str(recipe["recipe_id"]), "step_id": str(step["step_id"]),
            },
            recipe_id=str(recipe["recipe_id"]), step_id=str(step["step_id"]),
        )
        object_ref = register_structure_artifact(
            artifact_registrar, handoff["artifact"], handoff["validation_report"],
            handoff["binding"], custody_root=handoff["custody_root"])
        registration = {
            "schema_version": "molecule_conformer_registration_receipt/1.0.0",
            "request_sha256": request_sha, **scope,
            "structure_artifact_id": handoff["artifact"]["artifact_id"],
            "structure_sha256": handoff["artifact"]["sha256"],
            "structure_validation_report_sha256": handoff["validation_report"]["report_sha256"],
            "structure_binding_sha256": handoff["binding"]["binding_sha256"],
            "object_ref": object_ref,
        }
        _write_immutable(registration_receipt, registration)
        if json.loads(Path(_win_long_path(registration_receipt)).read_text(encoding="utf-8")) != registration:
            raise ValueError("registration receipt differs from canonical ObjectRef")
    except Exception as exc:
        return _result("ARTIFACT_REGISTRATION_BLOCKED", "CANONICAL_ARTIFACT_REGISTRATION_FAILED",
            f"Structure custody/read-back succeeded, but official #258 registration did not complete: {type(exc).__name__}: {exc}",
            builder_invocations=0 if resumed else 1, structure_path=str(output), structure_sha256=readback["sha256"],
            generation_receipt_path=str(generation_receipt), independent_validation=readback,
            builder_request_id=request_sha, builder_request=builder_request,
            attempt_path=str(attempt), artifact_registration="NOT_REGISTERED",
            registration_error=f"{type(exc).__name__}: {exc}",
            scientific_state="IDEALIZED_UNRELAXED_NOT_APPROVED")
    return {
        "status": "STRUCTURE_BUILT_FOR_REVIEW", "artifact_registration": "REGISTERED",
        "builder_invocations": 0 if resumed else 1, **scope,
        "recipe_id": recipe["recipe_id"], "step_id": step["step_id"],
        "structure_path": str(output), "structure_sha256": readback["sha256"],
        "independent_validation": readback, "data_analysis_artifact_ref": object_ref,
        "generation_receipt_path": str(generation_receipt),
        "builder_request_id": request_sha, "builder_request": builder_request,
        "registration_receipt_path": str(registration_receipt),
        "attempt_path": str(attempt), "scientific_state": "IDEALIZED_UNRELAXED_NOT_APPROVED",
        "scientific_validity_status": "NOT_ASSESSED", "owner_approval_status": "NOT_REQUESTED",
        "diagnostics": [],
    }


__all__ = ["execute_molecule_conformer_step"]
