"""Versioned operation descriptors and auditable operation-default materialization."""
from __future__ import annotations
import json, math
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
_DESCRIPTOR_DIR=Path(__file__).with_name("operation_descriptors")
_SCHEMA_PATH=Path(__file__).with_name("operation_descriptor.schema.json")
LEGACY_VACUUM_PARAMETER="vacuum_angstrom"
VACUUM_PADDING_PARAMETER="vacuum_padding_per_side_angstrom"

class OperationDescriptorNotFound(LookupError):
    """No matching registered operation descriptor exists."""

def _version_key(version: str) -> tuple[int,...]:
    try: return tuple(int(part) for part in version.split("."))
    except (AttributeError,TypeError,ValueError): return ()

def validate_operation_descriptor(descriptor: Mapping[str,Any]) -> dict[str,Any]:
    try: import jsonschema
    except ImportError as exc: raise RuntimeError("jsonschema is required to validate operation descriptors") from exc
    schema=json.loads(_SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    errors=sorted(jsonschema.Draft202012Validator(schema).iter_errors(dict(descriptor)),
                  key=lambda e:(str(list(e.absolute_path)),e.message))
    if errors:
        detail="; ".join(f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in errors[:8])
        raise ValueError(f"operation descriptor schema validation failed: {detail}")
    return dict(descriptor)

def list_operation_descriptors(operation_id: str|None=None) -> list[dict[str,Any]]:
    if not _DESCRIPTOR_DIR.is_dir(): return []
    rows=[]
    for path in sorted(_DESCRIPTOR_DIR.glob("*.json")):
        item=validate_operation_descriptor(json.loads(path.read_text(encoding="utf-8")))
        if operation_id is None or item.get("operation_id")==operation_id: rows.append(item)
    return sorted(rows,key=lambda x:(str(x.get("operation_id") or ""),_version_key(str(x.get("descriptor_version") or ""))))

def load_operation_descriptor(operation_id: str, descriptor_version: str|None=None) -> dict[str,Any]:
    if not isinstance(operation_id,str) or not operation_id.strip(): raise ValueError("operation_id must be non-empty")
    rows=list_operation_descriptors(operation_id.strip())
    if descriptor_version is not None: rows=[x for x in rows if x.get("descriptor_version")==descriptor_version]
    if not rows:
        suffix=f" version {descriptor_version!r}" if descriptor_version is not None else ""
        raise OperationDescriptorNotFound(f"no registered operation descriptor for {operation_id!r}{suffix}")
    return deepcopy(max(rows,key=lambda x:_version_key(str(x.get("descriptor_version") or ""))))

def operation_descriptor_ref(descriptor: Mapping[str,Any]) -> dict[str,str]:
    item=validate_operation_descriptor(descriptor)
    return {"descriptor_id":str(item["descriptor_id"]),"descriptor_version":str(item["descriptor_version"]),
            "descriptor_sha256":canonical_sha256(item)}

def _value_at(parameters: Mapping[str,Any], path: str) -> Any:
    value: Any=parameters
    for part in path.split("."):
        if not isinstance(value,Mapping) or part not in value: raise ValueError(f"operation parameter path {path!r} is absent")
        value=value[part]
    return value

def normalize_finite_cluster_vacuum(parameters: Mapping[str,Any],
        parameter_sources: Mapping[str,Sequence[Mapping[str,Any]]]) -> tuple[dict[str,Any],dict[str,list[dict[str,Any]]]]:
    values=deepcopy(dict(parameters))
    sources={str(k):[deepcopy(dict(x)) for x in rows if isinstance(x,Mapping)]
             for k,rows in parameter_sources.items()
             if isinstance(rows,Sequence) and not isinstance(rows,(str,bytes))}
    legacy=LEGACY_VACUUM_PARAMETER; canonical=VACUUM_PADDING_PARAMETER
    if legacy in values and canonical in values and values[legacy]!=values[canonical]:
        raise ValueError(f"{legacy} conflicts with {canonical}")
    if legacy in values:
        values.setdefault(canonical,values[legacy]); del values[legacy]
        old_rows=sources.pop(legacy,[])
        for row in old_rows: row["parameter_path"]=canonical
        if old_rows: sources[canonical]=sources.get(canonical,[])+old_rows
    return values,sources

def materialize_operation_parameters(operation_id: str, parameters: Mapping[str,Any],
        parameter_sources: Mapping[str,Sequence[Mapping[str,Any]]], *,
        descriptor_version: str|None=None) -> dict[str,Any]:
    if not isinstance(parameters,Mapping) or not isinstance(parameter_sources,Mapping):
        raise TypeError("parameters and parameter_sources must be mappings")
    values,sources=normalize_finite_cluster_vacuum(parameters,parameter_sources)
    try: descriptor=load_operation_descriptor(operation_id,descriptor_version)
    except OperationDescriptorNotFound as exc:
        return {"status":"PENDING_DESCRIPTOR","parameters":values,"parameter_sources":sources,
                "operation_descriptor_ref":None,"blockers":[str(exc)]}
    ref=operation_descriptor_ref(descriptor)
    if operation_id=="build_finite_metal_cluster":
        name=VACUUM_PADDING_PARAMETER
        if name in values:
            rows=sources.get(name,[])
            if len(rows)!=1 or rows[0].get("source_kind") not in {
                "MANIFEST_EVIDENCE","PROJECT_PROFILE","APPROVED_DECISION","OPERATION_DEFAULT"
            }:
                return {"status":"PENDING_PARAMETER_PROVENANCE","parameters":values,"parameter_sources":sources,
                        "operation_descriptor_ref":ref,"blockers":[f"{name} requires exactly one source-backed Manifest Evidence or approved DecisionRecord provenance row"]}
            source_row=rows[0]
            if source_row.get("value_sha256")!=canonical_sha256(values[name]):
                return {"status":"PENDING_PARAMETER_PROVENANCE","parameters":values,"parameter_sources":sources,
                        "operation_descriptor_ref":ref,"blockers":[f"{name} source provenance hash does not match the explicit value"]}
            if source_row.get("source_kind") in {"MANIFEST_EVIDENCE", "PROJECT_PROFILE"}:
                evidence_ids=source_row.get("evidence_ids")
                if not isinstance(evidence_ids,list) or not evidence_ids:
                    return {"status":"PENDING_PARAMETER_PROVENANCE","parameters":values,"parameter_sources":sources,
                            "operation_descriptor_ref":ref,"blockers":[f"{name} Manifest Evidence provenance has no evidence_ids"]}
            elif source_row.get("source_kind")=="OPERATION_DEFAULT":
                # An already materialized default row is valid only when it is
                # pinned to this exact descriptor; otherwise the value could be
                # a fabricated default and must fail closed.
                if (
                    source_row.get("operation_descriptor_id")!=ref["descriptor_id"]
                    or source_row.get("operation_descriptor_version")!=ref["descriptor_version"]
                    or source_row.get("operation_descriptor_sha256")!=ref["descriptor_sha256"]
                    or not str(source_row.get("default_id") or "").strip()
                ):
                    return {"status":"PENDING_PARAMETER_PROVENANCE","parameters":values,"parameter_sources":sources,
                            "operation_descriptor_ref":ref,"blockers":[f"{name} OPERATION_DEFAULT provenance is not pinned to the exact descriptor"]}
            elif not isinstance(source_row.get("decision_id"),str) or not source_row.get("decision_id").strip():
                return {"status":"PENDING_PARAMETER_PROVENANCE","parameters":values,"parameter_sources":sources,
                        "operation_descriptor_ref":ref,"blockers":[f"{name} approved DecisionRecord provenance has no decision_id"]}
        else:
            default=(descriptor.get("default_parameters") or {}).get(name)
            if not isinstance(default,Mapping):
                return {"status":"PENDING_OPERATION_DEFAULT","parameters":values,"parameter_sources":sources,
                        "operation_descriptor_ref":ref,"blockers":[f"descriptor has no default for {name}"]}
            value=deepcopy(default.get("value")); values[name]=value
            sources[name]=[{"parameter_path":name,"source_kind":str(default.get("provenance_class") or "OPERATION_DEFAULT"),
                "operation_descriptor_id":ref["descriptor_id"],"operation_descriptor_version":ref["descriptor_version"],
                "operation_descriptor_sha256":ref["descriptor_sha256"],"default_id":str(default["default_id"]),
                "value_sha256":canonical_sha256(value)}]
        if not isinstance((descriptor.get("parameter_contract") or {}).get(name),Mapping):
            return {"status":"PENDING_OPERATION_CONTRACT","parameters":values,"parameter_sources":sources,
                    "operation_descriptor_ref":ref,"blockers":[f"descriptor has no parameter contract for {name}"]}
        value=values[name]
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(float(value)) or float(value)<0:
            raise ValueError(f"{name} must be a finite non-negative number")
    return {"status":"READY","parameters":values,"parameter_sources":sources,
            "operation_descriptor_ref":ref,"blockers":[]}

def validate_operation_descriptor_provenance(recipe: Mapping[str,Any]) -> None:
    if not isinstance(recipe,Mapping): raise TypeError("ModelRecipe must be a mapping")
    steps=recipe.get("construction_steps") or []
    if not isinstance(steps,list): raise ValueError("construction_steps must be a list")
    decisions={str(x.get("decision_id")):x for x in (recipe.get("decision_records") or [])
               if isinstance(x,Mapping) and x.get("decision_id")}
    for step in steps:
        if not isinstance(step,Mapping): continue
        ref=step.get("operation_descriptor_ref"); rows=step.get("parameter_sources") or []
        if not isinstance(rows,list): raise ValueError("parameter_sources must be a list")
        has_default=any(isinstance(x,Mapping) and x.get("source_kind")=="OPERATION_DEFAULT" for x in rows)
        if ref is None:
            if has_default: raise ValueError("OPERATION_DEFAULT requires operation_descriptor_ref")
            continue
        if not isinstance(ref,Mapping): raise ValueError("operation_descriptor_ref must be an object")
        descriptor=load_operation_descriptor(str(step.get("operation_id") or ""),str(ref.get("descriptor_version") or ""))
        expected=operation_descriptor_ref(descriptor)
        if dict(ref)!=expected: raise ValueError("operation_descriptor_ref does not match the pinned descriptor")
        parameters=step.get("parameters") or {}
        if not isinstance(parameters,Mapping): raise ValueError("construction step parameters must be an object")
        for row in rows:
            if not isinstance(row,Mapping): raise ValueError("parameter_sources entries must be objects")
            path=row.get("parameter_path")
            if not isinstance(path,str) or not path.strip(): raise ValueError("parameter_sources.parameter_path is required")
            value=_value_at(parameters,path)
            if row.get("value_sha256")!=canonical_sha256(value):
                raise ValueError(f"{path} parameter value SHA-256 does not match its provenance")
            kind=row.get("source_kind")
            if kind=="OPERATION_DEFAULT":
                if (row.get("operation_descriptor_id")!=expected["descriptor_id"]
                    or row.get("operation_descriptor_version")!=expected["descriptor_version"]
                    or row.get("operation_descriptor_sha256")!=expected["descriptor_sha256"]):
                    raise ValueError(f"{path} OPERATION_DEFAULT does not match its descriptor pin")
                default=(descriptor.get("default_parameters") or {}).get(path)
                expected_source_kind=str(default.get("provenance_class") or "OPERATION_DEFAULT") if isinstance(default,Mapping) else None
                if (not isinstance(default,Mapping) or expected_source_kind!="OPERATION_DEFAULT"
                    or row.get("source_kind")!=expected_source_kind
                    or row.get("default_id")!=default.get("default_id") or value!=default.get("value")):
                    raise ValueError(f"{path} OPERATION_DEFAULT does not match descriptor value/provenance class")
            elif kind=="APPROVED_DECISION":
                decision=decisions.get(str(row.get("decision_id") or ""))
                expected_subject=str(
                    row.get("decision_subject")
                    or f"model_recipe.construction_steps.parameters.{path}"
                )
                approval_ref=decision.get("approval_ref") if isinstance(decision,Mapping) else None
                source_refs=row.get("source_refs")
                requires_immutable_ref = (
                    row.get("decision_subject") is not None
                    and expected_subject != f"model_recipe.construction_steps.parameters.{path}"
                )
                object_id=str(approval_ref.get("object_id") or "").strip() if isinstance(approval_ref,Mapping) else ""
                object_sha=str(approval_ref.get("sha256") or "").lower() if isinstance(approval_ref,Mapping) else ""
                invalid_immutable_ref = (
                    not isinstance(approval_ref,Mapping)
                    or approval_ref.get("object_type")!="LifecycleOwnerDecisionRecord"
                    or not object_id or len(object_sha)!=64
                    or any(char not in "0123456789abcdef" for char in object_sha)
                    or (decision.get("decision_record_id") is not None
                        and str(decision.get("decision_record_id"))!=object_id)
                    or (source_refs is not None and (
                        not isinstance(source_refs,list) or len(source_refs)!=1
                        or not isinstance(source_refs[0],Mapping)
                        or dict(source_refs[0])!=dict(approval_ref)
                    ))
                )
                if (decision is None or decision.get("status")!="APPROVED_BY_USER"
                    or decision.get("subject")!=expected_subject or decision.get("selected_value")!=value
                    or ((requires_immutable_ref or source_refs is not None) and invalid_immutable_ref)):
                    raise ValueError(f"{path} does not resolve to a matching approved DecisionRecord subject/value/immutable ObjectRef")
            elif kind == "USER_ANSWER":
                answer_digest = row.get("user_answer_record_sha256")
                if (
                    not isinstance(row.get("user_answer_record_id"), str)
                    or not row.get("user_answer_record_id")
                    or not isinstance(answer_digest, str)
                    or len(answer_digest) != 64
                    or any(character not in "0123456789abcdefABCDEF" for character in answer_digest)
                    or not isinstance(row.get("original_answer"), str)
                    or not row.get("original_answer").strip()
                    or "normalized_value" not in row
                    or canonical_sha256(row.get("normalized_value")) != canonical_sha256(value)
                    or row.get("responder_trust_level") != "UNVERIFIED"
                    or row.get("confirmation_status") != "UNCONFIRMED"
                    or row.get("responder_id") is not None
                    or not isinstance(row.get("dependencies"), Mapping)
                ):
                    raise ValueError(f"{path} USER_ANSWER provenance is incomplete or does not match the parameter value")
            elif kind not in {"MANIFEST_EVIDENCE","PROJECT_PROFILE","ARTIFACT_METADATA","APPROVED_POLICY"}:
                raise ValueError(f"{path} has unsupported parameter source_kind {kind!r}")


ENGINE_OPERATION_COMPATIBILITY = {
    "MOLECULE": ("orca.sp", "orca.opt", "orca.freq", "lammps.minimize", "lammps.nvt", "lammps.npt"),
    "FINITE_CLUSTER": ("orca.sp", "orca.opt", "orca.freq", "lammps.minimize", "lammps.nvt", "lammps.npt"),
    "COORDINATION_COMPLEX": ("orca.sp", "orca.opt", "orca.freq", "lammps.minimize", "lammps.nvt", "lammps.npt"),
    "USER_SUPPLIED_STRUCTURE": ("orca.sp", "orca.opt", "orca.freq", "lammps.minimize", "lammps.nvt", "lammps.npt"),
    "PERIODIC_SLAB": ("lammps.minimize", "lammps.nvt", "lammps.npt"),
    "PERIODIC_BULK": ("lammps.minimize", "lammps.nvt", "lammps.npt"),
}


def compatible_calculation_operations(
    model_family: str, *, periodicity: Any = None,
    descriptor: Mapping[str, Any] | None = None,
) -> list[str]:
    """Return operations compatible with a model family, not execution authorization."""
    family = str(model_family or "").strip().upper().replace("-", "_")
    family = {
        "FINITECLUSTER": "FINITE_CLUSTER",
        "COORDINATIONCOMPLEX": "COORDINATION_COMPLEX",
        "USER_SUPPLIED": "USER_SUPPLIED_STRUCTURE",
    }.get(family, family)
    policy = list(ENGINE_OPERATION_COMPATIBILITY.get(family, ()))
    if not policy:
        raise ValueError(f"no calculation-operation compatibility policy for model family {family!r}")
    declared = descriptor.get("compatible_calculation_operations") if isinstance(descriptor, Mapping) else None
    if declared is not None:
        if not isinstance(declared, (list, tuple)) or not declared:
            raise ValueError("compatible_calculation_operations must be a non-empty operation list")
        unknown = sorted(set(map(str, declared)) - set(policy))
        if unknown:
            raise ValueError("structure descriptor declares operations outside model-family policy: " + ", ".join(unknown))
        policy = [item for item in policy if item in set(map(str, declared))]
    if periodicity is not None:
        if isinstance(periodicity, (list, tuple)):
            is_periodic = any(bool(item) for item in periodicity)
        elif isinstance(periodicity, str):
            is_periodic = periodicity.strip().casefold() not in {
                "", "0", "false", "none", "no", "nonperiodic", "non-periodic"
            }
        else:
            is_periodic = bool(periodicity)
        if is_periodic:
            policy = [item for item in policy if item.startswith("lammps.")]
    return policy


def validate_calculation_operation_compatibility(
    model_family: str, operations: Sequence[str], *,
    periodicity: Any = None, descriptor: Mapping[str, Any] | None = None,
) -> list[str]:
    allowed = set(compatible_calculation_operations(
        model_family, periodicity=periodicity, descriptor=descriptor,
    ))
    requested = sorted(set(str(item) for item in operations))
    blocked = sorted(set(requested) - allowed)
    if blocked:
        raise ValueError(
            f"model family {model_family!r} is not compatible with calculation operation(s): "
            + ", ".join(blocked)
        )
    return requested


__all__=["OperationDescriptorNotFound","list_operation_descriptors","load_operation_descriptor",
 "validate_operation_descriptor","operation_descriptor_ref","normalize_finite_cluster_vacuum",
 "materialize_operation_parameters","validate_operation_descriptor_provenance",
 "ENGINE_OPERATION_COMPATIBILITY","compatible_calculation_operations",
 "validate_calculation_operation_compatibility"]
