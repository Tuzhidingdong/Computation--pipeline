"""End-to-end project orchestration over existing compiler, lifecycle and workflow APIs.

This module owns sequencing and provenance links only. Data_analysis remains the
Artifact/Evidence owner; WorkflowStore remains the sole persistent control ledger.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import copy
from copy import deepcopy
from pathlib import Path
from typing import Any, Mapping, Sequence
import hashlib
import importlib
import inspect
import json
import re
import shutil
import subprocess
import time

from .calculation_plan import CalculationPlan, compile_initial_tasks
from .plan_compiler.compiler import (
    CompilationResult, compile_confirmed_manifest, confirm_manifest_claims, write_manifest,
)
from .project_lifecycle import ProjectLifecycle
from .workflow import ExecutionResult, MockCP2KWorkflowAdapter, WorkflowController, WorkflowStore
from .project_adapters import get_project_adapter, PROJECT_ADAPTER_API_VERSION

class _VerifiedDataAnalysisReadBackAPI:
    """Normalize the #303 canonical read-back facade for legacy #291/#297/#292 contracts."""

    def __init__(self, provider_api):
        self._provider_api = provider_api

    def __getattr__(self, name):
        return getattr(self._provider_api, name)

    def _read_back(self, project_root, artifact_id):
        from .data_analysis_artifact_readback import read_data_analysis_artifact

        return read_data_analysis_artifact(
            artifact_id, project_root=project_root, api=self._provider_api,
        )

    def load_artifact_record(self, project_root, artifact_id):
        return dict(self._read_back(project_root, artifact_id).canonical_record)

    def read_artifact_record(self, project_root, artifact_id):
        return self.load_artifact_record(project_root, artifact_id)

    def resolve_artifact_path(self, project_root, artifact_id):
        return self._read_back(project_root, artifact_id).resolved_path

    def open_artifact(self, project_root, artifact_id):
        return self._read_back(project_root, artifact_id).open_bytes()


def _verified_data_analysis_api(api=None):
    """Load and preflight the official API; no local registry or path fallback."""
    if isinstance(api, _VerifiedDataAnalysisReadBackAPI):
        return api
    if api is None:
        from .real_adapters import load_data_analysis_api
        api = load_data_analysis_api()
    record_reader = getattr(api, "read_artifact_record", None)
    if not callable(record_reader):
        record_reader = getattr(api, "load_artifact_record", None)
    missing = []
    for name, callback in (
        ("register_inputs", getattr(api, "register_inputs", None)),
        ("load_artifact_record/read_artifact_record", record_reader),
        ("resolve_artifact_path", getattr(api, "resolve_artifact_path", None)),
        ("open_artifact", getattr(api, "open_artifact", None)),
    ):
        if not callable(callback):
            missing.append(name)
    if missing:
        from .data_analysis_artifact_readback import DataAnalysisArtifactCapabilityError
        raise DataAnalysisArtifactCapabilityError(tuple(missing))
    return _VerifiedDataAnalysisReadBackAPI(api)




def _canonical_run_relative_path(value: str | Path, *, run_root: str | Path) -> str:
    """Return a contained, separator-independent POSIX path beneath one Project Run.

    Lifecycle paths are persisted as POSIX-relative strings on every platform.
    Both slash styles are accepted when reading older records, but absolute paths,
    drive/UNC prefixes, traversal, alternate data streams and symlink components
    are rejected before the path is used.
    """
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("Run-relative path must be a non-empty string or Path")
    raw = str(value)
    if "\x00" in raw:
        raise ValueError("Run-relative path contains a NUL byte")
    normalized = raw.replace("\\\\", "/").replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError("Run-relative path must not be absolute or contain a Windows drive prefix")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} or ":" in part for part in parts):
        raise ValueError("Run-relative path contains an unsafe path component")

    root = Path(run_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError("Project Run root must be a directory")
    candidate = root
    for part in parts:
        candidate = candidate / part
        if candidate.is_symlink():
            raise ValueError("Run-relative path must not traverse a symlink")
    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("Run-relative path resolves outside its Project Run root") from exc
    return "/".join(parts)


def _sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _resolve_canonical_structure_object_ref(
    data_analysis_api,
    project_root: str | Path,
    object_ref: Mapping[str, Any],
    expected_sha256: str,
    *,
    candidate_id: str,
) -> tuple[dict[str, Any], dict[str, Any], Path]:
    """Resolve and independently read back one exact four-field DataAnalysisArtifact ObjectRef."""
    required_fields = {"object_type", "object_id", "schema_version", "sha256"}
    if not isinstance(object_ref, Mapping) or set(object_ref) != required_fields:
        raise ValueError(
            f"{candidate_id}: Builder handoff must contain the exact canonical four-field ObjectRef"
        )
    ref = dict(object_ref)
    artifact_id = ref.get("object_id")
    artifact_sha = str(ref.get("sha256") or "").lower()
    expected_sha = str(expected_sha256 or "").lower()
    if (
        ref.get("object_type") != "DataAnalysisArtifact"
        or not isinstance(artifact_id, str) or not artifact_id.strip()
        or not isinstance(ref.get("schema_version"), str) or not ref["schema_version"].strip()
        or not re.fullmatch(r"[0-9a-f]{64}", artifact_sha)
        or artifact_sha != expected_sha
    ):
        raise ValueError(
            f"{candidate_id}: canonical ObjectRef identity/schema/SHA does not bind the exact structure bytes"
        )
    read_record = getattr(data_analysis_api, "read_artifact_record", None)
    resolve_path = getattr(data_analysis_api, "resolve_artifact_path", None)
    if not callable(read_record) or not callable(resolve_path):
        raise RuntimeError(
            "Data_analysis read_artifact_record and resolve_artifact_path are required for canonical ObjectRef read-back"
        )
    root = Path(project_root).expanduser().resolve(strict=True)
    record = read_record(str(root), artifact_id)
    if not isinstance(record, Mapping):
        raise TypeError(f"{candidate_id}: Data_analysis Artifact read-back is not a mapping")
    record = dict(record)
    size_bytes = record.get("size_bytes")
    if (
        record.get("artifact_id") != artifact_id
        or record.get("schema_version") != ref["schema_version"]
        or str(record.get("sha256") or "").lower() != artifact_sha
        or isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0
    ):
        raise ValueError(
            f"{candidate_id}: Data_analysis registry record differs from the canonical ObjectRef ID/schema/SHA/size"
        )
    raw_path = Path(resolve_path(str(root), artifact_id)).expanduser()
    if raw_path.is_symlink():
        raise ValueError(f"{candidate_id}: Data_analysis resolver returned a symlink")
    resolved = raw_path.resolve(strict=True)
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{candidate_id}: Data_analysis resolver escaped its project workspace") from exc
    if (
        not resolved.is_file()
        or resolved.stat().st_size != size_bytes
        or _sha256(resolved).lower() != artifact_sha
    ):
        raise ValueError(
            f"{candidate_id}: independently resolved Data_analysis bytes/size do not match the canonical ObjectRef"
        )
    return ref, record, resolved


def _retained_manifest_source(
    manifest: Mapping[str, Any], ingest_outputs: Mapping[str, Any],
) -> tuple[str, Path, str]:
    """Resolve and verify retained source bytes according to the Manifest source type.

    Older Project Runs stored every compiler input under the source_docx key. For
    those existing Owner Intake Runs, accept that legacy path only when its
    basename matches the original TOML file name retained in the Manifest.
    """
    raw_intake = manifest.get("intake_source")
    intake_source = raw_intake if isinstance(raw_intake, Mapping) else {}
    raw_document = manifest.get("source_document")
    source_document = raw_document if isinstance(raw_document, Mapping) else {}
    source_type = (
        str(intake_source.get("source_type") or "owner_intake")
        if intake_source else "document"
    )

    if source_type == "owner_intake":
        if intake_source.get("source_type") != "owner_intake":
            raise ValueError("Manifest.intake_source.source_type must be owner_intake")
        expected_sha = str(intake_source.get("sha256") or "").lower()
        file_name = intake_source.get("file_name")
        if not isinstance(file_name, str) or not file_name.strip():
            raise ValueError("Manifest.intake_source.file_name is missing or invalid")
        manifest_file_name = source_document.get("file_name")
        if manifest_file_name is not None and manifest_file_name != file_name:
            raise ValueError("Manifest source_document file name does not match Manifest.intake_source.file_name")
        source_value = ingest_outputs.get("source_intake")
        if not isinstance(source_value, str) or not source_value.strip():
            legacy_value = ingest_outputs.get("source_docx")
            if (isinstance(legacy_value, str) and legacy_value.strip()
                    and (not isinstance(file_name, str) or Path(legacy_value).name == file_name)):
                source_value = legacy_value
        label = "Owner Intake TOML"
        manifest_source_sha = str(source_document.get("sha256") or "").lower()
        if not manifest_source_sha or manifest_source_sha != expected_sha:
            raise ValueError("Manifest source_document SHA does not match the retained Owner Intake TOML SHA")
        if isinstance(file_name, str) and file_name and Path(str(source_value or "")).name != file_name:
            raise ValueError("retained Owner Intake TOML file name does not match Manifest.intake_source.file_name")
    elif source_type == "document":
        expected_sha = str(source_document.get("sha256") or "").lower()
        source_value = ingest_outputs.get("source_docx")
        label = "Frozen DOCX"
    elif source_type == "user_statement":
        expected_sha = str(source_document.get("sha256") or "").lower()
        source_value = ingest_outputs.get("source_user_text")
        label = "User text statement"
        if source_document.get("source_type") != "user_statement":
            raise ValueError("Manifest.source_document.source_type must be user_statement")
        provenance = manifest.get("user_request_provenance")
        if not isinstance(provenance, Mapping) or str(provenance.get("content_sha256") or "").lower() != expected_sha:
            raise ValueError("user-request provenance digest does not match the retained source SHA-256")
    else:
        raise ValueError(f"unsupported retained Project Run source_type: {source_type}")

    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise ValueError(f"Manifest {label} SHA-256 is missing or invalid")
    stage_sha = str(ingest_outputs.get("source_sha256") or "").lower()
    if stage_sha != expected_sha:
        raise ValueError(f"retained {label} SHA-256 does not match the Project Run source-ingest record")
    if not isinstance(source_value, str) or not source_value.strip():
        raise ValueError(f"Project Run has no retained {label} source path")
    source_path = Path(source_value).expanduser().resolve(strict=True)
    actual_sha = _sha256(source_path).lower()
    if actual_sha != expected_sha:
        raise ValueError(f"retained {label} bytes do not match the Manifest source SHA-256")
    return source_type, source_path, actual_sha




def _adapt_model_recipe_dag_candidate_outputs(
    dag_result: Mapping[str, Any],
    *,
    recipe: Mapping[str, Any],
    output_dir: str | Path,
) -> dict:
    """Adapt only real typed structure outputs; never relabel a review-package JSON as a structure."""
    from .scientific_planning.bundle import canonical_sha256

    if dag_result.get("status") != "CANDIDATES_READY_FOR_REVIEW":
        raise ValueError("only a CANDIDATES_READY_FOR_REVIEW DAG result can enter candidate handoff")
    raw_candidates = dag_result.get("candidate_structures")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        raise ValueError("DAG result has no candidate_structures array")

    root = Path(output_dir).expanduser().resolve(strict=True)
    refs = list(recipe.get("input_artifact_refs") or []) + list(recipe.get("source_artifact_refs") or [])
    refs_by_id: dict[str, dict[str, Any]] = {}
    for ref in refs:
        if not isinstance(ref, Mapping):
            raise ValueError("ModelRecipe Artifact ObjectRef is malformed")
        artifact_id = str(ref.get("object_id") or "")
        digest = str(ref.get("sha256") or "").lower()
        if not artifact_id or ref.get("object_type") != "DataAnalysisArtifact" or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("ModelRecipe parent must be a SHA-bound DataAnalysisArtifact ObjectRef")
        if artifact_id in refs_by_id and refs_by_id[artifact_id] != dict(ref):
            raise ValueError(f"conflicting ModelRecipe Artifact references for {artifact_id!r}")
        refs_by_id[artifact_id] = dict(ref)

    steps = recipe.get("construction_steps")
    if not isinstance(steps, list):
        raise ValueError("ModelRecipe construction_steps are missing")
    steps_by_id = {
        str(step.get("step_id")): dict(step)
        for step in steps if isinstance(step, Mapping) and step.get("step_id")
    }
    composition = recipe.get("composition")
    if not isinstance(composition, Mapping) or not composition:
        raise ValueError("ModelRecipe has no explicit composition to verify against the structure read-back")
    normalized_composition = {}
    for element, count in composition.items():
        if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
            raise ValueError(f"ModelRecipe composition count for {element!r} is not a positive integer")
        normalized_composition[str(element)] = count
    expected_atom_count = sum(normalized_composition.values())

    coordination_route = str(recipe.get("model_type") or "").upper() == "COORDINATION_COMPLEX"
    topology = recipe.get("topology")
    if not coordination_route and (
        not isinstance(topology, Mapping) or not isinstance(topology.get("bonds"), list)
    ):
        raise ValueError("ModelRecipe has no explicit atom-indexed topology bond list for candidate review")

    expected_validators = (
        {"validate_coordination_complex_build"}
        if coordination_route
        else {"validate_candidate_geometry", "validate_candidate_topology"}
    )
    adapted = []
    seen_ids = set()
    for index, raw in enumerate(raw_candidates):
        if not isinstance(raw, Mapping):
            raise ValueError(f"candidate_structures[{index}] is not a typed output record")
        candidate_id = str(raw.get("candidate_id") or "")
        if not candidate_id or candidate_id in seen_ids:
            raise ValueError("typed DAG candidate output is missing a unique candidate_id")
        seen_ids.add(candidate_id)
        if str(raw.get("candidate_state") or "").upper() not in {"CANDIDATE", "VALIDATED_CANDIDATE", "REVIEW_READY"}:
            raise ValueError(f"{candidate_id}: typed output is not an unapproved review candidate")
        if raw.get("data_type") != "structure_candidate":
            raise ValueError(
                f"{candidate_id}: DAG output data_type={raw.get('data_type')!r} is not an atomic structure_candidate; "
                "review-candidate package JSON cannot be registered as a structure Artifact"
            )
        format_id = str(raw.get("format_id") or "")
        if not format_id or "json" in format_id.casefold():
            raise ValueError(f"{candidate_id}: typed output format is not a direct structure format")
        raw_path = Path(str(raw.get("path") or "")).expanduser()
        if not raw_path.is_file() or raw_path.is_symlink():
            raise ValueError(f"{candidate_id}: typed candidate path is not a regular non-symlink structure file")
        path = raw_path.resolve(strict=True)
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"{candidate_id}: typed candidate structure is outside the declared DAG output directory") from exc
        structure_sha = _sha256(path).lower()
        if not re.fullmatch(r"[0-9a-f]{64}", str(raw.get("sha256") or "").lower()) or structure_sha != str(raw.get("sha256")).lower():
            raise ValueError(f"{candidate_id}: typed candidate structure bytes do not match its output SHA-256")

        validation = raw.get("validation")
        if not isinstance(validation, Mapping) or validation.get("status") != "PASS":
            raise ValueError(f"{candidate_id}: DAG output validation is not PASS")
        provenance = raw.get("provenance")
        if not isinstance(provenance, Mapping):
            raise ValueError(f"{candidate_id}: DAG output provenance is missing")
        step_id = str(provenance.get("step_id") or "")
        step = steps_by_id.get(step_id)
        if step is None or str(step.get("operation_id") or "") != str(provenance.get("operation_id") or ""):
            raise ValueError(f"{candidate_id}: output provenance does not resolve to one exact ModelRecipe step")
        parameters = dict(step.get("parameters") or {})
        if canonical_sha256(parameters) != str(provenance.get("parameters_sha256") or ""):
            raise ValueError(f"{candidate_id}: step parameter fingerprint differs from the immutable ModelRecipe")
        operation_version = str(provenance.get("operation_version") or "")
        provider_id = str(provenance.get("provider_id") or "")
        if not provider_id or not operation_version:
            raise ValueError(f"{candidate_id}: registered provider/operation version provenance is incomplete")

        independent_reports = raw.get("independent_validation_reports")
        if not isinstance(independent_reports, list):
            raise ValueError(f"{candidate_id}: independent_validation_reports is missing")
        reports_by_id = {}
        report_source_ids = None
        builder_request_ids = set()
        candidate_definition_hashes = set()
        for report in independent_reports:
            if not isinstance(report, Mapping):
                raise ValueError(f"{candidate_id}: independent validator receipt is not an object")
            validator_id = str(report.get("validator_id") or "")
            if validator_id not in expected_validators or validator_id in reports_by_id:
                continue
            if report.get("status") != "PASS" or str(report.get("candidate_id") or "") != candidate_id:
                raise ValueError(f"{candidate_id}: {validator_id} did not PASS this exact candidate")
            if str((report.get("output_sha256s") or {}).get("builder_structure") or "").lower() != structure_sha:
                raise ValueError(f"{candidate_id}: {validator_id} did not validate the exact structure output bytes")
            source_ids = sorted({
                str(value) for value in (report.get("input_ids") or {}).get("source_artifact_ids", []) if str(value)
            })
            if not source_ids:
                raise ValueError(f"{candidate_id}: {validator_id} report has no source Artifact lineage")
            if report_source_ids is None:
                report_source_ids = source_ids
            elif report_source_ids != source_ids:
                raise ValueError(f"{candidate_id}: Geometry and Topology reports have different source Artifact lineage")
            request_id = str(report.get("builder_request_id") or "")
            candidate_sha = str((report.get("input_sha256s") or {}).get("candidate") or "").lower()
            if not request_id or not re.fullmatch(r"[0-9a-f]{64}", candidate_sha):
                raise ValueError(f"{candidate_id}: {validator_id} report does not pin the Builder request/candidate definition")
            builder_request_ids.add(request_id)
            candidate_definition_hashes.add(candidate_sha)
            reports_by_id[validator_id] = dict(report)
        if set(reports_by_id) != expected_validators:
            requirement = (
                "the composite coordination topology/geometry/steric/charge/stoichiometry PASS report"
                if coordination_route else
                "both independent Geometry and Topology PASS reports"
            )
            raise ValueError(f"{candidate_id}: {requirement} is required")
        if len(builder_request_ids) != 1 or len(candidate_definition_hashes) != 1:
            raise ValueError(f"{candidate_id}: independent validation reports do not share candidate/Builder identity")
        source_ids = report_source_ids or []
        missing_parents = sorted(set(source_ids) - set(refs_by_id))
        if missing_parents:
            raise ValueError(f"{candidate_id}: validator reports reference ModelRecipe parents that are not declared: {missing_parents}")
        source_artifacts = [
            {"artifact_id": artifact_id, "sha256": refs_by_id[artifact_id]["sha256"],
             "object_type": "DataAnalysisArtifact"}
            for artifact_id in source_ids
        ]
        topology_path_value = raw.get("topology_path")
        if coordination_route:
            if not isinstance(topology_path_value, str) or not topology_path_value:
                raise ValueError(f"{candidate_id}: coordination candidate requires its explicit typed topology sidecar.")
            topology_path = Path(topology_path_value).expanduser()
            if topology_path.is_symlink() or not topology_path.is_file():
                raise ValueError(f"{candidate_id}: coordination topology sidecar must be a regular non-symlink file.")
            topology_path = topology_path.resolve(strict=True)
            try:
                topology_path.relative_to(root)
            except ValueError as exc:
                raise ValueError(f"{candidate_id}: coordination topology sidecar escaped the DAG output directory.") from exc
            topology = _load_json(topology_path)
            if not isinstance(topology, Mapping) or not isinstance(topology.get("bonds"), list):
                raise ValueError(f"{candidate_id}: coordination review topology must contain an explicit atom-indexed bonds list.")
            for bond in topology["bonds"]:
                if (
                    not isinstance(bond, Mapping)
                    or not str(bond.get("atom1") or "")
                    or not str(bond.get("atom2") or "")
                    or str(bond.get("atom1")) == str(bond.get("atom2"))
                ):
                    raise ValueError(f"{candidate_id}: coordination review topology contains an invalid atom edge.")
            topology_path_value = str(topology_path)
        else:
            topology_path = Path(str(topology_path_value or "")).expanduser() if topology_path_value else None
            if topology_path is not None:
                topology_path = topology_path.resolve(strict=True)
                try:
                    topology_path.relative_to(root)
                except ValueError as exc:
                    raise ValueError(f"{candidate_id}: topology sidecar escaped the DAG output directory.") from exc
                topology = _load_json(topology_path)
            else:
                topology = deepcopy(dict(recipe.get("topology") or {}))
        adapted.append({
            "candidate_id": candidate_id,
            "path": str(path),
            "sha256": structure_sha,
            "format_id": format_id,
            "builder_id": provider_id,
            "builder_version": operation_version,
            "parameters": parameters,
            "random_seed": parameters.get("random_seed"),
            "source_artifacts": source_artifacts,
            "validation": dict(validation),
            "atom_count": expected_atom_count,
            "composition": normalized_composition,
            "topology": deepcopy(dict(topology)),
            "topology_path": topology_path_value,
            "coordination": deepcopy(raw.get("coordination") or []),
            "independent_validation_reports": [
                reports_by_id[validator_id] for validator_id in sorted(expected_validators)
            ],
            "candidate_sha256": next(iter(candidate_definition_hashes)),
            "builder_request_id": next(iter(builder_request_ids)),
            "builder_request": {"request_id": next(iter(builder_request_ids))},
            "data_analysis_artifact_ref": deepcopy(raw.get("data_analysis_artifact_ref") or validation.get("data_analysis_artifact_ref")),
            "dag_output_id": raw.get("output_id"),
            "dag_output_provenance": deepcopy(dict(provenance)),
        })

    if not adapted:
        raise ValueError("typed ModelRecipe DAG produced no structure-backed candidates")
    return {
        "status": "STRUCTURES_BUILT",
        "candidate_structures": adapted,
        "provenance": {
            **dict(dag_result.get("provenance") or {}),
            "dag_dispatcher_status": "CANDIDATES_READY_FOR_REVIEW",
            "dag_step_receipts": deepcopy(dag_result.get("step_receipts") or []),
            "dag_step_states": deepcopy(dag_result.get("step_states") or {}),
            "dag_raw_candidate_structures": deepcopy(raw_candidates),
            "scientific_approval": False,
        },
        "diagnostics": deepcopy(dag_result.get("diagnostics") or []),
    }


def _build_model_recipe_external_inputs(
    recipe: Mapping[str, Any],
    *,
    project_run_id: str,
    manifest: Mapping[str, Any],
    ingest_outputs: Mapping[str, Any],
    evidence_review_outputs: Mapping[str, Any],
    planning_input: Mapping[str, Any],
    data_analysis_api,
    data_analysis_project_root: str | Path | None,
) -> dict[str, dict[str, Any]]:
    """Resolve the exact #170 DAG external EvidenceRef and Data_analysis inputs for one Run."""
    if recipe.get("schema_version") != "1.1.0":
        raise ValueError("typed DAG external inputs are only built for ModelRecipe 1.1.0")
    if str(recipe.get("project_run_id") or "") != project_run_id:
        raise ValueError("ModelRecipe project_run_id does not match the executing Project Run")
    project = planning_input.get("project") if isinstance(planning_input.get("project"), Mapping) else {}
    if str(project.get("project_run_id") or "") != project_run_id:
        raise ValueError("Manifest Planning Input belongs to a different Project Run")

    source_type, source_path, source_sha = _retained_manifest_source(manifest, ingest_outputs)
    reviewed_type = str(evidence_review_outputs.get("evidence_review_source_type") or "")
    reviewed_sha = str(evidence_review_outputs.get("evidence_review_source_sha256") or "").lower()
    if reviewed_type != source_type or reviewed_sha != source_sha:
        raise ValueError("completed Evidence Review does not pin the same retained source type/SHA as this Run")

    raw_evidence_refs = recipe.get("source_evidence_refs")
    if not isinstance(raw_evidence_refs, list):
        raise ValueError("ModelRecipe source_evidence_refs must be an array")
    evidence_by_id: dict[str, dict[str, Any]] = {}
    for ref in raw_evidence_refs:
        if not isinstance(ref, Mapping):
            raise ValueError("ModelRecipe source_evidence_refs contains a malformed EvidenceRef")
        evidence_id = str(ref.get("evidence_id") or "")
        if not evidence_id:
            raise ValueError("ModelRecipe EvidenceRef has no evidence_id")
        if evidence_id in evidence_by_id and evidence_by_id[evidence_id] != dict(ref):
            raise ValueError(f"ModelRecipe EvidenceRef ID {evidence_id!r} is ambiguous")
        evidence_by_id[evidence_id] = dict(ref)

    raw_planning_refs = planning_input.get("evidence_refs")
    if not isinstance(raw_planning_refs, list):
        raise ValueError("same-Run Manifest Planning Input has no EvidenceRef array")
    planning_evidence_by_id = {
        str(ref.get("evidence_id")): dict(ref)
        for ref in raw_planning_refs
        if isinstance(ref, Mapping) and ref.get("evidence_id")
    }

    artifact_by_id: dict[str, dict[str, Any]] = {}
    for key in ("input_artifact_refs", "source_artifact_refs"):
        values = recipe.get(key) or []
        if not isinstance(values, list):
            raise ValueError(f"ModelRecipe {key} must be an array")
        for ref in values:
            if not isinstance(ref, Mapping):
                raise ValueError(f"ModelRecipe {key} contains a malformed ObjectRef")
            artifact_id = str(ref.get("object_id") or "")
            if not artifact_id:
                raise ValueError(f"ModelRecipe {key} contains an ObjectRef without object_id")
            if ref.get("object_type") != "DataAnalysisArtifact":
                raise ValueError(f"ModelRecipe Artifact {artifact_id!r} is not a DataAnalysisArtifact ObjectRef")
            if artifact_id in artifact_by_id and artifact_by_id[artifact_id] != dict(ref):
                raise ValueError(f"conflicting ModelRecipe Artifact ObjectRefs share object_id {artifact_id!r}")
            artifact_by_id[artifact_id] = dict(ref)

    bindings: dict[tuple[str, str], dict[str, Any]] = {}
    steps = recipe.get("construction_steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("ModelRecipe 1.1.0 requires a non-empty construction_steps array")
    for step in steps:
        if not isinstance(step, Mapping):
            raise ValueError("ModelRecipe construction_steps contains a malformed step")
        input_bindings = step.get("input_bindings") or []
        if not isinstance(input_bindings, list):
            raise ValueError(f"{step.get('step_id')}: input_bindings must be an array")
        for binding in input_bindings:
            if not isinstance(binding, Mapping):
                raise ValueError(f"{step.get('step_id')}: input binding must be an object")
            kind = str(binding.get("source_kind") or "")
            if kind not in {"MANIFEST_EVIDENCE", "DATA_ANALYSIS_ARTIFACT"}:
                continue
            source_ref = str(binding.get("source_ref") or "")
            if not source_ref:
                raise ValueError(f"{step.get('step_id')}: external input source_ref is missing")
            key = (kind, source_ref)
            contract = {
                "data_type": str(binding.get("data_type") or ""),
                "format_id": str(binding.get("expected_format_id") or ""),
                "schema_version": binding.get("expected_schema_version"),
                "expected_sha256": str(binding.get("expected_sha256") or "").lower(),
            }
            if not contract["data_type"] or not contract["format_id"]:
                raise ValueError(f"{step.get('step_id')}: external input requires declared data_type and expected_format_id")
            if key in bindings and bindings[key] != contract:
                raise ValueError(f"external source {source_ref!r} has conflicting DAG input contracts")
            bindings[key] = contract

    external_inputs: dict[str, dict[str, Any]] = {}
    for (kind, source_ref), contract in bindings.items():
        if kind == "MANIFEST_EVIDENCE":
            ref = evidence_by_id.get(source_ref)
            planning_ref = planning_evidence_by_id.get(source_ref)
            if ref is None or planning_ref is None or ref != planning_ref:
                raise ValueError(f"Manifest EvidenceRef {source_ref!r} is not present unchanged in both the ModelRecipe and same-Run Planning Input")
            if (str(ref.get("source_type") or "") != source_type
                    or str(ref.get("source_sha256") or "").lower() != source_sha
                    or not isinstance(ref.get("locator"), Mapping)
                    or not ref["locator"].get("kind") or ref["locator"].get("value") in (None, "")):
                raise ValueError(f"Manifest EvidenceRef {source_ref!r} does not pin the exact retained {source_type} source and a usable locator")
            if contract["expected_sha256"] and contract["expected_sha256"] != source_sha:
                raise ValueError(f"Manifest EvidenceRef {source_ref!r} differs from the DAG's expected source SHA-256")
            external_inputs[source_ref] = {
                "verified": True,
                "evidence_id": source_ref,
                "project_run_id": project_run_id,
                "source_type": source_type,
                "source_uri": str(ref.get("source_uri") or source_path.name),
                "source_sha256": source_sha,
                "sha256": source_sha,
                "locator": deepcopy(dict(ref["locator"])),
                "path": str(source_path),
                "data_type": contract["data_type"],
                "format_id": contract["format_id"],
                "schema_version": str(contract["schema_version"] or "1.0.0"),
            }
            continue

        ref = artifact_by_id.get(source_ref)
        if ref is None:
            raise ValueError(f"Data_analysis Artifact {source_ref!r} is not declared in this Run's ModelRecipe")
        artifact_sha = str(ref.get("sha256") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", artifact_sha):
            raise ValueError(f"Data_analysis Artifact {source_ref!r} has no valid SHA-256")
        if contract["expected_sha256"] and contract["expected_sha256"] != artifact_sha:
            raise ValueError(f"Data_analysis Artifact {source_ref!r} differs from the DAG's expected SHA-256")
        ref_run = str(ref.get("project_run_id") or "")
        if ref_run and ref_run != project_run_id:
            raise ValueError(f"Data_analysis Artifact {source_ref!r} is explicitly owned by another Project Run")
        if data_analysis_project_root is None:
            raise ValueError("the existing Data_analysis project root is required to resolve ModelRecipe Artifact inputs")
        if not callable(getattr(data_analysis_api, "resolve_artifact_path", None)):
            raise ValueError("Data_analysis resolve_artifact_path API is required for ModelRecipe Artifact inputs")
        artifact_root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        raw_path = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), source_ref)).expanduser()
        if raw_path.is_symlink():
            raise ValueError(f"Data_analysis Artifact {source_ref!r} resolved to a symlink")
        artifact_path = raw_path.resolve(strict=True)
        if not artifact_path.is_file() or _sha256(artifact_path).lower() != artifact_sha:
            raise ValueError(f"Data_analysis Artifact {source_ref!r} bytes do not match the immutable ModelRecipe ObjectRef SHA")
        external_inputs[source_ref] = {
            "verified": True,
            "artifact_id": source_ref,
            "object_type": "DataAnalysisArtifact",
            "project_run_id": project_run_id,
            "sha256": artifact_sha,
            "path": str(artifact_path),
            "uri": artifact_path.as_uri(),
            "artifact_schema_version": str(ref.get("schema_version") or ""),
            "artifact_format_id": ref.get("format_id"),
            "data_type": contract["data_type"],
            "format_id": contract["format_id"],
            "schema_version": str(contract["schema_version"] or ref.get("schema_version") or "1.0.0"),
        }

    return external_inputs


def _write_json(path: str | Path, payload: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                      encoding="utf-8")
    return target


def _build_candidate_validation_receipt(
    *,
    project_id: str,
    project_run_id: str,
    run_root: str | Path,
    candidate_id: str,
    artifact_id: str,
    structure_path: str | Path,
    structure_sha256: str,
    candidate_sha256: str,
    builder_request_id: str,
    source_artifact_ids: Sequence[str],
    independent_validation_reports: Sequence[Mapping[str, Any]],
    manifest_sha256: str,
    structure_inventory_sha256: str,
    structure_selection_sha256: str,
    model_recipe_id: str,
    model_recipe_sha256: str,
    receipt_path: str | Path,
    target_id: str | None = None,
    model_type: str = "",
) -> dict:
    """Re-open independent structure-validation reports and bind them to one Run/Artifact."""
    from .scientific_planning.bundle import canonical_sha256

    root = Path(run_root).expanduser().resolve(strict=True)
    raw_structure = Path(structure_path).expanduser()
    if raw_structure.is_symlink():
        raise ValueError("candidate structure must not be a symlink")
    structure = raw_structure.resolve(strict=True)
    if not structure.is_file():
        raise ValueError("candidate structure must be a regular non-symlink file")
    actual_structure_sha = _sha256(structure).lower()
    expected_structure_sha = str(structure_sha256 or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_structure_sha) or actual_structure_sha != expected_structure_sha:
        raise ValueError("registered candidate Artifact bytes do not match the expected structure SHA-256")

    required_context = {
        "manifest_sha256": manifest_sha256,
        "structure_inventory_sha256": structure_inventory_sha256,
        "structure_selection_sha256": structure_selection_sha256,
        "model_recipe_sha256": model_recipe_sha256,
    }
    for name, digest in required_context.items():
        if not re.fullmatch(r"[0-9a-f]{64}", str(digest or "").lower()):
            raise ValueError(f"{name} is missing or not a SHA-256 digest")
    if not project_id or not project_run_id or not candidate_id or not artifact_id or not model_recipe_id:
        raise ValueError("Project, Run, candidate, Artifact and ModelRecipe identities are required")

    expected_candidate_sha = str(candidate_sha256 or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_candidate_sha):
        raise ValueError("registered candidate definition SHA-256 is missing or malformed")
    expected_builder_request_id = str(builder_request_id or "").strip()
    if not expected_builder_request_id:
        raise ValueError("registered candidate Builder request ID is missing")
    source_ids = sorted({str(value) for value in source_artifact_ids if str(value)})
    if not source_ids:
        raise ValueError("independent validation requires at least one resolved source Artifact ID")
    if not isinstance(independent_validation_reports, Sequence) or isinstance(independent_validation_reports, (str, bytes)):
        raise ValueError("independent_validation_reports must be an array of immutable report receipts")

    expected_validators = (
        {"validate_coordination_complex_build"}
        if str(model_type or "").upper() == "COORDINATION_COMPLEX"
        else {"validate_candidate_geometry", "validate_candidate_topology"}
    )
    seen: dict[str, dict[str, Any]] = {}
    candidate_hashes: set[str] = set()
    builder_request_ids: set[str] = set()
    for raw_receipt in independent_validation_reports:
        if not isinstance(raw_receipt, Mapping):
            raise ValueError("independent validation report receipt must be an object")
        validator_id = str(raw_receipt.get("validator_id") or "")
        if validator_id not in expected_validators:
            continue
        if validator_id in seen:
            raise ValueError(f"duplicate independent validation report: {validator_id}")
        if raw_receipt.get("status") != "PASS":
            raise ValueError(f"{validator_id} did not return PASS")
        report_path_value = raw_receipt.get("report_path")
        report_file_sha = str(raw_receipt.get("report_file_sha256") or "").lower()
        report_id = str(raw_receipt.get("report_id") or "")
        output_report_sha = str(raw_receipt.get("output_report_sha256") or "").lower()
        if not isinstance(report_path_value, str) or not report_path_value.strip():
            raise ValueError(f"{validator_id} report_path is missing")
        if not re.fullmatch(r"[0-9a-f]{64}", report_file_sha):
            raise ValueError(f"{validator_id} report_file_sha256 is missing or malformed")
        if not report_id or not re.fullmatch(r"[0-9a-f]{64}", output_report_sha):
            raise ValueError(f"{validator_id} immutable report identity/digest is missing")

        raw_report_path = Path(report_path_value).expanduser()
        if raw_report_path.is_symlink():
            raise ValueError(f"{validator_id} report must not be a symlink")
        report_path = raw_report_path.resolve(strict=True)
        if not report_path.is_file():
            raise ValueError(f"{validator_id} report must be a regular non-symlink file")
        try:
            report_path.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"{validator_id} report is outside this Project Run; cross-Run report reuse is prohibited") from exc
        report_bytes = report_path.read_bytes()
        actual_report_file_sha = hashlib.sha256(report_bytes).hexdigest()
        if actual_report_file_sha != report_file_sha:
            raise ValueError(f"{validator_id} report file SHA-256 mismatch")
        try:
            report = json.loads(report_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"{validator_id} report is not valid UTF-8 JSON") from exc
        if not isinstance(report, Mapping):
            raise ValueError(f"{validator_id} report file must contain a JSON object")
        if report.get("schema_version") != "StructureValidationReport/1.0.0":
            raise ValueError(f"{validator_id} report schema version is unsupported")
        if report.get("validator_id") != validator_id or report.get("operation_id") != validator_id:
            raise ValueError(f"{validator_id} report identity does not match its receipt")
        if report.get("status") != "PASS":
            raise ValueError(f"{validator_id} persisted report does not have PASS status")
        if report.get("report_id") != report_id:
            raise ValueError(f"{validator_id} report_id does not match the immutable report file")
        report_body = dict(report)
        report_body.pop("output_report_sha256", None)
        if canonical_sha256(report_body) != output_report_sha:
            raise ValueError(f"{validator_id} output_report_sha256 does not match report content")
        report_identity_body = dict(report)
        report_identity_body.pop("report_id", None)
        report_identity_body.pop("output_report_sha256", None)
        expected_report_id = "validation-report-" + canonical_sha256(report_identity_body)[:24]
        if expected_report_id != report_id:
            raise ValueError(f"{validator_id} report_id does not match canonical report identity")

        if str(raw_receipt.get("candidate_id") or "") != candidate_id:
            raise ValueError(f"{validator_id} receipt belongs to a different candidate")
        if str(report.get("candidate_id") or "") != candidate_id:
            raise ValueError(f"{validator_id} persisted report belongs to a different candidate")
        input_ids = report.get("input_ids") if isinstance(report.get("input_ids"), Mapping) else {}
        provenance = report.get("provenance") if isinstance(report.get("provenance"), Mapping) else {}
        report_source_ids = sorted({str(x) for x in input_ids.get("source_artifact_ids", []) if str(x)})
        provenance_source_ids = sorted({str(x) for x in provenance.get("source_artifact_ids", []) if str(x)})
        if report_source_ids != source_ids or provenance_source_ids != source_ids:
            raise ValueError(f"{validator_id} report source Artifact IDs do not match this candidate's registered parents")
        if str(input_ids.get("candidate_id") or "") != candidate_id or str(provenance.get("candidate_id") or "") != candidate_id:
            raise ValueError(f"{validator_id} report candidate lineage is incomplete")
        observed_builder_request_id = str(report.get("builder_request_id") or "")
        if (not observed_builder_request_id
                or str(input_ids.get("builder_request_id") or "") != observed_builder_request_id
                or str(provenance.get("builder_request_id") or "") != observed_builder_request_id):
            raise ValueError(f"{validator_id} report has incomplete or conflicting Builder request lineage")
        if observed_builder_request_id != expected_builder_request_id:
            raise ValueError(f"{validator_id} report Builder request ID differs from the registered candidate")
        input_hashes = report.get("input_sha256s") if isinstance(report.get("input_sha256s"), Mapping) else {}
        observed_candidate_sha = str(input_hashes.get("candidate") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", observed_candidate_sha):
            raise ValueError(f"{validator_id} report does not pin the candidate definition SHA-256")
        if observed_candidate_sha != expected_candidate_sha:
            raise ValueError(f"{validator_id} report candidate definition SHA-256 differs from the registered candidate")
        output_hashes = report.get("output_sha256s") if isinstance(report.get("output_sha256s"), Mapping) else {}
        if str(output_hashes.get("builder_structure") or "").lower() != expected_structure_sha:
            raise ValueError(f"{validator_id} report is not bound to the exact registered candidate Artifact bytes")

        candidate_hashes.add(observed_candidate_sha)
        builder_request_ids.add(observed_builder_request_id)
        seen[validator_id] = {
            "validator_id": validator_id,
            "status": "PASS",
            "candidate_id": candidate_id,
            "report_path": str(report_path),
            "report_file_sha256": actual_report_file_sha,
            "report_id": report_id,
            "output_report_sha256": output_report_sha,
            "candidate_sha256": observed_candidate_sha,
            "builder_request_id": observed_builder_request_id,
            "builder_structure_sha256": expected_structure_sha,
            "source_artifact_ids": source_ids,
        }

    if set(seen) != expected_validators:
        missing = sorted(expected_validators - set(seen))
        requirement = (
            "the composite coordination topology/geometry/steric/charge/stoichiometry PASS report"
            if str(model_type or "").upper() == "COORDINATION_COMPLEX"
            else "both independent Geometry and Topology PASS reports"
        )
        raise ValueError(requirement + " is required; missing: " + ", ".join(missing))
    if len(candidate_hashes) != 1 or len(builder_request_ids) != 1:
        raise ValueError("independent validation reports do not describe the same candidate definition and Builder request")

    payload = {
        "schema_version": "ProjectCandidateValidationReceipt/1.0.0",
        "project_id": project_id,
        "project_run_id": project_run_id,
        "manifest_sha256": str(manifest_sha256).lower(),
        "structure_inventory_sha256": str(structure_inventory_sha256).lower(),
        "structure_selection_sha256": str(structure_selection_sha256).lower(),
        "model_recipe_id": model_recipe_id,
        "model_recipe_sha256": str(model_recipe_sha256).lower(),
        "target_id": str(target_id) if target_id else None,
        "candidate_id": candidate_id,
        "artifact_id": artifact_id,
        "candidate_artifact_sha256": expected_structure_sha,
        "source_artifact_ids": source_ids,
        "candidate_definition_sha256": next(iter(candidate_hashes)),
        "builder_request_id": next(iter(builder_request_ids)),
        "validator_reports": [seen[key] for key in sorted(expected_validators)],
        "status": "PASS",
    }
    payload["receipt_sha256"] = canonical_sha256(payload)

    destination = Path(receipt_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if destination.is_symlink():
        raise FileExistsError("candidate validation receipt path must not be a symlink")
    if destination.exists():
        if destination.read_text(encoding="utf-8") != serialized:
            raise FileExistsError("candidate validation receipt already exists with different content")
    else:
        destination.write_text(serialized, encoding="utf-8")
        destination.chmod(0o444)
    payload["receipt_path"] = str(destination.resolve())
    payload["receipt_file_sha256"] = _sha256(destination)
    return payload


def _load_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _stage_status(lifecycle: ProjectLifecycle, run_id: str, stage: str) -> str:
    return str(lifecycle.stage(run_id, stage)["status"])


def _current_pipeline_git_commit() -> str:
    """Return the exact checked-out Pipeline commit used to create the Project Run."""
    repository_root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        ["git", "-C", str(repository_root), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    )
    value = result.stdout.strip().lower()
    if len(value) not in {40, 64} or any(ch not in "0123456789abcdef" for ch in value):
        raise RuntimeError("could not establish a valid Pipeline Git commit for Run provenance")
    return value


def _validate_manifest_schema(manifest: Mapping[str, Any], *, label: str) -> None:
    schema_path = Path(__file__).resolve().parents[1] / "schemas" / "project_manifest.schema.json"
    try:
        import jsonschema
    except ImportError as exc:
        raise RuntimeError("jsonschema is required to validate a resolved Project Manifest") from exc
    schema = _load_json(schema_path)
    errors = sorted(
        jsonschema.Draft202012Validator(schema).iter_errors(dict(manifest)),
        key=lambda item: list(map(str, item.absolute_path)),
    )
    if errors:
        first = errors[0]
        location = ".".join(str(item) for item in first.absolute_path) or "<root>"
        raise ValueError(
            f"{label} does not satisfy project_manifest.schema.json at {location}: {first.message}"
        )


def _load_json_mapping(path: str | Path, *, label: str) -> dict:
    source = Path(path).expanduser().resolve(strict=True)
    try:
        value = json.loads(source.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} is not valid UTF-8 JSON: {source}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object: {source}")
    return value


class _RegisteredMockAdapter:
    """Decorates the existing Mock controller adapter with Data_analysis Artifact registration."""
    execution_mode = "mock"

    def __init__(self, delegate, data_analysis_api, project_root: Path,
                 approved_artifact_id: str, approved_structure_path: Path):
        self.delegate = delegate
        self.api = data_analysis_api
        self.root = project_root
        self.approved_artifact_id = approved_artifact_id
        self.approved_structure_path = approved_structure_path

    def preflight(self, task):
        return self.delegate.preflight(task)

    def execute(self, task, existing_job_id=None):
        result = self.delegate.execute(task, existing_job_id=existing_job_id)
        if result.status != "COMPLETED":
            return result
        if task.get("operation") == "cp2k.geo_opt":
            from .scientific_planning.engines import evaluate_qc
            evidence = {
                "output_files_complete": bool(result.output_artifacts),
                "artifact_hashes_verified": all(len(str(x.get("sha256", ""))) == 64 for x in result.output_artifacts),
                "program_normal_termination": result.scheduler_state == "COMPLETED",
                "scheduler_completed": result.scheduler_state == "COMPLETED" and result.application_exit_code == 0,
                "technical_convergence": result.converged is True,
                "all_optimizer_criteria_met": result.converged is True,
                "numerical_values_finite": True,
                "structural_anomalies_absent": True,
                "atom_count_and_identity_preserved": True,
                "cell_constraints_preserved": True,
            }
            qc_result = evaluate_qc("geo_opt", evidence)
            mock_qc = {
                "agent_a_qc": qc_result,
                "qc_evidence_mode": "MOCK_ADAPTER_SYNTHETIC_EVIDENCE_NOT_SCIENTIFIC_VALIDATION",
                "scientific_conclusion_status": "REQUIRES_SCIENTIFIC_REVIEW",
                "user_acceptance_status": "WAITING_FOR_USER_ACCEPTANCE",
            }
            result = replace(result, converged=(result.converged is True and
                                                 qc_result.get("technical_qc_status") == "TECHNICAL_QC_PASSED"),
                             qc={**dict(result.qc), **mock_qc})
        if task.get("operation") != "cp2k.geo_opt":
            return result
        # Mock output bytes are explicitly copied from the approved input; they do
        # not claim a geometry optimization. They still exercise Artifact custody/SHA.
        output_dir = self.root / "mock_execution_outputs"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / f"{task['task_id']}-optimized.extxyz"
        if output_path.exists():
            if _sha256(output_path) != _sha256(self.approved_structure_path):
                raise ValueError("existing mock optimized structure differs from the frozen approved input")
        else:
            shutil.copyfile(self.approved_structure_path, output_path)
        before = _sha256(output_path)
        registered = self.api.register_derived_artifact(
            str(self.root), str(output_path),
            source_artifact_ids=[self.approved_artifact_id],
            format_id="extxyz",
            provenance={"execution_mode": "mock", "task_id": task["task_id"],
                        "kind": "optimized_structure", "not_a_scientific_optimization": True},
        )
        artifact_id = str(registered.get("artifact_id", ""))
        if not artifact_id or str(registered.get("sha256", "")).lower() != before.lower():
            raise ValueError("Data_analysis did not return the exact mock structure Artifact SHA")
        resolved = Path(self.api.resolve_artifact_path(str(self.root), artifact_id)).resolve(strict=True)
        if not resolved.is_file() or _sha256(resolved).lower() != before.lower():
            raise ValueError("resolved mock structure Artifact bytes failed SHA-256 verification")
        output_artifacts = []
        for item in result.output_artifacts:
            if item.get("kind") == "optimized_structure":
                output_artifacts.append({
                    "artifact_id": artifact_id, "sha256": before, "kind": "optimized_structure",
                    "source_system": "Data_analysis", "verified": True,
                    "uri": resolved.as_uri(), "execution_mode": "mock",
                })
            else:
                output_artifacts.append(dict(item))
        return replace(result, output_artifacts=tuple(output_artifacts))

    def analyze(self, task, artifacts):
        """Persist explicitly labelled Mock result, Analysis Run and Evidence Package via Data_analysis."""
        mock = self.delegate.analyze(task, artifacts)
        if mock.status != "COMPLETED":
            return mock
        from .scientific_planning.engines import evaluate_qc
        analysis_qc = evaluate_qc("energy_scf", {
            "output_files_complete": bool(artifacts),
            "artifact_hashes_verified": all(len(str(x.get("sha256", ""))) == 64 for x in artifacts),
            "program_normal_termination": True,
            "scheduler_completed": True,
            "technical_convergence": True,
            "scf_converged": True,
            "numerical_values_finite": True,
            "structural_anomalies_absent": True,
            "electronic_state_consistent": True,
            "energy_reference_declared": True,
        })
        task_id = str(task["task_id"])
        mock_dir = self.root / "mock_execution_outputs"
        mock_dir.mkdir(parents=True, exist_ok=True)
        result_path = mock_dir / f"{task_id}-analysis-result.json"
        result_payload = {
            "schema_version": "1.0.0", "result_type": "mock_energy_execution",
            "execution_mode": "mock", "not_scientific_result": True,
            "pipeline_task_id": task_id,
            "input_artifact_id": str(task.get("input", {}).get("artifact_id", "")),
            "mock_cp2k_output_artifacts": [dict(item) for item in artifacts],
            "scientific_qc": "not_assessed",
            "agent_a_qc": analysis_qc,
            "qc_evidence_mode": "MOCK_ADAPTER_SYNTHETIC_EVIDENCE_NOT_SCIENTIFIC_VALIDATION",
        }
        _write_json(result_path, result_payload)
        digest = _sha256(result_path)
        parent_ids = [self.approved_artifact_id]
        input_id = str(task.get("input", {}).get("artifact_id", ""))
        if input_id and input_id not in parent_ids:
            parent_ids.append(input_id)
        registered = self.api.register_derived_artifact(
            str(self.root), str(result_path),
            source_artifact_ids=parent_ids,
            format_id="json_records",
            parser_id="pipeline-mock-workflow",
            parser_version="1",
            parse_status="parsed",
            parse_assurance="unverified",
            quality_status="not_assessed",
            analysis_eligibility="not_assessed",
            use_status="undecided",
            warnings=["Mock execution only; no CP2K calculation or scientific result was produced."],
            provenance={
                "operation_id": "pipeline.mock.cp2k.energy",
                "operation_version": "1",
                "pipeline_task_id": task_id,
                "execution_mode": "mock",
            },
        )
        if not isinstance(registered, Mapping):
            raise TypeError("Data_analysis register_derived_artifact must return a mapping")
        required = {"artifact_id", "sha256", "format_id", "source_locator", "artifact", "record_path"}
        missing = required.difference(registered)
        if missing:
            raise ValueError("Data_analysis derived Artifact response missing: " + ", ".join(sorted(missing)))
        if str(registered["sha256"]).lower() != digest.lower():
            raise ValueError("Data_analysis mock result Artifact SHA-256 does not match persisted bytes")
        resolved_result = Path(self.api.resolve_artifact_path(
            str(self.root), str(registered["artifact_id"])
        )).resolve(strict=True)
        if not resolved_result.is_file() or _sha256(resolved_result).lower() != digest.lower():
            raise ValueError("Data_analysis resolver returned mock result bytes with a different SHA-256")
        analysis_response = self.api.create_dft_analysis_run_from_project(
            project_root=str(self.root),
            input_artifact_ids=[input_id] if input_id else [self.approved_artifact_id],
            output_artifacts=[dict(registered)],
            operation_id="pipeline.mock.cp2k.energy",
            operation_version="1",
            parameters={
                "pipeline_task_id": task_id, "execution_mode": "mock",
                "not_scientific_result": True,
            },
            software={"pipeline": "Computation--pipeline", "execution_mode": "mock"},
            persist=True, status="completed",
            structure_artifact_id=input_id or self.approved_artifact_id,
            structure_sha256=str(task.get("input", {}).get("sha256") or
                                 _sha256(self.approved_structure_path)),
            approved_model_sha256=_sha256(self.approved_structure_path),
            upstream_job_reference=task.get("_upstream_job_reference"),
            parser_id="pipeline-mock-workflow", parser_version="1",
            units={}, assumptions=("No CP2K execution was performed.",),
            warnings=("Mock result only; no scientific energy value is represented.",),
            qc_status="not_assessed", environment={"execution_mode": "mock"},
        )
        if (not isinstance(analysis_response, Mapping)
                or not isinstance(analysis_response.get("analysis_run"), Mapping)
                or not analysis_response.get("record_path")):
            raise ValueError("Data_analysis did not persist a valid Mock Analysis Run")
        analysis_run = dict(analysis_response["analysis_run"])
        analysis_id = str(analysis_run.get("analysis_run_id") or "")
        if not analysis_id:
            raise ValueError("Data_analysis Analysis Run has no analysis_run_id")
        if str(registered["artifact_id"]) not in list(analysis_run.get("output_artifact_ids", [])):
            raise ValueError("Data_analysis Analysis Run did not retain the registered Mock result Artifact ID")
        output_hashes = dict(analysis_run.get("output_hashes", {}))
        if str(output_hashes.get(str(registered["artifact_id"]), "")).lower() != digest.lower():
            raise ValueError("Data_analysis Analysis Run did not retain the registered Mock result Artifact SHA-256")
        evidence_response = self.api.build_evidence_package(
            dft_analysis_runs=[analysis_response["record_path"]],
            question="Mock Pipeline workflow result and provenance (not scientific evidence)",
        )
        if not isinstance(evidence_response, Mapping) or not evidence_response.get("evidence_package_id"):
            raise ValueError("Data_analysis did not build a Mock Evidence Package")
        evidence_id = str(evidence_response["evidence_package_id"])
        return replace(
            mock, output_artifacts=({"artifact_id": str(registered["artifact_id"]),
                                     "sha256": digest, "kind": "mock_analysis_result",
                                     "source_system": "Data_analysis", "verified": True,
                                     "record_path": str(registered["record_path"]),
                                     "execution_mode": "mock"},),
            analysis_run_id=analysis_id, evidence_package_id=evidence_id,
            runtime={**dict(mock.runtime), "analysis_execution_mode": "mock",
                     "analysis_result_artifact_id": str(registered["artifact_id"]),
                     "analysis_result_sha256": digest},
        )


def _normalise_cp2k_asset_values(value: Any, label: str) -> list[str]:
    """Normalize one source asset or an ordered collection of source assets."""
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        values = []
    if not values or any(not isinstance(item, str) or not item.strip() for item in values):
        raise RuntimeError(
            f"CP2K input preparation is blocked: {label} must be a non-empty string or string list"
        )
    return values


def _normalise_cp2k_lookup_names(value: Any, label: str) -> list[str]:
    values = _normalise_cp2k_asset_values(value, label)
    if (
        any(item != item.strip() or any(char.isspace() or char == "\x00" for char in item) for item in values)
        or len(set(values)) != len(values)
    ):
        raise ValueError(f"{label} entries must be unique, individual CP2K filename tokens")
    return values


def _cp2k_sha_values_valid(value: Any) -> bool:
    values = [value] if isinstance(value, str) else list(value) if isinstance(value, (list, tuple)) else []
    return bool(values) and all(
        isinstance(item, str) and re.fullmatch(r"[0-9a-fA-F]{64}", item)
        for item in values
    )


def _verify_cp2k_basis_potential_assets(profile_metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Verify every declared BASIS/POTENTIAL file against its own SHA and source EvidenceRef."""
    if not isinstance(profile_metadata, Mapping):
        raise RuntimeError("CP2K input preparation is blocked: source-backed DFT profile metadata is missing")
    paths = profile_metadata.get("basis_potential_file_paths")
    hashes = profile_metadata.get("basis_potential_file_sha256")
    evidence_ids = profile_metadata.get("basis_potential_file_evidence_ids")
    source_evidence_ids = {
        str(item) for item in (profile_metadata.get("source_evidence_ids") or [])
        if isinstance(item, str) and item.strip()
    }
    digest_pattern = re.compile(r"^[0-9a-fA-F]{64}$")
    if not all(isinstance(item, Mapping) for item in (paths, hashes, evidence_ids)):
        raise RuntimeError(
            "CP2K input preparation is blocked: explicit BASIS/POTENTIAL file paths, SHA-256 values "
            "and per-file Evidence IDs are required"
        )
    verified: dict[str, Any] = {}
    for role in ("basis", "potential"):
        raw_role_paths = paths.get(role)
        if raw_role_paths in (None, "", [], ()):
            raise RuntimeError(
                f"CP2K input preparation is blocked: {role} asset path is missing"
            )
        role_paths = _normalise_cp2k_asset_values(raw_role_paths, f"{role} asset paths")
        role_hashes = _normalise_cp2k_asset_values(hashes.get(role), f"{role} asset SHA-256 values")
        role_evidence_ids = _normalise_cp2k_asset_values(
            evidence_ids.get(role), f"{role} asset Evidence IDs"
        )
        if not (len(role_paths) == len(role_hashes) == len(role_evidence_ids)):
            raise RuntimeError(
                f"CP2K input preparation is blocked: {role} path/SHA/Evidence ID list lengths differ"
            )
        verified_rows = []
        for index, (raw_path, raw_sha, raw_evidence_id) in enumerate(
            zip(role_paths, role_hashes, role_evidence_ids), start=1
        ):
            expected_sha = raw_sha.lower()
            evidence_id = raw_evidence_id.strip()
            if not digest_pattern.fullmatch(expected_sha):
                raise RuntimeError(
                    f"CP2K input preparation is blocked: {role} asset #{index} SHA-256 is missing or invalid"
                )
            if not evidence_id or evidence_id not in source_evidence_ids:
                raise RuntimeError(
                    f"CP2K input preparation is blocked: {role} asset #{index} Evidence ID is not in the frozen source evidence set"
                )
            source_path = Path(raw_path).expanduser()
            if source_path.is_symlink():
                raise RuntimeError(
                    f"CP2K input preparation is blocked: {role} asset #{index} must not be a symlink"
                )
            try:
                resolved = source_path.resolve(strict=True)
            except OSError as exc:
                raise RuntimeError(
                    f"CP2K input preparation is blocked: {role} asset #{index} is unavailable"
                ) from exc
            if not resolved.is_file():
                raise RuntimeError(
                    f"CP2K input preparation is blocked: {role} asset #{index} is not a regular file"
                )
            actual_sha = hashlib.sha256(resolved.read_bytes()).hexdigest()
            if actual_sha.lower() != expected_sha:
                raise RuntimeError(
                    f"CP2K input preparation is blocked: {role} asset #{index} bytes do not match the frozen SHA-256"
                )
            verified_rows.append({
                "path": str(resolved),
                "sha256": actual_sha,
                "evidence_id": evidence_id,
            })
        verified[role] = verified_rows[0] if len(verified_rows) == 1 else verified_rows
    return verified


def _verify_cp2k_input_artifact_registration(
    registered_result: Mapping[str, Any], *,
    expected_sha256: str,
    expected_size_bytes: int,
    project_run_id: str,
    calculation_plan_id: str,
    calculation_plan_sha256: str,
    source_structure_artifact_id: str,
    source_structure_sha256: str,
) -> tuple[str, dict[str, Any]]:
    """Verify the exact Data_analysis cp2k_input registration record and provenance."""
    if not isinstance(registered_result, Mapping):
        raise ValueError("Data_analysis derived registration returned a non-object response")
    artifact_id = str(registered_result.get("artifact_id") or "")
    registered_sha = str(registered_result.get("sha256") or "").lower()
    if not artifact_id or registered_sha != expected_sha256.lower():
        raise ValueError("Data_analysis registered CP2K input ID/SHA does not match the generated bytes")
    if str(registered_result.get("format_id") or "") != "cp2k_input":
        raise ValueError("Data_analysis registration response format_id must be cp2k_input")
    artifact_record = registered_result.get("artifact")
    if not isinstance(artifact_record, Mapping):
        raise ValueError("Data_analysis registration response is missing its immutable Artifact record")
    if str(artifact_record.get("artifact_id") or "") != artifact_id:
        raise ValueError("Data_analysis Artifact record ID differs from the registration response")
    if str(artifact_record.get("sha256") or "").lower() != expected_sha256.lower():
        raise ValueError("Data_analysis Artifact record SHA differs from the generated CP2K input bytes")
    if str(artifact_record.get("format_id") or "") != "cp2k_input":
        raise ValueError("registered Data_analysis Artifact record format_id must be cp2k_input")
    if artifact_record.get("size_bytes") != expected_size_bytes:
        raise ValueError("registered Data_analysis Artifact record size_bytes differs from the generated input")
    expected_parents = [str(source_structure_artifact_id)]
    if ([str(item) for item in (artifact_record.get("parent_artifact_ids") or [])] != expected_parents
            or [str(item) for item in (artifact_record.get("derived_from_artifact_ids") or [])] != expected_parents):
        raise ValueError("registered CP2K input Artifact must have the approved structure as its sole parent")
    provenance = artifact_record.get("provenance")
    expected_provenance_ids = {
        "project_run_id": str(project_run_id),
        "calculation_plan_id": str(calculation_plan_id),
        "source_structure_artifact_id": str(source_structure_artifact_id),
    }
    expected_provenance_hashes = {
        "calculation_plan_sha256": str(calculation_plan_sha256).lower(),
        "source_structure_sha256": str(source_structure_sha256).lower(),
        "input_sha256": expected_sha256.lower(),
    }
    if (
        not isinstance(provenance, Mapping)
        or any(str(provenance.get(key) or "") != value for key, value in expected_provenance_ids.items())
        or any(str(provenance.get(key) or "").lower() != value
               for key, value in expected_provenance_hashes.items())
    ):
        raise ValueError("registered CP2K input Artifact provenance does not bind the same Run, Plan and source Artifact")
    return artifact_id, dict(artifact_record)


def _legacy_docx_review_is_complete(
    manifest: Mapping[str, Any],
    evidence_stage: Mapping[str, Any],
    ingest_stage: Mapping[str, Any],
    manifest_sha256: str,
) -> bool:
    """Recognize a historical DOCX review only while the retained source is unchanged."""
    project = manifest.get("project") if isinstance(manifest.get("project"), Mapping) else {}
    source_document = manifest.get("source_document")
    if (
        isinstance(manifest.get("intake_source"), Mapping)
        or str(project.get("source_format") or "").lower() == "toml"
        or not isinstance(source_document, Mapping)
        or evidence_stage.get("status") != "COMPLETED"
    ):
        return False
    outputs = evidence_stage.get("outputs") or {}
    ingest_outputs = ingest_stage.get("outputs") or {}
    if not isinstance(outputs, Mapping) or outputs.get("evidence_review_package_path"):
        return False
    if outputs.get("reviewed") is not True:
        return False

    parent_run_id = str(ingest_outputs.get("parent_project_run_id") or "")
    if parent_run_id and not (
        outputs.get("legacy_docx_review_inherited") is True
        and str(outputs.get("source_project_run_id") or "") == parent_run_id
        and str(outputs.get("reviewed_source_sha256") or "").lower()
            == str(source_document.get("sha256") or "").lower()
        and str(outputs.get("manifest_sha256") or "").lower() == str(manifest_sha256).lower()
    ):
        return False

    expected_sha = str(source_document.get("sha256") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        return False
    if str(ingest_outputs.get("source_sha256") or "").lower() != expected_sha:
        return False
    raw_path = ingest_outputs.get("source_docx")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return False
    source_value = Path(raw_path).expanduser()
    if source_value.is_symlink():
        return False
    try:
        source_path = source_value.resolve(strict=True)
        if not source_path.is_file():
            return False
        if source_path.name != str(source_document.get("file_name") or ""):
            return False
        expected_size = source_document.get("size_bytes")
        if expected_size is not None and source_path.stat().st_size != expected_size:
            return False
        if _sha256(source_path).lower() != expected_sha:
            return False
    except OSError:
        return False
    return True


class ProjectPipeline:
    """Persistent end-to-end orchestration using one WorkflowStore database."""
    def __init__(self, state_db: str | Path, output_root: str | Path):
        self.state_db_path = state_db
        self.store = WorkflowStore(state_db)
        self.lifecycle = ProjectLifecycle(self.store)
        self.output_root = Path(output_root).expanduser().resolve()
        self.output_root.mkdir(parents=True, exist_ok=True)

    def close(self):
        self.store.close()

    def _run_root(self, run_id: str) -> Path:
        return self.output_root / run_id

    def _source_lineage(self, run_id: str) -> dict | None:
        path = self._run_root(run_id) / "source_lineage.json"
        return _load_json(path) if path.is_file() else None

    def _project_adapter_reference(self, run_id: str) -> tuple[str, str | None]:
        """Resolve the adapter identity pinned by this Run; never infer a project fallback."""
        manifest = self.lifecycle.manifest(run_id)
        run_info = self.lifecycle.run_info(run_id)
        ingest = self.lifecycle.stage(run_id, "DOCX_INGEST").get("outputs") or {}
        project = manifest.get("project") if isinstance(manifest.get("project"), Mapping) else {}
        overlay = manifest.get("profile_overlay") if isinstance(manifest.get("profile_overlay"), Mapping) else {}
        profile_values = overlay.get("values") if isinstance(overlay.get("values"), Mapping) else {}
        profile_adapter = profile_values.get("project_adapter") if isinstance(profile_values.get("project_adapter"), Mapping) else {}
        project_adapter = project.get("project_adapter") if isinstance(project.get("project_adapter"), Mapping) else {}

        adapter_ids = [
            value for value in (
                ingest.get("project_adapter_id"),
                project.get("project_adapter_id"),
                project_adapter.get("id"),
                profile_adapter.get("id"),
            )
            if isinstance(value, str) and value.strip() and value.strip().lower() != "generic"
        ]
        unique_ids = set(adapter_ids)
        if len(unique_ids) > 1:
            raise RuntimeError(
                f"Project Run {run_id} contains conflicting ProjectAdapter identities: {sorted(unique_ids)}"
            )
        adapter_id = next(iter(unique_ids), "")
        versions = [
            value for value in (
                ingest.get("project_adapter_version"),
                project.get("project_adapter_version"),
                project_adapter.get("version"),
                profile_adapter.get("version"),
            )
            if isinstance(value, str) and value.strip()
        ]
        unique_versions = set(versions)
        if len(unique_versions) > 1:
            raise RuntimeError(
                f"Project Run {run_id} contains conflicting ProjectAdapter versions: {sorted(unique_versions)}"
            )
        expected_version = next(iter(unique_versions), None)
        if not adapter_id:
            raise RuntimeError(
                f"Project Run {run_id} ({run_info.get('project_id')}) does not declare a ProjectAdapter; "
                "project-specific stages are blocked rather than routed to a default adapter"
            )
        if not expected_version:
            raise RuntimeError(
                f"Project Run {run_id} declares ProjectAdapter {adapter_id!r} without a pinned implementation version"
            )
        declared_api_versions = [
            value for value in (
                ingest.get("project_adapter_api_version"),
                project_adapter.get("api_version"),
                profile_adapter.get("api_version"),
            )
            if isinstance(value, str) and value.strip()
        ]
        if not declared_api_versions or any(
            value != PROJECT_ADAPTER_API_VERSION for value in declared_api_versions
        ):
            raise RuntimeError(
                f"Project Run {run_id} does not pin a compatible ProjectAdapter API version: "
                f"{declared_api_versions}; core requires {PROJECT_ADAPTER_API_VERSION}"
            )
        return adapter_id, expected_version

    def _project_adapter_for_run(self, run_id: str, *, required_capabilities=()):
        adapter_id, expected_version = self._project_adapter_reference(run_id)
        return get_project_adapter(
            adapter_id,
            required_capabilities=required_capabilities,
            expected_version=expected_version,
        )

    def start_docx(
        self,
        docx_path: str | Path,
        *,
        project_id: str,
        compiler: str = "generic",
        plan_version: str | None = None,
        project_adapter_id: str | None = None,
    ) -> dict:
        source = Path(docx_path).expanduser().resolve(strict=True)
        if compiler == "generic":
            from .plan_compiler.compiler import compile_docx
            compilation = compile_docx(source, project_id=project_id, plan_version=plan_version)
        else:
            adapter = get_project_adapter(
                compiler, required_capabilities=("document_compiler",),
            )
            compilation = adapter.compile_document(source, plan_version=plan_version)
        return self.start_from_compilation(
            source,
            project_id=project_id,
            compilation=compilation,
            compiler=compiler,
            project_adapter_id=project_adapter_id,
        )


    def start_text(
        self, text: str, *, project_id: str, submitted_by: str | None = None,
        profile_path: str | Path | None = None, profile_resolver=None,
        project_profile_adapter=None, project_root: str | Path | None = None,
        information_gap_loop=None, workflow_plan_adapter=None,
        request_mode="NEXT_STEP", context_store=None, semantic_transport=None,
        provider_registry=None, selected_model_candidate_id=None, model_catalog_path=None, planner=None,
    ) -> dict:
        """Create one persistent Project Run from exact user-supplied UTF-8 text."""
        from .text_intake import start_text_project_run
        return start_text_project_run(
            self, text, project_id=project_id, submitted_by=submitted_by,
            explicit_profile_path=profile_path, profile_resolver=profile_resolver,
            project_profile_adapter=project_profile_adapter, project_root=project_root,
            information_gap_loop=information_gap_loop,
            workflow_plan_adapter=workflow_plan_adapter,
            request_mode=request_mode, context_store=context_store, semantic_transport=semantic_transport,
            provider_registry=provider_registry, selected_model_candidate_id=selected_model_candidate_id,
            model_catalog_path=model_catalog_path, planner=planner,
        )

    def resume_text(
        self, run_id: str, *, profile_path: str | Path | None = None,
        profile_resolver=None, project_profile_adapter=None,
        project_root: str | Path | None = None,
        information_gap_loop=None, workflow_plan_adapter=None,
        request_mode="NEXT_STEP", context_store=None, semantic_transport=None, provider_registry=None,
        selected_model_candidate_id=None, model_catalog_path=None, planner=None,
    ) -> dict:
        """Resume text-originated planning in the same immutable Project Run."""
        from .text_intake import resume_text_project_run
        return resume_text_project_run(
            self, run_id, explicit_profile_path=profile_path,
            profile_resolver=profile_resolver,
            project_profile_adapter=project_profile_adapter, project_root=project_root,
            information_gap_loop=information_gap_loop,
            workflow_plan_adapter=workflow_plan_adapter,
            request_mode=request_mode, context_store=context_store, semantic_transport=semantic_transport,
            provider_registry=provider_registry, selected_model_candidate_id=selected_model_candidate_id,
            model_catalog_path=model_catalog_path, planner=planner,
        )


    def _continue_docx_run(
        self,
        project_run_id: str,
        *,
        request_mode: str = "NEXT_STEP",
        model_config: Mapping[str, Any] | None = None,
        data_analysis_api=None,
        data_analysis_project_root: str | Path | None = None,
        profile_path: str | Path | None = None,
        workflow_plan_adapter=None,
        information_gap_loop=None,
        context_store=None,
        semantic_transport=None,
    ) -> dict:
        """Continue one frozen DOCX Run through the shared Manifest/Next-Step path.

        DOCX compilation and Evidence remain immutable inputs. This adapter only
        verifies that the exact retained DOCX/Manifest still belong to this Run,
        then delegates to the established #284/#267/#270 planning integration.
        Formal Evidence Review/Owner authorization remains downstream of planning
        and is never represented as an ordinary USER_ANSWER question.
        """
        normalized_mode = str(request_mode or "NEXT_STEP").strip().upper()
        if normalized_mode not in {"NEXT_STEP", "FULL_WORKFLOW"}:
            return {
                "status": "BLOCKED_INPUT",
                "project_run_id": project_run_id,
                "input_mode": "DOCX",
                "request_mode": normalized_mode,
                "blockers": [{
                    "code": "PROJECT_REQUEST_MODE_INVALID",
                    "message": "request_mode must be NEXT_STEP or FULL_WORKFLOW.",
                }],
                "workflow_dispatched": False,
            }

        try:
            run_root = self._run_root(project_run_id).resolve(strict=True)
            manifest = self.lifecycle.manifest(project_run_id)
            ingest_stage = self.lifecycle.stage(project_run_id, "DOCX_INGEST")
            ingest_outputs = ingest_stage.get("outputs") or {}
            if ingest_stage.get("status") != "COMPLETED":
                raise ValueError("DOCX_INGEST is not COMPLETED for this Project Run")

            raw_source = ingest_outputs.get("source_docx")
            if not isinstance(raw_source, str) or not raw_source.strip():
                raise ValueError("DOCX_INGEST does not retain the original source_docx path")
            source_candidate = Path(raw_source).expanduser()
            if source_candidate.is_symlink():
                raise ValueError("retained DOCX source path is a symlink")
            if any(parent.is_symlink() for parent in source_candidate.absolute().parents):
                raise ValueError("retained DOCX source path traverses a symlinked parent")

            source_type, source_path, source_sha = _retained_manifest_source(
                manifest, ingest_outputs,
            )
            if source_type != "document":
                raise ValueError(
                    f"DOCX continuation requires a document source, not {source_type!r}"
                )
            source_document = manifest.get("source_document")
            if not isinstance(source_document, Mapping):
                raise ValueError("Manifest.source_document is missing")
            if source_document.get("source_type") not in {None, "document"}:
                raise ValueError("Manifest.source_document.source_type is not document")
            if source_path.name != str(source_document.get("file_name") or ""):
                raise ValueError("retained DOCX file name differs from Manifest.source_document.file_name")
            expected_size = source_document.get("size_bytes")
            if (
                expected_size is not None
                and (
                    isinstance(expected_size, bool)
                    or not isinstance(expected_size, int)
                    or source_path.stat().st_size != expected_size
                )
            ):
                raise ValueError("retained DOCX byte size differs from Manifest.source_document.size_bytes")
            try:
                source_path.relative_to(run_root)
            except ValueError as exc:
                raise ValueError("retained DOCX source is outside this Project Run root") from exc

            manifest_path = run_root / "manifest.json"
            if manifest_path.is_symlink() or not manifest_path.is_file():
                raise ValueError("the retained Project Run Manifest is missing or unsafe")
            persisted_manifest = _load_json(manifest_path)
            if persisted_manifest != dict(manifest):
                raise ValueError(
                    "retained Manifest bytes do not match the canonical ProjectLifecycle Manifest"
                )
        except KeyError:
            return {
                "status": "BLOCKED_INPUT",
                "project_run_id": project_run_id,
                "input_mode": "DOCX",
                "request_mode": normalized_mode,
                "blockers": [{
                    "code": "PROJECT_RUN_NOT_FOUND",
                    "message": "The requested DOCX Project Run does not exist.",
                }],
                "workflow_dispatched": False,
            }
        except Exception as exc:
            message = str(exc)
            source_changed = (
                "bytes do not match the Manifest source SHA-256" in message
                or "byte size differs" in message
                or "retained DOCX bytes" in message
            )
            return {
                "status": "BLOCKED_INPUT",
                "project_run_id": project_run_id,
                "input_mode": "DOCX",
                "request_mode": normalized_mode,
                "blockers": [{
                    "code": "DOCX_SOURCE_CHANGED" if source_changed else "DOCX_SOURCE_PROVENANCE_INVALID",
                    "error_type": type(exc).__name__,
                    "message": message,
                }],
                "workflow_dispatched": False,
            }

        compile_status = self.lifecycle.stage(project_run_id, "PLAN_COMPILE").get("status")
        if compile_status != "COMPLETED":
            return {
                "status": "BLOCKED_TECHNICAL",
                "project_run_id": project_run_id,
                "input_mode": "DOCX",
                "request_mode": normalized_mode,
                "current_status": self.status(project_run_id),
                "blockers": [{
                    "code": "DOCX_PLAN_COMPILE_NOT_COMPLETE",
                    "kind": "TECHNICAL_PROVENANCE",
                    "message": "The retained DOCX has not passed PLAN_COMPILE; planning cannot advance.",
                }],
                "workflow_dispatched": False,
            }

        if normalized_mode == "FULL_WORKFLOW" and workflow_plan_adapter is None:
            return {
                "status": "BLOCKED_CAPABILITY",
                "project_run_id": project_run_id,
                "input_mode": "DOCX",
                "request_mode": normalized_mode,
                "current_status": self.status(project_run_id),
                "blockers": [{
                    "code": "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED",
                    "kind": "SOFTWARE_CAPABILITY",
                    "message": (
                        "DOCX FULL_WORKFLOW requires an explicit complete Project-owned "
                        "WorkflowPlan adapter; the partial Manifest/ModelRecipe frontier "
                        "is not a complete scientific workflow."
                    ),
                }],
                "workflow_dispatched": False,
            }

        try:
            planning_flow = self._generate_models_from_manifest_planning(
                project_run_id,
                model_config=model_config or {},
                data_analysis_api=data_analysis_api,
                preview_renderer=None,
                project_profile_path=profile_path,
                data_analysis_project_root=data_analysis_project_root,
                request_mode=normalized_mode,
                workflow_plan_adapter=workflow_plan_adapter,
                information_gap_loop=information_gap_loop,
                context_store=context_store,
                semantic_transport=semantic_transport,
            )
        except Exception as exc:
            return {
                "status": "BLOCKED_TECHNICAL",
                "project_run_id": project_run_id,
                "input_mode": "DOCX",
                "request_mode": normalized_mode,
                "current_status": self.status(project_run_id),
                "blockers": [{
                    "code": "DOCX_NEXT_STEP_CONTINUATION_FAILED",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }],
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_dispatched": False,
            }

        policy_result = planning_flow.get("information_gap_policy")
        policy_result = policy_result if isinstance(policy_result, Mapping) else None
        diagnostics = list(
            (policy_result or {}).get("blockers")
            or planning_flow.get("diagnostics")
            or []
        )
        next_step = dict(policy_result) if policy_result is not None else None
        if next_step is not None:
            policy_decision = next_step.get("policy_decision")
            decision_id = (
                policy_decision.get("next_step_id")
                if isinstance(policy_decision, Mapping)
                else getattr(policy_decision, "next_step_id", None)
            )
            decision_status = (
                policy_decision.get("status")
                if isinstance(policy_decision, Mapping)
                else getattr(policy_decision, "status", None)
            )
            # The typed policy decision is the canonical source. Preserve older
            # adapter result shapes as read-only fallbacks, without guessing from
            # question text or translating Owner/Evidence blockers into inputs.
            if not decision_id:
                for key in ("decision", "next_step", "policy"):
                    nested = next_step.get(key)
                    if isinstance(nested, Mapping) and nested.get("next_step_id"):
                        decision_id = nested.get("next_step_id")
                        break
                    candidate = getattr(nested, "next_step_id", None)
                    if candidate:
                        decision_id = candidate
                        break
            if decision_id:
                next_step.setdefault("next_step_id", decision_id)
            if decision_status:
                next_step.setdefault("decision_status", decision_status)
        return {
            "status": planning_flow.get("status", "BLOCKED_TECHNICAL"),
            "project_run_id": project_run_id,
            "input_mode": "DOCX",
            "request_mode": normalized_mode,
            "current_status": self.status(project_run_id),
            "planning_flow": planning_flow,
            "next_step": next_step,
            "blockers": diagnostics,
            "user_answer_context_status": planning_flow.get("user_answer_context_status", "NOT_USED"),
            "information_gap": planning_flow.get("information_gap"),
            "information_gap_replan": planning_flow.get("information_gap_replan"),
            "workflow_dispatched": bool(planning_flow.get("workflow_created")),
        }

    def _docx_next_step_decision(self, project_run_id: str, *, request_mode: str = "NEXT_STEP") -> dict:
        """Evaluate the DOCX lifecycle frontier without treating Owner approval as USER_ANSWER.

        The current DOCX lifecycle has a formal Manifest evidence-review gate followed
        by Manifest/ModelRecipe planning. This adapter exposes those real stages to
        the shared #284 policy. It deliberately does not invent a complete
        FULL_WORKFLOW graph or dispatch ModelRecipe/Builder work without its owning
        execution integration.
        """
        from .scientific_planning.next_step_policy import (
            BlockerKind, CapabilityReadiness, ExecutionBlocker,
            NextStepExecutionPolicy, RequestMode, RunStageState,
            WorkflowPlan, WorkflowStep,
        )

        mode = str(request_mode or "NEXT_STEP").strip().upper()
        if mode != RequestMode.NEXT_STEP.value:
            return {
                "schema": "pipeline.docx_next_step_decision",
                "schema_version": "1.0.0",
                "request_mode": mode,
                "status": "BLOCKED_CAPABILITY",
                "next_step_id": None,
                "blocking_reasons": [{
                    "code": "DOCX_FULL_WORKFLOW_PLAN_REQUIRED",
                    "kind": BlockerKind.SOFTWARE_CAPABILITY.value,
                    "message": (
                        "DOCX FULL_WORKFLOW requires a Project-owned complete WorkflowPlan; "
                        "the DOCX lifecycle stages alone are not a complete scientific workflow."
                    ),
                    "step_id": None,
                    "field_paths": [],
                    "source_refs": [],
                }],
                "user_question": None,
                "user_answer_supported": False,
                "recommended_action": "Provide the complete Project-owned WorkflowPlan adapter; no future-stage inputs were guessed.",
            }

        stages = {item["stage"]: item for item in self.lifecycle.stages(project_run_id)}
        compile_stage = stages.get("PLAN_COMPILE") or {}
        review_stage = stages.get("EVIDENCE_REVIEW") or {}
        compile_status = str(compile_stage.get("status") or "PENDING").upper()
        review_status = str(review_stage.get("status") or "PENDING").upper()

        global_blockers = []
        if compile_status != "COMPLETED":
            compile_outputs = compile_stage.get("outputs") or {}
            diagnostics = compile_outputs.get("blocking_diagnostics") or []
            global_blockers.append(ExecutionBlocker(
                "DOCX_PLAN_COMPILE_NOT_COMPLETE",
                BlockerKind.TECHNICAL_PROVENANCE,
                "The retained DOCX has not passed PLAN_COMPILE; evidence review and scientific planning cannot advance.",
                source_refs=tuple(diagnostics),
            ))

        review_blockers = ()
        if compile_status == "COMPLETED" and review_status != "COMPLETED":
            review_blockers = (ExecutionBlocker(
                "OWNER_AUTHORIZATION_REQUIRED",
                BlockerKind.OWNER_AUTHORIZATION,
                "Review the retained Manifest and explicitly confirm the relevant source evidence. "
                "This is a formal Owner action, not an ordinary USER_ANSWER clarification.",
                field_paths=("manifest.evidence",),
                source_refs=tuple(
                    item.get("evidence_id")
                    for item in (self.lifecycle.manifest(project_run_id).get("evidence") or [])
                    if isinstance(item, Mapping) and item.get("evidence_id")
                ),
            ),)

        workflow = WorkflowPlan(
            steps=(
                WorkflowStep(
                    "manifest-evidence-review", 1,
                    capability=CapabilityReadiness("pipeline.project_manifest_review", "1.0.0"),
                    execution_blockers=review_blockers,
                ),
                WorkflowStep(
                    "manifest-model-recipe-planning", 2,
                    dependencies=("manifest-evidence-review",),
                    capability=CapabilityReadiness(
                        "pipeline.scientific_planning.prepare_manifest_model_planning",
                        "1.0.0",
                        registered=True,
                        available=False,
                    ),
                    execution_blockers=(ExecutionBlocker(
                        "DOCX_MODEL_RECIPE_DISPATCH_NOT_WIRED",
                        BlockerKind.SOFTWARE_CAPABILITY,
                        "The Run is past evidence review, but the unified DOCX route has no safe "
                        "dispatch adapter for the Manifest ModelRecipe/InformationGap stage yet.",
                    ),),
                ),
            ),
            goal_step_ids=("manifest-model-recipe-planning",),
        )
        completed = ("manifest-evidence-review",) if review_status == "COMPLETED" else ()
        state = RunStageState(
            project_id=str(self.lifecycle.run_info(project_run_id).get("project_id") or ""),
            project_run_id=project_run_id,
            completed_step_ids=completed,
            global_blockers=tuple(global_blockers),
        )
        decision = NextStepExecutionPolicy().evaluate(workflow, state, RequestMode.NEXT_STEP)
        blockers = [{
            "code": item.code,
            "kind": item.kind.value,
            "message": item.message,
            "step_id": item.step_id,
            "field_paths": list(item.field_paths),
            "source_refs": list(item.source_refs),
        } for item in decision.blockers]
        if decision.next_step_id == "manifest-evidence-review":
            action = (
                "Run the existing Manifest review and explicit evidence-confirmation operation "
                "(project review, then project confirm). Do not store the confirmation as USER_ANSWER."
            )
        elif decision.next_step_id == "manifest-model-recipe-planning":
            action = (
                "The evidence-review gate is complete. The remaining blocker is the DOCX "
                "ModelRecipe/InformationGap dispatch seam; no Builder, calculation or HPC job was started."
            )
        else:
            action = "Inspect the returned lifecycle blockers; no stage was dispatched."
        return {
            "schema": "pipeline.docx_next_step_decision",
            "schema_version": "1.0.0",
            "request_mode": mode,
            "status": decision.status.value,
            "decision_sha256": decision.decision_sha256,
            "next_step_id": decision.next_step_id,
            "capability": {
                "identity": decision.capability_identity,
                "version": decision.capability_version,
            } if decision.capability_identity else None,
            "required_field_paths": list(decision.required_field_paths),
            "missing_external_field_paths": list(decision.missing_external_field_paths),
            "deferred_field_paths": list(decision.deferred_field_paths),
            "blocking_reasons": blockers,
            "user_question": None,
            "user_answer_supported": False,
            "recommended_action": action,
        }

    def start_input(
        self,
        mode: str,
        *,
        project_id: str,
        source_path: str | Path | None = None,
        text: str | None = None,
        structure_path: str | Path | None = None,
        source_root: str | Path | None = None,
        structure_file: str | Path | None = None,
        input_files: Sequence[str | Path] | None = None,
        artifact_id: str | None = None,
        result_file: str | Path | None = None,
        expected_sha256: str | None = None,
        format_id: str | None = None,
        source_type: str = "computational_output",
        data_analysis_api=None,
        data_analysis_project_root: str | Path | None = None,
        target_id: str | None = None,
        imported_by: str | None = None,
        request_mode: str = "NEXT_STEP",
        profile_path: str | Path | None = None,
        profile_resolver=None,
        project_profile_adapter=None,
        project_root: str | Path | None = None,
        information_gap_loop=None,
        workflow_plan_adapter=None,
        context_store=None,
        semantic_transport=None,
        provider_registry=None,
        selected_model_candidate_id=None,
        model_catalog_path=None,
        planner=None,
        model_config: Mapping[str, Any] | None = None,
        builder_evidence_resolver=None,
        builder_artifact_registrar=None,
        builder_capability_registry=None,
        builder_operation_registry=None,
        builder_validator=None,
    ) -> dict:
        """Route one explicitly-declared input mode through its owning intake contract.

        The router does not infer a scientific input type from a filename. Result
        and structure intake retain their own official Artifact/API boundaries.
        """
        selected_mode = str(mode or "").strip().upper().replace("-", "_")
        if selected_mode not in {
            "DOCX", "TEXT", "STRUCTURE_ONLY", "STRUCTURE_AND_INPUTS", "RESULT_FILE",
        }:
            return {
                "status": "BLOCKED_INPUT",
                "project_id": project_id,
                "input_mode": selected_mode or None,
                "blockers": [{
                    "code": "PROJECT_INPUT_MODE_UNSUPPORTED",
                    "message": "mode must be one of DOCX, TEXT, STRUCTURE_ONLY, STRUCTURE_AND_INPUTS or RESULT_FILE.",
                }],
            }
        selected_request_mode = str(request_mode or "NEXT_STEP").strip().upper()
        if selected_request_mode not in {"NEXT_STEP", "FULL_WORKFLOW"}:
            return {
                "status": "BLOCKED_INPUT", "project_id": project_id,
                "input_mode": selected_mode,
                "blockers": [{
                    "code": "PROJECT_REQUEST_MODE_INVALID",
                    "message": "request_mode must be NEXT_STEP or FULL_WORKFLOW.",
                }],
            }

        if selected_mode == "DOCX":
            if source_path is None:
                return {"status": "BLOCKED_INPUT", "blockers": [{
                    "code": "DOCX_SOURCE_REQUIRED", "message": "DOCX mode requires source_path.",
                }]}
            # The unified DOCX entry must not silently fall back to the generic compiler
            # when the project has a registered document compiler: the generic
            # path drops project-specific Manifest content such as the verified
            # profile overlay, which later evidence review requires.
            docx_compiler = "generic"
            docx_adapter_id = None
            try:
                candidate_adapter = get_project_adapter(
                    project_id, required_capabilities=("document_compiler",),
                )
                docx_compiler = project_id
                docx_adapter_id = project_id
            except Exception:
                pass
            if docx_adapter_id is None:
                result = dict(self.start_docx(source_path, project_id=project_id))
            else:
                result = dict(self.start_docx(
                    source_path, project_id=project_id,
                    compiler=docx_compiler, project_adapter_id=docx_adapter_id,
                ))
            run_id = result.get("project_run_id")
            if not isinstance(run_id, str) or not run_id:
                return {
                    **result,
                    "input_mode": selected_mode,
                    "request_mode": selected_request_mode,
                    "next_step": {
                        "status": "BLOCKED_TECHNICAL",
                        "next_step_id": None,
                        "blocking_reasons": [{
                            "code": "DOCX_PROJECT_RUN_ID_MISSING",
                            "kind": "TECHNICAL_PROVENANCE",
                            "message": "DOCX intake did not return its persisted Project Run ID.",
                        }],
                    },
                }
            continued = self._continue_docx_run(
                run_id,
                request_mode=selected_request_mode,
                model_config=model_config,
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
                profile_path=profile_path,
                workflow_plan_adapter=workflow_plan_adapter,
                information_gap_loop=information_gap_loop,
                context_store=context_store,
                semantic_transport=semantic_transport,
            )
            return {
                **result,
                **continued,
                "input_mode": selected_mode,
                "request_mode": selected_request_mode,
                "project_run_created": True,
            }

        if selected_mode == "TEXT":
            if not isinstance(text, str) or not text.strip():
                return {"status": "BLOCKED_INPUT", "project_id": project_id, "input_mode": selected_mode,
                        "blockers": [{"code": "USER_TEXT_REQUIRED", "message": "TEXT mode requires non-empty exact user text."}]}
            result = dict(self.start_text(
                text, project_id=project_id, profile_path=profile_path,
                profile_resolver=profile_resolver,
                project_profile_adapter=project_profile_adapter,
                project_root=project_root,
                information_gap_loop=information_gap_loop,
                workflow_plan_adapter=workflow_plan_adapter,
                request_mode=selected_request_mode,
                context_store=context_store,
                semantic_transport=semantic_transport,
                provider_registry=provider_registry,
                selected_model_candidate_id=selected_model_candidate_id,
                model_catalog_path=model_catalog_path,
                planner=planner,
            ))
            planner_result = result.get("planner_result")
            model_recipe = planner_result.get("model_recipe") if isinstance(planner_result, Mapping) else None
            if selected_request_mode == "NEXT_STEP" and isinstance(model_recipe, Mapping) and model_recipe.get("model_type") == "MOLECULE":
                run_id = result.get("project_run_id")
                builder_result = self.execute_builder_step_if_ready(
                    str(run_id or ""), result,
                    target_id=str(model_recipe.get("target_id") or target_id or ""),
                    evidence_resolver=builder_evidence_resolver,
                    artifact_registrar=builder_artifact_registrar,
                    capability_registry=builder_capability_registry,
                    operation_registry=builder_operation_registry,
                    validator=builder_validator,
                    use_default_workflow_policy=workflow_plan_adapter is None,
                )
                result["builder_execution"] = builder_result
                result["builder_invoked"] = bool(builder_result.get("builder_invocations"))
            return {**dict(result), "input_mode": selected_mode}

        if selected_mode in {"STRUCTURE_ONLY", "STRUCTURE_AND_INPUTS"}:
            from .project_input_intake import ProjectInputIntake, ProjectInputIntakeError

            if data_analysis_project_root is None:
                return {"status": "BLOCKED_CAPABILITY", "project_id": project_id, "input_mode": selected_mode,
                        "blockers": [{"code": "DATA_ANALYSIS_PROJECT_ROOT_REQUIRED",
                                      "message": "Structure intake requires the configured Data_analysis project root."}]}
            try:
                try:
                    data_analysis_api = _verified_data_analysis_api(data_analysis_api)
                except Exception as exc:
                    code = getattr(exc, "code", "DATA_ANALYSIS_API_UNAVAILABLE")
                    status = "BLOCKED_CAPABILITY" if getattr(exc, "status", None) == "BLOCKED_CAPABILITY" else "BLOCKED_ENVIRONMENT"
                    return {
                        "status": status, "project_id": project_id, "input_mode": selected_mode,
                        "blockers": [{"code": code, "message": str(exc)}],
                        "scientific_workflow_started": False,
                    }
                with ProjectInputIntake(
                    self.state_db_path, self.output_root,
                    project_root=project_root,
                    project_profile_resolver=profile_resolver,
                    project_profile_adapter=project_profile_adapter,
                    context_store=context_store,
                    workflow_plan_adapter=workflow_plan_adapter,
                    information_gap_loop=information_gap_loop,
                    planner=planner,
                    request_mode=selected_request_mode,
                ) as intake:
                    if selected_mode == "STRUCTURE_ONLY":
                        if structure_path is None:
                            raise ProjectInputIntakeError("STRUCTURE_SOURCE_REQUIRED", "STRUCTURE_ONLY requires structure_path.")
                        result = intake.intake_structure(
                            structure_path, project_id=project_id,
                            data_analysis_api=data_analysis_api,
                            data_analysis_project_root=data_analysis_project_root,
                            target_id=target_id, imported_by=imported_by,
                        )
                    else:
                        if source_root is None or structure_file is None or not input_files:
                            raise ProjectInputIntakeError(
                                "STRUCTURE_AND_INPUTS_REQUIRED",
                                "STRUCTURE_AND_INPUTS requires source_root, structure_file and at least one input_file.",
                            )
                        result = intake.intake_structure_with_inputs(
                            source_root, structure_file=structure_file, input_files=input_files,
                            project_id=project_id, imported_by=imported_by or "project-input-router",
                            data_analysis_api=data_analysis_api,
                            data_analysis_project_root=data_analysis_project_root,
                            target_id=target_id,
                        )
                return {**dict(result), "input_mode": selected_mode}
            except ProjectInputIntakeError as exc:
                capability = any(token in exc.code.upper() for token in ("API_UNAVAILABLE", "CAPABILITY", "PROJECT_ROOT"))
                return {
                    "status": "BLOCKED_CAPABILITY" if capability else "BLOCKED_INPUT",
                    "project_id": project_id,
                    "input_mode": selected_mode,
                    "blockers": [{"code": exc.code, "message": str(exc)}],
                    "scientific_workflow_started": False,
                }
            except Exception as exc:
                exc_status = getattr(exc, "status", None)
                status = exc_status if exc_status in {"BLOCKED_CAPABILITY", "FAILED_VERIFICATION"} else "BLOCKED_ENVIRONMENT"
                return {
                    "status": status,
                    "project_id": project_id,
                    "input_mode": selected_mode,
                    "blockers": [{
                        "code": getattr(exc, "code", "STRUCTURE_INTAKE_FAILED"),
                        "message": str(exc),
                    }],
                    "scientific_workflow_started": False,
                }

        # RESULT_FILE: one immutable Project Run is keyed by exact bytes (or the
        # existing Artifact ID), declared source class, format and Project scope.
        from .project_result_intake import ProjectResultIntakeRequest, ProjectResultIntakeService

        if bool(artifact_id) == bool(result_file):
            return {"status": "BLOCKED_INPUT", "project_id": project_id, "input_mode": selected_mode,
                    "blockers": [{"code": "RESULT_SOURCE_AMBIGUOUS",
                                  "message": "Provide exactly one of artifact_id or result_file."}]}
        if data_analysis_project_root is None:
            return {"status": "BLOCKED_CAPABILITY", "project_id": project_id, "input_mode": selected_mode,
                    "blockers": [{"code": "DATA_ANALYSIS_PROJECT_ROOT_REQUIRED",
                                  "message": "Result intake requires the configured Data_analysis project root."}]}

        resolved_input = None
        actual_sha = expected_sha256.lower() if isinstance(expected_sha256, str) else None
        actual_size = None
        original_name = None
        if result_file is not None:
            raw_path = Path(result_file).expanduser()
            current = raw_path.absolute()
            for parent in (current, *current.parents):
                if parent.is_symlink():
                    return {"status": "BLOCKED_INPUT", "project_id": project_id, "input_mode": selected_mode,
                            "blockers": [{"code": "RESULT_SOURCE_SYMLINK",
                                          "message": "Result source must not traverse a symlink."}]}
            try:
                resolved_input = raw_path.resolve(strict=True)
                if not resolved_input.is_file():
                    raise ValueError("result_file must be a regular file")
                payload = resolved_input.read_bytes()
                digest = hashlib.sha256(payload).hexdigest()
                if actual_sha and actual_sha != digest:
                    raise ValueError("result_file bytes do not match expected_sha256")
                actual_sha, actual_size = digest, len(payload)
                original_name = resolved_input.name
            except Exception as exc:
                return {"status": "BLOCKED_INPUT", "project_id": project_id, "input_mode": selected_mode,
                        "blockers": [{"code": "RESULT_SOURCE_INVALID",
                                      "message": f"{type(exc).__name__}: {exc}"}]}

        key_material = {
            "project_id": project_id,
            "mode": selected_mode,
            "artifact_id": artifact_id,
            "source_sha256": actual_sha,
            "source_type": source_type,
            "format_id": format_id,
        }
        request_sha = hashlib.sha256(json.dumps(
            key_material, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        run_id = None
        run_created = False
        rows = self.lifecycle.db.execute(
            "SELECT project_run_id, manifest_json FROM project_lifecycle_runs WHERE project_id=? ORDER BY created_at",
            (project_id,),
        ).fetchall()
        for row in rows:
            try:
                manifest = json.loads(row["manifest_json"] or "{}")
            except (TypeError, ValueError):
                continue
            prior = manifest.get("project_input") if isinstance(manifest.get("project_input"), Mapping) else {}
            if prior.get("request_sha256") == request_sha:
                run_id = str(row["project_run_id"])
                break
        if run_id is None:
            manifest = {
                "schema_version": "project-input-run/1.0.0",
                "project": {"project_id": project_id},
                "project_input": {
                    "mode": selected_mode,
                    "request_sha256": request_sha,
                    "source_type": source_type,
                    "format_id": format_id,
                    "artifact_id": artifact_id,
                    "source_sha256": actual_sha,
                    "source_size_bytes": actual_size,
                    "original_name": original_name,
                },
            }
            run_id = self.lifecycle.create(project_id, manifest)
            run_created = True
        run_root = self._run_root(run_id)
        run_root.mkdir(parents=True, exist_ok=True)
        request_record = {
            "schema_version": "project-result-intake-request/1.0.0",
            "project_id": project_id,
            "project_run_id": run_id,
            "request_sha256": request_sha,
            "artifact_id": artifact_id,
            "input_path": str(resolved_input) if resolved_input else None,
            "expected_sha256": actual_sha,
            "format_id": format_id,
            "source_type": source_type,
        }
        request_path = run_root / "result_intake_request.json"
        if not request_path.exists():
            _write_json(request_path, request_record)
        request = ProjectResultIntakeRequest(
            project_root=data_analysis_project_root,
            artifact_id=artifact_id,
            input_path=str(resolved_input) if resolved_input else None,
            expected_sha256=actual_sha,
            format_id=format_id,
            source_type=source_type,
            project_id=project_id,
            project_run_id=run_id,
        )
        try:
            data_analysis_api = _verified_data_analysis_api(data_analysis_api)
        except Exception as exc:
            code = getattr(exc, "code", "DATA_ANALYSIS_API_UNAVAILABLE")
            status = "BLOCKED_CAPABILITY" if getattr(exc, "status", None) == "BLOCKED_CAPABILITY" else "BLOCKED_ENVIRONMENT"
            blocker = {"code": code, "message": str(exc)}
            self.store.event(run_id, None, "PROJECT_RESULT_INTAKE_BLOCKED", {
                "request_sha256": request_sha, "status": status, "blockers": [blocker],
            })
            return {
                "status": status, "project_id": project_id, "project_run_id": run_id,
                "project_run_created": run_created, "input_mode": selected_mode,
                "request_sha256": request_sha, "result_intake": {
                    "status": status, "blockers": [blocker], "analysis_result": {"status": "NOT_STARTED"},
                }, "result_delivery_status": "NOT_STARTED",
            }
        receipt = ProjectResultIntakeService(
            api=data_analysis_api, workflow_store=self.store,
        ).intake(request)
        receipt_dict = receipt.to_dict()
        self.store.event(run_id, None, "PROJECT_RESULT_INTAKE_RECEIPT", {
            "request_sha256": request_sha,
            "status": receipt_dict.get("status"),
            "artifact_id": (receipt_dict.get("artifact") or {}).get("artifact_id"),
            "analysis_request_id": receipt_dict.get("analysis_request_id"),
            "analysis_response_id": receipt_dict.get("analysis_response_id"),
            "blockers": receipt_dict.get("blockers") or [],
        })
        return {
            "status": receipt_dict.get("status", "BLOCKED_ENVIRONMENT"),
            "project_id": project_id,
            "project_run_id": run_id,
            "project_run_created": run_created,
            "input_mode": selected_mode,
            "request_sha256": request_sha,
            "result_intake": receipt_dict,
            "result_delivery_status": "NOT_STARTED",
        }

    def resume_input(
        self,
        project_run_id: str,
        *,
        mode: str | None = None,
        data_analysis_api=None,
        data_analysis_project_root: str | Path | None = None,
        request_mode: str = "NEXT_STEP",
        profile_path: str | Path | None = None,
        profile_resolver=None,
        project_profile_adapter=None,
        project_root: str | Path | None = None,
        information_gap_loop=None,
        workflow_plan_adapter=None,
        context_store=None,
        semantic_transport=None,
        provider_registry=None,
        selected_model_candidate_id=None,
        model_catalog_path=None,
        planner=None,
        builder_evidence_resolver=None,
        builder_artifact_registrar=None,
        builder_capability_registry=None,
        builder_operation_registry=None,
        builder_validator=None,
        model_config: Mapping[str, Any] | None = None,
    ) -> dict:
        """Resume the same Run through its owning intake contract; never fork a new Run."""
        run = self.lifecycle.run_info(project_run_id)
        manifest = run.get("manifest") if isinstance(run.get("manifest"), Mapping) else {}
        project_id = str(run.get("project_id") or "")
        project_input = manifest.get("project_input") if isinstance(manifest.get("project_input"), Mapping) else {}
        selected_mode = str(mode or project_input.get("mode") or "").strip().upper().replace("-", "_")
        if not selected_mode:
            intake = manifest.get("intake_source") if isinstance(manifest.get("intake_source"), Mapping) else {}
            source_document = manifest.get("source_document")
            source_document = source_document if isinstance(source_document, Mapping) else {}
            if project_input.get("mode"):
                selected_mode = str(project_input.get("mode"))
            elif intake.get("mode") in {"STRUCTURE_ONLY", "STRUCTURE_AND_CALCULATION_INPUTS"}:
                selected_mode = "STRUCTURE_AND_INPUTS" if intake.get("mode") == "STRUCTURE_AND_CALCULATION_INPUTS" else "STRUCTURE_ONLY"
            elif source_document.get("source_type") == "user_statement":
                selected_mode = "TEXT"
            else:
                selected_mode = "DOCX"

        if selected_mode == "TEXT":
            result = dict(self.resume_text(
                project_run_id, profile_path=profile_path,
                profile_resolver=profile_resolver,
                project_profile_adapter=project_profile_adapter,
                project_root=project_root,
                information_gap_loop=information_gap_loop,
                workflow_plan_adapter=workflow_plan_adapter,
                request_mode=request_mode,
                context_store=context_store,
                semantic_transport=semantic_transport,
                provider_registry=provider_registry,
                selected_model_candidate_id=selected_model_candidate_id,
                model_catalog_path=model_catalog_path,
                planner=planner,
            ))
            planner_result = result.get("planner_result")
            model_recipe = planner_result.get("model_recipe") if isinstance(planner_result, Mapping) else None
            if str(request_mode or "NEXT_STEP").upper() == "NEXT_STEP" and isinstance(model_recipe, Mapping) and model_recipe.get("model_type") == "MOLECULE":
                builder_result = self.execute_builder_step_if_ready(
                    project_run_id, result,
                    target_id=model_recipe.get("target_id") if isinstance(model_recipe.get("target_id"), str) else None,
                    evidence_resolver=builder_evidence_resolver,
                    artifact_registrar=builder_artifact_registrar,
                    capability_registry=builder_capability_registry,
                    operation_registry=builder_operation_registry,
                    validator=builder_validator,
                    use_default_workflow_policy=workflow_plan_adapter is None,
                )
                result["builder_execution"] = builder_result
                result["builder_invoked"] = bool(builder_result.get("builder_invocations"))
            return {**result, "project_run_id": project_run_id, "input_mode": selected_mode}
        if selected_mode in {"STRUCTURE_ONLY", "STRUCTURE_AND_INPUTS"}:
            from .project_input_intake import ProjectInputIntake, ProjectInputIntakeError
            if data_analysis_project_root is None:
                return {"status": "BLOCKED_CAPABILITY", "project_run_id": project_run_id,
                        "blockers": [{"code": "DATA_ANALYSIS_PROJECT_ROOT_REQUIRED",
                                      "message": "Structure resume requires the configured Data_analysis project root."}]}
            try:
                data_analysis_api = _verified_data_analysis_api(data_analysis_api)
                with ProjectInputIntake(
                    self.state_db_path, self.output_root,
                    project_root=project_root,
                    project_profile_resolver=profile_resolver,
                    project_profile_adapter=project_profile_adapter,
                    context_store=context_store,
                    workflow_plan_adapter=workflow_plan_adapter,
                    information_gap_loop=information_gap_loop,
                    planner=planner,
                    request_mode=request_mode,
                ) as intake:
                    receipt = intake.resume(
                        project_run_id, data_analysis_api=data_analysis_api,
                        data_analysis_project_root=data_analysis_project_root, replan=True,
                    )
                return {**dict(receipt), "project_run_id": project_run_id, "input_mode": selected_mode}
            except ProjectInputIntakeError as exc:
                return {"status": "BLOCKED_CAPABILITY" if "API" in exc.code.upper() else "BLOCKED_INPUT",
                        "project_run_id": project_run_id,
                        "blockers": [{"code": exc.code, "message": str(exc)}]}
            except Exception as exc:
                exc_status = getattr(exc, "status", None)
                status = exc_status if exc_status in {"BLOCKED_CAPABILITY", "FAILED_VERIFICATION"} else "BLOCKED_ENVIRONMENT"
                return {
                    "status": status,
                    "project_run_id": project_run_id,
                    "input_mode": selected_mode,
                    "blockers": [{
                        "code": getattr(exc, "code", "DATA_ANALYSIS_API_UNAVAILABLE"),
                        "message": str(exc),
                    }],
                    "scientific_workflow_started": False,
                }
        if selected_mode == "RESULT_FILE":
            request_path = self._run_root(project_run_id) / "result_intake_request.json"
            if request_path.is_symlink() or not request_path.is_file():
                return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                        "blockers": [{"code": "RESULT_INTAKE_REQUEST_MISSING",
                                      "message": "The original result-intake request receipt is missing or unsafe."}]}
            record = _load_json(request_path)
            if (
                record.get("project_run_id") != project_run_id
                or record.get("project_id") != project_id
                or record.get("request_sha256") != project_input.get("request_sha256")
            ):
                return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                        "blockers": [{"code": "RESULT_INTAKE_REQUEST_SCOPE_MISMATCH",
                                      "message": "Stored result-intake request does not match the Project/Run identity or immutable request digest."}]}
            input_path = record.get("input_path")
            if input_path:
                raw_path = Path(input_path).expanduser()
                if any(parent.is_symlink() for parent in (raw_path.absolute(), *raw_path.absolute().parents)):
                    return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                            "blockers": [{"code": "RESULT_SOURCE_SYMLINK",
                                          "message": "The original result source now traverses a symlink."}]}
                try:
                    current_path = raw_path.resolve(strict=True)
                    current_bytes = current_path.read_bytes()
                except Exception as exc:
                    return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                            "blockers": [{"code": "RESULT_SOURCE_UNAVAILABLE",
                                          "message": f"{type(exc).__name__}: the original result source cannot be re-read."}]}
                current_sha = hashlib.sha256(current_bytes).hexdigest()
                if current_sha != record.get("expected_sha256"):
                    return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                            "blockers": [{"code": "RESULT_SOURCE_CHANGED",
                                          "message": "The original result bytes changed after intake; resume did not create another Project Run."}]}
            elif not record.get("artifact_id"):
                return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                        "blockers": [{"code": "RESULT_SOURCE_IDENTITY_MISSING",
                                      "message": "Stored request has neither a local input path nor an existing Artifact ID."}]}
            resumed = self.start_input(
                "RESULT_FILE", project_id=project_id,
                artifact_id=record.get("artifact_id"), result_file=input_path,
                expected_sha256=record.get("expected_sha256"), format_id=record.get("format_id"),
                source_type=record.get("source_type") or "computational_output",
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
            )
            if resumed.get("project_run_id") != project_run_id:
                return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                        "blockers": [{"code": "RESULT_RESUME_FORK_PREVENTED",
                                      "message": "Result intake identity changed; a replacement Project Run was not accepted as a resume."}]}
            return resumed
        if selected_mode == "DOCX":
            return self._continue_docx_run(
                project_run_id,
                request_mode=request_mode,
                model_config=model_config,
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
                profile_path=profile_path,
                workflow_plan_adapter=workflow_plan_adapter,
                information_gap_loop=information_gap_loop,
                context_store=context_store,
                semantic_transport=semantic_transport,
            )
        return {"status": "BLOCKED_INPUT", "project_run_id": project_run_id,
                "blockers": [{"code": "PROJECT_INPUT_MODE_UNSUPPORTED",
                              "message": f"Cannot resume input mode {selected_mode!r}."}]}



    def execute_builder_step_if_ready(
        self,
        project_run_id: str,
        planning_result: Mapping[str, Any],
        *,
        target_id: str | None = None,
        evidence_resolver=None,
        artifact_registrar=None,
        capability_registry=None,
        operation_registry=None,
        validator=None,
        use_default_workflow_policy: bool = False,
    ) -> dict:
        """Run #299 only after the shared #284 policy marks molecule execution ready.

        #283's default graph ends with a completed "builder-parameter-readiness"
        stage. This adapter appends a distinct executable molecule-conformer stage;
        it never mistakes the readiness check itself for a Builder invocation.
        """
        if not isinstance(planning_result, Mapping):
            return {"status": "BLOCKED_TECHNICAL", "project_run_id": project_run_id,
                    "builder_invocations": 0, "blockers": [{
                        "code": "BUILDER_POLICY_INPUT_REQUIRED",
                        "message": "A complete text-intake result is required to evaluate the Builder frontier.",
                    }]}
        planner_result = planning_result.get("planner_result")
        if not isinstance(planner_result, Mapping):
            planner_result = planning_result.get("model_recipe_planner_result")
        model_recipe = planner_result.get("model_recipe") if isinstance(planner_result, Mapping) else None
        if not isinstance(model_recipe, Mapping):
            return {"status": "NOT_APPLICABLE", "project_run_id": project_run_id,
                    "builder_invocations": 0, "blockers": []}
        if model_recipe.get("model_type") != "MOLECULE":
            return {"status": "NOT_APPLICABLE", "project_run_id": project_run_id,
                    "builder_invocations": 0, "blockers": []}
        if model_recipe.get("status") != "READY_FOR_REVIEW" or model_recipe.get("evidence_gaps"):
            return {"status": "BLOCKED_PROVENANCE", "project_run_id": project_run_id,
                    "builder_invocations": 0, "blockers": [{
                        "code": "BUILDER_MODEL_RECIPE_NOT_READY",
                        "message": "Only a sealed READY_FOR_REVIEW ModelRecipe without evidence gaps can reach the Builder.",
                    }]}

        run_info = self.lifecycle.run_info(project_run_id)
        project_id = str(run_info.get("project_id") or "")
        # A text-originated Run has no Structure Inventory target selected, so its
        # ModelRecipe declares no target and execution is scoped to the Run itself.
        recipe_target_id = model_recipe.get("target_id") if isinstance(model_recipe.get("target_id"), str) else None
        supplied_target_id = target_id if isinstance(target_id, str) and target_id.strip() else None
        selected_target_id = supplied_target_id or recipe_target_id
        run_level = selected_target_id is None
        if (
            model_recipe.get("project_id") != project_id
            or model_recipe.get("project_run_id") != project_run_id
            or (not run_level and recipe_target_id != selected_target_id)
        ):
            return {"status": "BLOCKED_PROVENANCE", "project_id": project_id,
                    "project_run_id": project_run_id, "builder_invocations": 0, "blockers": [{
                        "code": "BUILDER_RECIPE_SCOPE_MISMATCH",
                        "message": "ModelRecipe Project/Run/target identity does not exactly match this Project Run.",
                    }]}

        info = planning_result.get("information_gap_policy")
        info = info if isinstance(info, Mapping) else {}
        supplied_decision = info.get("policy_decision")
        if not isinstance(supplied_decision, Mapping):
            supplied_decision = planning_result.get("policy_decision")
        request_mode = str(info.get("request_mode") or
                           (supplied_decision.get("request_mode") if isinstance(supplied_decision, Mapping) else None)
                           or "NEXT_STEP").upper()
        if request_mode != "NEXT_STEP":
            return {"status": "NOT_DISPATCHED", "project_id": project_id,
                    "project_run_id": project_run_id, "builder_invocations": 0, "blockers": [{
                        "code": "BUILDER_REQUIRES_NEXT_STEP",
                        "message": "Automatic molecule Builder dispatch is scoped to NEXT_STEP; FULL_WORKFLOW requires its complete caller-owned WorkflowPlan.",
                    }]}

        # A policy decision emitted by the active workflow adapter is authoritative.
        # In particular WAITING_FOR_NEXT_STEP_INPUT must never be overwritten by a
        # convenient default graph after the Planner has asked the user a question.
        if isinstance(supplied_decision, Mapping) and not use_default_workflow_policy:
            if (
                str(supplied_decision.get("status") or "").upper() != "READY_TO_EXECUTE_NEXT_STEP"
                or supplied_decision.get("next_step_id") != "molecule-conformer-execution"
            ):
                return {
                    "status": str(supplied_decision.get("status") or "NOT_DISPATCHED"),
                    "project_id": project_id, "project_run_id": project_run_id,
                    "builder_invocations": 0,
                    "current_frontier": supplied_decision.get("next_step_id"),
                    "policy_decision": deepcopy(dict(supplied_decision)),
                    "blockers": [{
                        "code": "MOLECULE_BUILDER_NOT_CURRENT_FRONTIER",
                        "message": "The caller-owned #284 decision did not select the executable molecule-conformer stage as its ready frontier.",
                    }],
                }
            decision_payload = dict(supplied_decision)
        else:
            # #283's default plan intentionally ends at parameter-readiness. Extend
            # that default typed plan with the actual #299 execution stage below.
            # Preserve its missing fields, capability blockers and completed-stage
            # state by reusing its RunStageState, not its truncated decision.
            decision_payload = None

        # Re-evaluate against the shared #284 evaluator. The current text-intake
        # adapter supplies the two prerequisite stages; #288 adds the actual
        # registered Builder operation as a third stage, after readiness.
        try:
            if decision_payload is not None:
                raise StopIteration
            from .text_intake import _default_text_workflow_plan_adapter
            from .scientific_planning.next_step_policy import (
                CapabilityReadiness, NextStepExecutionPolicy, RunStageState, WorkflowPlan, WorkflowStep,
            )
            from .scientific_planning.molecule_conformer_execution import (
                CAPABILITY_ID, CAPABILITY_VERSION, OPERATION_ID,
            )
            from .scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY

            base = _default_text_workflow_plan_adapter(
                project_id=project_id, project_run_id=project_run_id,
                target_id=selected_target_id, planner_result=planner_result,
                request_mode="NEXT_STEP",
            )
            base_plan = base.get("workflow_plan")
            base_state = base.get("run_stage_state")
            if not isinstance(base_plan, WorkflowPlan) or not isinstance(base_state, RunStageState):
                raise TypeError("default text adapter did not return typed #284 policy inputs")
            registry = capability_registry or MODEL_PLUGIN_REGISTRY
            descriptors = registry.operation_descriptors("MOLECULE")
            operation = next((
                item for item in descriptors if isinstance(item, Mapping)
                and item.get("operation_id") == OPERATION_ID
                and item.get("capability_id") == CAPABILITY_ID
                and str(item.get("capability_version")) == CAPABILITY_VERSION
            ), None)
            registered = isinstance(operation, Mapping)
            available = bool(
                registered
                and operation.get("execution_status") == "AVAILABLE"
                and operation.get("integration_status") == "VERIFIED_FOR_SCOPE"
            )
            execution_step = WorkflowStep(
                "molecule-conformer-execution", 3,
                dependencies=("builder-parameter-readiness",),
                capability=CapabilityReadiness(
                    CAPABILITY_ID, CAPABILITY_VERSION,
                    registered=registered, available=available,
                ),
            )
            plan = WorkflowPlan(
                steps=tuple(base_plan.steps) + (execution_step,),
                goal_step_ids=("molecule-conformer-execution",),
            )
            state = RunStageState(
                project_id=base_state.project_id,
                project_run_id=base_state.project_run_id,
                target_id=base_state.target_id,
                current_stage=base_state.current_stage,
                current_step_id=base_state.current_step_id,
                completed_step_ids=base_state.completed_step_ids,
                field_evidence=base_state.field_evidence,
                generated_outputs=base_state.generated_outputs,
                dependency_fingerprints=dict(base_state.dependency_fingerprints),
                user_answer_context=base_state.user_answer_context,
                global_blockers=base_state.global_blockers,
            )
            decision = NextStepExecutionPolicy().evaluate(plan, state)
            decision_payload = decision.to_dict()
        except StopIteration:
            pass
        except Exception as exc:
            return {"status": "BLOCKED_TECHNICAL", "project_id": project_id,
                    "project_run_id": project_run_id, "builder_invocations": 0, "blockers": [{
                        "code": "BUILDER_FRONTIER_EVALUATION_FAILED",
                        "message": f"{type(exc).__name__}: the registered Builder frontier could not be evaluated.",
                    }]}

        if decision_payload.get("next_step_id") != "molecule-conformer-execution":
            return {
                "status": decision_payload.get("status", "NOT_DISPATCHED"),
                "project_id": project_id, "project_run_id": project_run_id,
                "builder_invocations": 0,
                "current_frontier": decision_payload.get("next_step_id"),
                "policy_decision": decision_payload,
                "blockers": [{
                    "code": "MOLECULE_BUILDER_NOT_CURRENT_FRONTIER",
                    "message": "The shared #284 policy selected a prerequisite, user input, or capability blocker before molecule execution.",
                }],
            }
        if decision_payload.get("status") != "READY_TO_EXECUTE_NEXT_STEP":
            return {
                "status": decision_payload.get("status"),
                "project_id": project_id, "project_run_id": project_run_id,
                "builder_invocations": 0,
                "current_frontier": decision_payload.get("next_step_id"),
                "policy_decision": decision_payload,
                "blockers": [{
                    "code": "MOLECULE_BUILDER_FRONTIER_BLOCKED",
                    "message": "The Builder operation is not available or a current prerequisite remains blocked.",
                }],
            }

        from .scientific_planning.molecule_conformer_execution import execute_molecule_conformer_step
        result = execute_molecule_conformer_step(
            project_id=project_id, project_run_id=project_run_id,
            target_id=selected_target_id, model_recipe=model_recipe,
            run_root=self._run_root(project_run_id),
            capability_registry=capability_registry,
            operation_registry=operation_registry,
            evidence_resolver=evidence_resolver,
            artifact_registrar=artifact_registrar,
            validator=validator,
        )
        payload = dict(result) if isinstance(result, Mapping) else {
            "status": "BLOCKED_TECHNICAL", "code": "BUILDER_RESULT_INVALID",
            "message": "The #299 Builder returned a non-object result.",
        }
        self.store.event(project_run_id, None, "MOLECULE_CONFORMER_BUILDER_RESULT", {
            "status": payload.get("status"), "code": payload.get("code"),
            "builder_invocations": payload.get("builder_invocations", 0),
            "scientific_approval": False,
            "artifact_registration": payload.get("artifact_registration"),
            "policy_decision_sha256": decision_payload.get("decision_sha256"),
        })
        return {
            **payload, "project_id": project_id, "project_run_id": project_run_id,
            "current_frontier": decision_payload.get("next_step_id"),
            "policy_decision": decision_payload, "scientific_approval": False,
        }

    def deliver_result(
        self,
        project_run_id: str,
        analysis_receipt: Mapping[str, Any],
        *,
        data_analysis_api=None,
        data_analysis_project_root: str | Path,
        requested_visualizations: Sequence[Any] = (),
        visualization_executor=None,
        target_id: str | None = None,
        workflow_run_id: str | None = None,
        job_record_id: str | None = None,
        scheduler_job_id: str | None = None,
        stage_records: Sequence[Mapping[str, Any]] = (),
        source_provenance: Mapping[str, Any] | None = None,
        unresolved_fields: Sequence[str] = (),
        diagnostics: Sequence[Any] = (),
    ) -> dict:
        """Deliver one completed official AnalysisRun through #292 and #303.

        This method accepts the provider's AnalysisReceipt verbatim. It does not
        synthesize a receipt from summary fields or transition ProjectLifecycle
        stages that have not actually completed.
        """
        from .project_result_delivery import (
            ProjectResultDeliveryRequest, deliver_project_result,
        )
        run = self.lifecycle.run_info(project_run_id)
        project_id = str(run.get("project_id") or "")
        try:
            verified_api = _verified_data_analysis_api(data_analysis_api)
        except Exception as exc:
            return {
                "status": "BLOCKED_CAPABILITY" if getattr(exc, "status", None) == "BLOCKED_CAPABILITY" else "BLOCKED_ENVIRONMENT",
                "project_id": project_id, "project_run_id": project_run_id,
                "blockers": [{"code": getattr(exc, "code", "DATA_ANALYSIS_API_UNAVAILABLE"),
                              "message": str(exc)}],
                "delivery_complete": False,
            }
        request = ProjectResultDeliveryRequest(
            project_id=project_id,
            project_run_id=project_run_id,
            analysis_receipt=analysis_receipt,
            target_id=target_id,
            workflow_run_id=workflow_run_id,
            job_record_id=job_record_id,
            scheduler_job_id=scheduler_job_id,
            stage_records=tuple(stage_records),
            source_provenance=dict(source_provenance or {}),
            requested_visualizations=tuple(requested_visualizations),
            unresolved_fields=tuple(unresolved_fields),
            diagnostics=tuple(diagnostics),
        )
        result = deliver_project_result(
            request,
            data_analysis_api=verified_api,
            project_root=data_analysis_project_root,
            visualization_executor=visualization_executor,
        )
        payload = result.to_dict() if callable(getattr(result, "to_dict", None)) else dict(result)
        self.store.event(project_run_id, None, "PROJECT_RESULT_DELIVERY_RECEIPT", {
            "status": payload.get("status"),
            "result_delivery_complete": payload.get("result_delivery_complete"),
            "delivery_id": payload.get("delivery_id"),
            "blockers": payload.get("blockers") or [],
        })
        return payload

    def start_from_compilation(
        self,
        source_path: str | Path,
        *,
        project_id: str,
        compilation: CompilationResult,
        compiler: str,
        project_adapter_id: str | None = None,
    ) -> dict:
        """Persist a compilation result; also used by the extracted-block E2E fixture."""
        source = Path(source_path).expanduser().resolve(strict=True)
        source_hash = _sha256(source)
        manifest = dict(compilation.manifest)
        raw_intake = manifest.get("intake_source")
        intake_source = raw_intake if isinstance(raw_intake, Mapping) else {}
        source_type = (
            str(intake_source.get("source_type") or "owner_intake")
            if intake_source else "document"
        )
        if source_type not in {"document", "owner_intake"}:
            raise ValueError(f"unsupported compilation source_type: {source_type}")
        source_record_key = "source_intake" if source_type == "owner_intake" else "source_docx"
        source_label = "Owner Intake TOML" if source_type == "owner_intake" else "Frozen DOCX"
        if source_type == "owner_intake":
            intake_file_name = intake_source.get("file_name")
            if not isinstance(intake_file_name, str) or not intake_file_name.strip():
                raise ValueError("Manifest.intake_source.file_name is missing or invalid")
            if intake_file_name != source.name:
                raise ValueError("Owner Intake TOML file name does not match Manifest.intake_source.file_name")
            if str(intake_source.get("sha256") or "").lower() != source_hash:
                raise ValueError("Owner Intake TOML bytes do not match Manifest.intake_source.sha256")
        manifest.setdefault("source_document", {})
        manifest["source_document"].update({
            "file_name": source.name, "size_bytes": source.stat().st_size,
            "sha256": source_hash, "compiler": compiler,
        })
        # Compiler/source labels (for example, a TOML Owner Intake compiler)
        # are not ProjectAdapter identities. Prefer the adapter declared by the
        # Manifest/Profile, and use the compiler argument only as a legacy
        # explicit adapter selector when no project declaration exists.
        project = manifest.get("project") if isinstance(manifest.get("project"), Mapping) else {}
        project_adapter = project.get("project_adapter") if isinstance(project.get("project_adapter"), Mapping) else {}
        overlay = manifest.get("profile_overlay") if isinstance(manifest.get("profile_overlay"), Mapping) else {}
        profile_values = overlay.get("values") if isinstance(overlay.get("values"), Mapping) else {}
        profile_adapter = profile_values.get("project_adapter") if isinstance(profile_values.get("project_adapter"), Mapping) else {}

        declared_adapter_ids = [
            value for value in (
                project.get("project_adapter_id"),
                project_adapter.get("id"),
                profile_adapter.get("id"),
            )
            if isinstance(value, str) and value.strip()
        ]
        unique_declared_adapter_ids = set(declared_adapter_ids)
        if len(unique_declared_adapter_ids) > 1:
            raise ValueError(
                f"compilation Manifest contains conflicting ProjectAdapter IDs: {sorted(unique_declared_adapter_ids)}"
            )
        declared_adapter_id = next(iter(unique_declared_adapter_ids), "")
        explicit_adapter_id = str(project_adapter_id or "").strip()
        if explicit_adapter_id and declared_adapter_id and explicit_adapter_id != declared_adapter_id:
            raise ValueError(
                "explicit ProjectAdapter ID differs from the adapter declared by the compilation Manifest/Profile"
            )
        adapter_id = explicit_adapter_id or declared_adapter_id or (
            compiler if compiler != "generic" else ""
        )
        declared_versions = [
            value for value in (
                project.get("project_adapter_version"),
                project_adapter.get("version"),
                profile_adapter.get("version"),
            )
            if isinstance(value, str) and value.strip()
        ]
        if len(set(declared_versions)) > 1:
            raise ValueError(
                f"compilation Manifest contains conflicting ProjectAdapter versions: {sorted(set(declared_versions))}"
            )
        expected_adapter_version = declared_versions[0] if declared_versions else None
        declared_api_versions = [
            value for value in (
                project_adapter.get("api_version"),
                profile_adapter.get("api_version"),
            )
            if isinstance(value, str) and value.strip()
        ]
        if any(value != PROJECT_ADAPTER_API_VERSION for value in declared_api_versions):
            raise ValueError(
                f"compilation Manifest declares an incompatible ProjectAdapter API version: {declared_api_versions}"
            )

        adapter_ref = None
        if adapter_id:
            adapter = get_project_adapter(adapter_id, expected_version=expected_adapter_version)
            if declared_api_versions and adapter.api_version not in declared_api_versions:
                raise ValueError(
                    f"ProjectAdapter {adapter_id!r} API version does not match compilation Manifest metadata"
                )
            adapter_ref = {
                "id": adapter.adapter_id,
                "version": adapter.version,
                "api_version": adapter.api_version,
            }
            manifest.setdefault("project", {})["project_adapter_id"] = adapter.adapter_id
            manifest["project"]["project_adapter_version"] = adapter.version
            manifest["project"]["project_adapter"] = dict(adapter_ref)
        run_id = self.lifecycle.create(project_id, manifest)
        root = self._run_root(run_id)
        root.mkdir(parents=True, exist_ok=False)
        source_copy = root / "source" / source.name
        source_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, source_copy)
        if _sha256(source_copy) != source_hash:
            raise ValueError(f"retained {source_label} copy failed SHA-256 verification")
        manifest_path = write_manifest(manifest, root / "manifest.json")
        manifest_hash = _sha256(manifest_path)
        diagnostics_path = _write_json(root / "compile_diagnostics.json",
                                       list(manifest.get("diagnostics", [])))
        # DOCX_INGEST is the existing source-ingest lifecycle stage. Keep its
        # output key source-type specific so TOML is never labelled as a DOCX.
        ingest_outputs = {
            source_record_key: str(source_copy),
            "source_sha256": source_hash,
            "source_size_bytes": source.stat().st_size,
        }
        if adapter_ref is not None:
            ingest_outputs.update({
                "project_adapter_id": adapter_ref["id"],
                "project_adapter_version": adapter_ref["version"],
                "project_adapter_api_version": adapter_ref["api_version"],
            })
        self.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs=ingest_outputs)
        blocking = [item for item in manifest.get("diagnostics", [])
                    if item.get("blocks_execution")]
        if blocking or manifest.get("compilation_status") == "BLOCKED":
            self.lifecycle.transition(run_id, "PLAN_COMPILE", "BLOCKED",
                outputs={"manifest_path": str(manifest_path), "manifest_sha256": manifest_hash,
                         "diagnostics_path": str(diagnostics_path),
                         "blocking_diagnostics": blocking},
                error="Blocking compilation/scientific decisions remain unresolved.")
        else:
            self.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED",
                outputs={"manifest_path": str(manifest_path), "manifest_sha256": manifest_hash,
                         "diagnostics_path": str(diagnostics_path)})
            self.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING",
                outputs={"review_required": True})
        return self.status(run_id)

    def start_from_resolved_manifest(
        self,
        resolved_manifest_path: str | Path,
        *,
        parent_manifest_path: str | Path,
        frozen_docx_path: str | Path,
        project_id: str,
        project_profile_path: str | Path,
        expected_resolved_manifest_sha256: str | None = None,
        expected_parent_manifest_sha256: str | None = None,
        expected_frozen_docx_sha256: str | None = None,
        pipeline_git_commit: str | None = None,
        project_adapter_id: str | None = None,
    ) -> dict:
        """Create a new immutable Project Run from a project-resolved Manifest validated by its adapter.

        This path does not compile a DOCX, approve a model, create a CalculationPlan,
        or start a workflow. The resolved Manifest is retained byte-for-byte as the
        Run's active manifest, while the original Manifest, Frozen DOCX and Project
        Profile are copied independently under the new Run root.
        """
        resolved_path = Path(resolved_manifest_path).expanduser().resolve(strict=True)
        parent_path = Path(parent_manifest_path).expanduser().resolve(strict=True)
        docx_path = Path(frozen_docx_path).expanduser().resolve(strict=True)
        profile_path = Path(project_profile_path).expanduser().resolve(strict=True)

        # Hash and load every input before any WorkflowStore or Run-directory write.
        resolved_sha = _sha256(resolved_path)
        parent_sha = _sha256(parent_path)
        docx_sha = _sha256(docx_path)
        profile_sha = _sha256(profile_path)
        for label, expected, actual in (
            ("resolved Manifest", expected_resolved_manifest_sha256, resolved_sha),
            ("parent Manifest", expected_parent_manifest_sha256, parent_sha),
            ("Frozen DOCX", expected_frozen_docx_sha256, docx_sha),
        ):
            if expected is not None and str(expected).lower() != actual:
                raise ValueError(
                    f"{label} SHA-256 mismatch: expected {expected}; actual {actual}"
                )

        resolved = _load_json_mapping(resolved_path, label="resolved Manifest")
        parent = _load_json_mapping(parent_path, label="parent Manifest")
        profile = _load_json_mapping(profile_path, label="Project Profile")
        _validate_manifest_schema(parent, label="parent Manifest")
        _validate_manifest_schema(resolved, label="resolved Manifest")

        if not project_id.strip():
            raise ValueError("project_id is required")
        if str(parent.get("project", {}).get("project_id") or "") != project_id:
            raise ValueError("parent Manifest project_id does not match --project-id")
        if str(resolved.get("project", {}).get("project_id") or "") != project_id:
            raise ValueError("resolved Manifest project_id does not match --project-id")
        if str(profile.get("project_id") or "") != project_id:
            raise ValueError("Project Profile project_id does not match --project-id")

        # Both Manifests must name the exact same Frozen DOCX bytes and size.
        for label, manifest in (("parent Manifest", parent), ("resolved Manifest", resolved)):
            source = manifest.get("source_document") or {}
            if str(source.get("sha256") or "").lower() != docx_sha:
                raise ValueError(
                    f"{label} source_document.sha256 does not match the supplied Frozen DOCX"
                )
            if int(source.get("size_bytes") or 0) != docx_path.stat().st_size:
                raise ValueError(f"{label} source_document.size_bytes does not match Frozen DOCX")
        if parent.get("source_document") != resolved.get("source_document"):
            raise ValueError("parent and resolved Manifest source_document records differ")

        adapter_metadata = profile.get("project_adapter") if isinstance(profile.get("project_adapter"), Mapping) else {}
        declared_adapter_id = str(adapter_metadata.get("id") or "").strip()
        selected_adapter_id = str(project_adapter_id or declared_adapter_id).strip()
        if declared_adapter_id and selected_adapter_id != declared_adapter_id:
            raise ValueError("explicit ProjectAdapter ID differs from the Project Profile declaration")
        if not selected_adapter_id:
            raise RuntimeError(
                "Project Profile does not declare a ProjectAdapter ID; resolved-manifest import is blocked"
            )
        expected_adapter_version = str(adapter_metadata.get("version") or "").strip()
        expected_adapter_api = str(adapter_metadata.get("api_version") or "").strip()
        if not expected_adapter_version or expected_adapter_api != PROJECT_ADAPTER_API_VERSION:
            raise RuntimeError(
                "Project Profile must pin a compatible ProjectAdapter implementation version and core API version"
            )
        adapter = get_project_adapter(
            selected_adapter_id,
            required_capabilities=("resolved_profile_validation",),
            expected_version=expected_adapter_version,
        )
        if adapter.api_version != expected_adapter_api:
            raise RuntimeError(
                f"ProjectAdapter {selected_adapter_id!r} API mismatch: "
                f"Profile declares {expected_adapter_api}, adapter provides {adapter.api_version}"
            )
        adapter_validation = adapter.validate_resolved_profile(parent, resolved, profile)
        compilation_status = str(adapter_validation.get("compilation_status") or "")
        if compilation_status not in {"BLOCKED", "NEEDS_REVIEW", "READY_FOR_APPROVAL"}:
            raise ValueError(f"ProjectAdapter returned unsupported compilation_status: {compilation_status}")
        project_adapter_lineage = adapter_validation.get("lineage") or {}
        if not isinstance(project_adapter_lineage, Mapping):
            raise ValueError("ProjectAdapter resolved-profile validation must return a lineage mapping")
        blocking = [
            dict(item) for item in resolved.get("diagnostics", [])
            if isinstance(item, Mapping) and item.get("blocks_execution")
        ]
        current_commit = (pipeline_git_commit or _current_pipeline_git_commit()).lower()
        if len(current_commit) not in {40, 64} or any(
            char not in "0123456789abcdef" for char in current_commit
        ):
            raise ValueError("pipeline_git_commit must be an exact hexadecimal Git commit SHA")

        # Provenance metadata is stored separately: manifest.json remains an exact
        # byte-for-byte copy of the resolved Manifest, so its declared SHA is stable.
        run_id = None
        root = None
        root_created = False
        try:
            run_id = self.lifecycle.create(project_id, resolved)
            root = self._run_root(run_id)
            root.mkdir(parents=True, exist_ok=False)
            root_created = True
            source_dir = root / "source"
            source_dir.mkdir(parents=True, exist_ok=False)

            docx_copy = source_dir / docx_path.name
            parent_copy = source_dir / "parent_manifest.json"
            resolved_source_copy = source_dir / "resolved_manifest.json"
            profile_copy = source_dir / "project_profile.json"
            active_manifest_copy = root / "manifest.json"

            shutil.copyfile(docx_path, docx_copy)
            shutil.copyfile(parent_path, parent_copy)
            shutil.copyfile(resolved_path, resolved_source_copy)
            shutil.copyfile(resolved_path, active_manifest_copy)
            shutil.copyfile(profile_path, profile_copy)

            copied_hashes = {
                "frozen_docx_sha256": _sha256(docx_copy),
                "parent_manifest_sha256": _sha256(parent_copy),
                "resolved_manifest_sha256": _sha256(active_manifest_copy),
                "resolved_manifest_source_copy_sha256": _sha256(resolved_source_copy),
                "project_profile_sha256": _sha256(profile_copy),
            }
            expected_copied_hashes = {
                "frozen_docx_sha256": docx_sha,
                "parent_manifest_sha256": parent_sha,
                "resolved_manifest_sha256": resolved_sha,
                "resolved_manifest_source_copy_sha256": resolved_sha,
                "project_profile_sha256": profile_sha,
            }
            if copied_hashes != expected_copied_hashes:
                raise RuntimeError("one or more independent Project Run source copies failed SHA-256 verification")

            lineage = {
                "schema_version": "1.0.0",
                "classification": "RESOLVED_MANIFEST_PROJECT_RUN_SOURCE_LINEAGE",
                "project_id": project_id,
                "project_run_id": run_id,
                "pipeline_git_commit": current_commit,
                "created_from": {
                    "parent_manifest": {
                        "original_path": str(parent_path),
                        "run_copy_path": str(parent_copy),
                        "sha256": parent_sha,
                    },
                    "resolved_manifest": {
                        "original_path": str(resolved_path),
                        "run_copy_path": str(resolved_source_copy),
                        "active_manifest_path": str(active_manifest_copy),
                        "sha256": resolved_sha,
                    },
                    "frozen_docx": {
                        "original_path": str(docx_path),
                        "run_copy_path": str(docx_copy),
                        "sha256": docx_sha,
                    },
                    "project_profile": {
                        "original_path": str(profile_path),
                        "run_copy_path": str(profile_copy),
                        "sha256": profile_sha,
                        "version": profile.get("schema_version"),
                        "profile_source": profile.get("profile_source"),
                    },
                },
                "project_adapter": {
                    "id": adapter.adapter_id,
                    "version": adapter.version,
                    "api_version": adapter.api_version,
                },
                "manifest_parent_relation": {
                    "verification": adapter_validation.get("verification", "PROJECT_ADAPTER_VALIDATED"),
                    "parent_manifest_sha256": parent_sha,
                    "resolved_manifest_sha256": resolved_sha,
                    "source_document_sha256": docx_sha,
                },
                **dict(project_adapter_lineage),
                "compilation_status": compilation_status,
                "remaining_diagnostics": [dict(item) for item in resolved.get("diagnostics", [])],
            }
            lineage_path = _write_json(root / "source_lineage.json", lineage)
            diagnostics_path = _write_json(
                root / "compile_diagnostics.json",
                list(resolved.get("diagnostics", [])),
            )
            lineage_sha = _sha256(lineage_path)
            manifest_outputs = {
                "manifest_path": str(active_manifest_copy),
                "manifest_sha256": resolved_sha,
                "parent_manifest_path": str(parent_copy),
                "parent_manifest_sha256": parent_sha,
                "resolved_manifest_source_copy_path": str(resolved_source_copy),
                "resolved_manifest_sha256": resolved_sha,
                "source_docx": str(docx_copy),
                "source_sha256": docx_sha,
                "project_profile_path": str(profile_copy),
                "project_profile_sha256": profile_sha,
                "source_lineage_path": str(lineage_path),
                "source_lineage_sha256": lineage_sha,
                "diagnostics_path": str(diagnostics_path),
                "blocking_diagnostics": blocking,
                "compilation_status": compilation_status,
            }
            self.lifecycle.transition(
                run_id, "DOCX_INGEST", "COMPLETED",
                outputs={
                    "source_docx": str(docx_copy),
                    "source_sha256": docx_sha,
                    "source_size_bytes": docx_copy.stat().st_size,
                    "parent_manifest_path": str(parent_copy),
                    "parent_manifest_sha256": parent_sha,
                    "resolved_manifest_path": str(active_manifest_copy),
                    "resolved_manifest_sha256": resolved_sha,
                    "project_profile_path": str(profile_copy),
                    "project_profile_sha256": profile_sha,
                    "source_lineage_path": str(lineage_path),
                    "source_lineage_sha256": lineage_sha,
                    "project_adapter_id": adapter.adapter_id,
                    "project_adapter_version": adapter.version,
                    "project_adapter_api_version": adapter.api_version,
                },
            )
            if blocking or compilation_status == "BLOCKED":
                self.lifecycle.transition(
                    run_id, "PLAN_COMPILE", "BLOCKED",
                    outputs=manifest_outputs,
                    error="Resolved Manifest retains blocking diagnostics; review is required before downstream stages.",
                )
            else:
                self.lifecycle.transition(
                    run_id, "PLAN_COMPILE", "COMPLETED",
                    outputs=manifest_outputs,
                )
                self.lifecycle.transition(
                    run_id, "EVIDENCE_REVIEW", "RUNNING",
                    outputs={
                        "review_required": True,
                        "compilation_status": compilation_status,
                        "profile_reconciliation_count": len(resolved.get("profile_reconciliation", [])),
                        "unresolved_definition_count": len(resolved.get("unresolved_definitions", [])),
                        "unresolved_structured_field_count": len(resolved.get("unresolved_structured_fields", [])),
                    },
                )
            result = self.status(run_id)
            result.update({
                "project_run_root": str(root),
                "resolved_manifest_sha256": resolved_sha,
                "parent_manifest_sha256": parent_sha,
                "frozen_docx_sha256": docx_sha,
                "project_profile_sha256": profile_sha,
                "source_lineage_sha256": lineage_sha,
                "compilation_status": compilation_status,
                "review_status": _stage_status(self.lifecycle, run_id, "EVIDENCE_REVIEW"),
                "blocking_diagnostics": blocking,
            })
            return result
        except Exception:
            if root_created and root is not None:
                shutil.rmtree(root, ignore_errors=True)
            if run_id is not None:
                self.lifecycle.discard_created_run(run_id)
            raise

    def review(self, run_id: str) -> dict:
        manifest = self.lifecycle.manifest(run_id)
        stages = self.lifecycle.stages(run_id)
        root = self._run_root(run_id)
        review_path = root / "model_review" / "model_review_package.json"
        return {
            "project_run_id": run_id, "status": self.lifecycle.run_info(run_id)["status"],
            "compilation_status": manifest.get("compilation_status"),
            "source_lineage": self._source_lineage(run_id),
            "source_document": manifest.get("source_document"),
            "manifest": manifest, "claims": manifest.get("claims", []),
            "evidence": manifest.get("evidence", []),
            "blocking_conflicts": [x for x in manifest.get("diagnostics", [])
                                   if x.get("blocks_execution")],
            "unresolved_structured_fields": manifest.get("unresolved_structured_fields", []),
            "unresolved_definitions": manifest.get("unresolved_definitions", []),
            "profile_reconciliation": manifest.get("profile_reconciliation", []),
            "confirmations": manifest.get("confirmations", []),
            "model_review_package": _load_json(review_path) if review_path.is_file() else None,
            "stages": stages,
        }

    def confirm_evidence(self, run_id: str, *, evidence_ids: list[str], confirmer: str,
                         rationale: str, changes: Mapping[str, Any]) -> dict:
        if _stage_status(self.lifecycle, run_id, "PLAN_COMPILE") != "COMPLETED":
            raise RuntimeError("evidence confirmation cannot override a blocked compilation or scientific blocker")

        # Evidence Review is the only mutable confirmation window. BLOCKED is
        # intentional here: it permits additional batches while unresolved
        # source definitions remain. Once completed, the Manifest is immutable.
        review_status = _stage_status(self.lifecycle, run_id, "EVIDENCE_REVIEW")
        if review_status not in {"RUNNING", "BLOCKED"}:
            raise RuntimeError(
                f"Manifest confirmation is closed when EVIDENCE_REVIEW is {review_status}"
            )
        downstream_stages = (
            "MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW", "MODEL_APPROVAL",
            "MODEL_ARTIFACT_FREEZE", "CALCULATION_PLAN", "WORKFLOW_EXECUTION",
            "RESULT_DELIVERY",
        )
        started = [
            stage for stage in downstream_stages
            if _stage_status(self.lifecycle, run_id, stage) != "PENDING"
        ]
        if started:
            raise RuntimeError(
                "Manifest confirmation is closed after downstream stages have started: "
                + ", ".join(started)
            )
        if not changes:
            raise ValueError("confirmation changes must describe what was confirmed or changed")

        # No Manifest read/transform or persistent write occurs before the phase
        # and downstream-stage guards above have passed.
        manifest = self.lifecycle.manifest(run_id)
        confirmed = confirm_manifest_claims(manifest, evidence_ids=evidence_ids,
                                             confirmer=confirmer, rationale=rationale)
        confirmed["confirmations"][-1]["changes"] = dict(changes)
        confirmed["confirmations"][-1]["recorded_at_unix"] = time.time()
        # Evidence IDs must remain references to the original retained-source set.
        known = {item.get("evidence_id") for item in manifest.get("evidence", [])}
        selected_ids = {str(value) for value in evidence_ids}
        if not selected_ids.issubset(known):
            raise ValueError("confirmation references an evidence ID outside this Manifest")
        confirmation = {
            "confirmed_by": confirmer,
            "rationale": rationale,
            "evidence_ids": sorted(selected_ids),
            "changes": dict(changes),
            "recorded_at_unix": confirmed["confirmations"][-1]["recorded_at_unix"],
        }
        # Apply the confirmation only to structured records whose complete
        # EvidenceRef set is covered by this explicit user-selected evidence.
        for collection in ("systems", "models", "tasks"):
            records = confirmed.get(collection)
            if not isinstance(records, list):
                continue
            for record in records:
                if not isinstance(record, dict):
                    continue
                record_ids = {
                    str(value) for value in (record.get("evidence_ids") or [])
                    if isinstance(value, str) and value
                }
                if record_ids and record_ids.issubset(selected_ids):
                    record["status"] = "CONFIRMED"
                    record["source_confirmation"] = {
                        **confirmation,
                        "evidence_ids": sorted(record_ids),
                    }
        unresolved_records = confirmed.get("unresolved_structured_fields")
        if isinstance(unresolved_records, list):
            for record in unresolved_records:
                if not isinstance(record, dict):
                    continue
                record_ids = {
                    str(value) for value in (record.get("evidence_ids") or [])
                    if isinstance(value, str) and value
                }
                if record_ids and record_ids.issubset(selected_ids):
                    record["status"] = "CONFIRMED"
                    record["source_confirmation"] = {
                        **confirmation,
                        "evidence_ids": sorted(record_ids),
                    }
        self.lifecycle.update_manifest(run_id, confirmed)
        path = _write_json(self._run_root(run_id) / "manifest.json", confirmed)
        unresolved = confirmed.get("unresolved_definitions", [])
        if unresolved:
            self.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "BLOCKED",
                inputs={"evidence_ids": list(evidence_ids), "confirmed_by": confirmer},
                outputs={"manifest_path": str(path), "remaining_unresolved": unresolved},
                error="Additional source claims remain unconfirmed.")
        else:
            self.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "COMPLETED",
                inputs={"evidence_ids": list(evidence_ids), "confirmed_by": confirmer,
                        "rationale": rationale, "changes": dict(changes)},
                outputs={"manifest_path": str(path), "manifest_sha256": _sha256(path)})
        return self.status(run_id)


    def _secondary_evidence_binding_history(self, run_id: str, project_id: str) -> list[dict]:
        """Load the append-only, Run-scoped secondary-source binding chain."""
        from .scientific_planning.bundle import canonical_sha256
        from .scientific_planning.secondary_document_evidence import validate_generated_evidence_row

        directory = self._run_root(run_id) / "secondary_evidence_bindings"
        if directory.is_symlink():
            raise ValueError("secondary Evidence binding directory must not be a symlink")
        if not directory.exists():
            return []
        if not directory.is_dir():
            raise ValueError("secondary Evidence binding directory must be a regular Run-owned directory")
        files = sorted(directory.glob("binding_revision_*.json"))
        history: list[dict] = []
        previous_sha = None
        for expected_revision, path in enumerate(files, start=1):
            if path.is_symlink() or path.name != f"binding_revision_{expected_revision:04d}.json":
                raise ValueError("secondary Evidence binding revisions are not a contiguous immutable sequence")
            record = _load_json_mapping(path, label="immutable secondary Evidence binding revision")
            if (
                record.get("schema_version") != "project-run-secondary-evidence-binding/1.0.0"
                or record.get("project_id") != project_id
                or record.get("project_run_id") != run_id
                or record.get("revision") != expected_revision
                or record.get("previous_binding_sha256") != previous_sha
                or not isinstance(record.get("sources"), list)
                or not isinstance(record.get("evidence_refs"), list)
                or not isinstance(record.get("evidence_rows", []), list)
                or not isinstance(record.get("target_evidence_bindings", []), list)
            ):
                raise ValueError("secondary Evidence binding revision identity, sequence or schema is invalid")
            digest = str(record.get("binding_sha256") or "").lower()
            body = {key: value for key, value in record.items() if key != "binding_sha256"}
            if not re.fullmatch(r"[0-9a-f]{64}", digest) or canonical_sha256(body) != digest:
                raise ValueError("secondary Evidence binding revision SHA-256 verification failed")
            source_ids = []
            artifact_ids = []
            for source in record["sources"]:
                if not isinstance(source, Mapping):
                    raise ValueError("secondary Evidence binding source entry must be an object")
                source_id = source.get("source_id")
                artifact_id = source.get("artifact_id")
                artifact = source.get("artifact")
                evidence_ids = source.get("evidence_ids")
                claim_bindings = source.get("claim_bindings", [])
                relative_path = artifact.get("stored_relative_path") if isinstance(artifact, Mapping) else None
                relative_parts = relative_path.split("/") if isinstance(relative_path, str) else []
                artifact_name = artifact.get("original_name") if isinstance(artifact, Mapping) else None
                if (
                    not isinstance(source_id, str)
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", source_id)
                    or source_id == "manifest-primary"
                    or not isinstance(artifact_id, str) or not re.fullmatch(r"ART-[A-F0-9]{16}", artifact_id)
                    or source.get("source_type") != "document"
                    or source.get("source_uri") != f"data-analysis://artifact/{artifact_id}"
                    or not re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256") or "").lower())
                    or not re.fullmatch(r"[0-9a-f]{64}", str(source.get("artifact_record_sha256") or "").lower())
                    or not re.fullmatch(r"[0-9a-f]{64}", str(source.get("artifact_snapshot_sha256") or "").lower())
                    or not isinstance(artifact, Mapping)
                    or artifact.get("artifact_id") != artifact_id
                    or artifact.get("schema_version") != "1.0.0"
                    or artifact.get("custody_class") != "original_as_received"
                    or str(artifact.get("sha256") or "").lower() != str(source.get("sha256") or "").lower()
                    or canonical_sha256(dict(artifact)) != source.get("artifact_snapshot_sha256")
                    or not isinstance(artifact_name, str) or not artifact_name.strip()
                    or "/" in artifact_name or "\\" in artifact_name
                    or Path(artifact_name).suffix.lower() not in {".docx", ".pdf"}
                    or not isinstance(artifact.get("size_bytes"), int)
                    or isinstance(artifact.get("size_bytes"), bool)
                    or artifact.get("size_bytes") <= 0
                    or not isinstance(relative_path, str) or not relative_path
                    or relative_path.startswith("/")
                    or "\\" in relative_path
                    or not relative_parts
                    or ":" in relative_parts[0]
                    or any(part in {"", ".", ".."} for part in relative_parts)
                    or not isinstance(evidence_ids, list)
                    or any(not isinstance(item, str) or not item.strip() for item in evidence_ids)
                    or len(evidence_ids) != len(set(evidence_ids))
                    or not isinstance(claim_bindings, list)
                    or any(
                        not isinstance(item, Mapping)
                        or set(item) != {"target_id", "field_path"}
                        or not isinstance(item.get("target_id"), str) or not item["target_id"].strip()
                        or not isinstance(item.get("field_path"), str) or not item["field_path"].strip()
                        for item in claim_bindings
                    )
                    or (not evidence_ids and not claim_bindings)
                ):
                    raise ValueError("secondary Evidence binding source identity or custody snapshot is invalid")
                source_ids.append(source_id)
                artifact_ids.append(artifact_id)
            if len(source_ids) != len(set(source_ids)) or len(artifact_ids) != len(set(artifact_ids)):
                raise ValueError("secondary Evidence binding revision contains duplicate source or Artifact identities")
            ref_ids = [
                item.get("evidence_id") for item in record["evidence_refs"]
                if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
            ]
            expected_ref_ids = [
                evidence_id for source in record["sources"]
                for evidence_id in source["evidence_ids"]
            ]
            if len(ref_ids) != len(record["evidence_refs"]) or sorted(ref_ids) != sorted(expected_ref_ids):
                raise ValueError("secondary Evidence binding EvidenceRefs do not match the declared evidence_ids")
            source_by_id = {
                str(source["source_id"]): source for source in record["sources"]
            }
            if len(ref_ids) != len(set(ref_ids)):
                raise ValueError("secondary Evidence binding revision contains duplicate EvidenceRef IDs")
            for ref in record["evidence_refs"]:
                source = source_by_id.get(str(ref.get("source_id") or ""))
                locator = ref.get("locator")
                if (
                    source is None
                    or ref.get("source_type") != source.get("source_type")
                    or str(ref.get("source_sha256") or "").lower() != str(source.get("sha256") or "").lower()
                    or ref.get("source_uri") != source.get("source_uri")
                    or not isinstance(locator, Mapping)
                    or not locator.get("kind") or not locator.get("value")
                ):
                    raise ValueError("secondary Evidence binding EvidenceRef differs from its source identity or locator")
            generated_rows = record.get("evidence_rows", [])
            generated_ids: set[str] = set()
            for row in generated_rows:
                if not isinstance(row, Mapping):
                    raise ValueError("secondary Evidence registration row must be an object")
                evidence_id = str(row.get("evidence_id") or "")
                source = source_by_id.get(str(row.get("source_id") or ""))
                if (
                    not evidence_id or evidence_id in generated_ids or source is None
                    or evidence_id not in ref_ids
                    or row.get("source_type") != source.get("source_type")
                    or str(row.get("source_sha256") or "").lower() != str(source.get("sha256") or "").lower()
                    or row.get("source_uri") != source.get("source_uri")
                ):
                    raise ValueError("secondary Evidence row is not uniquely bound to its custody-verified source and EvidenceRef")
                validate_generated_evidence_row(row, str(source["artifact_id"]))
                generated_ids.add(evidence_id)

            target_bindings = record.get("target_evidence_bindings", [])
            for item in target_bindings:
                if not isinstance(item, Mapping):
                    raise ValueError("secondary target Evidence binding must be an object")
                status = item.get("status")
                evidence_ids = item.get("evidence_ids")
                source = source_by_id.get(str(item.get("source_id") or ""))
                if (
                    source is None
                    or item.get("artifact_id") != source.get("artifact_id")
                    or item.get("artifact_sha256") != source.get("sha256")
                    or not isinstance(item.get("target_id"), str) or not item["target_id"]
                    or not isinstance(item.get("field_path"), str) or not item["field_path"]
                    or status not in {"SUPPORTED", "SOURCE_EVIDENCE_MISSING"}
                    or not isinstance(evidence_ids, list)
                    or len(evidence_ids) != len(set(evidence_ids))
                    or (status == "SUPPORTED" and not evidence_ids)
                    or (status == "SOURCE_EVIDENCE_MISSING" and evidence_ids)
                ):
                    raise ValueError("secondary target Evidence binding identity or support state is invalid")
                for evidence_id in evidence_ids:
                    row = next((value for value in generated_rows if value.get("evidence_id") == evidence_id), None)
                    if (
                        row is None or row.get("target_id") != item.get("target_id")
                        or row.get("claim_field_path") != item.get("field_path")
                        or row.get("source_id") != item.get("source_id")
                    ):
                        raise ValueError("secondary target Evidence binding does not point to its exact target/claim rows")

            previous_sha = digest
            history.append(record)
        return history

    def _manifest_with_secondary_evidence_bindings(
        self, run_id: str, project_id: str, manifest: Mapping[str, Any], manifest_sha256: str,
    ) -> tuple[dict, dict | None]:
        """Apply the latest verified binding as an in-memory Manifest overlay only."""
        from .scientific_planning.bundle import canonical_sha256
        from .scientific_planning.secondary_document_evidence import validate_generated_evidence_row

        history = self._secondary_evidence_binding_history(run_id, project_id)
        review_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        review_outputs = review_stage.get("outputs") or {}
        if not history:
            if any(review_outputs.get(key) not in (None, "") for key in (
                "secondary_evidence_binding_revision",
                "secondary_evidence_binding_sha256",
                "secondary_evidence_binding_path",
            )):
                raise ValueError("ProjectLifecycle references a missing secondary Evidence binding revision")
            return deepcopy(dict(manifest)), None
        binding = history[-1]
        if str(binding.get("manifest_sha256") or "").lower() != manifest_sha256.lower():
            raise ValueError(
                "secondary Evidence binding is stale for this Manifest SHA; create a new Run-scoped binding revision"
            )
        expected_binding_path = _canonical_run_relative_path(
            f"secondary_evidence_bindings/binding_revision_{int(binding['revision']):04d}.json",
            run_root=self._run_root(run_id),
        )
        observed_binding_path = _canonical_run_relative_path(
            review_outputs.get("secondary_evidence_binding_path"),
            run_root=self._run_root(run_id),
        )
        if (
            review_outputs.get("secondary_evidence_binding_revision") != binding.get("revision")
            or str(review_outputs.get("secondary_evidence_binding_sha256") or "").lower()
                != str(binding.get("binding_sha256") or "").lower()
            or observed_binding_path != expected_binding_path
        ):
            raise ValueError(
                "secondary Evidence binding is not anchored by this Run's Lifecycle record or its revision has changed"
            )
        overlay = deepcopy(dict(manifest))
        raw_sources = overlay.get("evidence_sources", [])
        if raw_sources is None:
            raw_sources = []
        if not isinstance(raw_sources, list):
            raise ValueError("Manifest.evidence_sources must be an array before secondary Evidence binding")
        source_ids = {
            str(item.get("source_id")) for item in raw_sources
            if isinstance(item, Mapping) and item.get("source_id")
        }
        raw_evidence = overlay.get("evidence", [])
        if not isinstance(raw_evidence, list):
            raise ValueError("Manifest.evidence must be an array before secondary Evidence binding")
        evidence_positions: dict[str, list[int]] = {}
        for index, item in enumerate(raw_evidence):
            if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str):
                evidence_positions.setdefault(item["evidence_id"], []).append(index)
        generated_ids = set()
        source_by_id = {
            str(item["source_id"]): item for item in binding["sources"]
        }
        for row in binding.get("evidence_rows", []):
            evidence_id = str(row.get("evidence_id") or "") if isinstance(row, Mapping) else ""
            source = source_by_id.get(str(row.get("source_id") or "")) if isinstance(row, Mapping) else None
            if (
                not evidence_id or evidence_id in generated_ids
                or evidence_id in evidence_positions or source is None
            ):
                raise ValueError("secondary Evidence registration row collides with or duplicates a Manifest Evidence ID")
            validate_generated_evidence_row(row, str(source["artifact_id"]))
            if (
                row.get("source_type") != source.get("source_type")
                or str(row.get("source_sha256") or "").lower() != str(source.get("sha256") or "").lower()
                or row.get("source_uri") != source.get("source_uri")
            ):
                raise ValueError("secondary Evidence registration row differs from its bound Artifact custody")
            raw_evidence.append(dict(row))
            evidence_positions[evidence_id] = [len(raw_evidence) - 1]
            generated_ids.add(evidence_id)
        for source in binding["sources"]:
            source_id = str(source["source_id"])
            artifact_id = str(source["artifact_id"])
            artifact = dict(source["artifact"])
            if (
                artifact.get("artifact_id") != artifact_id
                or canonical_sha256(artifact) != source.get("artifact_snapshot_sha256")
                or str(artifact.get("sha256") or "").lower() != str(source.get("sha256") or "").lower()
            ):
                raise ValueError("secondary Evidence binding Artifact snapshot integrity check failed")
            declared = next(
                (
                    item for item in raw_sources
                    if isinstance(item, Mapping) and str(item.get("source_id")) == source_id
                ),
                None,
            )
            if declared is not None:
                # A resolved-manifest Run can already declare this custody-verified
                # Artifact. Reuse that exact declaration rather than appending a
                # duplicate source, but only after every custody field matches.
                declared_artifact = declared.get("artifact")
                if (
                    source_id == "manifest-primary"
                    or str(declared.get("source_type") or "") != str(source.get("source_type") or "")
                    or str(declared.get("sha256") or declared.get("source_sha256") or "").lower()
                        != str(source.get("sha256") or "").lower()
                    or declared.get("source_uri") != source.get("source_uri")
                    or not isinstance(declared_artifact, Mapping)
                    or canonical_sha256(dict(declared_artifact))
                        != str(source.get("artifact_snapshot_sha256") or "").lower()
                ):
                    raise ValueError(
                        "Manifest-declared source conflicts with its immutable secondary Evidence binding custody"
                    )
                continue
            if source_id == "manifest-primary":
                raise ValueError("secondary Evidence binding source_id conflicts with a Manifest source declaration")
            raw_sources.append({
                "source_id": source_id,
                "source_type": source["source_type"],
                "sha256": source["sha256"],
                "source_uri": source["source_uri"],
                "artifact": artifact,
            })
            source_ids.add(source_id)
            for evidence_id in source["evidence_ids"]:
                positions = evidence_positions.get(evidence_id, [])
                if len(positions) != 1:
                    raise ValueError(
                        f"secondary Evidence binding evidence_id {evidence_id!r} does not identify exactly one Manifest Evidence row"
                    )
                item = raw_evidence[positions[0]]
                if not isinstance(item, dict):
                    raise ValueError("bound Manifest Evidence row must be an object")
                for key, expected in (
                    ("source_id", source_id), ("source_type", source["source_type"]),
                    ("source_sha256", source["sha256"]), ("source_uri", source["source_uri"]),
                ):
                    existing = item.get(key)
                    if existing is not None and existing != expected:
                        raise ValueError(
                            f"Manifest Evidence {evidence_id!r} conflicts with its immutable secondary source binding at {key}"
                        )
                    item[key] = expected
        overlay["evidence_sources"] = raw_sources
        overlay["secondary_evidence_target_bindings"] = list(
            binding.get("target_evidence_bindings") or []
        )
        supported_claim_keys = {
            (item.get("target_id"), item.get("field_path"))
            for item in overlay["secondary_evidence_target_bindings"]
            if item.get("status") == "SUPPORTED"
        }
        overlay["secondary_evidence_unresolved_claims"] = [
            dict(item) for item in overlay["secondary_evidence_target_bindings"]
            if item.get("status") == "SOURCE_EVIDENCE_MISSING"
            and (item.get("target_id"), item.get("field_path")) not in supported_claim_keys
        ]
        return overlay, binding

    @staticmethod
    def _validate_secondary_evidence_binding_refs(binding: Mapping[str, Any] | None, planning_input: Mapping[str, Any]) -> None:
        """Require every bound EvidenceRef to be reconstructed unchanged by the canonical adapter."""
        if binding is None:
            return
        from .scientific_planning.bundle import canonical_sha256

        observed: dict[str, dict] = {}
        for item in planning_input.get("evidence_refs", []):
            if not isinstance(item, Mapping) or not isinstance(item.get("evidence_id"), str):
                continue
            evidence_id = str(item["evidence_id"])
            if evidence_id in observed:
                raise ValueError(f"duplicate adapted EvidenceRef for bound evidence_id {evidence_id!r}")
            observed[evidence_id] = dict(item)
        expected = {
            str(item["evidence_id"]): dict(item)
            for item in binding.get("evidence_refs", [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        for evidence_id, expected_ref in expected.items():
            actual = observed.get(evidence_id)
            if actual is None or canonical_sha256(actual) != canonical_sha256(expected_ref):
                raise ValueError(
                    f"canonical Manifest adapter did not retain bound secondary EvidenceRef {evidence_id!r} unchanged"
                )

    def bind_secondary_evidence_sources(
        self, run_id: str, sources: Sequence[Mapping[str, Any]], *,
        expected_manifest_sha256: str, data_analysis_api: Any,
        data_analysis_project_root: str | Path,
    ) -> dict:
        """Register custody-backed DOCX/PDF Evidence rows in one Project Run.

        Both Owner Intake (TOML) and Resolved-Manifest (document) Runs are
        supported; any other retained source type is rejected. Existing Manifest
        Evidence IDs remain supported. A claim_bindings request instead supplies
        exact same-Run Inventory target/field pairs; the official parser derives
        the claim value, true locator and bounded excerpt from the reverified
        Artifact bytes. Generated rows are stored in an append-only, hash-chained
        Run-local registry and replayed into an in-memory Manifest overlay.
        Source-document bytes, the retained Manifest and the Data_analysis
        registry are never copied or modified.
        """
        from .scientific_planning.bundle import canonical_sha256
        from .scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
        from .scientific_planning.secondary_document_evidence import (
            extract_claim_evidence_rows, validate_generated_evidence_row,
        )
        from .scientific_planning.structure_inventory import validate_structure_inventory

        if isinstance(sources, (str, bytes)) or not isinstance(sources, Sequence) or not sources:
            raise ValueError("sources must be a non-empty array of typed secondary-source bindings")
        if not callable(getattr(data_analysis_api, "read_artifact_record", None)) or not callable(
            getattr(data_analysis_api, "resolve_artifact_path", None)
        ):
            raise ValueError("the pinned Data_analysis Artifact record reader and public resolver are required")
        workspace = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        if not workspace.is_dir():
            raise NotADirectoryError("Data_analysis project root must be an existing directory")

        info = self.lifecycle.run_info(run_id)
        project_id = str(info.get("project_id") or "")
        run_root = self._run_root(run_id)
        manifest_path = (run_root / "manifest.json").resolve(strict=True)
        manifest = _load_json_mapping(manifest_path, label="retained Project Run Manifest")
        if not isinstance(info.get("manifest"), Mapping) or dict(info["manifest"]) != manifest:
            raise ValueError("retained Manifest differs from the same Project Run's WorkflowStore Manifest")
        manifest_sha = _sha256(manifest_path)
        if (
            not isinstance(expected_manifest_sha256, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_manifest_sha256)
            or expected_manifest_sha256.lower() != manifest_sha.lower()
        ):
            raise ValueError("expected_manifest_sha256 does not match the exact retained Project Run Manifest bytes")
        if self.lifecycle.stage(run_id, "DOCX_INGEST").get("status") != "COMPLETED":
            raise RuntimeError("secondary Evidence binding requires this Run's completed DOCX_INGEST stage")
        if self.lifecycle.stage(run_id, "PLAN_COMPILE").get("status") != "COMPLETED":
            raise RuntimeError("secondary Evidence binding requires this Run's completed PLAN_COMPILE stage")
        source_type, _, primary_sha = _retained_manifest_source(
            manifest, self.lifecycle.stage(run_id, "DOCX_INGEST").get("outputs") or {},
        )
        if source_type not in {"owner_intake", "document"}:
            raise ValueError(
                "secondary Evidence binding supports Owner Intake and Resolved-Manifest (document) Project Runs only"
            )
        if source_type == "owner_intake":
            if str(((manifest.get("intake_source") or {}).get("sha256") or "")).lower() != primary_sha.lower():
                raise ValueError("Owner Intake TOML identity differs from the retained Project Run source bytes")
        elif str(((manifest.get("source_document") or {}).get("sha256") or "")).lower() != primary_sha.lower():
            raise ValueError("Resolved-Manifest source_document identity differs from the retained Project Run source bytes")

        raw_manifest_sources = manifest.get("evidence_sources", [])
        if raw_manifest_sources is None:
            raw_manifest_sources = []
        if not isinstance(raw_manifest_sources, list):
            raise ValueError("Manifest.evidence_sources must be an array")
        manifest_source_ids = {
            str(item.get("source_id")) for item in raw_manifest_sources
            if isinstance(item, Mapping) and item.get("source_id")
        }
        manifest_artifact_ids = {
            str((item.get("artifact") or {}).get("artifact_id"))
            for item in raw_manifest_sources
            if isinstance(item, Mapping) and isinstance(item.get("artifact"), Mapping)
            and item["artifact"].get("artifact_id")
        }
        manifest_sources_by_artifact: dict[str, list[dict]] = {}
        for item in raw_manifest_sources:
            if not isinstance(item, Mapping) or not isinstance(item.get("artifact"), Mapping):
                continue
            artifact_id = str(item["artifact"].get("artifact_id") or "")
            if artifact_id:
                manifest_sources_by_artifact.setdefault(artifact_id, []).append(dict(item))
        history = self._secondary_evidence_binding_history(run_id, project_id)
        if history:
            # Do not extend a broken, stale or Lifecycle-unanchored chain.
            self._manifest_with_secondary_evidence_bindings(
                run_id, project_id, manifest, manifest_sha,
            )
        else:
            prior_review_outputs = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW").get("outputs") or {}
            if any(prior_review_outputs.get(key) not in (None, "") for key in (
                "secondary_evidence_binding_revision",
                "secondary_evidence_binding_sha256",
                "secondary_evidence_binding_path",
            )):
                raise ValueError("ProjectLifecycle references a missing secondary Evidence binding revision")
        previous = history[-1] if history else None
        previous_sources = list(previous.get("sources") or []) if previous else []
        requested: list[dict] = []
        for raw in sources:
            if not isinstance(raw, Mapping):
                raise TypeError("each secondary source binding must be an object")
            unexpected = set(raw) - {
                "source_id", "source_type", "artifact_id", "evidence_ids", "claim_bindings",
            }
            if unexpected:
                raise ValueError("secondary source binding contains unsupported fields: " + ", ".join(sorted(unexpected)))
            source_id = raw.get("source_id")
            source_type_value = raw.get("source_type")
            artifact_id = raw.get("artifact_id")
            evidence_ids = raw.get("evidence_ids", [])
            claim_bindings = raw.get("claim_bindings", [])
            if (
                not isinstance(source_id, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", source_id)
                or source_id == "manifest-primary"
            ):
                raise ValueError("secondary source_id must be a unique, non-reserved identifier")
            if source_type_value != "document":
                raise ValueError("DOCX/PDF secondary sources must use source_type='document'")
            if not isinstance(artifact_id, str) or not re.fullmatch(r"ART-[A-F0-9]{16}", artifact_id):
                raise ValueError("secondary source artifact_id must be an official Data_analysis Artifact ID")
            if (
                not isinstance(evidence_ids, list)
                or any(
                    not isinstance(item, str) or not item.strip() or item != item.strip()
                    for item in evidence_ids
                )
                or len(evidence_ids) != len(set(evidence_ids))
            ):
                raise ValueError("evidence_ids must be a duplicate-free array of existing Manifest Evidence IDs")
            if not isinstance(claim_bindings, list):
                raise ValueError("claim_bindings must be an array of exact Inventory target/field bindings")
            normalized_claims = []
            for claim in claim_bindings:
                if (
                    not isinstance(claim, Mapping)
                    or set(claim) != {"target_id", "field_path"}
                    or not isinstance(claim.get("target_id"), str) or not claim["target_id"].strip()
                    or not isinstance(claim.get("field_path"), str) or not claim["field_path"].strip()
                ):
                    raise ValueError("each claim_binding must contain only non-empty target_id and field_path")
                normalized_claims.append({
                    "target_id": claim["target_id"].strip(),
                    "field_path": claim["field_path"].strip(),
                })
            claim_keys = [(item["target_id"], item["field_path"]) for item in normalized_claims]
            if len(claim_keys) != len(set(claim_keys)):
                raise ValueError("claim_bindings must not repeat a target_id/field_path pair")
            if not evidence_ids and not normalized_claims:
                raise ValueError("each secondary source requires evidence_ids or claim_bindings")
            requested.append({
                "source_id": source_id, "source_type": source_type_value,
                "artifact_id": artifact_id, "evidence_ids": list(evidence_ids),
                "claim_bindings": normalized_claims,
            })

        claim_inventory = None
        claim_targets: dict[str, dict] = {}
        if any(item.get("claim_bindings") for item in requested):
            inventory_path = run_root / "structure_inventory.json"
            if inventory_path.is_symlink() or not inventory_path.is_file():
                raise FileNotFoundError(
                    "claim_bindings require this same Run's pre-binding structure_inventory.json"
                )
            claim_inventory = _load_json_mapping(inventory_path, label="pre-binding Structure Inventory")
            validate_structure_inventory(claim_inventory)
            inventory_provenance = claim_inventory.get("provenance") or {}
            if (
                claim_inventory.get("project_id") != project_id
                or claim_inventory.get("project_run_id") != run_id
                or str(inventory_provenance.get("manifest_sha256") or "").lower() != manifest_sha
            ):
                raise ValueError("claim_bindings require an Inventory from this exact Project Run and Manifest SHA")
            claim_targets = {
                str(item.get("target_id")): dict(item)
                for item in claim_inventory.get("targets", [])
                if isinstance(item, Mapping) and isinstance(item.get("target_id"), str)
            }
            for source in requested:
                for claim in source.get("claim_bindings", []):
                    if claim["target_id"] not in claim_targets:
                        raise ValueError(
                            f"claim_binding target_id {claim['target_id']!r} is not present in this Run's Inventory"
                        )

        prior_ids = {str(item.get("source_id")) for item in previous_sources if isinstance(item, Mapping)}
        prior_artifacts = {str(item.get("artifact_id")) for item in previous_sources if isinstance(item, Mapping)}
        request_ids = [item["source_id"] for item in requested]
        request_artifacts = [item["artifact_id"] for item in requested]

        # A resolved-manifest Run can already declare a custody-verified
        # Data_analysis Artifact as a Manifest evidence source. Reuse that exact
        # declaration to add claim-backed EvidenceRefs; every custody field is
        # reverified against the registry record below. A second declaration of
        # the same Artifact is never appended to the Manifest overlay.
        reused_declared: dict[str, dict] = {}
        for item in previous_sources + requested:
            if not isinstance(item, Mapping):
                continue
            source_id = str(item.get("source_id") or "")
            artifact_id = str(item.get("artifact_id") or "")
            candidates = manifest_sources_by_artifact.get(artifact_id, [])
            if not candidates:
                continue
            if source_type != "document":
                raise ValueError("duplicate secondary source_id or Data_analysis Artifact identity is not allowed")
            if len(candidates) != 1:
                raise ValueError("Manifest declares this Data_analysis Artifact more than once; binding is ambiguous")
            declared = candidates[0]
            if str(declared.get("source_id") or "") != source_id:
                raise ValueError(
                    "a Manifest-declared Data_analysis Artifact must be bound with its exact declared source_id"
                )
            reused_declared[source_id] = declared
        reused_ids = set(reused_declared)
        reused_artifacts = {
            str(item.get("artifact_id") or "")
            for item in previous_sources + requested
            if isinstance(item, Mapping) and str(item.get("source_id") or "") in reused_ids
        }
        if (
            len(request_ids) != len(set(request_ids))
            or len(request_artifacts) != len(set(request_artifacts))
            or prior_ids.intersection(request_ids)
            or prior_artifacts.intersection(request_artifacts)
            or (manifest_artifact_ids - reused_artifacts).intersection(prior_artifacts | set(request_artifacts))
            or (manifest_source_ids - reused_ids).intersection(prior_ids | set(request_ids))
        ):
            raise ValueError("duplicate secondary source_id or Data_analysis Artifact identity is not allowed")
        all_inputs = [
            {
                "source_id": str(item["source_id"]),
                "source_type": str(item["source_type"]),
                "artifact_id": str(item["artifact_id"]),
                "evidence_ids": list(item.get("evidence_ids") or []),
                "claim_bindings": list(item.get("claim_bindings") or []),
                "prior": item in previous_sources,
                "prior_record": item if item in previous_sources else None,
            }
            for item in previous_sources
        ] + [
            {**item, "prior": False, "prior_record": None} for item in requested
        ]
        all_evidence_ids = [
            evidence_id for item in all_inputs for evidence_id in item["evidence_ids"]
        ]
        if len(all_evidence_ids) != len(set(all_evidence_ids)):
            raise ValueError("one Manifest Evidence ID cannot be bound to more than one secondary source")

        raw_evidence = manifest.get("evidence", [])
        if not isinstance(raw_evidence, list):
            raise ValueError("Manifest.evidence must be an array")
        evidence_positions: dict[str, list[Mapping[str, Any]]] = {}
        for item in raw_evidence:
            if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str):
                evidence_positions.setdefault(str(item["evidence_id"]), []).append(item)
        previous_rows = list(previous.get("evidence_rows") or []) if previous else []
        previous_generated_ids = {
            str(item.get("evidence_id")) for item in previous_rows
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        for evidence_id in all_evidence_ids:
            if evidence_id in previous_generated_ids:
                continue
            if len(evidence_positions.get(evidence_id, [])) != 1:
                raise ValueError(
                    f"secondary binding evidence_id {evidence_id!r} must resolve to exactly one row in this Run's Manifest "
                    "or a verified prior secondary Evidence revision"
                )

        source_records: list[dict] = []
        new_evidence_rows: list[dict] = []
        new_target_bindings: list[dict] = []
        artifact_ids_seen: set[str] = set()
        for source in all_inputs:
            artifact_id = source["artifact_id"]
            if artifact_id in artifact_ids_seen:
                raise ValueError("one Data_analysis Artifact cannot be assigned to multiple secondary source identities")
            artifact_ids_seen.add(artifact_id)
            artifact_record = data_analysis_api.read_artifact_record(str(workspace), artifact_id)
            if not isinstance(artifact_record, Mapping) or artifact_record.get("artifact_id") != artifact_id:
                raise ValueError(f"Data_analysis Artifact registry record identity mismatch: {artifact_id}")
            artifact = dict(artifact_record)
            relative_value = artifact.get("stored_relative_path") or artifact.get("relative_path")
            if not isinstance(relative_value, str) or not relative_value.strip() or "\\" in relative_value:
                raise ValueError(f"Data_analysis Artifact {artifact_id} has no safe stored-relative path")
            relative_parts = relative_value.split("/")
            if (
                relative_value.startswith("/")
                or ":" in relative_parts[0]
                or any(part in {"", ".", ".."} for part in relative_parts)
            ):
                raise ValueError(f"Data_analysis Artifact {artifact_id} has an unsafe stored-relative path")
            if (
                artifact.get("schema_version") != "1.0.0"
                or artifact.get("custody_class") != "original_as_received"
                or artifact.get("source_class") not in {
                    "instrument_raw", "instrument_export", "author_processed", "computational_output",
                    "ml_output", "published_dataset", "literature_document", "manuscript_asset", "other", "unknown",
                }
            ):
                raise ValueError(f"Data_analysis Artifact {artifact_id} lacks supported original-as-received custody metadata")
            original_name = artifact.get("original_name")
            if (
                not isinstance(original_name, str) or not original_name.strip()
                or "/" in original_name or "\\" in original_name
                or Path(original_name).suffix.lower() not in {".docx", ".pdf"}
            ):
                raise ValueError(f"secondary Artifact {artifact_id} must have a DOCX/PDF basename")
            size_bytes = artifact.get("size_bytes")
            sha = str(artifact.get("sha256") or "").lower()
            if not isinstance(size_bytes, int) or isinstance(size_bytes, bool) or size_bytes <= 0:
                raise ValueError(f"Data_analysis Artifact {artifact_id} has an invalid size_bytes")
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                raise ValueError(f"Data_analysis Artifact {artifact_id} has an invalid SHA-256")
            if (
                artifact.get("parse_status") not in {"not_attempted", "parsed", "partial", "failed", "unsupported", "ambiguous"}
                or artifact.get("quality_status") not in {
                    "not_assessed", "acceptable", "acceptable_with_caveat", "suspect", "failed_qc", "unreadable",
                }
                or artifact.get("analysis_eligibility") not in {
                    "not_assessed", "eligible", "eligible_with_caveat", "ineligible", "pending_author_decision",
                }
                or artifact.get("use_status") not in {
                    "undecided", "candidate", "used", "not_used", "pending_author_decision",
                }
            ):
                raise ValueError(f"Data_analysis Artifact {artifact_id} has unsupported registry status metadata")
            resolved_raw = Path(data_analysis_api.resolve_artifact_path(str(workspace), artifact_id))
            if resolved_raw.is_symlink():
                raise ValueError(f"Data_analysis Artifact {artifact_id} resolver returned a symlink")
            resolved = resolved_raw.resolve(strict=True)
            try:
                resolved.relative_to(workspace)
            except ValueError as exc:
                raise ValueError(f"Data_analysis Artifact {artifact_id} resolves outside its project root") from exc
            expected_path = workspace.joinpath(*relative_parts).resolve(strict=True)
            if resolved != expected_path or not resolved.is_file():
                raise ValueError(f"Data_analysis Artifact {artifact_id} resolver path does not match its registered relative path")
            if (
                resolved.name != original_name
                or resolved.stat().st_size != size_bytes
                or _sha256(resolved).lower() != sha
            ):
                raise ValueError(f"Data_analysis Artifact {artifact_id} bytes, basename or size do not match its custody record")

            if not source.get("prior"):
                for claim in source.get("claim_bindings", []):
                    extracted = extract_claim_evidence_rows(
                        resolved,
                        artifact_id=artifact_id,
                        source_id=str(source["source_id"]),
                        source_sha256=sha,
                        source_uri=f"data-analysis://artifact/{artifact_id}",
                        target=claim_targets[str(claim["target_id"])],
                        field_path=str(claim["field_path"]),
                    )
                    target_binding = dict(extracted["target_binding"])
                    target_binding["artifact_sha256"] = sha
                    target_binding["source_uri"] = f"data-analysis://artifact/{artifact_id}"
                    new_target_bindings.append(target_binding)
                    for row in extracted["evidence_rows"]:
                        validate_generated_evidence_row(row, artifact_id)
                        if any(existing.get("evidence_id") == row["evidence_id"] for existing in new_evidence_rows):
                            raise ValueError("duplicate generated Evidence ID within one secondary binding revision")
                        new_evidence_rows.append(dict(row))
                        source["evidence_ids"].append(str(row["evidence_id"]))
                if len(source["evidence_ids"]) != len(set(source["evidence_ids"])):
                    raise ValueError("generated secondary Evidence IDs collide with explicitly supplied Evidence IDs")

            # Persist only the Artifact fields required by the existing Manifest adapter.
            artifact_snapshot = {
                key: artifact[key] for key in (
                    "schema_version", "artifact_id", "custody_class", "source_class",
                    "original_name", "stored_relative_path", "size_bytes", "sha256",
                    "parse_status", "quality_status", "analysis_eligibility", "use_status",
                ) if key in artifact
            }
            if "stored_relative_path" not in artifact_snapshot:
                artifact_snapshot["stored_relative_path"] = relative_value
            artifact_record_sha = canonical_sha256(artifact)
            prior_record = source.get("prior_record")
            if prior_record is not None and (
                prior_record.get("artifact_record_sha256") != artifact_record_sha
                or canonical_sha256(prior_record.get("artifact") or {}) != canonical_sha256(artifact_snapshot)
            ):
                raise ValueError(f"previously bound Data_analysis Artifact {artifact_id} registry record changed")
            source_uri = f"data-analysis://artifact/{artifact_id}"
            declared_source = reused_declared.get(str(source["source_id"]))
            if declared_source is not None:
                declared_artifact = declared_source.get("artifact")
                if (
                    str(declared_source.get("source_type") or "") != "document"
                    or str(declared_source.get("sha256") or declared_source.get("source_sha256") or "").lower() != sha
                    or declared_source.get("source_uri") != source_uri
                    or not isinstance(declared_artifact, Mapping)
                    or canonical_sha256(dict(declared_artifact)) != canonical_sha256(artifact_snapshot)
                ):
                    raise ValueError(
                        f"Manifest-declared source for {artifact_id} conflicts with its custody-verified Data_analysis record"
                    )
            source_records.append({
                "source_id": source["source_id"],
                "source_type": "document",
                "artifact_id": artifact_id,
                "sha256": sha,
                "source_uri": source_uri,
                "artifact_record_sha256": artifact_record_sha,
                "artifact_snapshot_sha256": canonical_sha256(artifact_snapshot),
                "artifact": artifact_snapshot,
                "file_name": original_name,
                "size_bytes": size_bytes,
                "evidence_ids": list(source["evidence_ids"]),
                "claim_bindings": list(source.get("claim_bindings") or []),
            })

        generated_evidence_rows = previous_rows + new_evidence_rows
        target_evidence_bindings = (
            list(previous.get("target_evidence_bindings") or []) if previous else []
        ) + new_target_bindings
        overlay = deepcopy(dict(manifest))
        overlay_sources = list(overlay.get("evidence_sources") or [])
        for source in source_records:
            if source["source_id"] in reused_ids:
                # Already declared by the retained Manifest with matching custody.
                continue
            overlay_sources.append({
                "source_id": source["source_id"],
                "source_type": "document",
                "sha256": source["sha256"],
                "source_uri": source["source_uri"],
                "artifact": source["artifact"],
            })
        overlay["evidence_sources"] = overlay_sources
        overlay_evidence = overlay.get("evidence")
        if not isinstance(overlay_evidence, list):
            raise ValueError("Manifest.evidence must be an array before secondary Evidence rows are registered")
        for row in generated_evidence_rows:
            evidence_id = str(row.get("evidence_id") or "")
            if (
                not evidence_id
                or evidence_id in evidence_positions
                or len([item for item in generated_evidence_rows if item.get("evidence_id") == evidence_id]) != 1
            ):
                raise ValueError("generated secondary Evidence ID collides with an existing or duplicate Manifest Evidence ID")
            artifact_id = next(
                (
                    str(source["artifact_id"]) for source in source_records
                    if source.get("source_id") == row.get("source_id")
                ),
                "",
            )
            if not artifact_id:
                raise ValueError("generated secondary Evidence row has no source in the immutable binding")
            validate_generated_evidence_row(row, artifact_id)
            overlay_evidence.append(dict(row))
            evidence_positions[evidence_id] = [len(overlay_evidence) - 1]
        overlay["secondary_evidence_target_bindings"] = target_evidence_bindings
        supported_claim_keys = {
            (item.get("target_id"), item.get("field_path"))
            for item in target_evidence_bindings if item.get("status") == "SUPPORTED"
        }
        overlay["secondary_evidence_unresolved_claims"] = [
            dict(item) for item in target_evidence_bindings
            if item.get("status") == "SOURCE_EVIDENCE_MISSING"
            and (item.get("target_id"), item.get("field_path")) not in supported_claim_keys
        ]
        for source in source_records:
            for evidence_id in source["evidence_ids"]:
                rows = [
                    item for item in overlay_evidence
                    if isinstance(item, dict) and item.get("evidence_id") == evidence_id
                ]
                if len(rows) != 1:
                    raise ValueError(f"secondary Evidence {evidence_id!r} is not unique in the in-memory Manifest overlay")
                row = rows[0]
                for key, value in (
                    ("source_id", source["source_id"]), ("source_type", "document"),
                    ("source_sha256", source["sha256"]), ("source_uri", source["source_uri"]),
                ):
                    if row.get(key) is not None and row.get(key) != value:
                        raise ValueError(f"Manifest Evidence {evidence_id!r} conflicts with its custody-verified Artifact binding")
                    row[key] = value

        planning_input = adapt_manifest_for_scientific_planning(
            overlay, project_id=project_id, project_run_id=run_id,
            manifest_sha256=manifest_sha,
        )
        observed_refs = [
            dict(item) for item in planning_input.get("evidence_refs", [])
            if isinstance(item, Mapping)
        ]
        refs_by_id = {
            str(item.get("evidence_id")): item for item in observed_refs
            if isinstance(item.get("evidence_id"), str)
        }
        if len(refs_by_id) != len(observed_refs):
            raise ValueError("canonical Manifest adapter returned duplicate secondary EvidenceRef IDs")
        expected_refs = []
        for source in source_records:
            for evidence_id in source["evidence_ids"]:
                ref = refs_by_id.get(evidence_id)
                if (
                    ref is None
                    or ref.get("source_id") != source["source_id"]
                    or ref.get("source_type") != "document"
                    or str(ref.get("source_sha256") or "").lower() != source["sha256"]
                    or ref.get("source_uri") != source["source_uri"]
                    or not isinstance(ref.get("locator"), Mapping)
                    or not ref["locator"].get("kind") or not ref["locator"].get("value")
                ):
                    raise ValueError(
                        f"secondary Evidence {evidence_id!r} does not produce a custody-matched typed EvidenceRef with its true locator"
                    )
                expected_refs.append(ref)

        revision = (int(previous["revision"]) + 1) if previous else 1
        previous_sha = str(previous["binding_sha256"]) if previous else None
        body = {
            "schema_version": "project-run-secondary-evidence-binding/1.0.0",
            "project_id": project_id,
            "project_run_id": run_id,
            "manifest_sha256": manifest_sha,
            "revision": revision,
            "previous_binding_sha256": previous_sha,
            "sources": source_records,
            "evidence_rows": generated_evidence_rows,
            "target_evidence_bindings": target_evidence_bindings,
            "evidence_refs": sorted(expected_refs, key=lambda item: str(item.get("evidence_id") or "")),
        }
        binding = {**body, "binding_sha256": canonical_sha256(body)}
        binding_directory = run_root / "secondary_evidence_bindings"
        binding_directory.mkdir(parents=True, exist_ok=True)
        binding_path = binding_directory / f"binding_revision_{revision:04d}.json"
        if binding_path.exists() or binding_path.is_symlink():
            raise FileExistsError("refusing to overwrite an immutable secondary Evidence binding revision")
        binding_relative_path = _canonical_run_relative_path(
            binding_path.relative_to(run_root), run_root=run_root,
        )
        _write_json(binding_path, binding)

        # A new binding invalidates the prior Review result until it is rebuilt.
        review_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        review_outputs = dict(review_stage.get("outputs") or {})
        review_outputs.update({
            "secondary_evidence_binding_revision": revision,
            "secondary_evidence_binding_sha256": binding["binding_sha256"],
            "secondary_evidence_binding_path": binding_relative_path,
            "evidence_review_status": "EVIDENCE_REVIEW_BLOCKED",
        })
        self.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "BLOCKED",
            inputs=review_stage.get("inputs") or {},
            outputs=review_outputs,
            error="Secondary Evidence binding revision changed; rebuild Evidence Review before downstream use.",
        )
        return {
            "status": "SECONDARY_EVIDENCE_BOUND",
            "project_id": project_id,
            "project_run_id": run_id,
            "manifest_sha256": manifest_sha,
            "binding_revision": revision,
            "binding_sha256": binding["binding_sha256"],
            "binding_path": binding_relative_path,
            "bound_sources": [
                {
                    "source_id": item["source_id"], "source_type": item["source_type"],
                    "artifact_id": item["artifact_id"], "sha256": item["sha256"],
                    "file_name": item["file_name"], "size_bytes": item["size_bytes"],
                    "evidence_ids": list(item["evidence_ids"]),
                }
                for item in source_records
            ],
            "evidence_ref_count": len(expected_refs),
            "generated_evidence_row_count": len(new_evidence_rows),
            "supported_claim_count": sum(1 for item in new_target_bindings if item.get("status") == "SUPPORTED"),
            "missing_claim_count": sum(1 for item in new_target_bindings if item.get("status") == "SOURCE_EVIDENCE_MISSING"),
            "no_builder_invoked": True,
            "no_artifact_registered": True,
        }

    def build_manifest_evidence_review(
        self, run_id: str, *, capability_routes: Mapping[str, Any] | None = None,
    ) -> dict:
        """Build and persist the deterministic Evidence Review package for this exact Project Run.

        The package is read-only with respect to approvals and scientific choices. Its
        immutable file reference and digest are recorded in the existing EVIDENCE_REVIEW
        lifecycle stage. A blocked or stale package never authorizes Builder execution.
        """
        from .scientific_planning.bundle import canonical_sha256
        from .scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
        from .scientific_planning.manifest_evidence_review import build_manifest_evidence_review

        def blocked(category: str, code: str, message: str, *, field_path: str = "evidence_review") -> dict:
            diagnostic = {
                "code": code, "category": category, "field_path": field_path,
                "message": message, "project_run_id": run_id,
            }
            result = {
                "status": "EVIDENCE_REVIEW_BLOCKED",
                "project_run_id": run_id,
                "gate": {
                    "status": "EVIDENCE_REVIEW_BLOCKED", "ready": False,
                    "blockers": [{
                        "category": category, "field_path": field_path, "reason": message,
                    }],
                    "downstream_implementation_blockers": [],
                },
                "diagnostics": [diagnostic],
                "no_builder_invoked": True, "no_artifact_registered": True,
                "workflow_created": False, "calculation_plan_created": False,
            }
            try:
                stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
                if (
                    _stage_status(self.lifecycle, run_id, "PLAN_COMPILE") == "COMPLETED"
                    and stage.get("status") in {"RUNNING", "BLOCKED", "COMPLETED"}
                ):
                    outputs = dict(stage.get("outputs") or {})
                    outputs.update({
                        "evidence_review_status": "EVIDENCE_REVIEW_BLOCKED",
                        "evidence_review_diagnostics": [diagnostic],
                    })
                    self.lifecycle.transition(
                        run_id, "EVIDENCE_REVIEW", "BLOCKED",
                        inputs=stage.get("inputs") or {}, outputs=outputs, error=message,
                    )
            except (KeyError, RuntimeError, ValueError):
                pass
            return result

        try:
            info = self.lifecycle.run_info(run_id)
            project_id = str(info.get("project_id") or "")
            run_root = self._run_root(run_id)
            manifest_path = run_root / "manifest.json"
            if not manifest_path.is_file():
                return blocked(
                    "SOURCE_EVIDENCE_MISSING", "RUN_MANIFEST_NOT_PERSISTED",
                    f"Project Run Manifest is missing: {manifest_path}",
                )
            manifest_bytes = manifest_path.read_bytes()
            try:
                manifest = json.loads(manifest_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                return blocked(
                    "SOURCE_EVIDENCE_MISSING", "RUN_MANIFEST_INVALID",
                    f"Project Run Manifest is not valid UTF-8 JSON: {type(exc).__name__}",
                )
            if not isinstance(manifest, Mapping):
                return blocked(
                    "SOURCE_EVIDENCE_MISSING", "RUN_MANIFEST_NOT_OBJECT",
                    "Project Run Manifest must be a JSON object.",
                )
            if canonical_sha256(manifest) != canonical_sha256(info.get("manifest") or {}):
                return blocked(
                    "SOURCE_CONFLICT", "LIFECYCLE_MANIFEST_MISMATCH",
                    "The retained Manifest bytes differ from the Manifest snapshot in ProjectLifecycle.",
                )
            manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

            ingest_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
            ingest_outputs = ingest_stage.get("outputs") or {}
            try:
                source_type, source_path, source_sha = _retained_manifest_source(manifest, ingest_outputs)
            except (OSError, TypeError, ValueError) as exc:
                source_key = "intake_source" if isinstance(manifest.get("intake_source"), Mapping) else "source_document"
                message = str(exc)
                code = (
                    "FROZEN_DOCX_SHA_MISMATCH"
                    if source_key == "source_document" and "bytes do not match" in message
                    else "RETAINED_SOURCE_IDENTITY_INVALID"
                )
                return blocked(
                    "SOURCE_CONFLICT", code,
                    f"{type(exc).__name__}: {exc}",
                    field_path=source_key,
                )

            planning_manifest, secondary_binding = self._manifest_with_secondary_evidence_bindings(
                run_id, project_id, manifest, manifest_sha,
            )
            planning_input = adapt_manifest_for_scientific_planning(
                planning_manifest, project_id=project_id, project_run_id=run_id,
                manifest_sha256=manifest_sha,
            )
            if not isinstance(planning_input, Mapping):
                return blocked(
                    "IMPLEMENTATION_GAP", "MANIFEST_ADAPTER_INVALID_OUTPUT",
                    "Manifest adapter did not return a mapping.",
                )
            planning_input = dict(planning_input)
            self._validate_secondary_evidence_binding_refs(secondary_binding, planning_input)
            identity = planning_input.get("project") or {}
            provenance = planning_input.get("provenance") or {}
            if (
                planning_input.get("schema_version") != "manifest-planning-input/v1"
                or str(identity.get("project_id") or "") != project_id
                or str(identity.get("project_run_id") or "") != run_id
                or str(provenance.get("manifest_sha256") or "").lower() != manifest_sha
                or str(provenance.get("source_document_sha256") or "").lower() != source_sha
                or str(provenance.get("source_type") or "") != source_type
            ):
                return blocked(
                    "SOURCE_CONFLICT", "MANIFEST_ADAPTER_LINEAGE_MISMATCH",
                    "Manifest adapter output does not match the exact Project ID, Project Run ID, Manifest bytes and retained source SHA.",
                )

            review_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
            stage_outputs = review_stage.get("outputs") or {}
            raw_owner_approvals = stage_outputs.get("owner_approvals", [])
            # A matching Manifest/DOCX digest alone is not sufficient to reuse an
            # approval from an unrelated Run. Cross-Run transfer is accepted only
            # through _inherit_source_identity_owner_approvals(), which rewrites
            # the child identity after verifying the direct parent/source lineage.
            owner_approvals = [
                dict(item) for item in raw_owner_approvals
                if isinstance(item, Mapping)
                and str(item.get("project_run_id") or "") == run_id
            ] if isinstance(raw_owner_approvals, list) else []
            planning_input["owner_approvals"] = owner_approvals

            # Lifecycle approvals are accepted only after the existing Dossier,
            # immutable revision, parent/child and source-EvidenceRef checks pass.
            approved_decisions = []
            decision_rows = self.lifecycle.approved_scientific_decisions_for_revision(run_id)
            decision_evidence_refs = list(planning_input.get("decision_evidence_refs") or [])
            decision_refs_by_id = {
                str(item.get("evidence_id")): item
                for item in decision_evidence_refs
                if isinstance(item, Mapping) and item.get("evidence_id")
            }
            manifest_evidence_refs = {
                str(item.get("evidence_id")): item
                for item in planning_input.get("evidence_refs", [])
                if isinstance(item, Mapping) and item.get("evidence_id")
            }
            if decision_rows:
                from .scientific_planning.planning_orchestrator import _lifecycle_decision_to_task2_record
                for row in decision_rows:
                    record = dict(_lifecycle_decision_to_task2_record(self, run_id, row))
                    # The helper above validates the actual parent revision,
                    # immutable Dossier, approval, selected option and every
                    # source EvidenceRef. Bind that record to this exact child
                    # Run and expose those already-validated Dossier refs to
                    # the PR #61 validator; they remain references, not copies
                    # of literature content or new Evidence registry entries.
                    record["applicable_scope"] = f"Project Run {run_id}"
                    nested_decision = record.get("decision_record")
                    if isinstance(nested_decision, Mapping):
                        nested_decision = dict(nested_decision)
                        nested_decision["applicable_scope"] = f"Project Run {run_id}"
                        record["decision_record"] = nested_decision
                    for ref in record.get("source_evidence_refs", []):
                        if not isinstance(ref, Mapping) or not ref.get("evidence_id"):
                            raise ValueError("validated Lifecycle DecisionRecord contains a malformed source EvidenceRef")
                        evidence_id = str(ref["evidence_id"])
                        current = manifest_evidence_refs.get(evidence_id)
                        if current is not None and canonical_sha256(current) != canonical_sha256(ref):
                            raise ValueError(
                                f"DecisionRecord EvidenceRef {evidence_id!r} conflicts with a Frozen-DOCX EvidenceRef"
                            )
                        current = decision_refs_by_id.get(evidence_id)
                        if current is not None:
                            if canonical_sha256(current) != canonical_sha256(ref):
                                raise ValueError(
                                    f"DecisionRecord EvidenceRef {evidence_id!r} conflicts with another Dossier EvidenceRef"
                                )
                            continue
                        decision_refs_by_id[evidence_id] = dict(ref)
                        decision_evidence_refs.append(dict(ref))
                    approved_decisions.append(record)
            # Dossier EvidenceRefs stay in a separate, Run-local view. The PR #61
            # Manifest evidence_refs array remains exclusively SHA-bound to the
            # retained source and is never polluted with literature source hashes.
            planning_input["decision_evidence_refs"] = decision_evidence_refs
            planning_input["approved_decisions"] = approved_decisions

            selected_target_id = None
            selected_target_evidence_ids: list[str] = []
            try:
                selection_scope = self.validate_structure_selection(run_id)
                selected_ids = [
                    str(item) for item in (selection_scope.get("selection", {}).get("selected_target_ids") or [])
                ]
                if len(selected_ids) == 1:
                    target_rows = [
                        item for item in (selection_scope.get("inventory", {}).get("targets") or [])
                        if isinstance(item, Mapping) and str(item.get("target_id") or "") == selected_ids[0]
                    ]
                    if len(target_rows) == 1:
                        selected_target_id = selected_ids[0]
                        collected: set[str] = set()

                        def collect_target_evidence(value: Any) -> None:
                            if isinstance(value, Mapping):
                                for key, nested in value.items():
                                    if key == "evidence_id" and isinstance(nested, str) and nested.strip():
                                        collected.add(nested.strip())
                                    elif key in {"evidence_ids", "source_evidence_ids"} and isinstance(nested, list):
                                        collected.update(
                                            str(item).strip() for item in nested
                                            if isinstance(item, str) and item.strip()
                                        )
                                    else:
                                        collect_target_evidence(nested)
                            elif isinstance(value, list):
                                for nested in value:
                                    collect_target_evidence(nested)

                        collect_target_evidence(target_rows[0])
                        selected_target_evidence_ids = sorted(collected)
            except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError):
                selected_target_id = None
                selected_target_evidence_ids = []

            raw_target_owner_reviews = stage_outputs.get("target_owner_reviews", [])
            target_owner_reviews = [
                dict(item) for item in raw_target_owner_reviews
                if isinstance(item, Mapping)
                and str(item.get("project_run_id") or "") == run_id
            ] if isinstance(raw_target_owner_reviews, list) else []
            # An Owner review is usable only while its exact pre-review package
            # remains available and byte/canonical identities still match. This
            # prevents replaying a valid decision against a changed review package.
            verified_target_owner_reviews = []
            seen_reviewed_item_ids: set[str] = set()
            for review in target_owner_reviews:
                payload = review.get("payload")
                authorization = review.get("authorization")
                if not isinstance(payload, Mapping) or not isinstance(authorization, Mapping):
                    raise ValueError("stored target Owner review has no payload or authorization receipt")
                package_id = str(payload.get("package_id") or "")
                package_sha = str(payload.get("package_sha256") or "").lower()
                if (
                    not package_id or not re.fullmatch(r"[0-9a-f]{64}", package_sha)
                    or payload.get("project_id") != project_id
                    or payload.get("project_run_id") != run_id
                    or payload.get("target_id") != selected_target_id
                    or payload.get("manifest_sha256") != manifest_sha
                    or payload.get("source_sha256") != source_sha
                    or review.get("evidence_review_package_id") != package_id
                    or review.get("evidence_review_package_sha256") != package_sha
                    or review.get("manifest_sha256") != manifest_sha
                    or review.get("source_sha256") != source_sha
                ):
                    raise ValueError("stored target Owner review is stale or belongs to another target/source/package")
                archived_package_path = run_root / "evidence_review_packages" / f"{package_id}.json"
                if archived_package_path.is_symlink() or not archived_package_path.is_file():
                    raise ValueError("stored target Owner review's immutable Evidence Review package is missing")
                archived_package = _load_json_mapping(
                    archived_package_path, label="pre-review immutable Evidence Review package",
                )
                archived_body = dict(archived_package)
                archived_sha = str(archived_body.pop("evidence_review_package_sha256", "")).lower()
                if (
                    archived_package.get("package_id") != package_id
                    or archived_sha != package_sha
                    or canonical_sha256(archived_body) != package_sha
                    or archived_sha != str(payload.get("package_sha256") or "").lower()
                ):
                    raise ValueError("stored target Owner review's Evidence Review package digest failed verification")
                if archived_package.get("target_scope", {}).get("selected_target_id") != selected_target_id:
                    raise ValueError("stored target Owner review's archived package has a different target scope")
                archived_items = {
                    str(item.get("item_id")): item
                    for item in (archived_package.get("review_items") or [])
                    if isinstance(item, Mapping) and item.get("item_id")
                }
                payload_items = payload.get("items")
                if not isinstance(payload_items, list) or not payload_items:
                    raise ValueError("stored target Owner review has no explicitly selected review items")
                decision_key = str(payload.get("decision_key") or "")
                if decision_key not in {
                    "evidence_review.mention_only_review",
                    "evidence_review.fact_confirmation",
                }:
                    raise ValueError("stored target Owner review has an unregistered decision key")
                for reviewed_item in payload_items:
                    if not isinstance(reviewed_item, Mapping):
                        raise ValueError("stored target Owner review item payload is malformed")
                    item_id = str(reviewed_item.get("item_id") or "")
                    archived_item = archived_items.get(item_id)
                    base_match = bool(
                        item_id and item_id not in seen_reviewed_item_ids
                        and isinstance(archived_item, Mapping)
                        and archived_item.get("selected_target_id") == selected_target_id
                    )
                    if decision_key == "evidence_review.mention_only_review":
                        item_match = base_match and (
                            archived_item.get("category") == "MENTION_ONLY_REQUIRES_OWNER_REVIEW"
                            and archived_item.get("target_scope_status") == "TARGET_REFERENCED"
                            and archived_item.get("target_review_item_sha256") == reviewed_item.get("review_item_sha256")
                        )
                    else:
                        archived_state = archived_item.get("current_state") if isinstance(archived_item, Mapping) else None
                        item_match = base_match and (
                            archived_item.get("category") == "SOURCE_BACKED_FACT"
                            and isinstance(archived_state, Mapping)
                            and archived_state.get("resolution_status") == "SOURCE_BACKED_UNCONFIRMED"
                            and archived_item.get("fact_review_item_sha256") == reviewed_item.get("review_item_sha256")
                            and reviewed_item.get("review_item_sha256") == str(payload.get("evidence_review_sha256") or "").lower()
                        )
                    if not item_match:
                        raise ValueError("stored target Owner review item no longer matches its archived package")
                    seen_reviewed_item_ids.add(item_id)
                payload_sha = str(review.get("decision_payload_sha256") or "").lower()
                if canonical_sha256(payload) != payload_sha:
                    raise ValueError("stored target Owner review payload SHA-256 failed verification")
                expected_dispositions = (
                    {"APPROVE", "REJECT"} if decision_key == "evidence_review.mention_only_review"
                    else {"CONFIRM_FACT"}
                )
                expected_authorization = {
                    "project_id": project_id,
                    "project_run_id": run_id,
                    "target_id": selected_target_id,
                    "principal": payload.get("owner_identity"),
                    "authority": payload.get("owner_authority"),
                    "decision_key": decision_key,
                    "decision_payload_sha256": payload_sha,
                }
                if (
                    authorization.get("authorized") is not True
                    or authorization.get("explicit_confirmation") is not True
                    or any(authorization.get(key) != value for key, value in expected_authorization.items())
                    or not all(str(authorization.get(key) or "").strip() for key in (
                        "authorization_id", "provider", "confirmation_method", "actor_trust", "verified_at",
                    ))
                    or payload.get("decision_key") != decision_key
                    or payload.get("disposition") not in expected_dispositions
                ):
                    raise PermissionError("stored target Owner review authorization receipt is not valid for this exact payload")
                verified_target_owner_reviews.append(review)
            target_owner_reviews = verified_target_owner_reviews

            package = build_manifest_evidence_review(
                planning_manifest, planning_input,
                expected_manifest_sha256=manifest_sha,
                expected_source_sha256=source_sha,
                source_type=source_type,
                capability_routes=capability_routes,
                selected_target_id=selected_target_id,
                selected_target_evidence_ids=selected_target_evidence_ids,
                target_owner_reviews=target_owner_reviews,
            )
            if not isinstance(package, Mapping):
                return blocked(
                    "IMPLEMENTATION_GAP", "EVIDENCE_REVIEW_API_INVALID_OUTPUT",
                    "build_manifest_evidence_review did not return a mapping.",
                )
            package = dict(package)
            package_gate = package.get("gate")
            package_lineage = package.get("source_lineage")
            if not isinstance(package_gate, Mapping) or not isinstance(package_lineage, Mapping):
                return blocked(
                    "IMPLEMENTATION_GAP", "EVIDENCE_REVIEW_PACKAGE_INCOMPLETE",
                    "Evidence Review package is missing its structured gate or source lineage.",
                )
            if (
                str(package_lineage.get("manifest_sha256") or "").lower() != manifest_sha
                or str(package_lineage.get("source_sha256") or "").lower() != source_sha
                or str(package_lineage.get("source_type") or "") != source_type
                or str((package.get("project") or {}).get("project_id") or "") != project_id
                or str((package.get("project") or {}).get("project_run_id") or "") != run_id
            ):
                return blocked(
                    "SOURCE_CONFLICT", "EVIDENCE_REVIEW_PACKAGE_LINEAGE_MISMATCH",
                    "Evidence Review package identity or source SHA does not match this Project Run.",
                )
            package_id = str(package.get("package_id") or "")
            package_sha = str(package.get("evidence_review_package_sha256") or "")
            if not package_id or not re.fullmatch(r"[0-9a-fA-F]{64}", package_sha):
                return blocked(
                    "IMPLEMENTATION_GAP", "EVIDENCE_REVIEW_PACKAGE_DIGEST_MISSING",
                    "Evidence Review package must include a stable package_id and 64-character package SHA-256.",
                )

            package_dir = run_root / "evidence_review_packages"
            package_dir.mkdir(parents=True, exist_ok=True)
            package_path = package_dir / f"{package_id}.json"
            markdown_path = package_dir / f"{package_id}.md"
            if package_path.exists():
                existing = _load_json_mapping(package_path, label="immutable Evidence Review package")
                if canonical_sha256(existing) != canonical_sha256(package):
                    return blocked(
                        "SOURCE_CONFLICT", "EVIDENCE_REVIEW_PACKAGE_ID_COLLISION",
                        "An existing immutable Evidence Review package ID resolves to different package bytes.",
                    )
            else:
                _write_json(package_path, package)
            markdown = package.get("markdown_summary")
            if isinstance(markdown, str):
                if markdown_path.exists() and markdown_path.read_text(encoding="utf-8") != markdown:
                    return blocked(
                        "SOURCE_CONFLICT", "EVIDENCE_REVIEW_MARKDOWN_COLLISION",
                        "An existing Evidence Review Markdown package differs for the same package ID.",
                    )
                if not markdown_path.exists():
                    markdown_path.write_text(markdown.rstrip() + "\n", encoding="utf-8")

            dossier_result = self._persist_manifest_decision_dossier(
                run_id, planning_input, package.get("decision_dossier_proposal_inputs") or [],
                manifest_sha256=manifest_sha, origin="manifest_evidence_review",
            )
            ready = package_gate.get("status") == "EVIDENCE_REVIEW_READY" and package_gate.get("ready") is True
            outputs = dict(stage_outputs)
            if dossier_result and dossier_result.get("dossier_id"):
                outputs["decision_dossier_id"] = dossier_result["dossier_id"]
                outputs["decision_dossier_sha256"] = dossier_result["dossier_sha256"]
                outputs["decision_dossier_path"] = dossier_result["json_path"]
            if dossier_result:
                outputs["decision_dossier_status"] = dossier_result.get("status", "PERSISTED")
                outputs["decision_dossier_rejected_proposals"] = list(
                    dossier_result.get("rejected_proposals") or []
                )
            outputs.update({
                "evidence_review_status": "EVIDENCE_REVIEW_READY" if ready else "EVIDENCE_REVIEW_BLOCKED",
                "evidence_review_package_id": package_id,
                "evidence_review_package_path": str(package_path),
                "evidence_review_markdown_path": str(markdown_path) if isinstance(markdown, str) else None,
                "evidence_review_package_sha256": package_sha.lower(),
                "evidence_review_package_file_sha256": _sha256(package_path),
                "evidence_review_manifest_sha256": manifest_sha,
                "evidence_review_source_sha256": source_sha,
                "evidence_review_source_type": source_type,
                "secondary_evidence_binding_revision": (
                    secondary_binding.get("revision") if secondary_binding else None
                ),
                "secondary_evidence_binding_sha256": (
                    secondary_binding.get("binding_sha256") if secondary_binding else None
                ),
                "evidence_review_blockers": list(package_gate.get("blockers") or []),
                "downstream_implementation_blockers": list(
                    package_gate.get("downstream_implementation_blockers") or []
                ),
            })
            new_status = "COMPLETED" if ready else "BLOCKED"
            if (
                review_stage.get("status") != new_status
                or outputs != stage_outputs
            ):
                self.lifecycle.transition(
                    run_id, "EVIDENCE_REVIEW", new_status,
                    inputs=review_stage.get("inputs") or {}, outputs=outputs,
                    error=None if ready else "Manifest Evidence Review has actionable blockers.",
                )
            return {
                "status": "EVIDENCE_REVIEW_READY" if ready else "EVIDENCE_REVIEW_BLOCKED",
                "project_run_id": run_id,
                "package_id": package_id,
                "package_sha256": package_sha.lower(),
                "secondary_evidence_binding_revision": (
                    secondary_binding.get("revision") if secondary_binding else None
                ),
                "secondary_evidence_binding_sha256": (
                    secondary_binding.get("binding_sha256") if secondary_binding else None
                ),
                "package_path": str(package_path),
                "markdown_path": str(markdown_path) if isinstance(markdown, str) else None,
                "gate": dict(package_gate),
                "diagnostics": list(package_gate.get("blockers") or []),
                "downstream_implementation_blockers": list(
                    package_gate.get("downstream_implementation_blockers") or []
                ),
                "package": package,
                "decision_dossier": dossier_result,
                "no_builder_invoked": True, "no_artifact_registered": True,
                "workflow_created": False, "calculation_plan_created": False,
            }
        except (KeyError, OSError, TypeError, ValueError, RuntimeError, ImportError) as exc:
            category = "IMPLEMENTATION_GAP" if isinstance(exc, ImportError) else "SOURCE_CONFLICT"
            return blocked(
                category, "EVIDENCE_REVIEW_BUILD_FAILED",
                f"{type(exc).__name__}: {exc}",
            )

    def review_evidence_mention_only(
        self, run_id: str, *, target_id: str, item_ids: Sequence[str],
        disposition: str, owner_identity: str, owner_authority: str,
        authorization_ref: str, rationale: str, owner_authorizer,
    ) -> dict:
        """Review selected-target mention_only items with one payload-bound Owner authorization."""
        from .scientific_planning.bundle import canonical_sha256

        if disposition not in {"APPROVE", "REJECT"}:
            raise ValueError("mention_only disposition must be APPROVE or REJECT")
        if not str(target_id or "").strip():
            raise ValueError("an exact selected target_id is required")
        if not str(owner_identity or "").strip() or owner_authority not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}:
            raise ValueError("owner_identity and a registered Owner authority are required")
        if not str(authorization_ref or "").strip() or not str(rationale or "").strip():
            raise ValueError("authorization_ref and a non-empty Owner rationale are required")
        if not callable(owner_authorizer):
            raise PermissionError("OWNER_AUTHORIZATION_PROVIDER_UNAVAILABLE; no Evidence Review decision was written")
        normalized_ids = [str(item).strip() for item in item_ids if isinstance(item, str) and item.strip()]
        if not normalized_ids or len(normalized_ids) != len(set(normalized_ids)):
            raise ValueError("one or more unique --item-id values are required")

        current = self.build_manifest_evidence_review(run_id)
        package = current.get("package") if isinstance(current, Mapping) else None
        if not isinstance(package, Mapping):
            raise ValueError("a current, persisted Evidence Review package is required before mention_only review")
        scope = self.validate_structure_selection(run_id)
        selected_ids = [
            str(item) for item in (scope.get("selection", {}).get("selected_target_ids") or [])
        ]
        if selected_ids != [str(target_id)]:
            raise ValueError("mention_only review requires the exact single currently selected target")
        package_scope = package.get("target_scope") if isinstance(package.get("target_scope"), Mapping) else {}
        if package_scope.get("selected_target_id") != target_id:
            raise ValueError("Evidence Review package is not bound to the exact selected target")

        project_id = str((package.get("project") or {}).get("project_id") or "")
        project_run_id = str((package.get("project") or {}).get("project_run_id") or "")
        lineage = package.get("source_lineage") if isinstance(package.get("source_lineage"), Mapping) else {}
        manifest_sha = str(lineage.get("manifest_sha256") or "").lower()
        source_sha = str(lineage.get("source_sha256") or "").lower()
        package_id = str(package.get("package_id") or "")
        package_sha = str(package.get("evidence_review_package_sha256") or "").lower()
        if (
            project_run_id != run_id or not project_id
            or not re.fullmatch(r"[0-9a-f]{64}", manifest_sha)
            or not re.fullmatch(r"[0-9a-f]{64}", source_sha)
            or not package_id or not re.fullmatch(r"[0-9a-f]{64}", package_sha)
        ):
            raise ValueError("Evidence Review package has incomplete exact-run source/package identity")

        items_by_id = {
            str(item.get("item_id")): item
            for item in (package.get("review_items") or [])
            if isinstance(item, Mapping) and item.get("item_id")
        }
        selected_items = []
        for item_id in normalized_ids:
            item = items_by_id.get(item_id)
            if (
                not isinstance(item, Mapping)
                or item.get("category") != "MENTION_ONLY_REQUIRES_OWNER_REVIEW"
                or item.get("selected_target_id") != target_id
                or item.get("target_scope_status") != "TARGET_REFERENCED"
                or item.get("target_owner_review_status") != "PENDING_OWNER_REVIEW"
            ):
                raise ValueError(f"Evidence Review item {item_id!r} is not a pending mention_only item for this exact target")
            item_identity = {
                "selected_target_id": target_id,
                "claim_id": item.get("claim_id"),
                "field_path": item.get("field_path"),
                "raw_value": item.get("raw_value"),
                "evidence_ref_ids": list(item.get("evidence_ref_ids") or []),
                "source_manifest_path": item.get("source_manifest_path"),
            }
            item_sha = canonical_sha256(item_identity)
            if item_sha != item.get("target_review_item_sha256"):
                raise ValueError(f"Evidence Review item {item_id!r} identity digest is stale")
            selected_items.append({"item_id": item_id, "review_item_sha256": item_sha})

        decision_key = "evidence_review.mention_only_review"
        payload = {
            "schema_version": "evidence-review-mention-only-owner-decision/v1",
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "package_id": package_id,
            "package_sha256": package_sha,
            "manifest_sha256": manifest_sha,
            "source_sha256": source_sha,
            "decision_key": decision_key,
            "disposition": disposition,
            "items": sorted(selected_items, key=lambda item: item["item_id"]),
            "owner_identity": str(owner_identity).strip(),
            "owner_authority": str(owner_authority).strip(),
            "authorization_ref": str(authorization_ref).strip(),
            "rationale": str(rationale).strip(),
        }
        payload_sha = canonical_sha256(payload)
        authorization = owner_authorizer(
            project_id=project_id, project_run_id=run_id, target_id=target_id,
            decision_key=decision_key, decision_payload_sha256=payload_sha,
            owner_identity=str(owner_identity).strip(),
            owner_authority=str(owner_authority).strip(),
            authorization_ref=str(authorization_ref).strip(),
        )
        expected_auth = {
            "project_id": project_id, "project_run_id": run_id, "target_id": target_id,
            "principal": str(owner_identity).strip(), "authority": str(owner_authority).strip(),
            "decision_key": decision_key, "decision_payload_sha256": payload_sha,
        }
        if (
            not isinstance(authorization, Mapping)
            or authorization.get("authorized") is not True
            or any(str(authorization.get(key) or "") != value for key, value in expected_auth.items())
            or authorization.get("explicit_confirmation") is not True
            or not str(authorization.get("actor_trust") or "").strip()
            or not str(authorization.get("confirmation_method") or "").strip()
            or not str(authorization.get("authorization_id") or "").strip()
            or not str(authorization.get("provider") or "").strip()
            or not str(authorization.get("verified_at") or "").strip()
        ):
            raise PermissionError("OWNER_AUTHORIZATION_DENIED: exact target, item list and Evidence Review package confirmation is required")
        verified_authorization = {
            "authorized": True,
            **{key: authorization[key] for key in expected_auth},
            "authorization_id": str(authorization["authorization_id"]),
            "provider": str(authorization["provider"]).strip(),
            "explicit_confirmation": True,
            "confirmation_method": str(authorization["confirmation_method"]).strip(),
            "actor_trust": str(authorization["actor_trust"]).strip(),
            "verified_at": str(authorization["verified_at"]),
        }
        record_id = "mention-only-review-" + canonical_sha256({
            "payload": payload, "authorization": verified_authorization,
        })[:24]
        record = {
            "schema_version": "evidence-review-target-owner-review/v1",
            "review_record_id": record_id,
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "manifest_sha256": manifest_sha,
            "source_sha256": source_sha,
            "evidence_review_package_id": package_id,
            "evidence_review_package_sha256": package_sha,
            "disposition": "OWNER_APPROVED_FOR_TARGET" if disposition == "APPROVE" else "OWNER_REJECTED_FOR_TARGET",
            "items": selected_items,
            "payload": payload,
            "decision_payload_sha256": payload_sha,
            "authorization": verified_authorization,
        }
        stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        outputs = dict(stage.get("outputs") or {})
        existing = outputs.get("target_owner_reviews", [])
        existing = list(existing) if isinstance(existing, list) else []
        existing_ids = {
            str(entry.get("review_record_id")) for entry in existing if isinstance(entry, Mapping)
        }
        existing_items = {
            str(item.get("item_id"))
            for entry in existing if isinstance(entry, Mapping)
            for item in (entry.get("items") or []) if isinstance(item, Mapping)
        }
        if set(normalized_ids).intersection(existing_items) or record_id in existing_ids:
            raise RuntimeError("a target-scoped mention_only Owner review already exists for one or more selected items")
        outputs["target_owner_reviews"] = existing + [record]
        self.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "BLOCKED",
            inputs=stage.get("inputs") or {}, outputs=outputs,
            error="target-scoped mention_only Owner review recorded; Evidence Review refresh is required",
        )
        refreshed = self.build_manifest_evidence_review(run_id)
        return {
            "status": "MENTION_ONLY_OWNER_REVIEW_RECORDED",
            "project_run_id": run_id,
            "target_id": target_id,
            "review_record_id": record_id,
            "disposition": record["disposition"],
            "decision_payload_sha256": payload_sha,
            "evidence_review": refreshed,
            "builder_invoked": False,
            "artifact_registered": False,
        }

    def confirm_evidence_fact(
        self, run_id: str, *, target_id: str, item_id: str,
        evidence_review_sha256: str, owner_identity: str, owner_authority: str,
        authorization_ref: str, rationale: str, owner_authorizer,
    ) -> dict:
        """Explicitly confirm one in-scope, source-backed but unconfirmed fact.

        This channel never clears SOURCE_EVIDENCE_MISSING or SOURCE_CONFLICT and
        never creates or repairs an EvidenceRef. It binds one exact review item,
        its digest, the selected target and the immutable Evidence Review package.
        """
        from .scientific_planning.bundle import canonical_sha256

        target_id = str(target_id or "").strip()
        item_id = str(item_id or "").strip()
        evidence_review_sha256 = str(evidence_review_sha256 or "").strip().lower()
        if not target_id or not item_id:
            raise ValueError("an exact target_id and item_id are required")
        if not re.fullmatch(r"[0-9a-f]{64}", evidence_review_sha256):
            raise ValueError("--evidence-review-sha256 must be a 64-character SHA-256 digest")
        if not str(owner_identity or "").strip() or owner_authority not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}:
            raise ValueError("owner_identity and a registered Owner authority are required")
        if not str(authorization_ref or "").strip() or not str(rationale or "").strip():
            raise ValueError("authorization_ref and a non-empty Owner rationale are required")
        if not callable(owner_authorizer):
            raise PermissionError("OWNER_AUTHORIZATION_PROVIDER_UNAVAILABLE; no Evidence Review decision was written")

        current = self.build_manifest_evidence_review(run_id)
        package = current.get("package") if isinstance(current, Mapping) else None
        if not isinstance(package, Mapping):
            raise ValueError("a current, persisted Evidence Review package is required before fact confirmation")
        scope = self.validate_structure_selection(run_id)
        selected_ids = [str(item) for item in (scope.get("selection", {}).get("selected_target_ids") or [])]
        if selected_ids != [target_id]:
            raise ValueError("fact confirmation requires the exact single currently selected target")
        package_scope = package.get("target_scope") if isinstance(package.get("target_scope"), Mapping) else {}
        if package_scope.get("selected_target_id") != target_id:
            raise ValueError("Evidence Review package is not bound to the exact selected target")

        project_id = str((package.get("project") or {}).get("project_id") or "")
        project_run_id = str((package.get("project") or {}).get("project_run_id") or "")
        lineage = package.get("source_lineage") if isinstance(package.get("source_lineage"), Mapping) else {}
        manifest_sha = str(lineage.get("manifest_sha256") or "").lower()
        source_sha = str(lineage.get("source_sha256") or "").lower()
        package_id = str(package.get("package_id") or "")
        package_sha = str(package.get("evidence_review_package_sha256") or "").lower()
        if (
            project_run_id != run_id or not project_id
            or not re.fullmatch(r"[0-9a-f]{64}", manifest_sha)
            or not re.fullmatch(r"[0-9a-f]{64}", source_sha)
            or not package_id or not re.fullmatch(r"[0-9a-f]{64}", package_sha)
        ):
            raise ValueError("Evidence Review package has incomplete exact-run source/package identity")

        items_by_id = {
            str(item.get("item_id")): item
            for item in (package.get("review_items") or [])
            if isinstance(item, Mapping) and item.get("item_id")
        }
        item = items_by_id.get(item_id)
        if not isinstance(item, Mapping):
            raise ValueError(f"Evidence Review item {item_id!r} does not exist in the current package")
        category = str(item.get("category") or "")
        if category in {"SOURCE_EVIDENCE_MISSING", "SOURCE_CONFLICT"}:
            raise ValueError(
                f"Evidence Review item {item_id!r} is {category}; it cannot be cleared by fact confirmation"
            )
        current_state = item.get("current_state") if isinstance(item.get("current_state"), Mapping) else {}
        required_decision = item.get("required_decision") if isinstance(item.get("required_decision"), Mapping) else {}
        item_sha = str(item.get("fact_review_item_sha256") or "").lower()
        if (
            category != "SOURCE_BACKED_FACT"
            or current_state.get("resolution_status") != "SOURCE_BACKED_UNCONFIRMED"
            or item.get("blocks_evidence_review") is not True
            or item.get("selected_target_id") != target_id
            or item.get("fact_confirmation_status") != "PENDING_OWNER_CONFIRMATION"
            or required_decision.get("type") != "EXPLICIT_OWNER_FACT_CONFIRMATION"
            or required_decision.get("item_id") != item_id
            or not item_sha or item_sha != evidence_review_sha256
        ):
            raise ValueError(
                f"Evidence Review item {item_id!r} is not a pending, in-scope SOURCE_BACKED_UNCONFIRMED fact"
            )
        if not all(
            str(evidence_id).strip() for evidence_id in (item.get("evidence_ref_ids") or [])
        ):
            raise ValueError(f"Evidence Review item {item_id!r} has no verifiable EvidenceRef lineage")

        decision_key = "evidence_review.fact_confirmation"
        selected_item = {
            "item_id": item_id,
            "review_item_sha256": evidence_review_sha256,
            "field_path": str(item.get("field_path") or ""),
            "resolution_status": "SOURCE_BACKED_UNCONFIRMED",
        }
        payload = {
            "schema_version": "evidence-review-fact-confirmation-owner-decision/v1",
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "package_id": package_id,
            "package_sha256": package_sha,
            "manifest_sha256": manifest_sha,
            "source_sha256": source_sha,
            "decision_key": decision_key,
            "disposition": "CONFIRM_FACT",
            "evidence_review_sha256": evidence_review_sha256,
            "items": [selected_item],
            "owner_identity": str(owner_identity).strip(),
            "owner_authority": str(owner_authority).strip(),
            "authorization_ref": str(authorization_ref).strip(),
            "rationale": str(rationale).strip(),
        }
        payload_sha = canonical_sha256(payload)
        authorization = owner_authorizer(
            project_id=project_id, project_run_id=run_id, target_id=target_id,
            decision_key=decision_key, decision_payload_sha256=payload_sha,
            owner_identity=str(owner_identity).strip(),
            owner_authority=str(owner_authority).strip(),
            authorization_ref=str(authorization_ref).strip(),
        )
        expected_auth = {
            "project_id": project_id, "project_run_id": run_id, "target_id": target_id,
            "principal": str(owner_identity).strip(), "authority": str(owner_authority).strip(),
            "decision_key": decision_key, "decision_payload_sha256": payload_sha,
        }
        if (
            not isinstance(authorization, Mapping)
            or authorization.get("authorized") is not True
            or any(str(authorization.get(key) or "") != value for key, value in expected_auth.items())
            or authorization.get("explicit_confirmation") is not True
            or not str(authorization.get("actor_trust") or "").strip()
            or not str(authorization.get("confirmation_method") or "").strip()
            or not str(authorization.get("authorization_id") or "").strip()
            or not str(authorization.get("provider") or "").strip()
            or not str(authorization.get("verified_at") or "").strip()
        ):
            raise PermissionError(
                "OWNER_AUTHORIZATION_DENIED: exact target, item digest and Evidence Review package confirmation is required"
            )
        verified_authorization = {
            "authorized": True,
            **{key: authorization[key] for key in expected_auth},
            "authorization_id": str(authorization["authorization_id"]),
            "provider": str(authorization["provider"]).strip(),
            "explicit_confirmation": True,
            "confirmation_method": str(authorization["confirmation_method"]).strip(),
            "actor_trust": str(authorization["actor_trust"]).strip(),
            "verified_at": str(authorization["verified_at"]),
        }
        record_id = "fact-confirmation-" + canonical_sha256({
            "payload": payload, "authorization": verified_authorization,
        })[:24]
        record = {
            "schema_version": "evidence-review-fact-owner-confirmation/v1",
            "review_record_id": record_id,
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "manifest_sha256": manifest_sha,
            "source_sha256": source_sha,
            "evidence_review_package_id": package_id,
            "evidence_review_package_sha256": package_sha,
            "disposition": "OWNER_CONFIRMED_FACT",
            "items": [selected_item],
            "payload": payload,
            "decision_payload_sha256": payload_sha,
            "authorization": verified_authorization,
        }
        stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        outputs = dict(stage.get("outputs") or {})
        existing = outputs.get("target_owner_reviews", [])
        existing = list(existing) if isinstance(existing, list) else []
        existing_ids = {
            str(entry.get("review_record_id")) for entry in existing if isinstance(entry, Mapping)
        }
        existing_items = {
            str(entry_item.get("item_id"))
            for entry in existing if isinstance(entry, Mapping)
            for entry_item in (entry.get("items") or []) if isinstance(entry_item, Mapping)
        }
        if item_id in existing_items or record_id in existing_ids:
            raise RuntimeError("an Owner fact confirmation already exists for this Evidence Review item")
        outputs["target_owner_reviews"] = existing + [record]
        self.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "BLOCKED",
            inputs=stage.get("inputs") or {}, outputs=outputs,
            error="target-scoped source-backed fact confirmation recorded; Evidence Review refresh is required",
        )
        refreshed = self.build_manifest_evidence_review(run_id)
        return {
            "status": "FACT_OWNER_CONFIRMATION_RECORDED",
            "project_run_id": run_id,
            "target_id": target_id,
            "item_id": item_id,
            "review_record_id": record_id,
            "decision_payload_sha256": payload_sha,
            "evidence_review": refreshed,
            "builder_invoked": False,
            "artifact_registered": False,
        }

    def submit_owner_scientific_decision(
        self, run_id: str, *, target_id: str, decision_key: str, decision_value: Any,
        owner_identity: str, owner_authority: str, authorization_ref: str,
        rationale: str, source_evidence_ids: Sequence[str],
        owner_authorizer, expires_at: str | None = None,
    ) -> dict:
        """Submit one exact target-scoped Owner decision after external authorization."""
        from .scientific_planning.bundle import canonical_sha256
        from .scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning

        allowed_keys = {
            "model_recipe.model_type",
            "model_recipe.target_definition.scientific_role",
            "model_recipe.construction_mode",
            "model_recipe.composition",
            "model_recipe.electronic_state.charge",
            "model_recipe.electronic_state.multiplicity",
            "model_recipe.electronic_state.multiplicities",
        }
        parameter_prefix = "model_recipe.construction_steps.parameters."
        parameter_name = (
            decision_key[len(parameter_prefix):]
            if isinstance(decision_key, str) and decision_key.startswith(parameter_prefix)
            else None
        )
        if decision_key not in allowed_keys and not (
            isinstance(parameter_name, str)
            and parameter_name
            and "." not in parameter_name
            and parameter_name.replace("_", "a").isalnum()
        ):
            raise ValueError(f"unsupported Owner decision key: {decision_key!r}")
        if not str(owner_identity or "").strip() or owner_authority not in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"}:
            raise ValueError("owner_identity and a registered PROJECT_OWNER/AUTHORIZED_DELEGATE authority are required")
        if not str(authorization_ref or "").strip():
            raise ValueError("authorization_ref is required")
        if not str(rationale or "").strip():
            raise ValueError("a non-empty Owner rationale is required")
        if not callable(owner_authorizer):
            raise PermissionError("OWNER_AUTHORIZATION_PROVIDER_UNAVAILABLE; no DecisionRecord was written")

        if decision_key == "model_recipe.model_type":
            from .scientific_planning.model_recipe_planner import _normalise_model_type
            normalized_model_type = _normalise_model_type(decision_value)
            if normalized_model_type is None:
                raise ValueError(
                    "model_recipe.model_type must resolve to a registered ModelRecipe capability; "
                    "no family is inferred or defaulted"
                )
            decision_value = normalized_model_type
        elif decision_key == "model_recipe.target_definition.scientific_role":
            if not isinstance(decision_value, str) or not decision_value.strip():
                raise ValueError("model_recipe.target_definition.scientific_role must be explicit non-empty text")
            decision_value = decision_value.strip()
        elif decision_key == "model_recipe.construction_mode":
            if decision_value != "OWNER_APPROVED_BUILDER_GENERATION":
                raise ValueError("model_recipe.construction_mode must explicitly be OWNER_APPROVED_BUILDER_GENERATION")
        elif decision_key == "model_recipe.composition":
            if (
                not isinstance(decision_value, Mapping) or not decision_value
                or any(
                    not isinstance(symbol, str) or not symbol.strip()
                    or isinstance(count, bool) or not isinstance(count, int) or count < 1
                    for symbol, count in decision_value.items()
                )
            ):
                raise ValueError("model_recipe.composition must be an explicit element -> positive-integer count mapping")
            decision_value = dict(decision_value)
        elif decision_key == "model_recipe.electronic_state.charge":
            if isinstance(decision_value, bool) or not isinstance(decision_value, int):
                raise ValueError("model_recipe.electronic_state.charge must be an explicit integer")
        elif decision_key == "model_recipe.electronic_state.multiplicity":
            if isinstance(decision_value, bool) or not isinstance(decision_value, int) or decision_value < 1:
                raise ValueError("model_recipe.electronic_state.multiplicity must be an integer >= 1")
        elif decision_key == "model_recipe.electronic_state.multiplicities":
            if (
                not isinstance(decision_value, (list, tuple)) or len(decision_value) < 2
                or any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in decision_value)
                or len(set(decision_value)) != len(decision_value)
            ):
                raise ValueError("model_recipe.electronic_state.multiplicities must be a list of unique positive integers")
            decision_value = list(decision_value)
        elif decision_value is None:
            raise ValueError("Owner model parameters must be explicit and non-null")

        run = self.lifecycle.run_info(run_id)
        project_id = str(run["project_id"])
        scope = self.validate_structure_selection(run_id)
        selected_targets = list((scope.get("selection") or {}).get("selected_target_ids") or [])
        if target_id not in selected_targets:
            raise ValueError("Owner DecisionRecord target_id is not selected in this exact Project Run")
        if len(selected_targets) != 1:
            raise ValueError("Owner ModelRecipe decisions require exactly one explicitly selected target in this Run")

        manifest_path = self._run_root(run_id) / "manifest.json"
        if not manifest_path.is_file():
            raise FileNotFoundError("the exact Project Run Manifest is not persisted")
        manifest_sha = _sha256(manifest_path).lower()
        manifest = _load_json_mapping(manifest_path, label="same-Run Manifest")
        if dict(run.get("manifest") or {}) != manifest:
            raise ValueError("retained Manifest differs from the same Project Run WorkflowStore snapshot")
        planning_input = adapt_manifest_for_scientific_planning(
            manifest, project_id=project_id, project_run_id=run_id,
            manifest_sha256=manifest_sha,
        )
        identity = planning_input.get("project") or {}
        provenance = planning_input.get("provenance") or {}
        if (
            str(identity.get("project_id") or "") != project_id
            or str(identity.get("project_run_id") or "") != run_id
            or str(provenance.get("manifest_sha256") or "").lower() != manifest_sha
        ):
            raise ValueError("Manifest EvidenceRefs do not belong to this exact Project Run")
        available_refs = {
            str(item.get("evidence_id")): dict(item)
            for item in planning_input.get("evidence_refs", [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        if parameter_name is not None:
            from .scientific_planning.model_recipe_planner import (
                _all_records, _collect_fields, _unique_confirmed, _route_for,
            )
            confirmed_fields = _collect_fields(_all_records(planning_input), available_refs)
            model_type_value, _, _ = _unique_confirmed(confirmed_fields, "model_type")
            owner_rows = [
                row.get("decision_record")
                for row in self.lifecycle.owner_scientific_decision_records_for_run(run_id)
                if str(row.get("status") or "").upper() in {"APPROVED", "APPROVED_BY_USER"}
                and isinstance(row.get("decision_record"), Mapping)
                and str(row.get("target_id") or "") == str(target_id)
            ]
            prior_types = [
                row.get("selected_value") for row in owner_rows
                if row.get("subject") == "model_recipe.model_type"
            ]
            distinct_types = {canonical_sha256(value): value for value in prior_types if value is not None}
            if len(distinct_types) == 1:
                model_type_value = next(iter(distinct_types.values()))
            elif len(distinct_types) > 1:
                raise ValueError("More than one active Owner model_type decision exists for this exact target and Run")
            from .scientific_planning.model_recipe_planner import _normalise_model_type
            model_type = _normalise_model_type(model_type_value)
            if model_type is None:
                raise ValueError("Owner Builder-parameter decisions require one confirmed model_type from this exact Project Run")

            route = _route_for(model_type, None)
            declared_schemas: list[tuple[str, Mapping[str, Any]]] = []
            registered_fields: set[str] = set()
            route_fields = route.get("parameter_fields") or []
            route_schema = route.get("parameter_schema")
            if isinstance(route_fields, Mapping):
                route_fields = list((route_schema.get("properties") or {}).keys()) if isinstance(route_schema, Mapping) else list(route_fields)
            if isinstance(route_fields, Sequence) and not isinstance(route_fields, (str, bytes)):
                registered_fields.update(str(item) for item in route_fields if isinstance(item, str))
            route_properties = route_schema.get("properties") if isinstance(route_schema, Mapping) else {}
            if isinstance(route_properties, Mapping):
                property_schema = route_properties.get(parameter_name)
                if isinstance(property_schema, Mapping):
                    declared_schemas.append((str(route.get("plugin_id") or model_type), property_schema))
            # Routes whose versioned contract lives in their operation
            # descriptors (e.g. the registered molecule Builder) expose the
            # parameter schema there instead of as a route-level schema.
            for operation in route.get("operations") or []:
                if not isinstance(operation, Mapping):
                    continue
                registered_fields.update(
                    str(name) for name in (operation.get("parameter_fields") or [])
                    if isinstance(name, str)
                )
                operation_properties = (operation.get("parameter_schema") or {}).get("properties")
                if isinstance(operation_properties, Mapping):
                    operation_schema = operation_properties.get(parameter_name)
                    if isinstance(operation_schema, Mapping):
                        declared_schemas.append((
                            str(operation.get("plugin_id") or operation.get("capability_id") or model_type),
                            operation_schema,
                        ))

            if model_type == "FINITE_CLUSTER":
                from .model_plugins.structure import STRUCTURE_PLUGIN_REGISTRY
                composition, _, _ = _unique_confirmed(confirmed_fields, "composition")
                geometry, _, _ = _unique_confirmed(confirmed_fields, "geometry_type")
                prior_values: dict[str, list[Any]] = {}
                for row in owner_rows:
                    subject = str(row.get("subject") or "")
                    prefix = "model_recipe.construction_steps.parameters."
                    if subject.startswith(prefix):
                        prior_values.setdefault(subject[len(prefix):], []).append(row.get("selected_value"))
                for name, values in prior_values.items():
                    unique = {canonical_sha256(value): value for value in values if value is not None}
                    if len(unique) > 1:
                        raise ValueError(f"more than one active Owner parameter decision exists for {name!r}")
                    if len(unique) == 1:
                        if name == "composition" and composition is None:
                            composition = next(iter(unique.values()))
                        if name in {"shape", "geometry_type"} and geometry is None:
                            geometry = next(iter(unique.values()))
                if parameter_name == "shape":
                    geometry = decision_value
                if parameter_name == "composition":
                    composition = decision_value
                if parameter_name == "shape" and decision_value != geometry:
                    raise ValueError("Owner shape decision does not match the exact requested geometry")
                # Builder parameters are independently authorizable. Requiring
                # composition and geometry simultaneously here creates a cycle:
                # the first Owner decision cannot be submitted until the second
                # exists, while the second is guarded by the first. Filter only
                # by same-Run values that are already known; downstream Resolver
                # and Builder contracts still require a complete valid request.
                descriptors = [
                    row for row in STRUCTURE_PLUGIN_REGISTRY.descriptors("BUILDER")
                    if model_type in [str(item).upper() for item in row.get("model_types", [])]
                    and row.get("applicability_status") == "VERIFIED_FOR_SCOPE"
                    and row.get("execution_status") == "AVAILABLE"
                    and (
                        not isinstance(geometry, str) or not geometry.strip()
                        or geometry in (row.get("geometry_types") or [])
                    )
                ]
                if isinstance(composition, Mapping) and composition:
                    from .scientific_planning.structure_builder_runtime import _normal_composition
                    normalized_composition = _normal_composition(composition)
                    try:
                        from ase.data import atomic_numbers
                        ase_symbols = set(atomic_numbers)
                    except Exception as exc:
                        raise ValueError(f"trusted ASE periodic table is unavailable: {type(exc).__name__}: {exc}") from exc
                    descriptors = [
                        row for row in descriptors
                        if (
                            str(row.get("element_scope") or "ENUMERATED").upper() == "ASE_PERIODIC_TABLE"
                            and set(normalized_composition).issubset(ase_symbols)
                            or str(row.get("element_scope") or "ENUMERATED").upper() != "ASE_PERIODIC_TABLE"
                            and set(normalized_composition).issubset(set(row.get("supported_elements") or []))
                        )
                        and (
                            str(row.get("composition_scope") or "ENUMERATED").upper() == "ANY_VALID_COMPOSITION"
                            or normalized_composition in [
                                _normal_composition(item) for item in row.get("supported_compositions", [])
                                if isinstance(item, Mapping)
                            ]
                        )
                    ]
                for descriptor in descriptors:
                    properties = (descriptor.get("parameter_schema") or {}).get("properties") or {}
                    registered_fields.update(str(name) for name in properties if isinstance(name, str))
                    property_schema = properties.get(parameter_name)
                    if isinstance(property_schema, Mapping):
                        declared_schemas.append((str(descriptor.get("plugin_id") or descriptor.get("capability_id")), property_schema))
            if parameter_name not in registered_fields or not declared_schemas:
                raise ValueError(f"Owner parameter {parameter_name!r} is not declared by an available, verified registered Builder for model type {model_type!r}")
            try:
                import jsonschema
                errors = []
                for capability_name, property_schema in declared_schemas:
                    try:
                        jsonschema.validate(instance=decision_value, schema=property_schema)
                        break
                    except jsonschema.ValidationError as exc:
                        errors.append(f"{capability_name}: {exc.message}")
                else:
                    raise ValueError(f"Owner parameter {parameter_name!r} violates every registered capability schema: " + " | ".join(errors))
            except ImportError:
                pass
        requested_ids = sorted(set(str(item) for item in source_evidence_ids))
        owner_only_subjects = {
            "model_recipe.construction_mode",
            "model_recipe.composition",
            "model_recipe.electronic_state.charge",
            "model_recipe.electronic_state.multiplicity",
            "model_recipe.electronic_state.multiplicities",
        }
        if (
            (not requested_ids and parameter_name is None and decision_key not in owner_only_subjects)
            or any(not item for item in requested_ids)
        ):
            raise ValueError("Owner model-type/role decisions must cite an exact same-Run source EvidenceRef")
        if not set(requested_ids).issubset(available_refs):
            raise ValueError("Owner DecisionRecord source EvidenceRefs must all resolve in the same Project Run")
        source_refs = [available_refs[item] for item in requested_ids]

        selection = scope["selection"]
        inventory = scope["inventory"]
        context_refs = [
            {
                "ref_type": "PROJECT_RUN_MANIFEST",
                "project_id": project_id,
                "project_run_id": run_id,
                "sha256": manifest_sha,
            },
            {
                "ref_type": "STRUCTURE_INVENTORY",
                "project_run_id": run_id,
                "sha256": str(inventory.get("inventory_sha256") or ""),
            },
            {
                "ref_type": "STRUCTURE_SELECTION",
                "project_run_id": run_id,
                "sha256": str(selection.get("selection_sha256") or ""),
            },
            {"ref_type": "TARGET", "project_run_id": run_id, "target_id": target_id},
        ]

        decision_payload_sha256 = canonical_sha256({
            "schema_version": "owner-decision-authorization-payload/v1",
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "decision_key": decision_key,
            "decision_value": decision_value,
            "owner_identity": str(owner_identity).strip(),
            "owner_authority": str(owner_authority).strip(),
            "authorization_ref": str(authorization_ref).strip(),
        })
        authorization = owner_authorizer(
            project_id=project_id,
            project_run_id=run_id,
            target_id=target_id,
            decision_key=decision_key,
            decision_payload_sha256=decision_payload_sha256,
            owner_identity=str(owner_identity).strip(),
            owner_authority=str(owner_authority).strip(),
            authorization_ref=str(authorization_ref).strip(),
        )
        expected_auth = {
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "principal": str(owner_identity).strip(),
            "authority": str(owner_authority).strip(),
            "decision_key": decision_key,
            "decision_payload_sha256": decision_payload_sha256,
        }
        if (
            not isinstance(authorization, Mapping)
            or authorization.get("authorized") is not True
            or any(str(authorization.get(key) or "") != value for key, value in expected_auth.items())
            or authorization.get("explicit_confirmation") is not True
            or not str(authorization.get("actor_trust") or "").strip()
            or not str(authorization.get("confirmation_method") or "").strip()
            or not str(authorization.get("authorization_id") or "").strip()
            or not str(authorization.get("provider") or "").strip()
            or not str(authorization.get("verified_at") or "").strip()
        ):
            raise PermissionError(
                "OWNER_AUTHORIZATION_DENIED: verifier must explicitly confirm this exact principal, target and decision payload"
            )
        verified_authorization_ref = {
            "authorization_id": str(authorization["authorization_id"]),
            "provider": str(authorization["provider"]).strip(),
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "principal": str(owner_identity).strip(),
            "authority": str(owner_authority).strip(),
            "decision_key": decision_key,
            "decision_payload_sha256": decision_payload_sha256,
            "explicit_confirmation": True,
            "confirmation_method": str(authorization["confirmation_method"]).strip(),
            "actor_trust": str(authorization["actor_trust"]).strip(),
            "verified_at": str(authorization.get("verified_at") or ""),
            "request_ref": str(authorization_ref).strip(),
        }
        record = self.lifecycle.create_owner_scientific_decision_record(
            project_run_id=run_id, target_id=target_id, decision_key=decision_key,
            decision_value=decision_value, owner_identity=str(owner_identity).strip(),
            owner_authority=str(owner_authority).strip(), rationale=str(rationale).strip(),
            source_refs=source_refs, context_refs=context_refs,
            authorization_ref=verified_authorization_ref,
            expires_at=expires_at,
        )
        decision = record.get("decision_record") or {}
        read_back = self.lifecycle.owner_scientific_decision_record(str(record["decision_record_id"]))
        if (
            read_back.get("record_sha256") != record.get("record_sha256")
            or canonical_sha256(read_back.get("decision_record")) != canonical_sha256(decision)
        ):
            raise ValueError("Owner DecisionRecord immutable read-back identity does not match the created record")
        return {
            "status": "OWNER_DECISION_RECORDED",
            "project_id": project_id,
            "project_run_id": run_id,
            "target_id": target_id,
            "decision_key": decision_key,
            "decision_record_id": record["decision_record_id"],
            "decision_id": record["decision_id"],
            "record_sha256": record["record_sha256"],
            "read_back_verified": True,
            "planner_decision_record": decision,
            "builder_invoked": False,
            "artifact_registered": False,
        }

    def revoke_owner_scientific_decision(
        self, project_run_id: str, decision_record_id: str, *, revoked_by: str, owner_authority: str,
        authorization_ref: str, reason: str, owner_authorizer,
    ) -> dict:
        """Revoke future Planner use after payload-bound explicit Owner authorization."""
        from .scientific_planning.bundle import canonical_sha256

        if not callable(owner_authorizer):
            raise PermissionError("OWNER_AUTHORIZATION_PROVIDER_UNAVAILABLE; no revocation was written")
        item = self.lifecycle.owner_scientific_decision_record(decision_record_id)
        if str(item.get("project_run_id") or "") != str(project_run_id):
            raise ValueError("Owner DecisionRecord does not belong to the requested Project Run")
        run = self.lifecycle.run_info(str(project_run_id))
        project_id = str((run or {}).get("project_id") or "").strip()
        target_id = str(item.get("target_id") or "").strip()
        decision_key = str(item.get("field_path") or "").strip()
        owner_identity = str(revoked_by or "").strip()
        authority = str(owner_authority or "").strip()
        request_ref = str(authorization_ref or "").strip()
        if not all((project_id, str(project_run_id).strip(), target_id, decision_key,
                    owner_identity, authority, request_ref)):
            raise ValueError("Owner revocation authorization requires complete Project/Run/target/decision/principal scope")
        if "selected_value" not in item:
            raise ValueError("Owner DecisionRecord has no verified selected value for payload-bound revocation")

        decision_payload_sha256 = canonical_sha256({
            "schema_version": "owner-decision-authorization-payload/v1",
            "project_id": project_id,
            "project_run_id": str(project_run_id),
            "target_id": target_id,
            "decision_key": decision_key,
            "decision_value": item["selected_value"],
            "owner_identity": owner_identity,
            "owner_authority": authority,
            "authorization_ref": request_ref,
        })

        def payload_bound_owner_authorizer(**kwargs):
            authorization = owner_authorizer(
                **kwargs,
                decision_payload_sha256=decision_payload_sha256,
            )
            expected_auth = {
                "project_id": project_id,
                "project_run_id": str(project_run_id),
                "target_id": target_id,
                "principal": owner_identity,
                "authority": authority,
                "decision_key": decision_key,
                "decision_payload_sha256": decision_payload_sha256,
            }
            if (
                not isinstance(authorization, Mapping)
                or authorization.get("authorized") is not True
                or any(str(authorization.get(key) or "") != value for key, value in expected_auth.items())
                or authorization.get("explicit_confirmation") is not True
                or not str(authorization.get("actor_trust") or "").strip()
                or not str(authorization.get("confirmation_method") or "").strip()
                or not str(authorization.get("authorization_id") or "").strip()
                or not str(authorization.get("provider") or "").strip()
                or not str(authorization.get("verified_at") or "").strip()
            ):
                raise PermissionError(
                    "OWNER_AUTHORIZATION_DENIED: verifier must explicitly confirm this exact principal, target and decision payload"
                )
            return authorization

        return self.lifecycle.revoke_owner_scientific_decision_record(
            project_run_id, decision_record_id, revoked_by=owner_identity, owner_authority=authority,
            authorization_ref=request_ref, reason=reason,
            owner_authorizer=payload_bound_owner_authorizer,
        )

    def approve_evidence_review_owner(
        self, run_id: str, *, field_path: str, selected_value: Any,
        approved_by: str, rationale: str, evidence_ids: Sequence[str] = (),
    ) -> dict:
        """Record one explicit owner approval in the existing EVIDENCE_REVIEW stage."""
        from .scientific_planning.bundle import canonical_sha256

        if not str(approved_by or "").strip() or not str(rationale or "").strip():
            raise ValueError("approved_by and rationale are required")
        review = self.build_manifest_evidence_review(run_id)
        package = review.get("package")
        if not isinstance(package, Mapping):
            return review
        stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        if stage.get("status") == "COMPLETED":
            raise RuntimeError("Evidence Review is already ready; owner approvals are immutable for this Project Run")
        if stage.get("status") not in {"RUNNING", "BLOCKED"}:
            raise RuntimeError(f"owner approval is unavailable while EVIDENCE_REVIEW is {stage.get('status')}")
        def _accepted_values(raw: Any) -> list[Any]:
            values = [raw]
            if isinstance(raw, Mapping) and "profile_value" in raw:
                values.append(raw.get("profile_value"))
            return values

        items = [
            item for item in package.get("review_items", [])
            if isinstance(item, Mapping)
            and item.get("field_path") == field_path
            and item.get("category") == "OWNER_CONFIRMATION_REQUIRED"
            and item.get("blocks_evidence_review") is True
            and (selected_value is None or any(
                canonical_sha256(selected_value) == canonical_sha256(v)
                for v in _accepted_values(item.get("raw_value"))
            ))
        ]
        if len(items) != 1:
            raise ValueError(
                f"field_path {field_path!r} plus selected_value must resolve exactly one blocking OWNER_CONFIRMATION_REQUIRED item in the current package"
            )
        if selected_value is None or not any(
            canonical_sha256(selected_value) == canonical_sha256(v)
            for v in _accepted_values(items[0].get("raw_value"))
        ):
            raise ValueError("selected_value must exactly match the current package's owner-confirmation value")
        available_refs = {
            str(item.get("evidence_id")) for item in package.get("evidence_refs", [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        ids = sorted(set(str(value) for value in evidence_ids))
        if any(not value for value in ids) or not set(ids).issubset(available_refs):
            raise ValueError("owner approval EvidenceRef IDs must resolve in the current Project Run package")
        source_lineage = package.get("source_lineage") or {}
        approval_body = {
            "field_path": field_path,
            "selected_value": selected_value,
            "status": "OWNER_APPROVED",
            "approved_by": str(approved_by).strip(),
            "rationale": str(rationale).strip(),
            "evidence_ids": ids,
            "manifest_sha256": str(source_lineage.get("manifest_sha256") or ""),
            "source_sha256": str(source_lineage.get("source_sha256") or ""),
            "source_type": str(source_lineage.get("source_type") or "document"),
        }
        approval = {
            **approval_body,
            "approval_id": "owner-approval-" + canonical_sha256({
                **approval_body, "project_run_id": run_id,
            })[:20],
            "project_run_id": run_id,
            "source_kind": "project_lifecycle.EVIDENCE_REVIEW",
        }
        if approval["source_type"] == "document":
            approval["frozen_docx_sha256"] = approval["source_sha256"]
        outputs = dict(stage.get("outputs") or {})
        approvals = list(outputs.get("owner_approvals") or [])
        duplicate = next((
            item for item in approvals
            if isinstance(item, Mapping)
            and item.get("field_path") == field_path
            and canonical_sha256(item.get("selected_value")) == canonical_sha256(selected_value)
            and str(item.get("manifest_sha256") or "").lower() == approval["manifest_sha256"].lower()
            and str(item.get("source_sha256") or "").lower() == approval["source_sha256"].lower()
            and str(item.get("source_type") or "document") == approval["source_type"]
        ), None)
        if duplicate:
            if (
                duplicate.get("approved_by") != approval["approved_by"]
                or duplicate.get("rationale") != approval["rationale"]
                or canonical_sha256(duplicate.get("evidence_ids") or []) != canonical_sha256(ids)
            ):
                raise ValueError("a conflicting owner approval already exists for this exact Project Run/source SHA")
            return self.build_manifest_evidence_review(run_id)
        approvals.append(approval)
        outputs["owner_approvals"] = approvals
        self.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "BLOCKED",
            inputs=stage.get("inputs") or {}, outputs=outputs,
            error="Owner approval recorded; rebuild the Evidence Review package to evaluate the complete gate.",
        )
        return self.build_manifest_evidence_review(run_id)

    def _inherit_source_identity_owner_approvals(
        self, parent_run_id: str, child_run_id: str,
    ) -> list[dict]:
        """Rebind only unchanged source-identity and verified Profile baseline approvals."""
        from .scientific_planning.bundle import canonical_sha256

        parent_info = self.lifecycle.run_info(parent_run_id)
        child_info = self.lifecycle.run_info(child_run_id)
        if not parent_info or not child_info or parent_info.get("project_id") != child_info.get("project_id"):
            raise ValueError("owner approval inheritance requires two Runs in the same Project")

        parent_manifest = self.lifecycle.manifest(parent_run_id)
        child_manifest = self.lifecycle.manifest(child_run_id)
        parent_ingest = self.lifecycle.stage(parent_run_id, "DOCX_INGEST").get("outputs") or {}
        child_ingest_stage = self.lifecycle.stage(child_run_id, "DOCX_INGEST")
        child_ingest = child_ingest_stage.get("outputs") or {}
        if str(child_ingest.get("parent_project_run_id") or "") != parent_run_id:
            raise ValueError("owner approval inheritance requires the exact direct parent Project Run")

        parent_manifest_path = self._run_root(parent_run_id) / "manifest.json"
        child_manifest_path = self._run_root(child_run_id) / "manifest.json"
        parent_manifest_sha = _sha256(parent_manifest_path).lower()
        child_manifest_sha = _sha256(child_manifest_path).lower()
        parent_source_type, _parent_source_path, parent_source_sha = _retained_manifest_source(
            parent_manifest, parent_ingest,
        )
        child_source_type, _child_source_path, child_source_sha = _retained_manifest_source(
            child_manifest, child_ingest,
        )
        if parent_source_type != child_source_type or parent_source_sha != child_source_sha:
            raise ValueError("owner approval inheritance requires byte-identical retained parent/child source identity")

        source_key = "intake_source" if parent_source_type == "owner_intake" else "source_document"
        identity_field_path = f"{source_key}.identity"
        parent_source = parent_manifest.get(source_key)
        parent_source = parent_source if isinstance(parent_source, Mapping) else {}
        child_source = child_manifest.get(source_key)
        child_source = child_source if isinstance(child_source, Mapping) else {}
        parent_identity = {
            "file_name": parent_source.get("file_name"),
            "sha256": parent_source.get("sha256"),
        }
        child_identity = {
            "file_name": child_source.get("file_name"),
            "sha256": child_source.get("sha256"),
        }
        if parent_source_type == "owner_intake":
            parent_identity["source_type"] = "owner_intake"
            child_identity["source_type"] = "owner_intake"

        parent_review = self.lifecycle.stage(parent_run_id, "EVIDENCE_REVIEW")
        parent_review_outputs = parent_review.get("outputs") or {}
        parent_approvals = parent_review_outputs.get("owner_approvals") or []
        child_review_outputs = dict(child_ingest_stage.get("outputs") or {})
        del child_review_outputs  # the approvals belong to EVIDENCE_REVIEW, not DOCX_INGEST
        child_stage = self.lifecycle.stage(child_run_id, "EVIDENCE_REVIEW")
        outputs = dict(child_stage.get("outputs") or {})
        existing = list(outputs.get("owner_approvals") or [])
        inherited: list[dict] = []

        parent_overlay = parent_manifest.get("profile_overlay")
        child_overlay = child_manifest.get("profile_overlay")
        parent_overlay = parent_overlay if isinstance(parent_overlay, Mapping) else {}
        child_overlay = child_overlay if isinstance(child_overlay, Mapping) else {}
        profile_baseline_identical = all(
            canonical_sha256(parent_overlay.get(key)) == canonical_sha256(child_overlay.get(key))
            for key in ("source_kind", "profile_source", "profile_version", "values")
        )
        profile_source = parent_overlay.get("profile_source")
        profile_version = str(parent_overlay.get("profile_version") or "")
        profile_file_verified = False
        if profile_baseline_identical and isinstance(profile_source, str) and profile_source.strip():
            profile_path = Path(profile_source).expanduser()
            if profile_path.is_file() and not profile_path.is_symlink():
                profile_file_verified = _sha256(profile_path).lower() == profile_version.lower()

        def profile_value(manifest_overlay: Mapping[str, Any], field_path: str) -> tuple[bool, Any]:
            prefix = "profile_overlay.values."
            if not field_path.startswith(prefix):
                return False, None
            value: Any = manifest_overlay.get("values")
            for part in field_path[len(prefix):].split("."):
                if not isinstance(value, Mapping) or part not in value:
                    return False, None
                value = value[part]
            return True, value

        for raw in parent_approvals:
            if not isinstance(raw, Mapping) or raw.get("status") != "OWNER_APPROVED":
                continue
            field_path = str(raw.get("field_path") or "")
            if (
                str(raw.get("project_run_id") or parent_run_id) != parent_run_id
                or str(raw.get("manifest_sha256") or "").lower() != parent_manifest_sha
                or str(raw.get("source_type") or parent_source_type) != parent_source_type
                or str(raw.get("source_sha256") or "").lower() != parent_source_sha
            ):
                continue
            if parent_source_type == "document" and (
                str(raw.get("frozen_docx_sha256") or "").lower() != parent_source_sha
            ):
                continue

            inherited_kind = None
            if (
                field_path == identity_field_path
                and canonical_sha256(raw.get("selected_value")) == canonical_sha256(parent_identity)
                and canonical_sha256(parent_identity) == canonical_sha256(child_identity)
            ):
                inherited_kind = "inherited_source_identity"
            elif field_path.startswith("profile_overlay.values.") and profile_baseline_identical and profile_file_verified:
                parent_found, parent_value = profile_value(parent_overlay, field_path)
                child_found, child_value = profile_value(child_overlay, field_path)
                if (
                    parent_found and child_found
                    and canonical_sha256(raw.get("selected_value")) == canonical_sha256(parent_value)
                    and canonical_sha256(parent_value) == canonical_sha256(child_value)
                ):
                    inherited_kind = "inherited_profile_baseline"
            if inherited_kind is None:
                continue

            approval_body = {
                key: value for key, value in dict(raw).items()
                if key not in {
                    "approval_id", "project_run_id", "manifest_sha256",
                    "source_sha256", "source_type", "frozen_docx_sha256",
                    "source_kind", "inherited_from_project_run_id",
                }
            }
            approval_body.update({
                "manifest_sha256": child_manifest_sha,
                "source_sha256": child_source_sha,
                "source_type": child_source_type,
                "source_kind": f"project_lifecycle.EVIDENCE_REVIEW.{inherited_kind}",
            })
            if child_source_type == "document":
                approval_body["frozen_docx_sha256"] = child_source_sha
            approval_body["project_run_id"] = child_run_id
            approval_body["inherited_from_project_run_id"] = parent_run_id
            approval_body["approval_id"] = "owner-approval-" + canonical_sha256({
                key: value for key, value in approval_body.items() if key != "approval_id"
            })[:20]
            duplicate = next((
                item for item in existing + inherited
                if isinstance(item, Mapping)
                and item.get("field_path") == field_path
                and canonical_sha256(item.get("selected_value")) == canonical_sha256(raw.get("selected_value"))
                and str(item.get("inherited_from_project_run_id") or "") == parent_run_id
            ), None)
            inherited.append(dict(duplicate) if duplicate else approval_body)

        if inherited:
            outputs["owner_approvals"] = existing + [
                item for item in inherited
                if not any(
                    isinstance(existing_item, Mapping)
                    and existing_item.get("approval_id") == item.get("approval_id")
                    for existing_item in existing
                )
            ]
            self.lifecycle.transition(
                child_run_id, "EVIDENCE_REVIEW", "BLOCKED",
                inputs=child_stage.get("inputs") or {},
                outputs=outputs,
                error="Only exact same-source identity/Profile baseline approvals were inherited from the direct parent Run.",
            )
        return inherited

    def build_structure_inventory(
        self, run_id: str, *, project_profile_path: str | Path | None = None,
    ) -> dict:
        """Create/read the current Project Run's SHA-bound structure inventory.

        This operation is a planning/readback operation only. It never calls a
        structure Builder, creates a candidate structure, or registers an Artifact.
        """
        from .scientific_planning.bundle import canonical_sha256
        from .scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
        from .scientific_planning.structure_inventory import (
            build_structure_inventory, render_structure_inventory_markdown,
        )

        info = self.lifecycle.run_info(run_id)
        project_id = str(info.get("project_id") or "")
        root = self._run_root(run_id)
        docx_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
        compile_stage = self.lifecycle.stage(run_id, "PLAN_COMPILE")
        if docx_stage.get("status") != "COMPLETED":
            raise RuntimeError("Structure Inventory requires the same Project Run's completed DOCX_INGEST source record")
        if compile_stage.get("status") not in {"COMPLETED", "BLOCKED"}:
            raise RuntimeError("Structure Inventory requires a persisted Manifest from PLAN_COMPILE")

        manifest_path = (root / "manifest.json").resolve(strict=True)
        manifest = _load_json_mapping(manifest_path, label="retained Project Run Manifest")
        lifecycle_manifest = info.get("manifest")
        if not isinstance(lifecycle_manifest, Mapping) or dict(lifecycle_manifest) != manifest:
            raise ValueError("retained Manifest bytes do not match the same Project Run's WorkflowStore Manifest")
        manifest_sha = _sha256(manifest_path)
        manifest_project = manifest.get("project") if isinstance(manifest.get("project"), Mapping) else {}
        manifest_project_id = str(manifest_project.get("project_id") or project_id)
        if manifest_project_id != project_id:
            raise ValueError("retained Manifest project identity does not match its Project Run")

        source_outputs = docx_stage.get("outputs") or {}
        source_type, source_path, source_sha = _retained_manifest_source(manifest, source_outputs)
        # Source SHA is type-neutral. Only an actual DOCX populates the Frozen
        # DOCX identity field; Owner Intake retains its TOML SHA separately.
        frozen_docx_sha = source_sha if source_type == "document" else None
        docx_outputs = source_outputs

        lineage_path = root / "source_lineage.json"
        lineage: dict = {}
        if lineage_path.is_file() and source_type == "document":
            lineage = _load_json_mapping(lineage_path, label="Project Run source lineage")
            if (lineage.get("project_run_id") != run_id
                    or lineage.get("project_id") != project_id):
                raise ValueError("Project Run source_lineage identity does not match this Run")
            lineage_docx_sha = str(
                (((lineage.get("created_from") or {}).get("frozen_docx") or {}).get("sha256") or "")
            ).lower()
            if lineage_docx_sha != frozen_docx_sha:
                raise ValueError("Project Run source_lineage Frozen DOCX SHA does not match retained bytes")

        profile_path = None
        if project_profile_path is not None:
            profile_path = Path(project_profile_path).expanduser().resolve(strict=True)
        else:
            candidates = [
                docx_outputs.get("project_profile_path"),
                str(root / "source" / "project_profile.json"),
                str(root / "source" / "structure_inventory_project_profile.json"),
            ]
            candidate = next(
                (value for value in candidates if isinstance(value, str) and value.strip()
                 and Path(value).is_file()),
                None,
            )
            if candidate:
                profile_path = Path(candidate).expanduser().resolve(strict=True)

        profile_origin = None
        if profile_path is not None:
            profile = _load_json_mapping(profile_path, label="Project Profile")
            source_profile_sha = _sha256(profile_path)
            expected_profile_sha = str(docx_outputs.get("project_profile_sha256") or "").lower()
            if expected_profile_sha and source_profile_sha != expected_profile_sha:
                raise ValueError("Project Profile bytes do not match the DOCX_INGEST retained Profile SHA")
            # Every file-based Profile is retained under this Project Run, even
            # when the caller supplied an external path. The exact original SHA
            # is checked before and after copying; subsequent selection validation
            # reads only the Run-owned copy.
            try:
                profile_path.relative_to(root)
                retained_profile_path = profile_path
            except ValueError:
                retained_profile_path = root / "source" / "structure_inventory_project_profile.json"
                retained_profile_path.parent.mkdir(parents=True, exist_ok=True)
                if retained_profile_path.exists():
                    if _sha256(retained_profile_path) != source_profile_sha:
                        raise ValueError("an existing run-owned Structure Inventory Profile copy has different bytes")
                else:
                    shutil.copyfile(profile_path, retained_profile_path)
                if _sha256(retained_profile_path) != source_profile_sha:
                    raise ValueError("run-owned Project Profile copy failed SHA-256 verification")
            profile_path = retained_profile_path.resolve(strict=True)
            profile_sha = _sha256(profile_path)
            profile_origin = str(profile_path.relative_to(root))
            lineage_profile_sha = str(
                ((((lineage if lineage_path.is_file() else {}).get("created_from") or {}).get("project_profile") or {}).get("sha256") or "")
            ).lower()
            if lineage_profile_sha and profile_sha != lineage_profile_sha:
                raise ValueError("Project Profile bytes do not match the Project Run source_lineage SHA")
        else:
            overlay = manifest.get("profile_overlay")
            embedded = overlay.get("values") if isinstance(overlay, Mapping) else None
            if not isinstance(embedded, Mapping):
                raise FileNotFoundError(
                    "No run-owned Project Profile copy or verifiable Manifest profile_overlay.values is available"
                )
            profile = dict(embedded)
            profile_sha = canonical_sha256(profile)
            profile_origin = "Manifest.profile_overlay.values"
        if str(profile.get("project_id") or project_id) != project_id:
            raise ValueError("Project Profile project_id does not match this Project Run")
        overlay = manifest.get("profile_overlay")
        if isinstance(overlay, Mapping) and isinstance(overlay.get("values"), Mapping):
            if dict(overlay["values"]) != dict(profile):
                raise ValueError("selected Project Profile does not exactly match the retained Manifest Profile overlay")

        # Rebuild Task 1 from the exact current Manifest SHA, or verify the cached
        # result against this Run before reusing it. This is read-only with respect
        # to chemistry and does not promote unconfirmed claims.
        inventory_manifest, secondary_binding = self._manifest_with_secondary_evidence_bindings(
            run_id, project_id, manifest, manifest_sha,
        )
        task1 = adapt_manifest_for_scientific_planning(
            inventory_manifest, project_id=project_id, project_run_id=run_id,
            manifest_sha256=manifest_sha,
        )
        self._validate_secondary_evidence_binding_refs(secondary_binding, task1)
        task1_identity = task1.get("project") or {}
        task1_provenance = task1.get("provenance") or {}
        task1_source_type = str(task1_provenance.get("source_type") or "document")
        task1_source_sha = str(task1_provenance.get("source_document_sha256") or "").lower()
        if source_type == "owner_intake":
            source_identity_matches = (
                task1_source_type == "owner_intake"
                and task1_provenance.get("frozen_docx_sha256") is None
                and task1_source_sha == source_sha
            )
        else:
            source_identity_matches = (
                task1_source_type == "document"
                and str(task1_provenance.get("frozen_docx_sha256") or "").lower() == frozen_docx_sha
                and task1_source_sha == source_sha
            )
        if (task1.get("schema_version") != "manifest-planning-input/v1"
                or task1_identity.get("project_id") != project_id
                or task1_identity.get("project_run_id") != run_id
                or str(task1_provenance.get("manifest_sha256") or "").lower() != manifest_sha
                or not source_identity_matches):
            raise ValueError("Task 1 planning input does not preserve exact Project/Run/Manifest/source identity")

        from pipeline_contracts.model_plugins.structure import plugin_routes
        inventory = build_structure_inventory(
            inventory_manifest, profile, task1, project_id=project_id, project_run_id=run_id,
            manifest_sha256=manifest_sha,
            secondary_evidence_binding_sha256=(
                secondary_binding.get("binding_sha256") if secondary_binding else None
            ),
            frozen_docx_sha256=frozen_docx_sha,
            source_document_sha256=source_sha, source_type=source_type,
            profile_sha256=profile_sha, profile_source=profile_origin,
            profile_path=str(profile_path) if profile_path is not None else None,
            builder_routes=plugin_routes(),
        )
        revision_root = root / "structure_inventory_revisions"
        revision_root.mkdir(parents=True, exist_ok=True)
        existing_revisions = sorted(revision_root.glob("inventory_revision_*.json"))
        if existing_revisions:
            latest = _load_json_mapping(existing_revisions[-1], label="prior Structure Inventory")
            if latest.get("inventory_sha256") == inventory.get("inventory_sha256"):
                revision_path = existing_revisions[-1]
                revision = int(revision_path.stem.rsplit("_", 1)[-1])
                inventory = latest
            else:
                revision = int(existing_revisions[-1].stem.rsplit("_", 1)[-1]) + 1
                revision_path = revision_root / f"inventory_revision_{revision:04d}.json"
        else:
            revision = 1
            revision_path = revision_root / "inventory_revision_0001.json"
        if not revision_path.exists():
            _write_json(revision_path, inventory)
        revision_markdown_path = revision_root / f"inventory_revision_{revision:04d}.md"
        inventory_markdown = render_structure_inventory_markdown(inventory)
        if revision_markdown_path.is_file():
            if revision_markdown_path.read_text(encoding="utf-8") != inventory_markdown:
                raise ValueError("immutable Structure Inventory Markdown revision differs from its SHA-bound Inventory")
        else:
            revision_markdown_path.write_text(inventory_markdown, encoding="utf-8")
        task1_path = revision_root / f"task1_input_revision_{revision:04d}.json"
        if task1_path.is_file():
            persisted_task1 = _load_json_mapping(task1_path, label="revision Task 1 planning input")
            if canonical_sha256(persisted_task1) != canonical_sha256(task1):
                raise ValueError("persisted Task 1 input differs from the canonical input sealed into this Inventory revision")
        else:
            _write_json(task1_path, task1)
        latest_path = root / "structure_inventory.json"
        if (not latest_path.is_file()
                or _load_json_mapping(latest_path, label="latest Structure Inventory").get("inventory_sha256")
                != inventory.get("inventory_sha256")):
            _write_json(latest_path, inventory)
        latest_markdown_path = root / "structure_inventory.md"
        if (not latest_markdown_path.is_file()
                or latest_markdown_path.read_text(encoding="utf-8") != inventory_markdown):
            latest_markdown_path.write_text(inventory_markdown, encoding="utf-8")

        summary = {
            "target_count": inventory["target_count"],
            "status_counts": {
                status: sum(1 for item in inventory["targets"] if item.get("status") == status)
                for status in sorted({str(item.get("status")) for item in inventory["targets"]})
            },
            "profile_origin": profile_origin,
            "profile_sha256": profile_sha,
            "manifest_sha256": manifest_sha,
            "source_type": source_type,
            "source_document_sha256": source_sha,
            "frozen_docx_sha256": frozen_docx_sha,
            "task1_planning_input_sha256": inventory["provenance"]["task1_planning_input_sha256"],
            "secondary_evidence_binding_revision": (
                secondary_binding.get("revision") if secondary_binding else None
            ),
            "secondary_evidence_binding_sha256": (
                secondary_binding.get("binding_sha256") if secondary_binding else None
            ),
        }
        self.store.event(
            run_id, None,
            "STRUCTURE_INVENTORY_REUSED" if existing_revisions and revision_path == existing_revisions[-1]
            else "STRUCTURE_INVENTORY_CREATED",
            {
                "inventory_sha256": inventory["inventory_sha256"],
                "inventory_revision": revision,
                "target_count": inventory["target_count"],
                "status_counts": summary["status_counts"],
                "manifest_sha256": manifest_sha,
            },
        )
        return {
            "status": "INVENTORY_READY",
            "project_run_id": run_id,
            "inventory_revision": revision,
            "inventory_sha256": inventory["inventory_sha256"],
            "inventory_path": str(latest_path),
            "revision_path": str(revision_path),
            "human_summary_path": str(latest_markdown_path),
            "human_summary_revision_path": str(revision_markdown_path),
            "task1_planning_input_path": str(task1_path),
            "summary": summary,
            "inventory": inventory,
        }

    def select_structure_targets(
        self, run_id: str, *, mode: str, selected_by: str, rationale: str,
        expected_inventory_sha256: str, target_ids: Sequence[str] = (),
        project_profile_path: str | Path | None = None,
        selected_target_id: str | None = None,
        candidate_set: Mapping[str, Any] | None = None,
        selected_candidate_id: str | None = None,
        expected_candidate_set_sha256: str | None = None,
    ) -> dict:
        """Append an explicit target/candidate Selection; never starts a Builder."""
        from .scientific_planning.structure_inventory import create_selection_record

        current = self.build_structure_inventory(
            run_id, project_profile_path=project_profile_path,
        )
        inventory = current["inventory"]
        if str(expected_inventory_sha256 or "").lower() != inventory["inventory_sha256"]:
            raise ValueError("expected_inventory_sha256 does not match the current Inventory; review the updated list")
        revision_root = self._run_root(run_id) / "structure_selections"
        revision_root.mkdir(parents=True, exist_ok=True)
        prior_revisions = sorted(revision_root.glob("selection_revision_*.json"))
        revision = int(prior_revisions[-1].stem.rsplit("_", 1)[-1]) + 1 if prior_revisions else 1
        candidate_set_path = None
        candidate_file = None
        if candidate_set is not None:
            from .scientific_planning.finite_cluster_candidates import validate_finite_cluster_candidate_set
            validate_finite_cluster_candidate_set(candidate_set)
            candidate_set_id = str(candidate_set.get("candidate_set_id") or "")
            if not candidate_set_id:
                raise ValueError("CandidateSet has no official candidate_set_id")
            run_root = self._run_root(run_id)
            candidate_root = run_root / "structure_candidate_sets"
            candidate_file = candidate_root / f"{candidate_set_id}.json"
            candidate_set_path = f"structure_candidate_sets/{candidate_set_id}.json"
            run_root_real = run_root.resolve(strict=True)
            if candidate_root.exists():
                try:
                    candidate_root.resolve(strict=True).relative_to(run_root_real)
                except ValueError as exc:
                    raise ValueError("Project Run CandidateSet directory escapes its Run") from exc
            if candidate_file.exists():
                try:
                    candidate_file.resolve(strict=True).relative_to(run_root_real)
                except ValueError as exc:
                    raise ValueError("persisted CandidateSet path escapes its Project Run") from exc
                existing_candidate_set = _load_json_mapping(candidate_file, label="persisted CandidateSet")
                if existing_candidate_set != dict(candidate_set):
                    raise ValueError("an existing immutable CandidateSet ID resolves to different content")
        selection = create_selection_record(
            inventory, mode=mode, target_ids=target_ids,
            selected_by=selected_by, rationale=rationale,
            selection_revision=revision,
            selected_target_id=selected_target_id,
            candidate_set=candidate_set,
            selected_candidate_id=selected_candidate_id,
            expected_candidate_set_sha256=expected_candidate_set_sha256,
            candidate_set_path=candidate_set_path,
        )
        if candidate_file is not None and not candidate_file.exists():
            candidate_file.parent.mkdir(parents=True, exist_ok=True)
            try:
                candidate_file.parent.resolve(strict=True).relative_to(self._run_root(run_id).resolve(strict=True))
            except ValueError as exc:
                raise ValueError("Project Run CandidateSet directory escapes its Run") from exc
            _write_json(candidate_file, dict(candidate_set))
        revision_path = revision_root / f"selection_revision_{revision:04d}.json"
        _write_json(revision_path, selection)
        latest_path = self._run_root(run_id) / "structure_selection.json"
        _write_json(latest_path, selection)
        selected = set(selection["selected_target_ids"])
        selected_targets = [
            {
                "target_id": item["target_id"], "name": item["name"],
                "role": item["role"], "model_family": item.get("model_family"),
                "composition": item.get("composition"), "atom_count": item.get("atom_count"),
                "status": item.get("status"), "blocking_reasons": item.get("blocking_reasons", []),
            }
            for item in inventory["targets"] if item["target_id"] in selected
        ]
        self.store.event(run_id, None, "STRUCTURE_SELECTION_CONFIRMED", {
            "selection_revision": revision,
            "selection_sha256": selection["selection_sha256"],
            "inventory_sha256": inventory["inventory_sha256"],
            "selected_target_ids": selection["selected_target_ids"],
            "selected_candidate_id": selection.get("selected_candidate_id"),
            "selected_candidate_sha256": selection.get("selected_candidate_sha256"),
            "candidate_set_id": selection.get("candidate_set_id"),
            "candidate_set_sha256": selection.get("candidate_set_sha256"),
            "excluded_target_ids": selection["excluded_target_ids"],
            "scientific_approval": "NOT_GRANTED_BY_SCOPE_SELECTION",
        })
        return {
            "status": "SELECTION_RECORDED",
            "project_run_id": run_id,
            "selection_path": str(latest_path),
            "revision_path": str(revision_path),
            "candidate_set_path": str(candidate_file) if candidate_file is not None else None,
            "selection": selection,
            "selected_targets": selected_targets,
            "builder_invoked": False,
            "artifact_registered": False,
        }

    def validate_structure_selection(self, run_id: str) -> dict:
        """Return the latest Selection only if all Run, Manifest and Inventory SHAs still match."""
        from .scientific_planning.structure_inventory import (
            validate_selection_record, validate_structure_inventory,
        )

        root = self._run_root(run_id)
        inventory_path = root / "structure_inventory.json"
        selection_path = root / "structure_selection.json"
        if not inventory_path.is_file() or not selection_path.is_file():
            raise FileNotFoundError("a current Structure Inventory and explicit Selection Record are required before building")
        inventory = _load_json_mapping(inventory_path, label="Structure Inventory")
        selection = _load_json_mapping(selection_path, label="Structure Selection Record")
        manifest_path = (root / "manifest.json").resolve(strict=True)
        manifest = _load_json_mapping(manifest_path, label="retained Project Run Manifest")
        manifest_sha = _sha256(manifest_path)
        info = self.lifecycle.run_info(run_id)
        if not isinstance(info.get("manifest"), Mapping) or dict(info["manifest"]) != manifest:
            raise ValueError("retained Manifest bytes do not match the same Project Run's WorkflowStore Manifest")
        if str(inventory.get("project_run_id") or "") != run_id:
            raise ValueError("Structure Inventory belongs to another Project Run")
        if str(info.get("project_id") or "") != str(inventory.get("project_id") or ""):
            raise ValueError("Structure Inventory Project identity mismatch")
        validate_structure_inventory(inventory)
        provenance = inventory.get("provenance") or {}
        _, current_secondary_binding = self._manifest_with_secondary_evidence_bindings(
            run_id, str(info.get("project_id") or ""), manifest, manifest_sha,
        )
        expected_binding_sha = (
            str(current_secondary_binding.get("binding_sha256") or "").lower()
            if current_secondary_binding else None
        )
        recorded_binding_sha = provenance.get("secondary_evidence_binding_sha256")
        recorded_binding_sha = (
            str(recorded_binding_sha).lower() if recorded_binding_sha is not None else None
        )
        if recorded_binding_sha != expected_binding_sha:
            raise ValueError("Structure Selection is stale: the Run's secondary Evidence binding revision changed")
        ingest_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
        ingest_outputs = ingest_stage.get("outputs") or {}
        current_source_type, current_source_path, current_source_sha = _retained_manifest_source(
            manifest, ingest_outputs,
        )
        expected_source_type = str(provenance.get("source_type") or "document")
        expected_source_sha = str(
            provenance.get("source_document_sha256") or provenance.get("frozen_docx_sha256") or ""
        ).lower()
        if current_source_type != expected_source_type or current_source_sha != expected_source_sha:
            if expected_source_type == "owner_intake":
                raise ValueError("Structure Selection is stale: the retained Owner Intake TOML SHA changed")
            raise ValueError("Structure Selection is stale: the retained Frozen DOCX SHA changed")
        if expected_source_type == "owner_intake":
            if provenance.get("frozen_docx_sha256") is not None:
                raise ValueError("Owner Intake Structure Inventory must not carry a Frozen DOCX SHA")
        elif current_source_sha != str(provenance.get("frozen_docx_sha256") or "").lower():
            raise ValueError("Structure Selection is stale: the retained Frozen DOCX SHA changed")

        profile_path_value = provenance.get("project_profile_path")
        if isinstance(profile_path_value, str) and profile_path_value:
            profile_path = Path(profile_path_value).expanduser().resolve(strict=True)
            current_profile_sha = _sha256(profile_path)
            if current_profile_sha != str(provenance.get("project_profile_sha256") or "").lower():
                raise ValueError("Structure Selection is stale: the run-owned Project Profile SHA changed")
        elif provenance.get("project_profile_source") == "Manifest.profile_overlay.values":
            embedded = (manifest.get("profile_overlay") or {}).get("values")
            from .scientific_planning.structure_inventory import canonical_sha256
            if not isinstance(embedded, Mapping) or canonical_sha256(embedded) != str(provenance.get("project_profile_sha256") or ""):
                raise ValueError("Structure Selection is stale: the embedded Project Profile changed")
        else:
            raise ValueError("Structure Inventory does not identify a verifiable retained Project Profile")

        revision_root = root / "structure_inventory_revisions"
        all_revisions = sorted(revision_root.glob("inventory_revision_*.json"))
        matching_revisions = []
        for candidate in all_revisions:
            record = _load_json_mapping(candidate, label="Structure Inventory revision")
            if record.get("inventory_sha256") == inventory.get("inventory_sha256"):
                matching_revisions.append(candidate)
        if not matching_revisions or not all_revisions or matching_revisions[-1] != all_revisions[-1]:
            raise ValueError("latest Structure Inventory does not match the newest immutable revision record")
        revision = int(matching_revisions[-1].stem.rsplit("_", 1)[-1])
        task1_path = revision_root / f"task1_input_revision_{revision:04d}.json"
        if not task1_path.is_file():
            raise FileNotFoundError("Structure Inventory Task 1 provenance record is missing")
        task1 = _load_json_mapping(task1_path, label="Structure Inventory Task 1 input")
        from .scientific_planning.structure_inventory import canonical_sha256
        if canonical_sha256(task1) != str(provenance.get("task1_planning_input_sha256") or ""):
            raise ValueError("Structure Inventory Task 1 planning input SHA does not match its immutable record")
        self._validate_secondary_evidence_binding_refs(current_secondary_binding, task1)

        validate_selection_record(selection, inventory, current_manifest_sha256=manifest_sha)
        candidate_set = None
        if selection.get("candidate_selection_status") == "SELECTED":
            candidate_path = (root / str(selection.get("candidate_set_path") or "")).resolve(strict=True)
            try:
                candidate_path.relative_to(root.resolve(strict=True))
            except ValueError as exc:
                raise ValueError("persisted CandidateSet path escapes its Project Run") from exc
            candidate_set = _load_json_mapping(candidate_path, label="selected CandidateSet")
            from .scientific_planning.finite_cluster_candidates import validate_finite_cluster_candidate_set
            validate_finite_cluster_candidate_set(candidate_set)
            if (
                candidate_set.get("candidate_set_id") != selection.get("candidate_set_id")
                or candidate_set.get("candidate_set_sha256") != selection.get("candidate_set_sha256")
            ):
                raise ValueError("persisted CandidateSet ID/SHA does not match the official Selection")
            matches = [
                row for row in candidate_set.get("geometry_candidates", [])
                if isinstance(row, Mapping) and row.get("candidate_id") == selection.get("selected_candidate_id")
            ]
            if len(matches) != 1 or matches[0].get("candidate_sha256") != selection.get("selected_candidate_sha256"):
                raise ValueError("persisted selected candidate ID/SHA does not match the official Selection")

        selection_root = root / "structure_selections"
        selection_revisions = sorted(selection_root.glob("selection_revision_*.json"))
        matching_selections = []
        for candidate in selection_revisions:
            record = _load_json_mapping(candidate, label="Structure Selection revision")
            if record.get("selection_sha256") == selection.get("selection_sha256"):
                matching_selections.append(candidate)
        if (not selection_revisions or not matching_selections
                or matching_selections[-1] != selection_revisions[-1]):
            raise ValueError("latest Structure Selection pointer does not match the newest append-only Selection Record")
        return {"inventory": inventory, "selection": selection, "candidate_set": candidate_set}

    def _persist_manifest_decision_dossier(
        self, run_id: str, planning_input: Mapping[str, Any],
        proposal_inputs: Sequence[Mapping[str, Any]], *,
        manifest_sha256: str, origin: str,
    ) -> dict | None:
        """Persist evidence-bound pending proposals as a same-Run Decision Dossier."""
        from datetime import datetime, timezone
        from .scientific_planning.bundle import canonical_sha256

        proposals = [dict(item) for item in proposal_inputs if isinstance(item, Mapping)]
        if not proposals:
            return None
        refs_by_id: dict[str, dict] = {}
        for collection_name in ("evidence_refs", "decision_evidence_refs"):
            raw_refs = planning_input.get(collection_name) or []
            if not isinstance(raw_refs, list):
                raise ValueError(f"{collection_name} must be an array before creating a Decision Dossier")
            for raw_ref in raw_refs:
                if not isinstance(raw_ref, Mapping) or not raw_ref.get("evidence_id"):
                    raise ValueError("Decision Dossier source EvidenceRef is malformed")
                evidence_id = str(raw_ref["evidence_id"])
                current = refs_by_id.get(evidence_id)
                if current is not None and canonical_sha256(current) != canonical_sha256(dict(raw_ref)):
                    raise ValueError(f"Decision Dossier EvidenceRef {evidence_id!r} has conflicting identities")
                refs_by_id[evidence_id] = dict(raw_ref)

        evidence_matrix: dict[str, dict] = {}
        decisions_by_id: dict[str, dict] = {}
        rejected_proposals_by_sha: dict[str, dict] = {}
        latest = self.lifecycle.latest_research_dossier(run_id)
        if isinstance(latest, Mapping):
            previous_path = latest.get("json_path")
            if previous_path:
                path = Path(str(previous_path)).expanduser()
                if path.is_symlink():
                    raise ValueError("latest same-Run Decision Dossier must not be a symlink")
                previous = _load_json(path)
                if not isinstance(previous, Mapping) or str(previous.get("project_run_id") or "") != run_id:
                    raise ValueError("latest Decision Dossier is not bound to the current Project Run")
                previous_body = dict(previous)
                previous_sha = str(previous_body.pop("dossier_sha256", "")).lower()
                if not re.fullmatch(r"[0-9a-f]{64}", previous_sha) or canonical_sha256(previous_body) != previous_sha:
                    raise ValueError("latest same-Run Decision Dossier fails its canonical SHA-256")
                for row in previous.get("evidence_matrix") or []:
                    if not isinstance(row, Mapping) or not row.get("evidence_id"):
                        raise ValueError("latest Decision Dossier evidence matrix is malformed")
                    evidence_matrix[str(row["evidence_id"])] = dict(row)
                for row in previous.get("decisions") or []:
                    if not isinstance(row, Mapping) or not row.get("decision_id"):
                        raise ValueError("latest Decision Dossier decisions are malformed")
                    decisions_by_id[str(row["decision_id"])] = dict(row)
                for row in previous.get("rejected_proposals") or []:
                    if not isinstance(row, Mapping):
                        raise ValueError("latest Decision Dossier rejected proposal audit is malformed")
                    proposal_sha = str(row.get("proposal_sha256") or "")
                    if re.fullmatch(r"[0-9a-f]{64}", proposal_sha):
                        rejected_proposals_by_sha[proposal_sha] = dict(row)

        proposal_evidence_by_decision: dict[str, set[str]] = {}
        for proposal in proposals:
            nested = proposal.get("decision_record") if isinstance(proposal.get("decision_record"), Mapping) else {}
            source = proposal.get("source") if isinstance(proposal.get("source"), Mapping) else {}
            affected = proposal.get("affected_fields") if isinstance(proposal.get("affected_fields"), list) else []
            subject = str(proposal.get("subject") or (affected[0] if affected else nested.get("subject") or "")).strip()
            if not subject:
                raise ValueError("Decision Dossier proposal has no explicit subject/affected field")
            decision_id = str(
                nested.get("decision_id") or source.get("decision_id")
                or proposal.get("decision_id") or proposal.get("issue_id")
                or subject.rsplit(".", 1)[-1]
            ).strip()
            issue_id = str(proposal.get("issue_id") or nested.get("issue_id") or decision_id).strip()
            if not decision_id or not issue_id:
                raise ValueError("Decision Dossier proposal lacks a stable decision/issue identity")
            common_ids = set()
            unverified_source_reference = False
            explicit_source_refs = proposal.get("source_evidence_refs")
            if explicit_source_refs is not None and not isinstance(explicit_source_refs, list):
                unverified_source_reference = True
            if isinstance(explicit_source_refs, list):
                for raw_ref in explicit_source_refs:
                    if not isinstance(raw_ref, Mapping) or not raw_ref.get("evidence_id"):
                        unverified_source_reference = True
                        continue
                    evidence_id = str(raw_ref["evidence_id"])
                    current = refs_by_id.get(evidence_id)
                    if current is None or canonical_sha256(current) != canonical_sha256(dict(raw_ref)):
                        unverified_source_reference = True
                        continue
                    common_ids.add(evidence_id)
            raw_proposal_evidence_ids = proposal.get("evidence_ids", [])
            if raw_proposal_evidence_ids is not None and not isinstance(raw_proposal_evidence_ids, list):
                unverified_source_reference = True
            for raw_id in raw_proposal_evidence_ids if isinstance(raw_proposal_evidence_ids, list) else []:
                evidence_id = str(raw_id)
                if evidence_id not in refs_by_id:
                    unverified_source_reference = True
                    continue
                common_ids.add(evidence_id)

            option_rows = proposal.get("options") if isinstance(proposal.get("options"), list) else []
            options = []
            for raw_option in option_rows:
                if not isinstance(raw_option, Mapping):
                    raise ValueError("Decision Dossier proposal option is malformed")
                option_id = str(raw_option.get("option_id") or raw_option.get("candidate_id") or "").strip()
                if not option_id:
                    raise ValueError("Decision Dossier option lacks option_id")
                support_ids = raw_option.get("supporting_evidence_ids")
                if not isinstance(support_ids, list):
                    support_ids = raw_option.get("evidence_ids")
                support_ids = support_ids if isinstance(support_ids, list) else []
                challenge_ids = raw_option.get("challenging_evidence_ids")
                challenge_ids = challenge_ids if isinstance(challenge_ids, list) else []
                option_refs = raw_option.get("supporting_evidence_refs")
                if not isinstance(option_refs, list):
                    option_refs = raw_option.get("evidence_refs")
                option_refs = option_refs if isinstance(option_refs, list) else []
                verified_option_refs = []
                for raw_ref in option_refs:
                    if not isinstance(raw_ref, Mapping) or not raw_ref.get("evidence_id"):
                        unverified_source_reference = True
                        continue
                    evidence_id = str(raw_ref["evidence_id"])
                    current = refs_by_id.get(evidence_id)
                    if current is None or canonical_sha256(current) != canonical_sha256(dict(raw_ref)):
                        unverified_source_reference = True
                        continue
                    verified_option_refs.append(evidence_id)
                support_ids = list(support_ids) + verified_option_refs
                support = sorted({
                    str(value) for value in support_ids
                    if str(value) in refs_by_id
                })
                challenge = sorted({
                    str(value) for value in challenge_ids
                    if str(value) in refs_by_id
                })
                if len(support) != len({str(value) for value in support_ids if str(value)}):
                    unverified_source_reference = True
                if len(challenge) != len({str(value) for value in challenge_ids if str(value)}):
                    unverified_source_reference = True
                common_ids.update(support)
                common_ids.update(challenge)
                options.append({
                    "option_id": option_id,
                    "label": str(raw_option.get("label") or option_id),
                    "value": raw_option.get("value"),
                    "supporting_evidence_ids": support,
                    "challenging_evidence_ids": challenge,
                })
            if unverified_source_reference or not common_ids:
                proposal_sha = canonical_sha256(dict(proposal))
                rejected_proposals_by_sha[proposal_sha] = {
                    "decision_id": decision_id,
                    "issue_id": issue_id,
                    "subject": subject,
                    "status": (
                        "REJECTED_UNVERIFIABLE_SOURCE_EVIDENCE"
                        if unverified_source_reference else "REJECTED_NO_SOURCE_EVIDENCE"
                    ),
                    "reason": (
                        "One or more proposal EvidenceRefs are missing, malformed, stale or cannot be matched "
                        "to the current source SHA and locator. The entire proposal is quarantined from the "
                        "approvable Dossier; an unverified reference cannot be replaced by a neighboring citation."
                        if unverified_source_reference else
                        "The proposal and all alternatives lack source EvidenceRefs. It is quarantined from "
                        "the approvable Dossier; no Owner approval can promote it."
                    ),
                    "proposal_sha256": proposal_sha,
                }
                decisions_by_id.pop(decision_id, None)
                continue
            proposal_evidence_by_decision[decision_id] = common_ids
            decision = {
                "decision_id": decision_id,
                "issue_id": issue_id,
                "subject": subject,
                "question": str(proposal.get("question") or proposal.get("description") or proposal.get("minimum_question") or f"Resolve {subject} using the cited evidence."),
                "status": "PROPOSED",
                "approval_status": "PENDING",
                "options": options,
                "assessment": {"evidence_ids": sorted(common_ids), "status": "NOT_ASSESSED"},
            }
            old_decision = decisions_by_id.get(decision_id)
            if old_decision is not None and canonical_sha256(old_decision) != canonical_sha256(decision):
                raise ValueError(f"Decision Dossier decision ID {decision_id!r} collides with different proposal content")
            decisions_by_id[decision_id] = decision
            for evidence_id in common_ids:
                ref = refs_by_id[evidence_id]
                matrix_row = {
                    "evidence_id": evidence_id,
                    "title": evidence_id,
                    "excerpt": "",
                    "source_urls": [],
                    "locator": dict(ref.get("locator") or {}),
                    "source_evidence_ref": dict(ref),
                    "full_text_sha256": str(ref.get("source_sha256") or ""),
                    "polarity": "CONTEXT",
                }
                previous_row = evidence_matrix.get(evidence_id)
                if previous_row is not None:
                    old_ref = previous_row.get("source_evidence_ref")
                    if not isinstance(old_ref, Mapping) or canonical_sha256(dict(old_ref)) != canonical_sha256(ref):
                        raise ValueError(f"existing Dossier EvidenceRef {evidence_id!r} conflicts with current source")
                else:
                    evidence_matrix[evidence_id] = matrix_row
            for option in options:
                for evidence_id in option["supporting_evidence_ids"] + option["challenging_evidence_ids"]:
                    evidence_matrix[evidence_id]["polarity"] = (
                        "SUPPORTS" if evidence_id in option["supporting_evidence_ids"] else "CHALLENGES"
                    )

        decisions = [decisions_by_id[key] for key in sorted(decisions_by_id)]
        evidence_rows = [evidence_matrix[key] for key in sorted(evidence_matrix)]
        rejected_proposals = [
            rejected_proposals_by_sha[key] for key in sorted(rejected_proposals_by_sha)
        ]
        if not decisions:
            return {
                "status": "PROPOSALS_QUARANTINED_NO_SOURCE_EVIDENCE",
                "decision_ids": [],
                "rejected_proposals": rejected_proposals,
                "dossier_created": False,
            }
        if any(not proposal_evidence_by_decision.get(key) for key in proposal_evidence_by_decision):
            raise ValueError("an active Decision Dossier proposal has no source EvidenceRefs")

        identity_seed = {
            "project_run_id": run_id,
            "manifest_sha256": str(manifest_sha256).lower(),
            "decisions": decisions,
            "evidence_matrix": evidence_rows,
            "rejected_proposals": rejected_proposals,
        }
        dossier_id = "manifest-evidence-" + canonical_sha256(identity_seed)[:24]
        dossier_root = self._run_root(run_id) / "scientific_research" / "decision_dossiers"
        dossier_root.mkdir(parents=True, exist_ok=True)
        json_path = dossier_root / f"{dossier_id}.json"
        created_at = None
        if json_path.exists():
            if json_path.is_symlink() or not json_path.is_file():
                raise ValueError("existing immutable Decision Dossier path is not a regular file")
            previous = _load_json(json_path)
            previous_body = dict(previous) if isinstance(previous, Mapping) else {}
            previous_sha = str(previous_body.pop("dossier_sha256", "")).lower()
            previous_seed = {
                "project_run_id": str(previous.get("project_run_id") or ""),
                "manifest_sha256": str(
                    (previous.get("metadata") or {}).get("manifest_sha256")
                    if isinstance(previous.get("metadata"), Mapping) else manifest_sha256
                ).lower(),
                "decisions": previous.get("decisions") or [],
                "evidence_matrix": previous.get("evidence_matrix") or [],
                "rejected_proposals": previous.get("rejected_proposals") or [],
            }
            if (
                str(previous.get("dossier_id") or "") != dossier_id
                or not re.fullmatch(r"[0-9a-f]{64}", previous_sha)
                or canonical_sha256(previous_body) != previous_sha
                or canonical_sha256(previous_seed) != canonical_sha256(identity_seed)
            ):
                raise ValueError("existing immutable Decision Dossier does not match current proposal bytes")
            created_at = previous.get("created_at")
        elif isinstance(latest, Mapping) and latest.get("json_path"):
            previous_path = Path(str(latest["json_path"]))
            if previous_path.is_file() and not previous_path.is_symlink():
                previous = _load_json(previous_path)
                previous_seed = {
                    "project_run_id": run_id,
                    "manifest_sha256": str(
                        (previous.get("metadata") or {}).get("manifest_sha256")
                        if isinstance(previous.get("metadata"), Mapping) else ""
                    ).lower(),
                    "decisions": previous.get("decisions") or [],
                    "evidence_matrix": previous.get("evidence_matrix") or [],
                    "rejected_proposals": previous.get("rejected_proposals") or [],
                }
                if canonical_sha256(previous_seed) == canonical_sha256(identity_seed):
                    created_at = previous.get("created_at")
        dossier = {
            "schema_version": "1.0.0",
            "dossier_id": dossier_id,
            "project_run_id": run_id,
            "manifest_sha256": str(manifest_sha256).lower(),
            "created_at": created_at or datetime.now(timezone.utc).isoformat(),
            "status": "PROPOSED",
            "evidence_matrix": evidence_rows,
            "decisions": decisions,
            "rejected_proposals": rejected_proposals,
        }
        dossier["dossier_sha256"] = canonical_sha256(dossier)
        markdown_path = dossier_root / f"{dossier_id}.md"
        serialized = json.dumps(dossier, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if json_path.exists():
            if json_path.is_symlink() or json_path.read_text(encoding="utf-8") != serialized:
                raise FileExistsError("immutable Decision Dossier path already exists with different bytes")
        else:
            json_path.write_text(serialized, encoding="utf-8")
            json_path.chmod(0o444)
        markdown_lines = [
            "# Scientific Decision Dossier", "",
            f"- Project Run: {run_id}",
            f"- Manifest SHA-256: {str(manifest_sha256).lower()}",
            f"- Dossier SHA-256: {dossier['dossier_sha256']}", "",
        ]
        if rejected_proposals:
            markdown_lines.extend([
                "## Quarantined proposals (not approvable)", "",
                *[
                    f"- {item['decision_id']} ({item['status']}): {item['reason']}"
                    for item in rejected_proposals
                ],
                "",
            ])
        for decision in decisions:
            markdown_lines.extend([f"## {decision['decision_id']}: {decision['subject']}", "", decision["question"], ""])
            markdown_lines.extend([
                f"- {option['option_id']}: {option.get('label')}"
                for option in decision.get("options", [])
            ])
            markdown_lines.append("")
        markdown = "\n".join(markdown_lines).rstrip() + "\n"
        if markdown_path.exists() and markdown_path.read_text(encoding="utf-8") != markdown:
            raise FileExistsError("immutable Decision Dossier Markdown path already exists with different bytes")
        if not markdown_path.exists():
            markdown_path.write_text(markdown, encoding="utf-8")
            markdown_path.chmod(0o444)
        self.lifecycle.persist_research_dossier(
            run_id, dossier_id=dossier_id, dossier_sha256=dossier["dossier_sha256"],
            json_path=str(json_path), markdown_path=str(markdown_path),
            metadata={
                "origin": origin,
                "manifest_sha256": str(manifest_sha256).lower(),
                "decision_ids": [item["decision_id"] for item in decisions],
                "evidence_ids": sorted(evidence_matrix),
                "rejected_proposal_count": len(rejected_proposals),
            },
        )
        return {
            "dossier_id": dossier_id,
            "dossier_sha256": dossier["dossier_sha256"],
            "json_path": str(json_path),
            "markdown_path": str(markdown_path),
            "decision_ids": [item["decision_id"] for item in decisions],
            "rejected_proposals": rejected_proposals,
            "status": "PERSISTED_WITH_QUARANTINED_PROPOSALS" if rejected_proposals else "PERSISTED",
            "dossier_created": True,
        }

    def _single_target_structure_selection_gate(
        self, run_id: str, *, expected_model_family: str | None = None,
        target_id: str | None = None,
        model_recipe: Mapping[str, Any] | None = None,
    ) -> dict:
        """Permit a READY one-target selection only when it matches the planned Builder family."""
        try:
            scope = self.validate_structure_selection(run_id)
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
            return {
                "status": "BLOCKED",
                "stage": "STRUCTURE_SELECTION",
                "diagnostics": [{
                    "code": "STRUCTURE_SELECTION_REQUIRED_OR_STALE",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }],
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
        selected_ids = [str(item) for item in (scope["selection"].get("selected_target_ids") or [])]
        targets = list(scope["inventory"].get("targets") or [])
        active_target_id = str(target_id or "").strip()
        if not active_target_id and len(selected_ids) == 1:
            active_target_id = selected_ids[0]
        matches = [
            item for item in targets
            if isinstance(item, Mapping) and str(item.get("target_id") or "") == active_target_id
        ]
        if (
            not active_target_id or active_target_id not in selected_ids
            or len(matches) != 1 or len(set(selected_ids)) != len(selected_ids)
        ):
            return {
                "status": "BLOCKED",
                "stage": "TARGET_SCOPED_EXECUTOR",
                "structure_inventory_sha256": scope["inventory"].get("inventory_sha256"),
                "structure_selection_sha256": scope["selection"].get("selection_sha256"),
                "diagnostics": [{
                    "code": "TARGET_SCOPE_REQUIRED" if not active_target_id else "SELECTED_TARGET_SCOPE_INVALID",
                    "message": (
                        "Builder execution requires one exact target_id present exactly once in the immutable "
                        "Inventory and in the explicit SelectionRecord. Multi-target selections must be dispatched "
                        "as independent target-scoped executions; no Inventory-wide fallback is allowed."
                    ),
                    "inventory_target_count": len(targets),
                    "selected_target_ids": selected_ids,
                    "requested_target_id": active_target_id or None,
                    "matching_inventory_target_count": len(matches),
                }],
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
        target = matches[0]
        if expected_model_family:
            target_family = str(target.get("model_family") or "").upper().replace("-", "_").replace(" ", "_")
            expected_family = str(expected_model_family).upper().replace("-", "_").replace(" ", "_")
            if target_family != expected_family:
                return {
                    "status": "BLOCKED",
                    "stage": "TARGET_SCOPED_EXECUTOR",
                    "structure_inventory_sha256": scope["inventory"].get("inventory_sha256"),
                    "structure_selection_sha256": scope["selection"].get("selection_sha256"),
                    "diagnostics": [{
                        "code": "SELECTED_TARGET_MODEL_FAMILY_MISMATCH",
                        "target_id": target.get("target_id"),
                        "inventory_model_family": target_family or None,
                        "planned_model_family": expected_family,
                    }],
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                    "calculation_plan_created": False,
                }
        else:
            return {
                "status": "BLOCKED",
                "stage": "TARGET_SCOPED_EXECUTOR",
                "structure_inventory_sha256": scope["inventory"].get("inventory_sha256"),
                "structure_selection_sha256": scope["selection"].get("selection_sha256"),
                "diagnostics": [{
                    "code": (
                        "TARGET_SCOPED_EXECUTOR_NOT_IMPLEMENTED"
                        if not target_id else "PLANNED_MODEL_FAMILY_NOT_BOUND_TO_SELECTED_TARGET"
                    ),
                    "message": "The Task 2 READY ModelRecipe has no model family that can be matched to the selected target.",
                }],
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
        runtime_readiness = None
        if target.get("status") != "READY":
            if isinstance(model_recipe, Mapping):
                try:
                    from .scientific_planning.runtime_target_readiness import (
                        evaluate_target_runtime_readiness,
                    )
                    readiness = evaluate_target_runtime_readiness(
                        target,
                        model_recipe,
                        inventory_sha256=str(scope["inventory"].get("inventory_sha256") or ""),
                    )
                except Exception as exc:
                    readiness = {
                        "status": "BLOCKED",
                        "diagnostics": [{
                            "code": "TARGET_RUNTIME_READINESS_FAILED",
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        }],
                    }
                if readiness.get("status") == "READY":
                    target = readiness["target"]
                    runtime_readiness = readiness.get("runtime_readiness")
                else:
                    diagnostics = readiness.get("diagnostics") or [{
                        "code": "SELECTED_TARGET_NOT_READY",
                        "target_id": target.get("target_id"),
                        "status": target.get("status"),
                        "blocking_reasons": target.get("blocking_reasons", []),
                        "missing_parameters": (target.get("parameter_completeness") or {}).get("missing", []),
                    }]
                    return {
                        "status": "BLOCKED",
                        "stage": "STRUCTURE_SELECTION",
                        "structure_inventory_sha256": scope["inventory"].get("inventory_sha256"),
                        "structure_selection_sha256": scope["selection"].get("selection_sha256"),
                        "diagnostics": diagnostics,
                        "runtime_readiness": readiness,
                        "no_builder_invoked": True,
                        "no_artifact_registered": True,
                        "workflow_created": False,
                        "calculation_plan_created": False,
                    }
            else:
                return {
                    "status": "BLOCKED",
                    "stage": "STRUCTURE_SELECTION",
                    "structure_inventory_sha256": scope["inventory"].get("inventory_sha256"),
                    "structure_selection_sha256": scope["selection"].get("selection_sha256"),
                    "diagnostics": [{
                        "code": "SELECTED_TARGET_NOT_READY",
                        "target_id": target.get("target_id"),
                        "status": target.get("status"),
                        "blocking_reasons": target.get("blocking_reasons", []),
                        "missing_parameters": (target.get("parameter_completeness") or {}).get("missing", []),
                    }],
                    "no_builder_invoked": True,
                    "no_artifact_registered": True,
                    "workflow_created": False,
                    "calculation_plan_created": False,
                }
        return {
            "status": "READY",
            "scope": scope,
            "target": target,
            "runtime_readiness": runtime_readiness,
            "structure_inventory_sha256": scope["inventory"]["inventory_sha256"],
            "structure_selection_sha256": scope["selection"]["selection_sha256"],
        }

    def _register_user_supplied_structure(
        self, run_id: str, structure_input: Mapping[str, Any], *,
        data_analysis_api, data_analysis_project_root: str | Path | None,
    ) -> dict:
        """Import, validate, bind and register a supplied structure without a Builder."""
        if not isinstance(structure_input, Mapping):
            raise TypeError("user_supplied_structure must be a Mapping")
        allowed = {"source_path", "path", "format", "expected_sha256",
                   "original_filename", "imported_by", "schema_version"}
        unknown = set(structure_input) - allowed
        if unknown:
            raise ValueError("unsupported user_supplied_structure fields: " + ", ".join(sorted(unknown)))
        source_path = structure_input.get("source_path", structure_input.get("path"))
        if not isinstance(source_path, str) or not source_path.strip():
            raise ValueError("user_supplied_structure.source_path is required")

        manifest = self.lifecycle.manifest(run_id)
        project = manifest.get("project") if isinstance(manifest.get("project"), Mapping) else {}
        project_id = str(project.get("project_id") or manifest.get("project_id") or "").strip()
        if not project_id:
            raise ValueError("Project Run manifest does not identify project_id")
        scope = self.validate_structure_selection(run_id)
        targets = list(scope["inventory"].get("targets") or [])
        selected = list(scope["selection"].get("selected_target_ids") or [])
        if len(targets) != 1 or len(selected) != 1 or selected[0] != targets[0].get("target_id"):
            raise ValueError("USER_SUPPLIED import requires exactly one current Run-selected target")
        target = targets[0]
        if target.get("status") != "READY":
            raise ValueError("USER_SUPPLIED target is not READY in the current Structure Inventory")
        target_id = str(target.get("target_id") or "")
        if not target_id:
            raise ValueError("selected Structure Inventory target_id is missing")

        if data_analysis_api is None or any(
            not callable(getattr(data_analysis_api, name, None))
            for name in ("register_inputs", "read_artifact_record", "resolve_artifact_path")
        ):
            raise RuntimeError("pinned Data_analysis register_inputs/read_artifact_record/resolve_artifact_path API is required")
        if data_analysis_project_root is None:
            raise ValueError("existing Data_analysis project root is required; a second Artifact store is forbidden")
        artifact_root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        if not artifact_root.is_dir():
            raise ValueError("Data_analysis project root is not a directory")

        run_root = self._run_root(run_id).resolve()
        custody_root = run_root / "structure_custody"
        custody_root.mkdir(parents=True, exist_ok=True)
        request = {
            "schema_version": structure_input.get("schema_version", "structure_input/1.0.0"),
            "source_type": "USER_SUPPLIED", "source_path": source_path,
            "project_id": project_id, "project_run_id": run_id, "target_id": target_id,
        }
        for key in ("format", "expected_sha256", "original_filename", "imported_by"):
            if structure_input.get(key) is not None:
                request[key] = structure_input[key]
        from .model_plugins.structure import (
            intake_validate_and_bind_structure, make_structure_artifact_registrar,
        )
        handoff = intake_validate_and_bind_structure(request, custody_root=custody_root)
        if handoff.get("builder_invocations") != 0:
            raise RuntimeError("USER_SUPPLIED intake did not prove builder_invocations=0")
        expected_composition = target.get("composition")
        observed_composition = (handoff.get("validation_report") or {}).get("composition")
        if not isinstance(expected_composition, Mapping) or not expected_composition:
            raise ValueError("selected Structure Inventory target has no explicit element composition")
        normalized_expected = {}
        for element, count in expected_composition.items():
            if (
                not isinstance(element, str) or not element.strip()
                or isinstance(count, bool) or not isinstance(count, int) or count <= 0
            ):
                raise ValueError("selected Structure Inventory target composition is malformed")
            normalized_expected[element] = count
        if not isinstance(observed_composition, Mapping):
            raise ValueError("USER_SUPPLIED validation report has no parsed element composition")
        normalized_observed = {str(element): int(count) for element, count in observed_composition.items()}
        if normalized_observed != normalized_expected:
            raise ValueError(
                "USER_SUPPLIED structure element composition does not match the current selected target"
            )
        expected_atom_count = target.get("atom_count")
        observed_atom_count = (handoff.get("validation_report") or {}).get("atom_count")
        if (
            isinstance(expected_atom_count, bool) or not isinstance(expected_atom_count, int)
            or expected_atom_count <= 0 or observed_atom_count != expected_atom_count
        ):
            raise ValueError(
                "USER_SUPPLIED structure atom count does not match the current selected target"
            )
        registrar = make_structure_artifact_registrar(
            custody_root=custody_root, data_analysis_api=data_analysis_api,
            data_analysis_project_root=artifact_root,
        )
        registration = registrar.register_with_provenance(
            handoff["artifact"], handoff["validation_report"], handoff["binding"],
        )
        if not isinstance(registration, Mapping):
            raise TypeError("canonical Structure registrar did not return provenance Mapping")
        object_ref, record, resolved = _resolve_canonical_structure_object_ref(
            data_analysis_api, artifact_root, registration.get("object_ref"),
            str(handoff["artifact"].get("sha256") or ""),
            candidate_id=str(handoff["artifact"].get("artifact_id") or "USER_SUPPLIED"),
        )
        binding = handoff["binding"]
        if any(binding.get(key) != value for key, value in (
            ("project_id", project_id), ("project_run_id", run_id), ("target_id", target_id),
        )):
            raise ValueError("StructureBinding does not match active Project/Run/selected target")

        payload = {
            "schema_version": "1.0.0", "status": "USER_SUPPLIED_STRUCTURE_READY",
            "project_id": project_id, "project_run_id": run_id, "target_id": target_id,
            "source_type": "USER_SUPPLIED", "structure_artifact": dict(handoff["artifact"]),
            "validation_report": dict(handoff["validation_report"]), "binding": dict(binding),
            "object_ref": object_ref, "registry_record": record,
            "resolved_structure_path": str(resolved),
            "registrar_provenance": dict(registration.get("provenance") or {}),
            "registrar_locator": dict(registration.get("locator") or {}),
            "registration_status": registration.get("registration_status"),
            "builder_invocations": 0, "no_builder_invoked": True,
            "scientific_validity_status": "NOT_ASSESSED", "owner_approval_status": "NOT_REQUESTED",
            "workflow_created": False, "calculation_plan_created": False, "no_approval_created": True,
        }
        handoff_path = run_root / "user_supplied_structure_handoff.json"
        _write_json(handoff_path, payload)
        self.store.event(run_id, None, "USER_SUPPLIED_STRUCTURE_REGISTERED", {
            "handoff_path": str(handoff_path), "object_ref": object_ref, "builder_invocations": 0,
        })
        return {**payload, "handoff_path": str(handoff_path),
                "structure_custody_root": str(custody_root),
                "data_analysis_project_root": str(artifact_root)}

    def generate_models(self, run_id: str, model_config: Mapping[str, Any] | None = None, *,
                        data_analysis_api, preview_renderer, structure_writer=None,
                        validator=None, calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
                        project_profile: Mapping[str, Any] | None = None,
                        project_profile_path: str | Path | None = None,
                        data_analysis_project_root: str | Path | None = None,
                        source_resolutions: list[Mapping[str, Any]] | None = None) -> dict:
        """Build/register/review candidates from a Project Run.

        The default path is Manifest-first ModelRecipe planning. Existing callers that
        supply the legacy plugin_config retain the published Manifest ModelSpec
        compiler/build contract; an explicit model_specs list remains a direct
        compatibility override.
        """
        manifest = self.lifecycle.manifest(run_id)
        blocking = [x for x in manifest.get("diagnostics", []) if x.get("blocks_execution")]
        config = dict(model_config or {})
        specs = config.get("model_specs")
        legacy_override = isinstance(specs, list) and bool(specs)
        # plugin_config is the pre-existing public route used by callers that
        # compile Manifest model_specifications into typed ModelSpecs. Keep it on
        # that route; only a normal call without either legacy input enters the new
        # Manifest -> ModelRecipe -> Builder flow by default.
        legacy_manifest_compilation = "plugin_config" in config
        if blocking:
            raise RuntimeError("model generation blocked by Manifest diagnostics that explicitly block execution")
        if config.get("user_supplied_structure") is not None:
            if legacy_override or legacy_manifest_compilation:
                raise ValueError("user_supplied_structure cannot be combined with legacy ModelSpec compilation")
            return self._register_user_supplied_structure(
                run_id, config["user_supplied_structure"],
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
            )
        if manifest.get("unresolved_definitions") and legacy_override:
            raise RuntimeError("legacy explicit ModelSpec override remains blocked by unresolved Manifest definitions")
        if not legacy_override and not legacy_manifest_compilation:
            # The Manifest-first path owns its single Evidence Review gate below;
            # avoid building it twice at this public dispatch boundary.
            return self._generate_models_from_manifest_planning(
                run_id, model_config=config, data_analysis_api=data_analysis_api,
                preview_renderer=preview_renderer, calculator_bindings=calculator_bindings,
                project_profile=project_profile, project_profile_path=project_profile_path,
                data_analysis_project_root=data_analysis_project_root,
                source_resolutions=source_resolutions,
            )
        automatic = not legacy_override
        compilation_provenance = None
        parent_artifact_ids = list(config.get("parent_artifact_ids") or [])
        if automatic:
            from .model_spec_compiler import compile_project_model_specs
            profile_path = Path(project_profile_path).expanduser().resolve(strict=True) if project_profile_path else None
            if project_profile is not None:
                profile = dict(project_profile)
                profile_origin = str(profile_path) if profile_path else "caller-supplied project_profile mapping"
                profile_sha = _sha256(profile_path) if profile_path and profile_path.is_file() else hashlib.sha256(
                    json.dumps(profile, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
                ).hexdigest()
            else:
                if profile_path is None:
                    profile_path_value = self.lifecycle.stage(run_id, "DOCX_INGEST")["outputs"].get("project_profile_path")
                    if profile_path_value:
                        profile_path = Path(profile_path_value).expanduser().resolve(strict=True)
                if profile_path is None:
                    raise ValueError("automatic ModelSpec compilation requires the Run's retained Project Profile")
                profile = _load_json_mapping(profile_path, label="Project Profile")
                profile_origin = str(profile_path)
                profile_sha = _sha256(profile_path)
            active_manifest_path = self._run_root(run_id) / "manifest.json"
            manifest_sha = _sha256(active_manifest_path) if active_manifest_path.is_file() else hashlib.sha256(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest()
            plugin_config = config.get("plugin_config") or profile.get("model_generation_plugin")
            compiled = compile_project_model_specs(
                manifest, profile, plugin_config,
                manifest_sha256=manifest_sha,
                profile_origin=profile_origin,
                profile_sha256=profile_sha,
            )
            specs = list(compiled.model_specs)
            parent_artifact_ids = list(compiled.parent_artifact_ids)
            compilation_provenance = dict(compiled.provenance)
            compile_blockers = [dict(item) for item in compiled.blockers]
            format_ids = config.get("format_ids") or (
                plugin_config.get("format_ids") if isinstance(plugin_config, Mapping) else None
            ) or {}
            valence = config.get("pseudopotential_valence_by_model") or (
                plugin_config.get("pseudopotential_valence_by_model") if isinstance(plugin_config, Mapping) else None
            ) or {}
            if not isinstance(format_ids, Mapping) or not all(format_ids.get(key) for key in (
                "structure", "topology", "metadata", "validation_report"
            )):
                compile_blockers.append({
                    "code": "NEEDS_MODEL_SPECIFICATION",
                    "field": "model_generation_plugin.format_ids",
                    "message": "registered Data_analysis format IDs are required for structure/topology/metadata/validation files",
                    "evidence_ids": [], "blocks_execution": True,
                })
            if not isinstance(valence, Mapping) or not valence:
                compile_blockers.append({
                    "code": "NEEDS_MODEL_SPECIFICATION",
                    "field": "model_generation_plugin.pseudopotential_valence_by_model",
                    "message": "explicit per-model pseudopotential valence map is required for candidate validation",
                    "evidence_ids": [], "blocks_execution": True,
                })
            if not parent_artifact_ids:
                compile_blockers.append({
                    "code": "NEEDS_MODEL_SPECIFICATION",
                    "field": "model_generation_plugin.parent_artifact_ids",
                    "message": "at least one registered source Artifact parent is required before candidate registration",
                    "evidence_ids": [], "blocks_execution": True,
                })
            if data_analysis_project_root is None:
                compile_blockers.append({
                    "code": "NEEDS_MODEL_SPECIFICATION",
                    "field": "data_analysis_project_root",
                    "message": "automatic candidate generation requires the existing Data_analysis project root that owns the Manifest source Artifact IDs",
                    "evidence_ids": [], "blocks_execution": True,
                })
                artifact_root = self._run_root(run_id) / "model_candidates"
            else:
                artifact_root = Path(data_analysis_project_root).expanduser().resolve()
                if not artifact_root.is_dir():
                    compile_blockers.append({
                        "code": "DATA_ANALYSIS_API_UNAVAILABLE",
                        "field": "data_analysis_project_root",
                        "message": f"Data_analysis project root does not exist: {artifact_root}",
                        "evidence_ids": [], "blocks_execution": True,
                    })
            if isinstance(valence, Mapping):
                for compiled_spec in specs:
                    element_set = {str(atom.get("element")) for atom in compiled_spec.get("atoms", [])}
                    model_valence = valence.get(compiled_spec.get("model_id"))
                    if not isinstance(model_valence, Mapping):
                        compile_blockers.append({
                            "code": "NEEDS_MODEL_SPECIFICATION",
                            "field": f"pseudopotential_valence_by_model.{compiled_spec.get('model_id')}",
                            "message": "explicit valence-electron entries are required for every element in this ModelSpec",
                            "evidence_ids": [], "blocks_execution": True,
                        })
                        continue
                    missing_elements = sorted(element_set - set(model_valence))
                    invalid_elements = [
                        element for element in element_set.intersection(model_valence)
                        if isinstance(model_valence[element], bool)
                        or not isinstance(model_valence[element], (int, float))
                        or float(model_valence[element]) <= 0
                    ]
                    if missing_elements or invalid_elements:
                        compile_blockers.append({
                            "code": "NEEDS_MODEL_SPECIFICATION",
                            "field": f"pseudopotential_valence_by_model.{compiled_spec.get('model_id')}",
                            "message": f"missing elements={missing_elements}; invalid positive valence entries={invalid_elements}",
                            "evidence_ids": [], "blocks_execution": True,
                        })
            if artifact_root.is_dir() and callable(getattr(data_analysis_api, "resolve_artifact_path", None)):
                for parent_id in parent_artifact_ids:
                    try:
                        parent_path = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), str(parent_id))).resolve(strict=True)
                        if not parent_path.is_file():
                            raise FileNotFoundError(parent_path)
                    except Exception as exc:
                        compile_blockers.append({
                            "code": "DATA_ANALYSIS_PARENT_ARTIFACT_UNAVAILABLE",
                            "field": "model_generation_plugin.parent_artifact_ids",
                            "message": f"parent Artifact {parent_id!r} cannot be resolved before structure generation: {type(exc).__name__}",
                            "evidence_ids": [], "blocks_execution": True,
                        })
            if compile_blockers:
                result = {
                    "status": "BLOCKED",
                    "planning_mode": "manifest_model_spec_compiler",
                    "model_spec_compilation_status": "BLOCKED",
                    "model_spec_compilation_provenance": compilation_provenance,
                    "blocking_diagnostics": compile_blockers,
                    "candidate_results": [],
                    "registrations": {},
                    "structure_artifacts_created": False,
                }
                diagnostic_path = _write_json(
                    self._run_root(run_id) / "model_spec_compilation_blockers.json", result
                )
                self.lifecycle.transition(
                    run_id, "MODEL_GENERATE", "BLOCKED",
                    outputs={"model_spec_compilation": str(diagnostic_path),
                             "blocking_diagnostics": compile_blockers,
                             "structure_artifacts_created": False},
                    error="automatic ModelSpec compilation is blocked by missing or unconfirmed source fields",
                )
                self.store.event(run_id, None, "MODEL_SPEC_COMPILATION_BLOCKED", {
                    "blocking_diagnostics": compile_blockers,
                    "manifest_sha256": manifest_sha,
                    "project_profile_sha256": profile_sha,
                })
                return result
            if preview_renderer is None:
                from .integrations.ase_geometry_preview import render_geometry_preview
                preview_renderer = render_geometry_preview
            if not callable(preview_renderer):
                raise ValueError("automatic model generation requires a callable geometry preview renderer")
            config["format_ids"] = dict(format_ids)
            config["pseudopotential_valence_by_model"] = dict(valence)
        else:
            confirmed_ids = {
                evidence_id for record in manifest.get("confirmations", [])
                for evidence_id in record.get("evidence_ids", [])
            }
            source_ids = {item.get("evidence_id") for item in manifest.get("evidence", [])}
            for raw in specs:
                for item in raw.get("evidence", []):
                    evidence_id = item.get("evidence_id")
                    if evidence_id not in source_ids or evidence_id not in confirmed_ids:
                        raise ValueError(f"ModelSpec evidence must reference explicitly confirmed Manifest evidence: {evidence_id}")
        # Validate each ModelSpec using the project's declared provider before any Builder side effect.
        project_adapter = self._project_adapter_for_run(
            run_id, required_capabilities=("model_spec_validation",),
        )
        for raw_spec in specs:
            project_adapter.validate_model_spec(raw_spec)
        root = self._run_root(run_id)
        artifact_root = Path(data_analysis_project_root).expanduser().resolve() if data_analysis_project_root else (
            root / "model_candidates"
        )
        try:
            kwargs = {
                "lifecycle": self.lifecycle, "project_run_id": run_id,
                "data_analysis_api": data_analysis_api,
                "data_analysis_project_root": str(artifact_root),
                "format_ids": dict(config.get("format_ids") or {}),
                "parent_artifact_ids": parent_artifact_ids,
                "pseudopotential_valence_by_model": dict(config.get("pseudopotential_valence_by_model") or {}),
                "structure_writer": structure_writer, "preview_renderer": preview_renderer,
            }
            if validator is not None:
                kwargs["validator"] = validator
            project_adapter = self._project_adapter_for_run(
                run_id, required_capabilities=("model_generation_review",),
            )
            result = project_adapter.generate_validate_review(
                specs, root / "model_candidates", **kwargs,
            )
            result_path = _write_json(root / "model_pipeline_result.json", {
                **result,
                "planning_mode": "manifest_model_spec_compiler" if automatic else "explicit_model_specs_override",
                "model_spec_compilation_provenance": compilation_provenance,
                "parent_artifact_ids": parent_artifact_ids,
            })
            if result.get("status") == "AWAITING_APPROVAL":
                self.lifecycle.transition(run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL",
                    outputs={"pipeline_result": str(result_path),
                             "candidate_ids": [x["candidate_id"] for x in result["candidate_results"]],
                             "review_package": result["review_package"],
                             "planning_mode": "manifest_model_spec_compiler" if automatic else "explicit_model_specs_override",
                             "model_spec_compilation_provenance": compilation_provenance,
                             "data_analysis_project_root": str(artifact_root)})
            self.store.event(run_id, None, "MODEL_SPECS_COMPILED_AND_BUILT", {
                "mode": "manifest_model_spec_compiler" if automatic else "explicit_model_specs_override",
                "model_count": len(specs),
                "candidate_ids": [x["candidate_id"] for x in result.get("candidate_results", [])],
                "parent_artifact_ids": parent_artifact_ids,
                "data_analysis_project_root": str(artifact_root),
                "manifest_sha256": (compilation_provenance or {}).get("manifest_sha256"),
                "project_profile_sha256": (compilation_provenance or {}).get("profile_sha256"),
            })
            return {
                "status": result.get("status"),
                "pipeline_result": result,
                "pipeline_result_path": str(result_path),
            }
        except Exception as exc:
            stage = next((name for name in ("MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW")
                          if _stage_status(self.lifecycle, run_id, name) in {"RUNNING", "PENDING"}), None)
            if stage and _stage_status(self.lifecycle, run_id, stage) == "RUNNING":
                self.lifecycle.transition(run_id, stage, "FAILED", error=f"{type(exc).__name__}: {exc}")
            raise

    def _run_selected_target_model_scopes(
        self, run_id: str, *, model_config, data_analysis_api, preview_renderer,
        calculator_bindings, project_profile, project_profile_path,
        data_analysis_project_root, request_mode, workflow_plan_adapter,
        information_gap_loop, context_store, semantic_transport,
        source_resolutions=None,
    ) -> dict:
        """Run one complete, isolated Planner/IGL/Builder custody chain per selected target."""
        from .scientific_planning.bundle import canonical_sha256

        scope = self.validate_structure_selection(run_id)
        selected_ids = [
            str(value) for value in (scope["selection"].get("selected_target_ids") or [])
        ]
        if len(selected_ids) < 2 or len(set(selected_ids)) != len(selected_ids):
            raise ValueError("multi-target dispatcher requires at least two unique, explicitly selected target IDs")
        inventory_targets = list(scope["inventory"].get("targets") or [])
        for target_id in selected_ids:
            if sum(
                1 for item in inventory_targets
                if isinstance(item, Mapping) and str(item.get("target_id") or "") == target_id
            ) != 1:
                raise ValueError(f"selected target {target_id!r} is missing or duplicated in current Inventory")

        run_root = self._run_root(run_id)
        manifest_path = run_root / "manifest.json"
        manifest_sha = _sha256(manifest_path).lower()
        inventory_sha = str(scope["inventory"].get("inventory_sha256") or "").lower()
        selection_sha = str(scope["selection"].get("selection_sha256") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", manifest_sha):
            raise ValueError("current parent Manifest has no valid SHA-256")
        if not re.fullmatch(r"[0-9a-f]{64}", inventory_sha) or not re.fullmatch(r"[0-9a-f]{64}", selection_sha):
            raise ValueError("current Structure Inventory/Selection SHA binding is missing or malformed")

        target_results = {}
        for target_id in selected_ids:
            try:
                child = self._generate_models_from_manifest_planning(
                    run_id, model_config=model_config, data_analysis_api=data_analysis_api,
                    preview_renderer=preview_renderer, calculator_bindings=calculator_bindings,
                    project_profile=project_profile, project_profile_path=project_profile_path,
                    data_analysis_project_root=data_analysis_project_root, request_mode=request_mode,
                    workflow_plan_adapter=workflow_plan_adapter, information_gap_loop=information_gap_loop,
                    context_store=context_store, semantic_transport=semantic_transport,
                    source_resolutions=source_resolutions,
                    _target_id=target_id, _target_scope_batch=True, _defer_lifecycle=True,
                )
            except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
                child = {
                    "status": "TARGET_SCOPE_EXCEPTION",
                    "stage": "TARGET_SCOPE_EXECUTION",
                    "diagnostics": [{
                        "code": "TARGET_SCOPE_EXECUTION_FAILED",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }],
                }
            target_results[target_id] = child if isinstance(child, Mapping) else {
                "status": "INVALID_CHILD_RESULT",
                "diagnostics": [{"code": "TARGET_SCOPE_INVALID_RESULT"}],
            }
        blocked_targets = {
            target_id: {
                "status": child.get("status"),
                "stage": child.get("stage"),
                "diagnostics": child.get("diagnostics") or [],
                "flow_status_path": child.get("flow_status_path"),
            }
            for target_id, child in target_results.items()
            if child.get("status") != "TARGET_SCOPE_READY"
        }
        if blocked_targets:
            return {
                "status": "TARGET_SCOPED_EXECUTION_BLOCKED",
                "project_run_id": run_id,
                "target_results": blocked_targets,
                "selected_target_ids": selected_ids,
                "manifest_sha256": manifest_sha,
                "structure_inventory_sha256": inventory_sha,
                "structure_selection_sha256": selection_sha,
                "no_approval_created": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }

        candidate_results = []
        review_candidates = []
        registrations = {}
        target_recipes = {}
        builder_paths = []
        candidate_ids = set()
        for target_id in selected_ids:
            child = target_results[target_id]
            execution = child.get("target_execution")
            if not isinstance(execution, Mapping):
                raise ValueError(f"target {target_id!r} did not return its isolated execution bundle")
            meta = execution.get("metadata")
            if not isinstance(meta, Mapping):
                raise ValueError(f"target {target_id!r} has no target-scoped execution metadata")
            meta = dict(meta)
            if (
                str(meta.get("target_id") or "") != target_id
                or str(meta.get("manifest_sha256") or "").lower() != manifest_sha
                or str(meta.get("structure_inventory_sha256") or "").lower() != inventory_sha
                or str(meta.get("structure_selection_sha256") or "").lower() != selection_sha
            ):
                raise ValueError(f"target {target_id!r} child lost exact parent Manifest/Inventory/Selection custody")
            planning_input_path = Path(str(meta.get("manifest_planning_input_path") or "")).expanduser()
            if planning_input_path.is_symlink():
                raise ValueError(f"target {target_id!r} PlanningInput path is a symlink")
            planning_input_path = planning_input_path.resolve(strict=True)
            planning_input_path.relative_to(run_root.resolve(strict=True))
            planning_input = _load_json(planning_input_path)
            if (
                canonical_sha256(planning_input) != str(meta.get("manifest_planning_input_sha256") or "").lower()
                or _sha256(planning_input_path).lower() != str(meta.get("manifest_planning_input_file_sha256") or "").lower()
            ):
                raise ValueError(f"target {target_id!r} PlanningInput canonical/file SHA-256 changed after planning")
            custody_path_value = meta.get("structure_artifact_custody_path")
            custody_path = Path(str(custody_path_value or "")).expanduser()
            if custody_path.is_symlink():
                raise ValueError(f"target {target_id!r} StructureArtifact custody path is a symlink")
            custody_path = custody_path.resolve(strict=True)
            custody_path.relative_to((run_root / "target_scopes" / canonical_sha256({"target_id": target_id})[:20]).resolve(strict=True))
            custody_record = _load_json(custody_path)
            custody_body = dict(custody_record)
            custody_sha = str(custody_body.pop("custody_sha256", "")).lower()
            if (
                not re.fullmatch(r"[0-9a-f]{64}", custody_sha)
                or canonical_sha256(custody_body) != custody_sha
                or _sha256(custody_path).lower() != str(meta.get("structure_artifact_custody_sha256") or "").lower()
                or str(custody_record.get("project_id") or "") != str(self.lifecycle.run_info(run_id).get("project_id") or "")
                or str(custody_record.get("project_run_id") or "") != run_id
                or str(custody_record.get("target_id") or "") != target_id
                or str(custody_record.get("manifest_sha256") or "").lower() != manifest_sha
                or str(custody_record.get("structure_inventory_sha256") or "").lower() != inventory_sha
                or str(custody_record.get("structure_selection_sha256") or "").lower() != selection_sha
            ):
                raise ValueError(f"target {target_id!r} StructureArtifact custody record is not bound to the exact parent Run/target/SHA scope")
            custody_artifacts = {
                str(item.get("candidate_id")): item
                for item in custody_record.get("artifacts") or []
                if isinstance(item, Mapping) and item.get("candidate_id")
            }
            if not custody_artifacts:
                raise ValueError(f"target {target_id!r} StructureArtifact custody record contains no registered candidates")
            builder_result_path = Path(str(custody_record.get("structure_generation_result_path") or "")).expanduser()
            if builder_result_path.is_symlink():
                raise ValueError(f"target {target_id!r} Builder result path is a symlink")
            builder_result_path = builder_result_path.resolve(strict=True)
            builder_result_path.relative_to((run_root / "target_scopes" / canonical_sha256({"target_id": target_id})[:20]).resolve(strict=True))
            if (
                _sha256(builder_result_path).lower()
                != str(custody_record.get("structure_generation_result_sha256") or "").lower()
                or str(custody_record.get("planning_input_sha256") or "").lower()
                != str(meta.get("manifest_planning_input_sha256") or "").lower()
                or str(custody_record.get("planning_input_file_sha256") or "").lower()
                != str(meta.get("manifest_planning_input_file_sha256") or "").lower()
                or str(custody_record.get("model_recipe_sha256") or "").lower()
                != str(meta.get("model_recipe_sha256") or "").lower()
            ):
                raise ValueError(f"target {target_id!r} StructureArtifact custody record lost its Builder/PlanningInput/Recipe SHA binding")
            if (
                str(planning_input.get("project_run_id") or "") != run_id
                or str((planning_input.get("project") or {}).get("target_id") or "") != target_id
                or str((planning_input.get("provenance") or {}).get("manifest_sha256") or "").lower() != manifest_sha
                or str((planning_input.get("provenance") or {}).get("structure_inventory_sha256") or "").lower() != inventory_sha
                or str((planning_input.get("provenance") or {}).get("structure_selection_sha256") or "").lower() != selection_sha
            ):
                raise ValueError(f"target {target_id!r} PlanningInput identity or parent SHA binding is stale")
            expected_candidate_ids = {
                str(item.get("candidate_id") or "")
                for item in (execution.get("candidate_results") or []) if isinstance(item, Mapping)
            }
            if expected_candidate_ids != set(custody_artifacts):
                raise ValueError(f"target {target_id!r} StructureArtifact custody does not enumerate exactly its Builder candidates")
            for candidate_id, custody_item in custody_artifacts.items():
                if (
                    str(custody_item.get("target_id") or "") != target_id
                    or str(custody_item.get("artifact_id") or "") == ""
                    or str(custody_item.get("structure_sha256") or "") == ""
                ):
                    raise ValueError(f"target {target_id!r} StructureArtifact custody has a cross-target or incomplete artifact")
            meta["structure_artifact_custody_path"] = str(custody_path)
            meta["structure_artifact_custody_sha256"] = _sha256(custody_path)
            target_recipes[target_id] = meta
            builder_paths.append(str(meta.get("structure_generation_result_path") or ""))
            raw_candidates = execution.get("candidate_results")
            if not isinstance(raw_candidates, list) or not raw_candidates:
                raise ValueError(f"target {target_id!r} Builder returned no candidates")
            for candidate in raw_candidates:
                if not isinstance(candidate, Mapping):
                    raise ValueError("target-scoped Builder returned a malformed candidate result")
                item = dict(candidate)
                candidate_id = str(item.get("candidate_id") or "")
                if not candidate_id or candidate_id in candidate_ids:
                    raise ValueError(f"candidate_id is missing or collides across target scopes: {candidate_id!r}")
                candidate_ids.add(candidate_id)
                if str(item.get("target_id") or "") != target_id:
                    raise ValueError("candidate target_id differs from its selected target-scoped Builder run")
                candidate_results.append(item)
            raw_review = execution.get("review_candidates")
            if not isinstance(raw_review, list) or not raw_review:
                raise ValueError(f"target {target_id!r} has no review candidates")
            for review in raw_review:
                if not isinstance(review, Mapping) or str(review.get("target_id") or "") != target_id:
                    raise ValueError("Review candidate target_id differs from its selected target")
                review_candidates.append(dict(review))
            target_registrations = execution.get("registrations") or {}
            if not isinstance(target_registrations, Mapping):
                raise ValueError("target-scoped Artifact registrations are malformed")
            for candidate_id, value in target_registrations.items():
                key = str(candidate_id)
                if key in registrations:
                    raise ValueError("candidate_id collision across target-scoped Artifact registrations")
                registrations[key] = value

        project_adapter = self._project_adapter_for_run(
            run_id, required_capabilities=("review_package_builder",),
        )
        if preview_renderer is None:
            from .integrations.ase_geometry_preview import render_geometry_preview
            preview_renderer = render_geometry_preview
        if not callable(preview_renderer):
            return {
                "status": "IMPLEMENTATION_GAP",
                "stage": "MODEL_REVIEW",
                "diagnostics": [{"code": "GEOMETRY_PREVIEW_RENDERER_UNAVAILABLE"}],
                "no_approval_created": True,
                "workflow_created": False,
            }
        review_dir = run_root / "model_review" / ("selection-" + selection_sha[:16])
        review_path = project_adapter.build_review_package(
            review_candidates, review_dir, preview_renderer=preview_renderer,
        )
        review_package = _load_json(review_path)
        if review_package.get("review_status") != "AWAITING_USER_REVIEW":
            return {
                "status": "BLOCKED_PREVIEW_UNAVAILABLE",
                "stage": "MODEL_REVIEW",
                "review_package_path": str(review_path),
                "review_package": review_package,
                "no_approval_created": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
        artifact_root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        model_types = sorted({str(item.get("model_type") or "") for item in candidate_results if item.get("model_type")})
        pipeline_result = {
            "planning_mode": "scientific_planning_core",
            "project_run_id": run_id,
            "status": "AWAITING_APPROVAL",
            "candidate_results": candidate_results,
            "registrations": registrations,
            "review_package": review_package,
            "review_package_path": str(review_path),
            "review_status": review_package.get("review_status"),
            "target_ids": selected_ids,
            "target_recipes": target_recipes,
            "model_type": model_types[0] if len(model_types) == 1 else "MULTI_TARGET",
            "model_recipe_id": None,
            "model_recipe_sha256": None,
            "manifest_sha256": manifest_sha,
            "structure_inventory_sha256": inventory_sha,
            "structure_selection_sha256": selection_sha,
            "data_analysis_project_root": str(artifact_root),
            "structure_generation_result_paths": builder_paths,
            "explicit_user_approval_required": True,
            "workflow_created": False,
            "calculation_plan_created": False,
        }
        pipeline_result_path = _write_json(run_root / "model_pipeline_result.json", pipeline_result)
        target_stage_outputs = {
            target_id: {
                key: meta.get(key) for key in (
                    "model_recipe_id", "model_recipe_sha256", "model_recipe_path",
                    "planning_bundle_id", "planning_bundle_sha256",
                    "manifest_planning_input_path", "manifest_planning_input_sha256",
                    "manifest_planning_input_file_sha256",
                )
            }
            for target_id, meta in target_recipes.items()
        }
        self.lifecycle.transition(
            run_id, "MODEL_GENERATE", "COMPLETED",
            inputs={"manifest_sha256": manifest_sha, "structure_inventory_sha256": inventory_sha,
                    "structure_selection_sha256": selection_sha},
            outputs={"target_recipes": target_stage_outputs,
                     "structure_generation_result_paths": builder_paths,
                     "candidate_ids": sorted(candidate_ids)},
        )
        self.lifecycle.transition(
            run_id, "MODEL_VALIDATE", "COMPLETED",
            outputs={
                "candidate_ids": sorted(candidate_ids),
                "validation_reports": [
                    report.get("report_path")
                    for item in candidate_results
                    for report in item.get("independent_validation_reports", [])
                    if isinstance(report, Mapping)
                ],
                "artifact_refs": [item.get("artifact_ref") for item in candidate_results],
            },
        )
        self.lifecycle.transition(
            run_id, "MODEL_REVIEW", "COMPLETED",
            outputs={"review_package_path": str(review_path),
                     "review_status": review_package.get("review_status"),
                     "candidate_ids": sorted(candidate_ids)},
        )
        self.lifecycle.transition(
            run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL",
            outputs={"pipeline_result": str(pipeline_result_path),
                     "candidate_ids": sorted(candidate_ids),
                     "review_package_path": str(review_path),
                     "review_package": review_package,
                     "planning_mode": "scientific_planning_core",
                     "target_recipes": target_stage_outputs,
                     "target_ids": selected_ids,
                     "data_analysis_project_root": str(artifact_root)},
        )
        self.store.event(run_id, None, "MANIFEST_MODEL_FLOW_AWAITING_APPROVAL", {
            "target_ids": selected_ids,
            "candidate_ids": sorted(candidate_ids),
            "pipeline_result_path": str(pipeline_result_path),
            "data_analysis_artifact_ids": [
                item.get("artifact_id") for item in candidate_results
            ],
        })
        return {
            "status": "AWAITING_APPROVAL",
            "pipeline_result": pipeline_result,
            "pipeline_result_path": str(pipeline_result_path),
            "candidate_ids": sorted(candidate_ids),
            "target_ids": selected_ids,
            "workflow_created": False,
            "calculation_plan_created": False,
        }

    def _generate_models_from_manifest_planning(
        self, run_id: str, *, model_config: Mapping[str, Any] | None,
        data_analysis_api, preview_renderer,
        calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
        project_profile: Mapping[str, Any] | None = None,
        project_profile_path: str | Path | None = None,
        data_analysis_project_root: str | Path | None = None,
        request_mode: str | None = None,
        workflow_plan_adapter=None,
        information_gap_loop=None,
        context_store=None,
        semantic_transport=None,
        source_resolutions: list[Mapping[str, Any]] | None = None,
        _target_id: str | None = None,
        _target_scope_batch: bool = False,
        _defer_lifecycle: bool = False,
    ) -> dict:
        """Default high-level Manifest -> Recipe -> Builder -> Artifact -> review flow.

        This path accepts a normal Project Run and the existing runtime integration.
        It does not require the caller to hand-author ModelSpecs, atom coordinates,
        bond graphs or a prebuilt recipe. The sibling planning/builder APIs are
        called by their fixed public contracts; missing implementations fail closed.
        """
        import json
        import math
        import re
        import uuid
        from collections import Counter

        from .scientific_planning.bundle import canonical_sha256
        from .scientific_planning.planning_orchestrator import prepare_manifest_model_planning

        run_manifest = self.lifecycle.manifest(run_id)
        evidence_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        ingest_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
        manifest_path = self._run_root(run_id) / "manifest.json"
        manifest_sha = _sha256(manifest_path) if manifest_path.is_file() else ""
        # The helper accepts only the old root-Run DOCX marker or a child marker
        # whose parent Run, retained source SHA and exact child Manifest SHA pin.
        legacy_docx_review_completed = _legacy_docx_review_is_complete(
            run_manifest, evidence_stage, ingest_stage, manifest_sha,
        )
        root = self._run_root(run_id)
        root.mkdir(parents=True, exist_ok=True)
        execution_root = (
            root / "target_scopes" / canonical_sha256({"target_id": str(_target_id)})[:20]
            if _target_scope_batch and _target_id else root
        )
        execution_root.mkdir(parents=True, exist_ok=True)
        flow_status_path = execution_root / "manifest_model_flow_status.json"

        # Once a review package is awaiting approval, repeat invocations are reads,
        # not a second Builder execution or a second set of Data_analysis Artifacts.
        approval_stage = self.lifecycle.stage(run_id, "MODEL_APPROVAL")
        if approval_stage["status"] == "AWAITING_APPROVAL":
            prior_path = approval_stage["outputs"].get("pipeline_result")
            if not prior_path or not Path(prior_path).is_file():
                raise RuntimeError("MODEL_APPROVAL is awaiting approval but its pipeline result is missing")
            prior = _load_json(prior_path)
            return {
                "status": prior.get("status"),
                "pipeline_result": prior,
                "pipeline_result_path": str(prior_path),
                "idempotent_reuse": True,
            }

        def persist_status(status: str, **details) -> dict:
            # Keep the returned user-facing result rich enough to show the exact
            # questions, but persist only the question/session summary. USER_ANSWER
            # values remain exclusively in the shared ScientificContextStore.
            safe_details = dict(details)
            # A pre-planner environment stop (for example, the provider root is
            # temporarily unavailable) must not erase the last valid IGL session.
            # Carry it forward only when this attempt has not produced a new
            # Planner result; the next resume still rechecks every dependency SHA.
            if (
                "information_gap" not in safe_details
                and not isinstance(safe_details.get("model_recipe_planner_result"), Mapping)
                and not isinstance(safe_details.get("information_gap_planner_result"), Mapping)
            ):
                if flow_status_path.is_symlink():
                    raise RuntimeError("manifest model-flow status path must not be a symlink")
                if flow_status_path.is_file():
                    previous_status = _load_json(flow_status_path)
                    previous_gap = previous_status.get("information_gap") if isinstance(previous_status, Mapping) else None
                    previous_planner = previous_status.get("information_gap_planner_result") if isinstance(previous_status, Mapping) else None
                    if (
                        isinstance(previous_gap, Mapping)
                        and previous_gap.get("session_id")
                        and isinstance(previous_planner, Mapping)
                        and previous_status.get("project_run_id") == run_id
                    ):
                        safe_details.setdefault("information_gap", dict(previous_gap))
                        safe_details.setdefault("information_gap_planner_result", dict(previous_planner))
                        safe_details.setdefault("planning_input_path", previous_status.get("planning_input_path"))
                        safe_details.setdefault("planning_input_sha256", previous_status.get("planning_input_sha256"))
            gap_result = safe_details.get("information_gap")
            if isinstance(gap_result, Mapping) and "pending_question_count" not in gap_result:
                pending = gap_result.get("pending_questions")
                answered = gap_result.get("answered_questions")
                safe_details["information_gap"] = {
                    "schema_version": gap_result.get("schema_version"),
                    "status": gap_result.get("status"),
                    "replan_status": gap_result.get("replan_status"),
                    "session_id": gap_result.get("session_id"),
                    "pending_question_count": len(pending) if isinstance(pending, list) else 0,
                    "pending_question_refs": [
                        {
                            "question_id": row.get("question_id"),
                            "field_path": row.get("field_path"),
                        }
                        for row in pending if isinstance(row, Mapping)
                    ] if isinstance(pending, list) else [],
                    "answered_question_count": len(answered) if isinstance(answered, list) else 0,
                    "blocking_software_gap_count": len(gap_result.get("blocking_software_gaps") or []),
                    "blocking_technical_failure_count": len(gap_result.get("blocking_technical_failures") or []),
                }
            payload = {
                "schema_version": "1.0.0",
                "project_run_id": run_id,
                "status": status,
                **safe_details,
            }
            _write_json(flow_status_path, payload)
            self.store.event(run_id, None, "MANIFEST_MODEL_FLOW_" + status, {
                "status_path": str(flow_status_path),
                "details": safe_details,
            })
            return {
                "status": status,
                "flow_status_path": str(flow_status_path),
                **details,
            }

        if not _target_scope_batch and _target_id is None:
            try:
                dispatch_scope = self.validate_structure_selection(run_id)
                dispatch_ids = list((dispatch_scope.get("selection") or {}).get("selected_target_ids") or [])
            except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError):
                dispatch_ids = []
            if len(dispatch_ids) == 1:
                _target_id = dispatch_ids[0]
            if len(dispatch_ids) > 1:
                try:
                    return self._run_selected_target_model_scopes(
                        run_id, model_config=model_config, data_analysis_api=data_analysis_api,
                        preview_renderer=preview_renderer, calculator_bindings=calculator_bindings,
                        project_profile=project_profile, project_profile_path=project_profile_path,
                        data_analysis_project_root=data_analysis_project_root, request_mode=request_mode,
                        workflow_plan_adapter=workflow_plan_adapter, information_gap_loop=information_gap_loop,
                        context_store=context_store, semantic_transport=semantic_transport,
                        source_resolutions=source_resolutions,
                    )
                except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
                    return persist_status(
                        "TARGET_SCOPED_EXECUTION_BLOCKED",
                        diagnostics=[{
                            "code": "TARGET_SCOPED_DISPATCH_FAILED",
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        }],
                        selected_target_ids=[str(value) for value in dispatch_ids],
                        no_approval_created=True,
                        workflow_created=False,
                        calculation_plan_created=False,
                    )

        if data_analysis_api is None or any(
            not callable(getattr(data_analysis_api, method, None))
            for method in ("register_inputs", "read_artifact_record", "resolve_artifact_path")
        ):
            return persist_status(
                "IMPLEMENTATION_GAP",
                stage="DATA_ANALYSIS_INTEGRATION",
                diagnostics=[{
                    "code": "DATA_ANALYSIS_ARTIFACT_API_UNAVAILABLE",
                    "message": "The pinned Data_analysis register_inputs / read_artifact_record / resolve_artifact_path API is required by the canonical Structure bridge.",
                }],
            )
        if data_analysis_project_root is None:
            return persist_status(
                "IMPLEMENTATION_GAP",
                stage="DATA_ANALYSIS_INTEGRATION",
                diagnostics=[{
                    "code": "DATA_ANALYSIS_PROJECT_ROOT_REQUIRED",
                    "message": "Supply the existing Data_analysis project root; no second Artifact store will be created.",
                }],
            )
        artifact_root = Path(data_analysis_project_root).expanduser().resolve()
        if not artifact_root.is_dir():
            return persist_status(
                "IMPLEMENTATION_GAP",
                stage="DATA_ANALYSIS_INTEGRATION",
                diagnostics=[{
                    "code": "DATA_ANALYSIS_PROJECT_ROOT_UNAVAILABLE",
                    "path": str(artifact_root),
                }],
            )

        planning_flow = prepare_manifest_model_planning(
            self, run_id, profile_path=project_profile_path,
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=artifact_root,
            capability_routes=(model_config or {}).get("capability_routes"),
            request_mode=request_mode,
            workflow_plan_adapter=workflow_plan_adapter,
            information_gap_loop=information_gap_loop,
            scientific_context_store=context_store,
            semantic_transport=semantic_transport,
            target_id=_target_id,
            source_resolutions=source_resolutions,
        )
        planner_status = str(planning_flow.get("status") or "").upper()
        if planner_status != "READY":
            return persist_status(
                planner_status or "IMPLEMENTATION_GAP",
                stage=planning_flow.get("stage"),
                planning=planning_flow.get("planning"),
                planning_input_path=planning_flow.get("planning_input_path"),
                planning_input_sha256=planning_flow.get("planning_input_sha256"),
                model_recipe_planner_result=planning_flow.get("model_recipe_planner_result"),
                information_gap_planner_result=planning_flow.get("information_gap_planner_result"),
                information_gap=planning_flow.get("information_gap"),
                information_gap_policy=planning_flow.get("information_gap_policy"),
                information_gap_replan=planning_flow.get("information_gap_replan"),
                user_answer_context_status=planning_flow.get("user_answer_context_status"),
                model_recipe_planner_status=planning_flow.get("model_recipe_planner_status"),
                diagnostics=planning_flow.get("diagnostics", []),
                decision_proposals=(
                    planning_flow.get("decision_proposals")
                    if planning_flow.get("decision_proposals") is not None
                    else (planning_flow.get("model_recipe_planner_result") or {}).get("decision_proposals", [])
                ),
                owner_decision_requirements=(
                    planning_flow.get("owner_decision_requirements")
                    if planning_flow.get("owner_decision_requirements") is not None
                    else (planning_flow.get("model_recipe_planner_result") or {}).get("owner_decision_requirements", [])
                ),
                no_builder_invoked=True,
                no_artifact_registered=True,
                workflow_created=False,
                calculation_plan_created=False,
            )

        # Task 1/2 must be allowed to return scientific decisions and missing-input
        # blockers. Evidence Review is a pre-Builder gate, not a pre-Planner gate.
        if not legacy_docx_review_completed:
            evidence_review = self.build_manifest_evidence_review(run_id)
            if evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
                return persist_status(
                    "EVIDENCE_REVIEW_BLOCKED",
                    stage="EVIDENCE_REVIEW",
                    evidence_review=evidence_review,
                    diagnostics=list(evidence_review.get("diagnostics") or []),
                    planning=planning_flow.get("planning"),
                    planning_input_path=planning_flow.get("planning_input_path"),
                    planning_input_sha256=planning_flow.get("planning_input_sha256"),
                    model_recipe_id=(planning_flow.get("model_recipe") or {}).get("recipe_id")
                        if isinstance(planning_flow.get("model_recipe"), Mapping) else None,
                    no_builder_invoked=True,
                    no_artifact_registered=True,
                    workflow_created=False,
                    calculation_plan_created=False,
                )

        # Do not let the legacy single-target implementation execute a whole
        # multi-target Manifest under a subset selection.
        planned_recipe = planning_flow.get("model_recipe")
        expected_model_family = (
            str(planned_recipe.get("model_type") or "")
            if isinstance(planned_recipe, Mapping) else None
        )
        scope_gate = self._single_target_structure_selection_gate(
            run_id, expected_model_family=expected_model_family, target_id=_target_id,
            model_recipe=planned_recipe,
        )
        if scope_gate.get("status") != "READY":
            return persist_status(
                scope_gate.get("status") or "BLOCKED",
                stage=scope_gate.get("stage"),
                diagnostics=scope_gate.get("diagnostics", []),
                structure_inventory_sha256=scope_gate.get("structure_inventory_sha256"),
                structure_selection_sha256=scope_gate.get("structure_selection_sha256"),
                no_builder_invoked=True,
                no_artifact_registered=True,
                workflow_created=False,
                calculation_plan_created=False,
            )
        scope = scope_gate["scope"]

        planning = planning_flow.get("planning") or {}
        recipe = planning_flow.get("model_recipe")
        planner_result = planning_flow.get("model_recipe_planner_result") or {}
        if not isinstance(recipe, Mapping):
            return persist_status(
                "BLOCKED",
                stage="MODEL_RECIPE",
                planning=planning,
                diagnostics=[{"code": "READY_RECIPE_MISSING", "message": "Task 2 READY status returned no ModelRecipe."}],
                no_builder_invoked=True,
                no_artifact_registered=True,
            )
        run_project = run_manifest.get("project") if isinstance(run_manifest.get("project"), Mapping) else {}
        expected_recipe_scope = {
            "project_id": str(run_project.get("project_id") or run_manifest.get("project_id") or ""),
            "project_run_id": run_id,
            "target_id": str((scope_gate.get("target") or {}).get("target_id") or ""),
        }
        planning_input_project = (
            (planning_flow.get("planning_input") or {}).get("project")
            if isinstance(planning_flow.get("planning_input"), Mapping) else {}
        )
        if not isinstance(planning_input_project, Mapping):
            planning_input_project = {}
        actual_recipe_scope = {
            "project_id": str(recipe.get("project_id") if "project_id" in recipe else (planning_input_project.get("project_id") or "")),
            "project_run_id": str(recipe.get("project_run_id") if "project_run_id" in recipe else (planning_input_project.get("project_run_id") or "")),
            "target_id": str(recipe.get("target_id") if "target_id" in recipe else (planning_input_project.get("target_id") or expected_recipe_scope["target_id"])),
        }
        scope_mismatches = {
            key: {"expected": expected, "actual": actual_recipe_scope[key]}
            for key, expected in expected_recipe_scope.items()
            if not expected or actual_recipe_scope[key] != expected
        }
        if scope_mismatches:
            return persist_status(
                "BLOCKED",
                stage="MODEL_RECIPE_SCOPE",
                planning=planning,
                model_recipe_id=recipe.get("recipe_id"),
                model_recipe_sha256=planning_flow.get("model_recipe_sha256"),
                diagnostics=[{
                    "code": "MODEL_RECIPE_PROJECT_RUN_TARGET_SCOPE_MISMATCH",
                    "mismatches": scope_mismatches,
                    "message": "ModelRecipe Project/Run/target scope must exactly match the active Run Manifest and current immutable Structure Selection.",
                }],
                no_builder_invoked=True,
                no_artifact_registered=True,
                workflow_created=False,
                calculation_plan_created=False,
            )
        recipe_sha = str(planning_flow.get("model_recipe_sha256") or "")
        if len(recipe_sha) != 64:
            return persist_status(
                "BLOCKED",
                stage="MODEL_RECIPE",
                planning=planning,
                diagnostics=[{"code": "MODEL_RECIPE_SHA_MISSING", "message": "The immutable ModelRecipe SHA-256 is missing."}],
                no_builder_invoked=True,
                no_artifact_registered=True,
            )

        external_inputs: dict[str, dict[str, Any]] = {}
        if recipe.get("schema_version") == "1.1.0":
            try:
                planning_input = planning_flow.get("planning_input")
                if not isinstance(planning_input, Mapping):
                    raise ValueError("Task 1 Manifest Planning Input is missing from the current Task 2 result")
                external_inputs = _build_model_recipe_external_inputs(
                    recipe,
                    project_run_id=run_id,
                    manifest=self.lifecycle.manifest(run_id),
                    ingest_outputs=self.lifecycle.stage(run_id, "DOCX_INGEST").get("outputs") or {},
                    evidence_review_outputs=self.lifecycle.stage(run_id, "EVIDENCE_REVIEW").get("outputs") or {},
                    planning_input=planning_input,
                    data_analysis_api=data_analysis_api,
                    data_analysis_project_root=artifact_root,
                )
            except (FileNotFoundError, OSError, TypeError, ValueError, RuntimeError) as exc:
                return persist_status(
                    "BLOCKED",
                    stage="MODEL_RECIPE_EXTERNAL_INPUTS",
                    model_recipe_id=recipe.get("recipe_id"),
                    model_recipe_sha256=recipe_sha,
                    diagnostics=[{
                        "code": "MODEL_RECIPE_EXTERNAL_INPUTS_INVALID",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }],
                    no_builder_invoked=True,
                    no_artifact_registered=True,
                    workflow_created=False,
                    calculation_plan_created=False,
                )

        try:
            from .scientific_planning.planning_orchestrator import _load_required_model_flow_function
            structure_builder = _load_required_model_flow_function(
                "pipeline_contracts.scientific_planning.structure_generation_adapter",
                "execute_model_recipe",
            )
        except Exception as exc:
            return persist_status(
                "IMPLEMENTATION_GAP",
                stage="STRUCTURE_BUILDER_ADAPTER",
                planning=planning,
                model_recipe_sha256=recipe_sha,
                diagnostics=[{
                    "code": "STRUCTURE_BUILDER_ADAPTER_IMPORT_FAILED",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }],
                no_builder_invoked=True,
                no_artifact_registered=True,
            )
        if structure_builder is None:
            return persist_status(
                "IMPLEMENTATION_GAP",
                stage="STRUCTURE_BUILDER_ADAPTER",
                planning=planning,
                model_recipe_sha256=recipe_sha,
                diagnostics=[{
                    "code": "STRUCTURE_BUILDER_ADAPTER_UNAVAILABLE",
                    "message": "Task 3 execute_model_recipe API is not present in this checkout; no fallback coordinates or placeholder structure are generated.",
                }],
                no_builder_invoked=True,
                no_artifact_registered=True,
            )

        structure_root = execution_root / "structures" / ("recipe-" + recipe_sha[:16])
        structure_root.mkdir(parents=True, exist_ok=True)
        output_dir = structure_root / "builder-output"
        builder_result_path = structure_root / "task3_builder_result.json"
        recipe_execution_sha = hashlib.sha256(json.dumps(
            recipe, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")).hexdigest()
        if builder_result_path.is_file():
            builder_result = _load_json(builder_result_path)
            saved_sha = str((builder_result.get("provenance") or {}).get("task4_recipe_sha256") or "")
            if saved_sha != recipe_execution_sha:
                return persist_status(
                    "RECOVERY_REQUIRED",
                    stage="STRUCTURE_BUILDER",
                    diagnostics=[{
                        "code": "BUILDER_REPLAY_RECIPE_MISMATCH",
                        "message": "A prior Task 3 result is retained for this Project Run/ModelRecipe directory but its recipe SHA differs; refusing to overwrite or execute again.",
                    }],
                    builder_result_path=str(builder_result_path),
                    no_artifact_registered=True,
                )
        else:
            if output_dir.exists() and any(output_dir.iterdir()):
                return persist_status(
                    "RECOVERY_REQUIRED",
                    stage="STRUCTURE_BUILDER",
                    diagnostics=[{
                        "code": "BUILDER_OUTPUT_WITHOUT_RESULT_RECORD",
                        "message": "Builder output exists but the immutable Task 3 result record is absent. No second Builder execution is attempted; reconcile this partial run or create a new Project Run revision.",
                    }],
                    builder_output_dir=str(output_dir),
                    no_artifact_registered=True,
                )
            output_dir.mkdir(parents=True, exist_ok=True)
            try:
                from .model_plugins.structure import make_structure_artifact_registrar
                structure_artifact_registrar = make_structure_artifact_registrar(
                    custody_root=output_dir,
                    data_analysis_api=data_analysis_api,
                    data_analysis_project_root=artifact_root,
                )
                structure_artifact_registrar.project_id = expected_recipe_scope["project_id"]
                structure_artifact_registrar.project_run_id = expected_recipe_scope["project_run_id"]
                structure_artifact_registrar.target_id = expected_recipe_scope["target_id"]
            except Exception as exc:
                return persist_status(
                    "IMPLEMENTATION_GAP",
                    stage="STRUCTURE_ARTIFACT_REGISTRAR",
                    model_recipe_sha256=recipe_sha,
                    diagnostics=[{
                        "code": "CANONICAL_STRUCTURE_REGISTRAR_UNAVAILABLE",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }],
                    no_builder_invoked=True,
                    no_artifact_registered=True,
                    workflow_created=False,
                    calculation_plan_created=False,
                )
            builder_result = structure_builder(
                recipe,
                output_dir=output_dir,
                external_inputs=external_inputs,
                calculator_bindings=calculator_bindings,
                structure_artifact_registrar=structure_artifact_registrar,
            )
            if not isinstance(builder_result, Mapping):
                raise TypeError("Task 3 execute_model_recipe must return a Mapping")
            builder_result = dict(builder_result)
            provenance_record = dict(builder_result.get("provenance") or {})
            provenance_record["task4_recipe_sha256"] = recipe_execution_sha
            provenance_record["task4_model_recipe_sha256"] = recipe_sha
            builder_result["provenance"] = provenance_record
            _write_json(builder_result_path, builder_result)
        builder_status = str(builder_result.get("status") or "").upper()
        if recipe.get("schema_version") == "1.1.0" and builder_status == "CANDIDATES_READY_FOR_REVIEW":
            raw_dag_result = builder_result
            try:
                builder_result = _adapt_model_recipe_dag_candidate_outputs(
                    raw_dag_result, recipe=recipe, output_dir=output_dir,
                )
                builder_status = "STRUCTURES_BUILT"
            except (FileNotFoundError, OSError, TypeError, ValueError) as exc:
                return persist_status(
                    "IMPLEMENTATION_GAP",
                    stage="MODELRECIPE_CANDIDATE_HANDOFF",
                    planning=planning,
                    model_recipe_sha256=recipe_sha,
                    builder_result=raw_dag_result,
                    builder_result_path=str(builder_result_path),
                    diagnostics=[{
                        "code": "TYPED_DAG_CANDIDATE_HANDOFF_UNAVAILABLE",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }],
                    no_artifact_registered=True,
                    no_approval_created=True,
                    workflow_created=False,
                    calculation_plan_created=False,
                )
        if builder_status != "STRUCTURES_BUILT":
            return persist_status(
                builder_status if builder_status in {"TOOL_UNAVAILABLE", "IMPLEMENTATION_GAP", "FAILED_VALIDATION"} else "BLOCKED",
                stage="STRUCTURE_BUILDER",
                planning=planning,
                model_recipe_sha256=recipe_sha,
                builder_result=builder_result,
                builder_output_dir=str(output_dir),
                no_artifact_registered=True,
                workflow_created=False,
                calculation_plan_created=False,
            )

        raw_candidates = builder_result.get("candidate_structures")
        if not isinstance(raw_candidates, list) or not raw_candidates:
            return persist_status(
                "FAILED_VALIDATION",
                stage="STRUCTURE_BUILDER",
                planning=planning,
                model_recipe_sha256=recipe_sha,
                builder_result=builder_result,
                diagnostics=[{"code": "BUILDER_CANDIDATES_EMPTY", "message": "STRUCTURES_BUILT must contain at least one candidate file."}],
                no_artifact_registered=True,
            )

        # Validate every output before registering any of them, so a malformed
        # member of a candidate batch cannot leave a partially-approved batch.
        try:
            from ase.io import read as ase_read
            project_adapter = self._project_adapter_for_run(
                run_id, required_capabilities=("review_package_builder",),
            )

            source_dir = output_dir.resolve(strict=True)
            recipe_refs = list(recipe.get("input_artifact_refs") or []) + list(recipe.get("source_artifact_refs") or [])
            allowed_parent_refs = {
                str(item.get("object_id")): str(item.get("sha256") or "").lower()
                for item in recipe_refs if isinstance(item, Mapping) and item.get("object_id")
            }
            normalized = []
            candidate_ids = set()
            topology_record = recipe.get("topology")
            for index, raw in enumerate(raw_candidates):
                if not isinstance(raw, Mapping):
                    raise ValueError(f"candidate_structures[{index}] is not an object")
                candidate = dict(raw)
                candidate_id = str(candidate.get("candidate_id") or "").strip()
                if not candidate_id or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", candidate_id):
                    raise ValueError(f"candidate_structures[{index}] has an invalid candidate_id")
                if candidate_id in candidate_ids:
                    raise ValueError(f"duplicate candidate_id: {candidate_id}")
                candidate_ids.add(candidate_id)
                source_path = Path(str(candidate.get("path") or "")).expanduser().resolve(strict=True)
                try:
                    source_path.relative_to(source_dir)
                except ValueError as exc:
                    raise ValueError(f"{candidate_id}: Builder output must remain inside its declared output_dir") from exc
                if not source_path.is_file() or source_path.is_symlink():
                    raise ValueError(f"{candidate_id}: Builder output is not a regular file")
                structure_sha = _sha256(source_path)
                reported_sha = str(candidate.get("sha256") or "").lower()
                if len(reported_sha) != 64 or reported_sha != structure_sha.lower():
                    raise ValueError(f"{candidate_id}: Builder-reported SHA-256 does not match output bytes")
                format_id = str(candidate.get("format_id") or "").strip()
                builder_id = str(candidate.get("builder_id") or "").strip()
                builder_version = str(candidate.get("builder_version") or "").strip()
                parameters = candidate.get("parameters")
                source_artifacts = candidate.get("source_artifacts")
                validation = candidate.get("validation")
                if not format_id or not builder_id or not builder_version or not isinstance(parameters, Mapping):
                    raise ValueError(f"{candidate_id}: format_id, builder identity/version and parameters are required")
                if not isinstance(source_artifacts, list) or not isinstance(validation, Mapping):
                    raise ValueError(f"{candidate_id}: source_artifacts and validation records are required")
                validation_status = str(validation.get("status") or validation.get("validation_status") or "").upper()
                if validation_status != "PASS":
                    raise ValueError(f"{candidate_id}: builder validation status is not PASS")
                atoms = ase_read(str(source_path), index=0)
                symbols = [str(item) for item in atoms.get_chemical_symbols()]
                actual_count = len(symbols)
                expected_count = candidate.get("atom_count")
                if isinstance(expected_count, bool) or not isinstance(expected_count, int) or expected_count != actual_count:
                    raise ValueError(f"{candidate_id}: read-back atom count differs from the Builder record")
                actual_composition = dict(sorted(Counter(symbols).items()))
                supplied_composition = candidate.get("composition")
                if not isinstance(supplied_composition, Mapping):
                    raise ValueError(f"{candidate_id}: Builder composition must be a mapping")
                normalized_composition = {
                    str(element): int(count) for element, count in supplied_composition.items()
                    if not isinstance(count, bool) and isinstance(count, (int, float)) and float(count).is_integer()
                }
                if normalized_composition != actual_composition:
                    raise ValueError(f"{candidate_id}: read-back element composition differs from the Builder record")
                positions = atoms.get_positions()
                if any(not math.isfinite(float(value)) for row in positions for value in row):
                    raise ValueError(f"{candidate_id}: read-back coordinates contain non-finite values")
                atom_id_values = atoms.arrays.get("atom_id")
                if atom_id_values is None:
                    raise ValueError(f"{candidate_id}: structure file is missing the stable atom_id array required for review")
                atom_ids = [str(value) for value in atom_id_values.tolist()]
                if len(atom_ids) != actual_count or any(not value for value in atom_ids) or len(set(atom_ids)) != len(atom_ids):
                    raise ValueError(f"{candidate_id}: read-back atom_id values are missing or non-unique")

                parent_ids = []
                for source_ref in source_artifacts:
                    if isinstance(source_ref, str):
                        parent_id = source_ref
                    elif isinstance(source_ref, Mapping):
                        parent_id = str(source_ref.get("artifact_id") or source_ref.get("object_id") or "")
                        parent_sha = str(source_ref.get("artifact_sha256") or source_ref.get("sha256") or "").lower()
                        if not parent_id or len(parent_sha) != 64:
                            raise ValueError(f"{candidate_id}: source Artifact reference must carry ID and SHA-256")
                        expected_parent_sha = allowed_parent_refs.get(parent_id)
                        if expected_parent_sha is None or expected_parent_sha != parent_sha:
                            raise ValueError(f"{candidate_id}: Builder source Artifact is not an exact ModelRecipe input/source reference")
                    else:
                        raise ValueError(f"{candidate_id}: malformed source_artifacts entry")
                    if not parent_id or parent_id not in allowed_parent_refs:
                        raise ValueError(f"{candidate_id}: Builder referenced an undeclared ModelRecipe parent Artifact")
                    if parent_id not in parent_ids:
                        parent_ids.append(parent_id)

                topology_path_value = candidate.get("topology_path")
                if not topology_path_value:
                    topology_path_value = validation.get("topology_path")
                if topology_path_value:
                    topology_path = Path(str(topology_path_value)).expanduser().resolve(strict=True)
                    try:
                        topology_path.relative_to(source_dir)
                    except ValueError as exc:
                        raise ValueError(f"{candidate_id}: topology output escaped the Builder output directory") from exc
                    topology = _load_json(topology_path)
                    if not isinstance(topology, Mapping):
                        raise ValueError(f"{candidate_id}: topology JSON must contain an object")
                else:
                    if not isinstance(topology_record, Mapping):
                        family = str(recipe.get("model_type") or "").upper().replace("-", "_").replace(" ", "_")
                        if family not in {"FINITE_CLUSTER", "FINITE_METAL_CLUSTER", "CLUSTER"}:
                            raise ValueError(f"{candidate_id}: ModelRecipe contains no explicit topology for review")
                        # Bare finite-cluster builders declare no chemical bonds;
                        # record the honest empty topology rather than inventing bonds.
                        topology = {
                            "schema_version": "1.0.0",
                            "bonds": [],
                            "declaration": "NO_EXPLICIT_BONDS_FROM_REGISTERED_BUILDER",
                        }
                    else:
                        topology = dict(topology_record)
                    topology_path = output_dir / candidate_id / "topology.json"
                    _write_json(topology_path, topology)
                bonds = topology.get("bonds")
                if not isinstance(bonds, list):
                    raise ValueError(f"{candidate_id}: explicit topology has no bonds list; preview/review cannot be fabricated")
                for bond in bonds:
                    if not isinstance(bond, Mapping):
                        raise ValueError(f"{candidate_id}: topology bond record is malformed")
                    first = str(bond.get("atom1") or "")
                    second = str(bond.get("atom2") or "")
                    if first not in atom_ids or second not in atom_ids:
                        raise ValueError(f"{candidate_id}: topology bond references an atom_id absent from the structure file")

                candidate_dir = output_dir / candidate_id
                candidate_dir.mkdir(parents=True, exist_ok=True)
                metadata_path = candidate_dir / "builder_metadata.json"
                metadata = {
                    "schema_version": "1.0.0",
                    "candidate_id": candidate_id,
                    "model_recipe_id": recipe.get("recipe_id"),
                    "model_recipe_sha256": recipe_sha,
                    "builder_id": builder_id,
                    "builder_version": builder_version,
                    "parameters": dict(parameters),
                    "parameter_sources": [
                        deepcopy(dict(source_row))
                        for construction_step in (recipe.get("construction_steps") or [])
                        if isinstance(construction_step, Mapping)
                        for source_row in (construction_step.get("parameter_sources") or [])
                        if isinstance(source_row, Mapping)
                    ],
                    "target_readiness": deepcopy(scope_gate.get("runtime_readiness")),
                    "random_seed": candidate.get("random_seed"),
                    "source_artifacts": list(source_artifacts),
                    "builder_provenance": dict(builder_result.get("provenance") or {}),
                    "candidate_validation": dict(validation),
                    "structure_sha256": structure_sha,
                    "synthetic": bool((builder_result.get("provenance") or {}).get("synthetic", False)),
                }
                _write_json(metadata_path, metadata)
                cell = atoms.cell.array.tolist()
                pbc = [bool(value) for value in atoms.pbc.tolist()]
                report = {
                    "status": "PASS",
                    "structure_sha256": structure_sha,
                    "atom_count": actual_count,
                    "composition": actual_composition,
                    "formula": atoms.get_chemical_formula(),
                    "atom_ids": atom_ids,
                    "cell_angstrom": cell,
                    "pbc": pbc,
                    "builder_validation": dict(validation),
                    "validation_scope": "read-back, file SHA-256, atom count, element composition, finite coordinates, atom identity and explicit topology integrity",
                    "scientific_validity": "REQUIRES_EXPLICIT_HUMAN_REVIEW",
                    "charge": (recipe.get("electronic_state") or {}).get("charge"),
                    "multiplicity": (recipe.get("electronic_state") or {}).get("multiplicity"),
                }
                validation_path = candidate_dir / "validation_report.json"
                _write_json(validation_path, report)
                independent_reports = candidate.get("independent_validation_reports") or []
                if not isinstance(independent_reports, list):
                    raise ValueError(f"{candidate_id}: independent_validation_reports must be an array")
                data_analysis_artifact_ref = candidate.get("data_analysis_artifact_ref")
                if data_analysis_artifact_ref is None and isinstance(validation, Mapping):
                    data_analysis_artifact_ref = validation.get("data_analysis_artifact_ref")
                if data_analysis_artifact_ref is not None and not isinstance(data_analysis_artifact_ref, Mapping):
                    raise ValueError(f"{candidate_id}: canonical Data_analysis ObjectRef must be a Mapping")
                normalized.append({
                    "candidate_id": candidate_id,
                    "source_path": str(source_path),
                    "structure_sha256": structure_sha,
                    "format_id": format_id,
                    "parent_artifact_ids": parent_ids,
                    "topology_path": str(topology_path),
                    "metadata_path": str(metadata_path),
                    "validation_report_path": str(validation_path),
                    "validation_report": report,
                    "data_analysis_artifact_ref": (
                        copy.deepcopy(dict(data_analysis_artifact_ref))
                        if isinstance(data_analysis_artifact_ref, Mapping) else None
                    ),
                    "independent_validation_reports": copy.deepcopy(independent_reports),
                    "candidate_sha256": candidate.get("candidate_sha256"),
                    "builder_request_id": (candidate.get("builder_request") or {}).get("request_id")
                        if isinstance(candidate.get("builder_request"), Mapping) else None,
                    "builder_request": (
                        copy.deepcopy(dict(candidate.get("builder_request") or {}))
                        if isinstance(candidate.get("builder_request"), Mapping) else {}
                    ),
                    "builder_metadata": metadata,
                    "atom_ids": atom_ids,
                    "composition": actual_composition,
                    "atom_count": actual_count,
                    "coordination": [
                        dict(bond) for bond in bonds
                        if str(bond.get("kind") or "").casefold() in {"coordination", "dative", "metal-ligand"}
                    ],
                })
        except Exception as exc:
            return persist_status(
                "FAILED_VALIDATION",
                stage="STRUCTURE_READBACK",
                planning=planning,
                model_recipe_sha256=recipe_sha,
                builder_output_dir=str(output_dir),
                builder_result=builder_result,
                diagnostics=[{"code": "CANDIDATE_READBACK_OR_VALIDATION_FAILED",
                              "error_type": type(exc).__name__, "message": str(exc)}],
                no_artifact_registered=True,
                workflow_created=False,
                calculation_plan_created=False,
            )

        registrations = {}
        candidate_results = []
        try:
            source_artifact = None
            ingest_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
            source_type, retained_source_path, expected_source_sha = _retained_manifest_source(
                self.lifecycle.manifest(run_id), ingest_stage.get("outputs") or {},
            )
            for item in normalized:
                candidate_id = item["candidate_id"]
                # Preserve the existing retained-source lineage Artifact when the
                # ModelRecipe has no explicit parent. This is not structure registration.
                if not item["parent_artifact_ids"]:
                    marker_name = (
                        "data_analysis_frozen_docx_artifact.json"
                        if source_type == "document"
                        else "data_analysis_owner_intake_artifact.json"
                    )
                    source_marker = root / marker_name
                    if source_marker.is_file():
                        source_artifact = _load_json(source_marker)
                    else:
                        _write_json(source_marker, {
                            "registration_status": "REGISTERING",
                            "source_system": "Data_analysis",
                            "source_type": source_type,
                            "expected_sha256": expected_source_sha,
                            "project_run_id": run_id,
                        })
                        source_class = "literature_document" if source_type == "document" else "other"
                        intake = data_analysis_api.register_inputs(
                            str(artifact_root), str(retained_source_path),
                            source_class=source_class,
                            received_from=f"Project Run {run_id} retained {source_type} source",
                        )
                        ids = list(intake.get("artifact_ids") or []) if isinstance(intake, Mapping) else []
                        if len(ids) != 1:
                            raise RuntimeError(
                                f"Data_analysis {source_type} intake did not return exactly one source Artifact ID"
                            )
                        source_id = str(ids[0])
                        source_resolved = Path(
                            data_analysis_api.resolve_artifact_path(str(artifact_root), source_id)
                        ).resolve(strict=True)
                        if not source_resolved.is_file() or _sha256(source_resolved).lower() != expected_source_sha:
                            raise RuntimeError(f"Data_analysis {source_type} resolver SHA-256 mismatch")
                        source_artifact = {
                            "registration_status": "REGISTERED",
                            "artifact_id": source_id,
                            "sha256": expected_source_sha,
                            "source_type": source_type,
                            "source_system": "Data_analysis",
                            "verified": True,
                            "uri": source_resolved.as_uri(),
                            "batch_id": intake.get("batch_id"),
                        }
                        _write_json(source_marker, source_artifact)
                    if (
                        not isinstance(source_artifact, Mapping)
                        or source_artifact.get("registration_status") != "REGISTERED"
                        or source_artifact.get("source_system") != "Data_analysis"
                        or source_artifact.get("source_type") != source_type
                        or source_artifact.get("verified") is not True
                        or str(source_artifact.get("sha256") or "").lower() != expected_source_sha
                    ):
                        raise RuntimeError("persisted Project source parent Artifact reference is invalid")
                    source_id = str(source_artifact.get("artifact_id") or "")
                    source_resolved = Path(
                        data_analysis_api.resolve_artifact_path(str(artifact_root), source_id)
                    ).resolve(strict=True)
                    if not source_resolved.is_file() or _sha256(source_resolved).lower() != expected_source_sha:
                        raise RuntimeError("persisted Project source parent Artifact SHA-256 mismatch")
                    item["parent_artifact_ids"] = [source_id]
                    item["parent_artifact_refs"] = [{
                        "artifact_id": source_id,
                        "sha256": expected_source_sha,
                    }]
                else:
                    parent_artifact_refs = []
                    for parent_id in item["parent_artifact_ids"]:
                        parent_value = Path(
                            data_analysis_api.resolve_artifact_path(str(artifact_root), parent_id)
                        ).expanduser()
                        if parent_value.is_symlink():
                            raise ValueError(f"{candidate_id}: Data_analysis parent Artifact resolved to a symlink")
                        parent_path = parent_value.resolve(strict=True)
                        try:
                            parent_path.relative_to(artifact_root)
                        except ValueError as exc:
                            raise ValueError(
                                f"{candidate_id}: Data_analysis parent Artifact escaped its project workspace"
                            ) from exc
                        expected_parent_sha = next(
                            (
                                str(ref.get("sha256") or "").lower()
                                for ref in recipe_refs if isinstance(ref, Mapping)
                                and str(ref.get("object_id") or "") == parent_id
                            ),
                            None,
                        )
                        if expected_parent_sha and (
                            not parent_path.is_file() or _sha256(parent_path).lower() != expected_parent_sha
                        ):
                            raise ValueError(
                                f"{candidate_id}: Data_analysis parent Artifact SHA-256 mismatch for {parent_id}"
                            )
                        actual_parent_sha = _sha256(parent_path).lower() if parent_path.is_file() else ""
                        if not re.fullmatch(r"[0-9a-f]{64}", actual_parent_sha):
                            raise ValueError(
                                f"{candidate_id}: registered parent Artifact {parent_id} has no verified SHA-256"
                            )
                        if expected_parent_sha and actual_parent_sha != expected_parent_sha:
                            raise ValueError(
                                f"{candidate_id}: registered parent Artifact {parent_id} SHA-256 differs from the ModelRecipe ObjectRef"
                            )
                        parent_artifact_refs.append({
                            "artifact_id": parent_id,
                            "sha256": actual_parent_sha,
                        })
                    item["parent_artifact_refs"] = parent_artifact_refs

                object_ref = item.get("data_analysis_artifact_ref")
                if not isinstance(object_ref, Mapping):
                    raise ValueError(
                        f"{candidate_id}: Builder result has no canonical DataAnalysisArtifact ObjectRef; "
                        "legacy post-Builder registration is disabled"
                    )
                object_ref, registration_record, resolved = _resolve_canonical_structure_object_ref(
                    data_analysis_api,
                    artifact_root,
                    object_ref,
                    item["structure_sha256"],
                    candidate_id=candidate_id,
                )
                artifact_id = str(object_ref["object_id"])
                registered_format = registration_record.get("format_id")
                if not registered_format and isinstance(registration_record.get("format"), Mapping):
                    registered_format = registration_record["format"].get("format_id")
                artifact_ref = {
                    "artifact_id": artifact_id,
                    "sha256": item["structure_sha256"],
                    "artifact_sha256": item["structure_sha256"],
                    "format_id": str(registered_format or item["format_id"]),
                    "source_system": "Data_analysis",
                    "verified": True,
                    "uri": resolved.as_uri(),
                }
                registrations[candidate_id] = {
                    "object_ref": object_ref,
                    "structure_artifact": artifact_ref,
                    "registration_record": registration_record,
                    "resolved_path": str(resolved),
                }
                candidate_results.append({
                    "candidate_id": candidate_id,
                    "structure_path": str(resolved),
                    "generated_structure_path": item["source_path"],
                    "artifact_id": artifact_id,
                    "structure_sha256": item["structure_sha256"],
                    "object_ref": object_ref,
                    "artifact_ref": artifact_ref,
                    "source_artifact_ids": list(item["parent_artifact_ids"]),
                    "source_artifact_refs": copy.deepcopy(item.get("parent_artifact_refs") or []),
                    "candidate_sha256": item.get("candidate_sha256"),
                    "builder_request_id": item.get("builder_request_id"),
                    "builder_request": copy.deepcopy(item.get("builder_request") or {}),
                    "independent_validation_reports": copy.deepcopy(item.get("independent_validation_reports") or []),
                    "composition": dict(item["composition"]),
                    "atom_count": item["atom_count"],
                    "coordination": copy.deepcopy(item["coordination"]),
                    "validation_report": item["validation_report"],
                    "validation_report_path": item["validation_report_path"],
                    "topology_path": item["topology_path"],
                    "metadata_path": item["metadata_path"],
                    "builder_metadata": item["builder_metadata"],
                    "model_recipe_id": recipe.get("recipe_id"),
                    "model_recipe_sha256": recipe_sha,
                })
        except Exception as exc:
            return persist_status(
                "ARTIFACT_HANDOFF_FAILED",
                stage="DATA_ANALYSIS_REGISTRATION",
                planning=planning,
                model_recipe_sha256=recipe_sha,
                builder_output_dir=str(output_dir),
                builder_result=builder_result,
                candidate_results=candidate_results,
                registrations=registrations,
                diagnostics=[{
                    "code": "CANONICAL_STRUCTURE_ARTIFACT_HANDOFF_FAILED",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }],
                no_approval_created=True,
                workflow_created=False,
                calculation_plan_created=False,
            )

        # Builder read-back is not independent validation. Re-open the #169
        # Geometry and Topology report files and bind both to this exact Run,
        # current target selection and the registered Data_analysis Artifact.
        manifest_path = root / "manifest.json"
        manifest_sha = _sha256(manifest_path)
        run_info = self.lifecycle.run_info(run_id)
        independent_validation_diagnostics = []
        for candidate_result in candidate_results:
            candidate_id = str(candidate_result["candidate_id"])
            receipt_path = (
                execution_root / "model_validation" / ("recipe-" + recipe_sha[:16])
                / candidate_id / "independent_validation_receipt.json"
            )
            try:
                # The legacy ModelRecipe 1.0 molecule route has a verified RDKit/ASE
                # Builder read-back but historically did not dispatch the #169
                # independent validators. Build the exact candidate definition
                # from its reviewed SMILES only after the parent Artifacts and the
                # structure Artifact have both been resolved and SHA-verified.
                validation_family = str(recipe.get("model_type") or "").upper().replace("-", "_").replace(" ", "_")
                if (
                    validation_family in {"MOLECULE", "FINITE_CLUSTER", "FINITE_METAL_CLUSTER", "CLUSTER"}
                    and not candidate_result.get("independent_validation_reports")
                ):
                    if validation_family == "MOLECULE":
                        from .scientific_planning.molecule_candidate_validation import (
                            validate_molecule_candidate as validate_candidate,
                        )
                    else:
                        from .scientific_planning.finite_cluster_candidate_validation import (
                            validate_finite_cluster_candidate as validate_candidate,
                        )
                    validation_root = (
                        execution_root / "model_validation" / ("recipe-" + recipe_sha[:16])
                        / candidate_id
                    )
                    validation_bundle = validate_candidate(
                        model_recipe=recipe,
                        candidate_result=candidate_result,
                        source_artifact_refs=candidate_result.get("source_artifact_refs"),
                        output_dir=validation_root,
                    )
                    candidate_result.update(validation_bundle)
                    matching_item = next(
                        item for item in normalized
                        if str(item.get("candidate_id") or "") == candidate_id
                    )
                    matching_item["candidate_sha256"] = validation_bundle["candidate_sha256"]
                    matching_item["builder_request_id"] = validation_bundle["builder_request_id"]
                    matching_item["builder_request"] = copy.deepcopy(validation_bundle["builder_request"])
                    matching_item["independent_validation_reports"] = copy.deepcopy(
                        validation_bundle["independent_validation_reports"]
                    )
                    candidate_metadata = dict(matching_item.get("builder_metadata") or {})
                    candidate_metadata.update(validation_bundle["validation_provenance"])
                    candidate_metadata["candidate_definition_sha256"] = validation_bundle["candidate_definition_sha256"]
                    candidate_metadata["candidate_definition_path"] = validation_bundle["candidate_definition_path"]
                    candidate_metadata["builder_request"] = copy.deepcopy(validation_bundle["builder_request"])
                    candidate_metadata["independent_validation_reports"] = copy.deepcopy(
                        validation_bundle["independent_validation_reports"]
                    )
                    matching_item["builder_metadata"] = candidate_metadata
                    _write_json(Path(matching_item["metadata_path"]), candidate_metadata)
                    candidate_result["builder_metadata"] = candidate_metadata
                    candidate_result["candidate_validation_provenance"] = copy.deepcopy(
                        validation_bundle["validation_provenance"]
                    )
                    # Keep the canonical structure-generation result in sync with
                    # the immutable sidecar metadata; never mutate the structure
                    # Artifact bytes or its ObjectRef identity.
                    raw_candidates = builder_result.get("candidate_structures")
                    if isinstance(raw_candidates, list):
                        for raw_candidate in raw_candidates:
                            if isinstance(raw_candidate, dict) and str(raw_candidate.get("candidate_id") or "") == candidate_id:
                                raw_candidate.update({
                                    "candidate_sha256": validation_bundle["candidate_sha256"],
                                    "candidate_definition_sha256": validation_bundle["candidate_definition_sha256"],
                                    "candidate_definition_path": validation_bundle["candidate_definition_path"],
                                    "builder_request_id": validation_bundle["builder_request_id"],
                                    "builder_request": copy.deepcopy(validation_bundle["builder_request"]),
                                    "independent_validation_reports": copy.deepcopy(
                                        validation_bundle["independent_validation_reports"]
                                    ),
                                    "validation_provenance": copy.deepcopy(validation_bundle["validation_provenance"]),
                                })
                                break
                receipt = _build_candidate_validation_receipt(
                    project_id=str(run_info["project_id"]),
                    project_run_id=run_id,
                    run_root=root,
                    candidate_id=candidate_id,
                    artifact_id=str(candidate_result["artifact_id"]),
                    structure_path=candidate_result["structure_path"],
                    structure_sha256=str(candidate_result["structure_sha256"]),
                    candidate_sha256=str(candidate_result.get("candidate_sha256") or ""),
                    builder_request_id=str(candidate_result.get("builder_request_id") or ""),
                    source_artifact_ids=list(candidate_result.get("source_artifact_ids") or []),
                    independent_validation_reports=list(candidate_result.get("independent_validation_reports") or []),
                    manifest_sha256=manifest_sha,
                    structure_inventory_sha256=str(scope["inventory"].get("inventory_sha256") or ""),
                    structure_selection_sha256=str(scope["selection"].get("selection_sha256") or ""),
                    model_recipe_id=str(recipe.get("recipe_id") or ""),
                    model_recipe_sha256=recipe_sha,
                    receipt_path=receipt_path,
                    target_id=str((scope.get("target") or {}).get("target_id") or ""),
                    model_type=str(recipe.get("model_type") or ""),
                )
                candidate_result["independent_validation_receipt"] = receipt
                candidate_result["independent_validation_receipt_path"] = receipt["receipt_path"]
                candidate_result["independent_validation_receipt_sha256"] = receipt["receipt_sha256"]

                # Persist a Project Run provenance record that points back to the
                # exact registered Data_analysis Artifact bytes. ObjectRefs remain
                # unchanged; the sidecar supplies the immutable validation lineage.
                validator_report_refs = [{
                    "validator_id": str(report.get("validator_id") or ""),
                    "status": str(report.get("status") or ""),
                    "report_id": str(report.get("report_id") or ""),
                    "report_path": str(report.get("report_path") or ""),
                    "report_file_sha256": str(report.get("report_file_sha256") or ""),
                    "output_report_sha256": str(report.get("output_report_sha256") or ""),
                } for report in candidate_result.get("independent_validation_reports") or []
                    if isinstance(report, Mapping)]
                required_validator_ids = (
                    {"validate_coordination_complex_build"}
                    if str(recipe.get("model_type") or "").upper() == "COORDINATION_COMPLEX"
                    else {"validate_candidate_geometry", "validate_candidate_topology"}
                )
                if {item["validator_id"] for item in validator_report_refs} != required_validator_ids:
                    raise ValueError("Artifact provenance is missing the exact model-family independent validation receipt set")
                provenance_body = {
                    "schema_version": "ProjectCandidateArtifactProvenance/1.0.0",
                    "project_id": str(run_info["project_id"]),
                    "project_run_id": run_id,
                    "target_id": str((scope.get("target") or {}).get("target_id") or ""),
                    "manifest_sha256": manifest_sha,
                    "structure_inventory_sha256": str(scope["inventory"].get("inventory_sha256") or ""),
                    "structure_selection_sha256": str(scope["selection"].get("selection_sha256") or ""),
                    "model_recipe_id": str(recipe.get("recipe_id") or ""),
                    "model_recipe_sha256": recipe_sha,
                    "candidate_id": candidate_id,
                    "candidate_definition_sha256": str(candidate_result.get("candidate_sha256") or ""),
                    "builder_request_id": str(candidate_result.get("builder_request_id") or ""),
                    "artifact": {
                        "artifact_id": str(candidate_result.get("artifact_id") or ""),
                        "structure_sha256": str(candidate_result.get("structure_sha256") or ""),
                        "object_ref": copy.deepcopy(candidate_result.get("object_ref") or {}),
                        "artifact_ref": copy.deepcopy(candidate_result.get("artifact_ref") or {}),
                    },
                    "independent_validator_reports": validator_report_refs,
                    "independent_validation_receipt": {
                        "receipt_path": str(receipt.get("receipt_path") or ""),
                        "receipt_sha256": str(receipt.get("receipt_sha256") or ""),
                        "receipt_file_sha256": str(receipt.get("receipt_file_sha256") or ""),
                    },
                    "status": "PASS",
                }
                if (
                    not re.fullmatch(r"[0-9a-f]{64}", provenance_body["candidate_definition_sha256"])
                    or not re.fullmatch(r"[0-9a-f]{64}", provenance_body["builder_request_id"])
                    or not provenance_body["artifact"]["artifact_id"]
                    or not re.fullmatch(r"[0-9a-f]{64}", provenance_body["artifact"]["structure_sha256"])
                ):
                    raise ValueError("candidate Artifact provenance is missing a registered identity or SHA-256")
                artifact_provenance = {
                    **provenance_body,
                    "provenance_sha256": canonical_sha256(provenance_body),
                }
                artifact_provenance_path = (
                    receipt_path.parent / "candidate_artifact_provenance.json"
                )
                artifact_provenance_serialized = (
                    json.dumps(artifact_provenance, ensure_ascii=False, sort_keys=True, indent=2) + chr(10)
                )
                if artifact_provenance_path.is_symlink():
                    raise ValueError("candidate Artifact provenance path must not be a symlink")
                if artifact_provenance_path.exists():
                    if (
                        not artifact_provenance_path.is_file()
                        or artifact_provenance_path.read_text(encoding="utf-8") != artifact_provenance_serialized
                    ):
                        raise FileExistsError("candidate Artifact provenance already exists with different content")
                else:
                    artifact_provenance_path.write_text(
                        artifact_provenance_serialized, encoding="utf-8",
                    )
                    artifact_provenance_path.chmod(0o444)
                candidate_result["artifact_provenance"] = artifact_provenance
                candidate_result["artifact_provenance_path"] = str(artifact_provenance_path.resolve())
                candidate_result["artifact_provenance_file_sha256"] = _sha256(artifact_provenance_path)
                registrations[candidate_id]["artifact_provenance"] = artifact_provenance
                matching_item = next(
                    item for item in normalized
                    if str(item.get("candidate_id") or "") == candidate_id
                )
                candidate_metadata = dict(matching_item.get("builder_metadata") or {})
                candidate_metadata["candidate_artifact_provenance"] = artifact_provenance
                candidate_metadata["candidate_artifact_provenance_path"] = str(artifact_provenance_path.resolve())
                matching_item["builder_metadata"] = candidate_metadata
                _write_json(Path(matching_item["metadata_path"]), candidate_metadata)
                candidate_result["builder_metadata"] = candidate_metadata
                raw_candidates = builder_result.get("candidate_structures")
                if isinstance(raw_candidates, list):
                    for raw_candidate in raw_candidates:
                        if isinstance(raw_candidate, dict) and str(raw_candidate.get("candidate_id") or "") == candidate_id:
                            raw_candidate["candidate_artifact_provenance"] = artifact_provenance
                            raw_candidate["candidate_artifact_provenance_path"] = str(artifact_provenance_path.resolve())
                            break
            except (OSError, TypeError, ValueError, RuntimeError, FileExistsError) as exc:
                independent_validation_diagnostics.append({
                    "code": "INDEPENDENT_VALIDATION_RECEIPT_BLOCKED",
                    "candidate_id": candidate_id,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                })

        if independent_validation_diagnostics:
            if _defer_lifecycle:
                return persist_status(
                    "TARGET_SCOPE_VALIDATION_BLOCKED",
                    target_id=_target_id,
                    candidate_results=candidate_results,
                    registrations=registrations,
                    diagnostics=independent_validation_diagnostics,
                    manifest_sha256=manifest_sha,
                    structure_inventory_sha256=scope["inventory"].get("inventory_sha256"),
                    structure_selection_sha256=scope["selection"].get("selection_sha256"),
                    no_approval_created=True,
                    workflow_created=False,
                    calculation_plan_created=False,
                )
            builder_result_path = _write_json(
                output_dir / "structure_generation_result.json", builder_result
            )
            pending_result = {
                "planning_mode": "scientific_planning_core",
                "status": "AWAITING_INDEPENDENT_VALIDATION",
                "candidate_results": candidate_results,
                "model_type": recipe.get("model_family") or recipe.get("model_type"),
                "model_recipe_id": recipe.get("recipe_id"),
                "model_recipe_sha256": recipe_sha,
                "data_analysis_project_root": str(artifact_root),
                "planning_bundle_id": planning.get("bundle_id"),
                "planning_bundle_sha256": planning.get("bundle_sha256"),
                "manifest_planning_input_path": planning_flow.get("planning_input_path"),
                "manifest_planning_input_sha256": planning_flow.get("planning_input_sha256"),
                "manifest_planning_input_file_sha256": planning_flow.get("planning_input_file_sha256"),
                "manifest_sha256": manifest_sha,
                "structure_inventory_sha256": scope["inventory"].get("inventory_sha256"),
                "structure_selection_sha256": scope["selection"].get("selection_sha256"),
                "structure_generation_result_path": str(builder_result_path),
                "validation_diagnostics": independent_validation_diagnostics,
                "explicit_user_approval_required": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
            pending_path = _write_json(root / "model_pipeline_result.json", pending_result)
            self.lifecycle.transition(
                run_id, "MODEL_GENERATE", "COMPLETED",
                inputs={"manifest_sha256": manifest_sha, "model_recipe_sha256": recipe_sha},
                outputs={
                    "planning_bundle_path": planning.get("files", {}).get("planning_bundle.json"),
                    "planning_bundle_sha256": planning.get("bundle_sha256"),
                    "model_recipe_path": planning.get("files", {}).get("model_recipe.json"),
                    "model_recipe_sha256": recipe_sha,
                    "structure_generation_result_path": str(builder_result_path),
                    "candidate_ids": [item["candidate_id"] for item in candidate_results],
                },
            )
            self.lifecycle.transition(
                run_id, "MODEL_VALIDATE", "BLOCKED",
                outputs={
                    "candidate_ids": [item["candidate_id"] for item in candidate_results],
                    "validation_diagnostics": independent_validation_diagnostics,
                    "required_validators": (
                        ["validate_coordination_complex_build"]
                        if str(recipe.get("model_type") or "").upper() == "COORDINATION_COMPLEX"
                        else ["validate_candidate_geometry", "validate_candidate_topology"]
                    ),
                    "pipeline_result": str(pending_path),
                    "no_approval_created": True,
                },
                error=(
                    "Independent coordination topology/geometry/steric/charge/stoichiometry PASS report is missing or invalid."
                    if str(recipe.get("model_type") or "").upper() == "COORDINATION_COMPLEX"
                    else "Independent Geometry + Topology PASS reports are missing or invalid for one or more exact candidate Artifacts."
                ),
            )
            return persist_status(
                "INDEPENDENT_VALIDATION_BLOCKED",
                stage="MODEL_VALIDATE",
                candidate_results=candidate_results,
                pipeline_result_path=str(pending_path),
                diagnostics=independent_validation_diagnostics,
                no_approval_created=True,
                workflow_created=False,
                calculation_plan_created=False,
            )

        if preview_renderer is None:
            from .integrations.ase_geometry_preview import render_geometry_preview
            preview_renderer = render_geometry_preview
        if not callable(preview_renderer):
            return persist_status(
                "IMPLEMENTATION_GAP",
                stage="MODEL_REVIEW",
                planning=planning,
                candidate_results=candidate_results,
                registrations=registrations,
                diagnostics=[{"code": "GEOMETRY_PREVIEW_RENDERER_UNAVAILABLE"}],
                no_approval_created=True,
            )
        review_candidates = []
        for item, candidate_result in zip(normalized, candidate_results):
            review_candidates.append({
                "candidate_id": item["candidate_id"],
                "structure_path": candidate_result["structure_path"],
                "topology_path": item["topology_path"],
                "artifact": candidate_result["artifact_ref"],
                "validation_report": item["validation_report"],
                "composition": item["composition"],
                "formula": item["validation_report"]["formula"],
                "atom_count": item["atom_count"],
                "charge": item["validation_report"]["charge"],
                "multiplicity": item["validation_report"]["multiplicity"],
                "coordination": item["coordination"],
                "differences": [],
            })
        target_id_value = str((scope.get("target") or {}).get("target_id") or "")
        target_meta = {
            "target_id": target_id_value,
            "manifest_sha256": manifest_sha,
            "structure_inventory_sha256": str(scope["inventory"].get("inventory_sha256") or ""),
            "structure_selection_sha256": str(scope["selection"].get("selection_sha256") or ""),
            "model_recipe_id": str(recipe.get("recipe_id") or ""),
            "model_recipe_sha256": recipe_sha,
            "model_recipe_path": planning.get("files", {}).get("model_recipe.json"),
            "planning_bundle_id": planning.get("bundle_id"),
            "planning_bundle_sha256": planning.get("bundle_sha256"),
            "manifest_planning_input_path": planning_flow.get("planning_input_path"),
            "manifest_planning_input_sha256": planning_flow.get("planning_input_sha256"),
                "manifest_planning_input_file_sha256": planning_flow.get("planning_input_file_sha256"),
            "model_type": str(recipe.get("model_family") or recipe.get("model_type") or ""),
        }
        for candidate_result in candidate_results:
            candidate_result.update(target_meta)
        for review_candidate in review_candidates:
            review_candidate["target_id"] = target_id_value
        if _defer_lifecycle:
            builder_result_path = _write_json(output_dir / "structure_generation_result.json", builder_result)
            target_meta["structure_generation_result_path"] = str(builder_result_path)
            for candidate_result in candidate_results:
                candidate_result["structure_generation_result_path"] = str(builder_result_path)
            custody_body = {
                "schema_version": "project_target_structure_custody/1.0.0",
                "project_id": str((planning_input.get("project") or {}).get("project_id") or ""),
                "project_run_id": run_id,
                "target_id": target_id_value,
                "manifest_sha256": manifest_sha,
                "structure_inventory_sha256": target_meta["structure_inventory_sha256"],
                "structure_selection_sha256": target_meta["structure_selection_sha256"],
                "target_identity_sha256": str((scope.get("target") or {}).get("identity_sha256") or ""),
                "planning_input_path": str(planning_flow.get("planning_input_path") or ""),
                "planning_input_sha256": str(planning_flow.get("planning_input_sha256") or ""),
                "planning_input_file_sha256": str(planning_flow.get("planning_input_file_sha256") or ""),
                "planning_bundle_id": str(planning.get("bundle_id") or ""),
                "planning_bundle_sha256": str(planning.get("bundle_sha256") or ""),
                "model_recipe_id": str(recipe.get("recipe_id") or ""),
                "model_recipe_sha256": recipe_sha,
                "structure_generation_result_path": str(builder_result_path),
                "structure_generation_result_sha256": _sha256(builder_result_path),
                "artifacts": [
                    {
                        "candidate_id": str(item.get("candidate_id") or ""),
                        "target_id": str(item.get("target_id") or ""),
                        "artifact_id": str(item.get("artifact_id") or ""),
                        "structure_sha256": str(item.get("structure_sha256") or ""),
                        "object_ref": dict(item.get("object_ref") or {}),
                        "artifact_ref": dict(item.get("artifact_ref") or {}),
                        "registration": {
                            key: value for key, value in (
                                (registrations.get(str(item.get("candidate_id") or "")) or {}).get("registration_record") or {}
                            ).items()
                            if key in {"artifact_id", "sha256", "size_bytes", "received_from", "source_class", "schema_version"}
                        } if isinstance(registrations.get(str(item.get("candidate_id") or "")), Mapping) else {},
                    }
                    for item in candidate_results
                ],
            }
            custody_record = {
                **custody_body,
                "custody_sha256": canonical_sha256(custody_body),
            }
            custody_path = execution_root / "structure_artifact_custody.json"
            custody_path.parent.mkdir(parents=True, exist_ok=True)
            if custody_path.exists():
                if custody_path.is_symlink() or not custody_path.is_file():
                    raise ValueError("target StructureArtifact custody path is not a regular file")
                previous_custody = _load_json(custody_path)
                if previous_custody != custody_record:
                    raise FileExistsError("immutable target StructureArtifact custody record already has different bytes")
            else:
                _write_json(custody_path, custody_record)
                custody_path.chmod(0o444)
            custody_sha = _sha256(custody_path)
            target_meta["structure_artifact_custody_path"] = str(custody_path)
            target_meta["structure_artifact_custody_sha256"] = custody_sha
            for candidate_result in candidate_results:
                candidate_result["structure_artifact_custody_path"] = str(custody_path)
                candidate_result["structure_artifact_custody_sha256"] = custody_sha
            persist_status(
                "TARGET_SCOPE_READY",
                target_id=target_id_value,
                model_recipe_sha256=recipe_sha,
                planning_input_sha256=planning_flow.get("planning_input_sha256"),
                structure_inventory_sha256=target_meta["structure_inventory_sha256"],
                structure_selection_sha256=target_meta["structure_selection_sha256"],
                structure_artifact_custody_path=str(custody_path),
                structure_artifact_custody_sha256=custody_sha,
                candidate_ids=[item.get("candidate_id") for item in candidate_results],
            )
            return {
                "status": "TARGET_SCOPE_READY",
                "target_id": target_id_value,
                "target_execution": {
                    "metadata": target_meta,
                    "candidate_results": candidate_results,
                    "review_candidates": review_candidates,
                    "registrations": registrations,
                    "planning": planning,
                    "builder_result": builder_result,
                    "structure_generation_status": builder_status,
                },
            }
        review_dir = execution_root / "model_review" / ("recipe-" + recipe_sha[:16])
        review_path = project_adapter.build_review_package(
            review_candidates, review_dir, preview_renderer=preview_renderer,
        )
        review_package = _load_json(review_path)
        if review_package.get("review_status") != "AWAITING_USER_REVIEW":
            return persist_status(
                "BLOCKED_PREVIEW_UNAVAILABLE",
                stage="MODEL_REVIEW",
                planning=planning,
                candidate_results=candidate_results,
                registrations=registrations,
                review_package_path=str(review_path),
                review_package=review_package,
                no_approval_created=True,
            )

        builder_result_path = _write_json(output_dir / "structure_generation_result.json", builder_result)
        pipeline_result = {
            "planning_mode": "scientific_planning_core",
            "status": "AWAITING_APPROVAL",
            "candidate_results": candidate_results,
            "registrations": registrations,
            "review_package": review_package,
            "review_package_path": str(review_path),
            "review_status": review_package.get("review_status"),
            "model_type": recipe.get("model_family") or recipe.get("model_type"),
            "model_recipe_id": recipe.get("recipe_id"),
            "model_recipe_sha256": recipe_sha,
            "data_analysis_project_root": str(artifact_root),
            "planning_bundle_id": planning.get("bundle_id"),
            "planning_bundle_sha256": planning.get("bundle_sha256"),
            "manifest_planning_input_path": planning_flow.get("planning_input_path"),
            "manifest_planning_input_sha256": planning_flow.get("planning_input_sha256"),
                "manifest_planning_input_file_sha256": planning_flow.get("planning_input_file_sha256"),
            "structure_generation_result_path": str(builder_result_path),
            "structure_generation_status": builder_status,
            "explicit_user_approval_required": True,
            "workflow_created": False,
            "calculation_plan_created": False,
        }
        pipeline_result_path = _write_json(root / "model_pipeline_result.json", pipeline_result)
        self.lifecycle.transition(
            run_id, "MODEL_GENERATE", "COMPLETED",
            inputs={"manifest_planning_input_sha256": planning_flow.get("planning_input_sha256"),
                "manifest_planning_input_file_sha256": planning_flow.get("planning_input_file_sha256"),
                    "model_recipe_sha256": recipe_sha},
            outputs={"planning_bundle_path": planning.get("files", {}).get("planning_bundle.json"),
                     "planning_bundle_sha256": planning.get("bundle_sha256"),
                     "model_recipe_path": planning.get("files", {}).get("model_recipe.json"),
                     "model_recipe_sha256": recipe_sha,
                     "structure_generation_result_path": str(builder_result_path),
                     "candidate_ids": [item["candidate_id"] for item in candidate_results]},
        )
        self.lifecycle.transition(
            run_id, "MODEL_VALIDATE", "COMPLETED",
            outputs={"candidate_ids": [item["candidate_id"] for item in candidate_results],
                     "validation_reports": [item["validation_report_path"] for item in normalized],
                     "independent_validation_receipts": [
                         item.get("independent_validation_receipt_path") for item in candidate_results
                     ],
                     "artifact_provenance_records": [
                         item.get("artifact_provenance_path") for item in candidate_results
                     ],
                     "artifact_refs": [item["artifact_ref"] for item in candidate_results]},
        )
        self.lifecycle.transition(
            run_id, "MODEL_REVIEW", "COMPLETED",
            outputs={"review_package_path": str(review_path),
                     "review_status": review_package.get("review_status"),
                     "candidate_ids": [item["candidate_id"] for item in candidate_results]},
        )
        self.lifecycle.transition(
            run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL",
            outputs={"pipeline_result": str(pipeline_result_path),
                     "candidate_ids": [item["candidate_id"] for item in candidate_results],
                     "candidate_id": candidate_results[0]["candidate_id"],
                     "review_package_path": str(review_path),
                     "review_package": review_package,
                     "planning_mode": "scientific_planning_core",
                     "model_recipe_sha256": recipe_sha,
                     "data_analysis_project_root": str(artifact_root)},
        )
        self.store.event(run_id, None, "MANIFEST_MODEL_FLOW_AWAITING_APPROVAL", {
            "candidate_ids": [item["candidate_id"] for item in candidate_results],
            "model_recipe_sha256": recipe_sha,
            "structure_generation_result_path": str(builder_result_path),
            "pipeline_result_path": str(pipeline_result_path),
            "data_analysis_artifact_ids": [item["artifact_id"] for item in candidate_results],
        })
        return {
            "status": pipeline_result["status"],
            "pipeline_result": pipeline_result,
            "pipeline_result_path": str(pipeline_result_path),
            "planning": planning,
            "candidate_ids": [item["candidate_id"] for item in candidate_results],
            "workflow_created": False,
            "calculation_plan_created": False,
            "idempotent_reuse": False,
        }

    def plan_scientific(self, run_id: str, *, profile_path: str | Path | None = None,
                        data_analysis_api=None, data_analysis_project_root: str | Path | None = None,
                        runtime_verified_version: str | None = None,
                        decision_overrides: list[Mapping[str, Any]] | None = None,
                        source_resolutions: list[Mapping[str, Any]] | None = None) -> dict:
        """Plan one explicit target at a time for multi-target DOCX Manifest Runs."""
        from .scientific_planning.bundle import canonical_sha256

        run_root = self._run_root(run_id)
        inventory_path = run_root / "structure_inventory.json"
        if inventory_path.is_file():
            inventory = _load_json(inventory_path)
            inventory_targets = inventory.get("targets") if isinstance(inventory, Mapping) else None
            inventory_targets = inventory_targets if isinstance(inventory_targets, list) else []
            if len(inventory_targets) > 1:
                selection_path = run_root / "structure_selection.json"
                if not selection_path.is_file():
                    return {
                        "status": "BLOCKED",
                        "stage": "TARGET_SCOPED_PLANNING",
                        "diagnostics": [{
                            "code": "STRUCTURE_SELECTION_REQUIRED",
                            "message": "Multi-target project planning requires an official, SHA-validated project select-structures SelectionRecord.",
                            "inventory_target_count": len(inventory_targets),
                        }],
                        "no_builder_invoked": True,
                        "workflow_created": False,
                        "calculation_plan_created": False,
                    }
                try:
                    selection_scope = self.validate_structure_selection(run_id)
                except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
                    return {
                        "status": "BLOCKED",
                        "stage": "TARGET_SCOPED_PLANNING",
                        "diagnostics": [{
                            "code": "STRUCTURE_SELECTION_INVALID",
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        }],
                        "no_builder_invoked": True,
                        "workflow_created": False,
                        "calculation_plan_created": False,
                    }
                selected_ids = [
                    str(value) for value in (selection_scope["selection"].get("selected_target_ids") or [])
                ]
                if not selected_ids or len(set(selected_ids)) != len(selected_ids):
                    return {
                        "status": "BLOCKED",
                        "stage": "TARGET_SCOPED_PLANNING",
                        "diagnostics": [{
                            "code": "SELECTED_TARGET_SET_EMPTY_OR_DUPLICATED",
                            "selected_target_ids": selected_ids,
                        }],
                        "no_builder_invoked": True,
                        "workflow_created": False,
                        "calculation_plan_created": False,
                    }
                if decision_overrides:
                    return {
                        "status": "BLOCKED",
                        "stage": "APPROVED_DECISION_APPLICATION",
                        "diagnostics": [{
                            "code": "UNVERIFIED_DECISION_OVERRIDE_NOT_ACCEPTED",
                            "message": "Manifest-first multi-target planning accepts only owner-approved DecisionRecords persisted in this Project Run WorkflowStore.",
                        }],
                        "no_builder_invoked": True,
                        "workflow_created": False,
                        "calculation_plan_created": False,
                    }
                manifest_path = run_root / "manifest.json"
                manifest_sha = _sha256(manifest_path).lower()
                inventory_sha = str(selection_scope["inventory"].get("inventory_sha256") or "").lower()
                selection_sha = str(selection_scope["selection"].get("selection_sha256") or "").lower()
                from .scientific_planning.planning_orchestrator import prepare_manifest_model_planning
                target_results = {}
                for target_id in selected_ids:
                    try:
                        flow = prepare_manifest_model_planning(
                            self, run_id, profile_path=profile_path,
                            data_analysis_api=data_analysis_api,
                            data_analysis_project_root=data_analysis_project_root,
                            source_resolutions=source_resolutions,
                            target_id=target_id,
                        )
                        if not isinstance(flow, Mapping):
                            raise TypeError("Manifest-first Planner returned a non-mapping result")
                        planning_input_path = Path(str(flow.get("planning_input_path") or "")).expanduser()
                        if planning_input_path.is_symlink():
                            raise ValueError("target-specific PlanningInput path is a symlink")
                        planning_input_path = planning_input_path.resolve(strict=True)
                        target_root = run_root / "target_scopes" / canonical_sha256({"target_id": target_id})[:20]
                        planning_input_path.relative_to(target_root.resolve(strict=True))
                        planning_input = _load_json(planning_input_path)
                        provenance = planning_input.get("provenance") or {}
                        if (
                            str(planning_input.get("project_run_id") or "") != run_id
                            or str((planning_input.get("project") or {}).get("target_id") or "") != target_id
                            or str(provenance.get("manifest_sha256") or "").lower() != manifest_sha
                            or str(provenance.get("structure_inventory_sha256") or "").lower() != inventory_sha
                            or str(provenance.get("structure_selection_sha256") or "").lower() != selection_sha
                            or canonical_sha256(planning_input) != str(flow.get("planning_input_sha256") or "").lower()
                            or _sha256(planning_input_path) != str(flow.get("planning_input_file_sha256") or "").lower()
                        ):
                            raise ValueError("target-specific PlanningInput identity or parent SHA binding failed validation")
                        target_results[target_id] = {
                            "status": str(flow.get("status") or "UNKNOWN"),
                            "stage": flow.get("stage"),
                            "planning": flow.get("planning"),
                            "planning_input_path": str(planning_input_path),
                            "planning_input_sha256": flow.get("planning_input_sha256"),
                            "planning_input_file_sha256": flow.get("planning_input_file_sha256"),
                            "model_recipe_sha256": flow.get("model_recipe_sha256"),
                            "planning_bundle_id": (flow.get("planning") or {}).get("bundle_id"),
                            "planning_bundle_sha256": (flow.get("planning") or {}).get("bundle_sha256"),
                            "information_gap": flow.get("information_gap"),
                            "information_gap_policy": flow.get("information_gap_policy"),
                            "information_gap_replan": flow.get("information_gap_replan"),
                            "decision_proposals": flow.get("decision_proposals") or (
                                (flow.get("model_recipe_planner_result") or {}).get("decision_proposals") or []
                            ),
                            "diagnostics": flow.get("diagnostics") or [],
                        }
                    except (FileNotFoundError, KeyError, OSError, TypeError, ValueError, RuntimeError) as exc:
                        target_results[target_id] = {
                            "status": "BLOCKED",
                            "stage": "TARGET_SCOPED_PLANNING",
                            "diagnostics": [{
                                "code": "TARGET_PLANNING_FAILED_CLOSED",
                                "error_type": type(exc).__name__,
                                "message": str(exc),
                            }],
                        }
                all_ready = all(item.get("status") == "READY" for item in target_results.values())
                return {
                    "status": "READY" if all_ready else "BLOCKED",
                    "planning_mode": "manifest_target_scoped",
                    "project_run_id": run_id,
                    "target_ids": selected_ids,
                    "target_results": target_results,
                    "manifest_sha256": manifest_sha,
                    "structure_inventory_sha256": inventory_sha,
                    "structure_selection_sha256": selection_sha,
                    "workflow_created": False,
                    "calculation_plan_created": False,
                    "builder_invoked": False,
                }
        from .scientific_planning.planning_orchestrator import plan_project_run
        return plan_project_run(
            self, run_id, profile_path=profile_path,
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=data_analysis_project_root,
            runtime_verified_version=runtime_verified_version,
            decision_overrides=decision_overrides,
            source_resolutions=source_resolutions,
        )

    def research_scientific(self, run_id: str, *, profile_path: str | Path | None = None,
                            skill_executor=None, allow_external_ai: bool = False,
                            paperqa2_documents=(), paperqa2_consent: bool = False,
                            allow_local_evidence_to_external_ai: bool = False,
                            data_analysis_api=None,
                            data_analysis_project_root: str | Path | None = None,
                            full_text_enabled: bool = False,
                            literature_acquisition_config: Mapping[str, Any] | None = None,
                            literature_acquisition_config_path: str | Path | None = None,
                            max_full_text_candidates: int | None = None,
                            max_records: int = 100, max_calls: int = 8) -> dict:
        """Run scientific reasoning, metadata search, and optional authenticated full-text acquisition."""
        from .scientific_planning.literature_engine import ScientificResearchEngine
        result = ScientificResearchEngine(self, max_records=max_records,
                                          max_calls=max_calls).run(
            run_id, profile_path=profile_path, skill_executor=skill_executor,
            allow_external_ai=allow_external_ai,
            paperqa2_documents=paperqa2_documents,
            paperqa2_consent=paperqa2_consent,
            allow_local_evidence_to_external_ai=allow_local_evidence_to_external_ai,
            full_text_enabled=full_text_enabled,
            literature_acquisition_config=literature_acquisition_config,
            literature_acquisition_config_path=literature_acquisition_config_path,
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=data_analysis_project_root,
            max_full_text_candidates=max_full_text_candidates,
        )
        dossier = self.scientific_decisions(run_id)
        source_issues = [item for item in dossier.get("issues", [])
                         if item.get("classification") == "SOURCE_RESOLVED"
                         and item.get("current_status") == "RESOLVED_AUTOMATICALLY"
                         and item.get("source_resolution")]
        if source_issues:
            result["source_resolution_revision"] = self._create_source_resolution_revision(
                run_id, source_issues, dossier, profile_path=profile_path,
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
            )
        return result

    def _create_source_resolution_revision(self, run_id: str,
                                           source_issues: list[Mapping[str, Any]],
                                           dossier: Mapping[str, Any], *,
                                           profile_path: str | Path | None = None,
                                           data_analysis_api=None,
                                           data_analysis_project_root: str | Path | None = None) -> dict:
        """Automatically recompile source-resolved issues in a new immutable Project Run."""
        parent = self.lifecycle.run_info(run_id)
        stages = {x["stage"]: x for x in self.lifecycle.stages(run_id)}
        if stages["EVIDENCE_REVIEW"]["status"] != "COMPLETED":
            return {"status": "DEFERRED_EVIDENCE_REVIEW_INCOMPLETE",
                    "reason": "Source facts are recorded, but Planning cannot be recompiled before Evidence Review is complete."}
        source_docx = Path(stages["DOCX_INGEST"]["outputs"].get("source_docx", ""))
        expected_sha = str((parent["manifest"].get("source_document") or {}).get("sha256") or "")
        if not source_docx.is_file() or _sha256(source_docx) != expected_sha:
            raise ValueError("the parent Frozen DOCX is missing or its SHA-256 differs from the Manifest")
        # Resolve every attached source location against the exact EvidenceRefs
        # generated from the retained Manifest before creating a child revision.
        # A source-resolution UI payload cannot mint or embellish a new EvidenceRef.
        from .scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
        parent_manifest_path = self._run_root(run_id) / "manifest.json"
        source_planning_input = adapt_manifest_for_scientific_planning(
            parent["manifest"],
            project_id=str(parent["project_id"]),
            project_run_id=run_id,
            manifest_sha256=_sha256(parent_manifest_path),
        )
        frozen_evidence = {
            str(item.get("evidence_id")): dict(item)
            for item in (source_planning_input.get("evidence_refs") or [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        overrides = []
        for issue in source_issues:
            if not isinstance(issue, Mapping):
                raise TypeError("source-resolution issue must be a Mapping")
            resolution = issue.get("source_resolution")
            if not isinstance(resolution, Mapping):
                raise ValueError("source-resolution issue has no adjudicated resolution")
            field_path = str((issue.get("affected_fields") or [""])[0]).strip()
            issue_id = str(issue.get("issue_id") or "").strip()
            if not field_path or not issue_id or resolution.get("resolved_value") is None:
                raise ValueError("source resolution requires an exact affected field, issue ID and resolved value")
            evidence_locations = resolution.get("evidence_locations")
            if not isinstance(evidence_locations, list) or not evidence_locations:
                raise ValueError("source resolution requires at least one existing frozen-Manifest EvidenceRef")
            references = []
            seen_evidence_ids = set()
            for location in evidence_locations:
                if not isinstance(location, Mapping):
                    raise TypeError("source-resolution evidence location must be a Mapping")
                evidence_id = str(location.get("evidence_id") or "")
                source_sha = str(location.get("source_sha256") or "").lower()
                locator = location.get("locator")
                current = frozen_evidence.get(evidence_id)
                if (
                    not evidence_id or evidence_id in seen_evidence_ids
                    or not re.fullmatch(r"[0-9a-f]{64}", source_sha)
                    or not isinstance(locator, Mapping)
                    or current is None
                    or current.get("source_type") != "document"
                    or str(current.get("source_sha256") or "").lower() != source_sha
                    or dict(current.get("locator") or {}) != dict(locator)
                    or source_sha != expected_sha.lower()
                ):
                    raise ValueError(
                        "source-resolution EvidenceRef must exactly match a unique frozen DOCX Manifest evidence ID, SHA-256 and locator"
                    )
                references.append(deepcopy(current))
                seen_evidence_ids.add(evidence_id)
            overrides.append({
                "issue_id": issue_id,
                "field_path": field_path,
                "value": deepcopy(resolution.get("resolved_value")),
                "source_evidence_refs": references,
                "dossier_sha256": dossier.get("dossier_sha256"),
            })

        # Invalid/unresolvable source locations above fail before any child Run,
        # retained DOCX copy, revision record, or planning artifact is created.
        child_id = self.lifecycle.create(str(parent["project_id"]), parent["manifest"])
        child_root = self._run_root(child_id)
        child_root.mkdir(parents=True, exist_ok=False)
        child_docx = child_root / "source" / source_docx.name
        child_docx.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_docx, child_docx)
        if _sha256(child_docx) != expected_sha:
            raise ValueError("source-resolution revision did not preserve the Frozen DOCX bytes")
        manifest_path = _write_json(child_root / "manifest.json", parent["manifest"])
        _write_json(child_root / "revision.json", {
            "project_run_id": child_id, "parent_project_run_id": run_id,
            "revision_type": "AUTOMATIC_SOURCE_RESOLUTION",
            "dossier_id": dossier.get("dossier_id"),
            "dossier_sha256": dossier.get("dossier_sha256"),
            "source_resolutions": overrides, "frozen_source_sha256": expected_sha,
        })
        self.lifecycle.transition(child_id, "DOCX_INGEST", "COMPLETED", outputs={
            "source_docx": str(child_docx), "source_sha256": expected_sha,
            "source_size_bytes": child_docx.stat().st_size, "parent_project_run_id": run_id,
        })
        self.lifecycle.transition(child_id, "PLAN_COMPILE", "COMPLETED", outputs={
            "manifest_path": str(manifest_path), "manifest_sha256": _sha256(manifest_path),
            "revision_of": run_id,
        })
        inherit_legacy_docx_review = _legacy_docx_review_is_complete(
            parent["manifest"], stages["EVIDENCE_REVIEW"], stages["DOCX_INGEST"],
            _sha256(self._run_root(run_id) / "manifest.json"),
        )
        child_review_outputs = {
            "inherited_confirmations": True,
            "source_project_run_id": run_id,
            "manifest_sha256": _sha256(manifest_path),
        }
        if inherit_legacy_docx_review:
            child_review_outputs.update({
                "reviewed": True,
                "legacy_docx_review_inherited": True,
                "reviewed_source_sha256": expected_sha,
            })
        self.lifecycle.transition(child_id, "EVIDENCE_REVIEW", "COMPLETED", outputs=child_review_outputs)
        self.store.event(child_id, None, "SOURCE_RESOLUTION_REVISION_CREATED", {
            "parent_project_run_id": run_id, "dossier_id": dossier.get("dossier_id"),
            "dossier_sha256": dossier.get("dossier_sha256"),
            "resolved_issue_ids": [x["issue_id"] for x in source_issues],
        })
        context_path = stages["MODEL_GENERATE"]["outputs"].get("planner_context_path")
        if context_path and Path(context_path).is_file():
            parent_context = _load_json(context_path)
            if profile_path is None:
                profile_path = parent_context.get("project_profile_path")
            if data_analysis_project_root is None:
                data_analysis_project_root = parent_context.get("data_analysis_project_root")
        planning = self.plan_scientific(
            child_id, profile_path=profile_path,
            data_analysis_api=data_analysis_api,
            data_analysis_project_root=data_analysis_project_root,
            source_resolutions=overrides,
        )
        return {"status": "RECOMPILED", "new_project_run_id": child_id,
                "parent_project_run_id": run_id, "resolved_issue_ids": [x["issue_id"] for x in source_issues],
                "planning_revision": planning}

    def scientific_decisions(self, run_id: str) -> dict:
        """Return the latest immutable Decision Dossier, if one exists."""
        item = self.lifecycle.latest_research_dossier(run_id)
        if not item:
            return {"project_run_id": run_id, "status": "NO_RESEARCH_DOSSIER"}
        path = Path(item["json_path"])
        if not path.is_file():
            raise FileNotFoundError(f"Decision Dossier JSON is missing: {path}")
        dossier = _load_json(path)
        dossier_run_id = dossier.get("project_run_id")
        if (
            not isinstance(dossier_run_id, str)
            or not dossier_run_id
            or not dossier_run_id.strip()
            or dossier_run_id != run_id
        ):
            owner_label = dossier_run_id if isinstance(dossier_run_id, str) else "<missing-or-non-string>"
            raise ValueError(
                f"Decision Dossier project_run_id {owner_label!r} "
                f"does not match requesting Project Run {run_id!r}"
            )
        from .scientific_planning.bundle import canonical_sha256
        expected = str(dossier.get("dossier_sha256") or "")
        actual = canonical_sha256({k: v for k, v in dossier.items() if k != "dossier_sha256"})
        if expected != actual or expected != item["dossier_sha256"]:
            raise ValueError("Decision Dossier SHA-256 does not match its immutable ledger reference")
        return dossier

    def approve_scientific_decision(
        self, run_id: str, *, decision_id: str, option_id: str, approved_by: str,
        rationale: str, profile_path: str | Path | None = None,
        data_analysis_api=None, data_analysis_project_root: str | Path | None = None,
    ) -> dict:
        """Persist explicit approval and compile a child Project Run revision."""
        already_approved = next((
            item for item in self.lifecycle.approved_scientific_decisions(run_id)
            if item.get("decision_id") == decision_id
        ), None)
        if already_approved:
            raise RuntimeError(
                f"scientific decision {decision_id!r} was already approved as "
                f"{already_approved.get('option_id')!r}; create a new research revision to propose a new decision"
            )
        dossier = self.scientific_decisions(run_id)
        if dossier.get("status") == "NO_RESEARCH_DOSSIER":
            raise RuntimeError("no Decision Dossier exists for this Project Run")
        dossier_manifest_sha = str(dossier.get("manifest_sha256") or "").lower()
        current_manifest_sha = _sha256(self._run_root(run_id) / "manifest.json").lower()
        if (
            dossier_manifest_sha
            and (
                not re.fullmatch(r"[0-9a-f]{64}", dossier_manifest_sha)
                or dossier_manifest_sha != current_manifest_sha
            )
        ):
            raise ValueError("Decision Dossier Manifest SHA-256 differs from the current frozen Project Run Manifest")
        if not approved_by.strip() or not rationale.strip():
            raise ValueError("approved_by and rationale are required")
        decision = next((x for x in dossier.get("decisions", [])
                         if x.get("decision_id") == decision_id), None)
        if decision is None:
            raise KeyError(f"unknown scientific decision ID: {decision_id}")
        if decision.get("status") != "PROPOSED" or decision.get("approval_status") != "PENDING":
            raise RuntimeError("only a PROPOSED / PENDING decision can be approved")
        option = next((x for x in decision.get("options", [])
                       if x.get("option_id") == option_id), None)
        if option is None:
            raise ValueError("option_id must match one of the explicitly declared alternatives")
        if "value" not in option or option.get("value") is None:
            raise ValueError("the selected scientific option must declare an explicit non-null value")
        source_run = self.lifecycle.run_info(run_id)
        evidence_ids = sorted(set(
            list(option.get("source_evidence_ids") or []) +
            list(option.get("supporting_evidence_ids") or []) +
            list(option.get("challenging_evidence_ids") or []) +
            list((decision.get("assessment") or {}).get("evidence_ids") or [])
        ))
        dossier_sha = str(dossier["dossier_sha256"])
        import uuid
        decision_record_id = "decision-record-" + uuid.uuid4().hex[:16]
        if not evidence_ids:
            raise ValueError("approved scientific option has no linked source Evidence IDs")
        from .scientific_planning.planning_orchestrator import _decision_evidence_refs
        # Validate the original Dossier evidence now, before creating a child Run
        # or persisting an approval. Missing locators/SHA must never be fabricated.
        source_evidence_refs = _decision_evidence_refs(
            dossier, evidence_ids, subject=str(decision.get("subject") or ""),
        )
        if not source_evidence_refs:
            raise ValueError("approved scientific option has no resolvable source EvidenceRefs")

        # Validate the frozen parent inputs before creating any approval record.
        # No existing Run, Planning Bundle or CalculationPlan is overwritten.
        parent_stages = {x["stage"]: x for x in self.lifecycle.stages(run_id)}
        if parent_stages["EVIDENCE_REVIEW"]["status"] != "COMPLETED":
            raise RuntimeError("the parent EVIDENCE_REVIEW must be completed before a decision revision can be compiled")
        source_docx = Path(parent_stages["DOCX_INGEST"]["outputs"].get("source_docx", ""))
        if not source_docx.is_file():
            raise FileNotFoundError("the parent Project Run's retained Frozen DOCX is unavailable")
        expected_source_sha = str((source_run["manifest"].get("source_document") or {}).get("sha256") or "")
        if _sha256(source_docx) != expected_source_sha:
            raise ValueError("Frozen DOCX bytes do not match the parent Manifest SHA-256")
        child_id = self.lifecycle.create(str(source_run["project_id"]), source_run["manifest"])
        child_root = self._run_root(child_id)
        child_root.mkdir(parents=True, exist_ok=False)
        child_docx = child_root / "source" / source_docx.name
        child_docx.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_docx, child_docx)
        if _sha256(child_docx) != expected_source_sha:
            raise ValueError("child Project Run Frozen DOCX copy failed SHA-256 verification")
        manifest_path = _write_json(child_root / "manifest.json", source_run["manifest"])
        _write_json(child_root / "revision.json", {
            "project_run_id": child_id, "parent_project_run_id": run_id,
            "decision_record_id": decision_record_id,
            "dossier_id": dossier["dossier_id"], "dossier_sha256": dossier_sha,
            "frozen_source_sha256": expected_source_sha,
        })
        self.lifecycle.transition(child_id, "DOCX_INGEST", "COMPLETED", outputs={
            "source_docx": str(child_docx), "source_sha256": expected_source_sha,
            "source_size_bytes": child_docx.stat().st_size, "parent_project_run_id": run_id,
        })
        self.lifecycle.transition(child_id, "PLAN_COMPILE", "COMPLETED", outputs={
            "manifest_path": str(manifest_path), "manifest_sha256": _sha256(manifest_path),
            "revision_of": run_id,
        })
        inherit_legacy_docx_review = _legacy_docx_review_is_complete(
            source_run["manifest"], parent_stages["EVIDENCE_REVIEW"], parent_stages["DOCX_INGEST"],
            _sha256(self._run_root(run_id) / "manifest.json"),
        )
        child_review_outputs = {
            "inherited_confirmations": True,
            "source_project_run_id": run_id,
            "manifest_sha256": _sha256(manifest_path),
        }
        if inherit_legacy_docx_review:
            child_review_outputs.update({
                "reviewed": True,
                "legacy_docx_review_inherited": True,
                "reviewed_source_sha256": expected_source_sha,
            })
        self.lifecycle.transition(child_id, "EVIDENCE_REVIEW", "COMPLETED", outputs=child_review_outputs)
        self.store.event(child_id, None, "PROJECT_RUN_REVISION_CREATED", {
            "parent_project_run_id": run_id, "decision_record_id": decision_record_id,
            "dossier_sha256": dossier_sha, "approved_field_path": decision["subject"],
            "approved_option_id": option_id,
        })

        old_gen = parent_stages["MODEL_GENERATE"]["outputs"]
        context_path = old_gen.get("planner_context_path")
        if context_path and Path(context_path).is_file():
            parent_context = _load_json(context_path)
            if profile_path is None:
                profile_path = parent_context.get("project_profile_path")
            if data_analysis_project_root is None:
                data_analysis_project_root = parent_context.get("data_analysis_project_root")
        # Persist and attach the immutable approval before any child planning.
        # ModelRecipe decisions enter through T1 -> T2; non-ModelRecipe decisions
        # remain attached until the normal planning entry routes them into the
        # existing ResearchPlan/MethodPlan boundary. Never freeze a competing
        # legacy PlanningBundle before Task 4's Manifest-first entry.
        record = self.lifecycle.create_scientific_decision_record(
            project_run_id=run_id, decision_id=decision_id,
            issue_id=str(decision["issue_id"]), field_path=str(decision["subject"]),
            option_id=option_id, selected_value=option.get("value"),
            approved_by=approved_by, rationale=rationale,
            dossier_id=str(dossier["dossier_id"]), dossier_sha256=dossier_sha,
            evidence_ids=evidence_ids, decision_record_id=decision_record_id,
        )
        self.lifecycle.attach_decision_revision(decision_record_id, child_id)
        if str(decision.get("subject") or "").startswith("model_recipe."):
            from .scientific_planning.planning_orchestrator import prepare_manifest_model_planning
            plan_result = prepare_manifest_model_planning(
                self, child_id, profile_path=profile_path,
                data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
            )
            planning_status = str(
                plan_result.get("status") or plan_result.get("planning_status") or "BLOCKED"
            )
        else:
            plan_result = {
                "status": "APPROVAL_ATTACHED",
                "stage": "CHILD_REVISION",
                "message": "Non-ModelRecipe approval is attached and will be applied by the existing Planning Core during normal Task 4 planning.",
            }
            planning_status = "APPROVAL_ATTACHED"
        return {
            "project_run_id": run_id, "decision_record": record,
            "new_project_run_id": child_id, "parent_project_run_id": run_id,
            "approved_decision": {"decision_id": decision_id, "option_id": option_id,
                                  "field_path": decision["subject"], "value": option.get("value")},
            "planning_revision": plan_result,
            "planning_status": planning_status,
            "decision_status": "APPROVED",
        }

    def attach_independent_validation_reports(
        self, run_id: str, *, candidate_id: str,
        independent_validation_reports: Sequence[Mapping[str, Any]],
    ) -> dict:
        """Attach #169 reports and resume only when every registered candidate is validated."""
        generate_stage = self.lifecycle.stage(run_id, "MODEL_GENERATE")
        validate_stage = self.lifecycle.stage(run_id, "MODEL_VALIDATE")
        if generate_stage["status"] != "COMPLETED" or validate_stage["status"] != "BLOCKED":
            raise RuntimeError(
                "independent reports can only be attached after candidate Artifact registration "
                "and a blocked MODEL_VALIDATE"
            )
        pipeline_path_value = validate_stage["outputs"].get("pipeline_result")
        if not pipeline_path_value or not Path(pipeline_path_value).is_file():
            raise FileNotFoundError("blocked MODEL_VALIDATE pipeline result is unavailable")
        pipeline_path = Path(pipeline_path_value)
        pipeline_result = _load_json(pipeline_path)
        if pipeline_result.get("status") != "AWAITING_INDEPENDENT_VALIDATION":
            raise ValueError("pipeline result is not awaiting independent validation")
        candidates = pipeline_result.get("candidate_results")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("pipeline result candidate_results is malformed or empty")
        candidate = next(
            (item for item in candidates
             if isinstance(item, dict) and item.get("candidate_id") == candidate_id),
            None,
        )
        if not isinstance(candidate, dict):
            raise KeyError(f"unknown candidate in this Project Run: {candidate_id}")
        if not isinstance(independent_validation_reports, Sequence) or isinstance(
            independent_validation_reports, (str, bytes)
        ):
            raise ValueError("independent_validation_reports must be a JSON array")

        root = self._run_root(run_id)
        manifest_sha = _sha256(root / "manifest.json")
        if manifest_sha != str(pipeline_result.get("manifest_sha256") or "").lower():
            raise ValueError("Project Manifest changed after this candidate was generated")
        model_recipe_sha = str(pipeline_result.get("model_recipe_sha256") or "").lower()
        model_recipe_path = generate_stage["outputs"].get("model_recipe_path")
        if (
            not model_recipe_path or not Path(model_recipe_path).is_file()
            or _sha256(model_recipe_path).lower() != model_recipe_sha
        ):
            raise ValueError("ModelRecipe bytes changed or are unavailable; stale candidate validation is prohibited")
        scope = self._single_target_structure_selection_gate(
            run_id, expected_model_family=str(pipeline_result.get("model_type") or ""),
        )
        if scope.get("status") != "READY":
            raise RuntimeError(
                "current target selection is no longer ready: "
                + json.dumps(scope.get("diagnostics") or [], ensure_ascii=False)
            )
        if (
            str(scope.get("structure_inventory_sha256") or "").lower()
            != str(pipeline_result.get("structure_inventory_sha256") or "").lower()
            or str(scope.get("structure_selection_sha256") or "").lower()
            != str(pipeline_result.get("structure_selection_sha256") or "").lower()
        ):
            raise ValueError("Structure Inventory or Selection changed after candidate generation")

        report_values = [
            dict(item) for item in independent_validation_reports
            if isinstance(item, Mapping)
        ]
        if len(report_values) != len(independent_validation_reports):
            raise ValueError("independent validation report array contains a malformed item")
        candidate["independent_validation_reports"] = copy.deepcopy(report_values)

        builder_result_path = pipeline_result.get("structure_generation_result_path")
        if not builder_result_path or not Path(builder_result_path).is_file():
            raise FileNotFoundError("persisted structure generation result is unavailable")
        builder_result = _load_json(builder_result_path)
        builder_candidates = builder_result.get("candidate_structures")
        if not isinstance(builder_candidates, list):
            raise ValueError("persisted candidate structure array is malformed")
        builder_matches = [
            item for item in builder_candidates
            if isinstance(item, dict) and item.get("candidate_id") == candidate_id
        ]
        if len(builder_matches) != 1:
            raise ValueError("candidate is not represented exactly once in the persisted Builder result")
        builder_matches[0]["independent_validation_reports"] = copy.deepcopy(report_values)

        run_info = self.lifecycle.run_info(run_id)
        verified_receipts = []
        pending_candidate_ids = []
        for current in candidates:
            if not isinstance(current, dict):
                raise ValueError("pipeline candidate_results contains a malformed item")
            current_id = str(current.get("candidate_id") or "")
            current_reports = current.get("independent_validation_reports")
            if not isinstance(current_reports, list) or not current_reports:
                pending_candidate_ids.append(current_id)
                continue
            receipt_path_value = current.get("independent_validation_receipt_path")
            if not receipt_path_value:
                receipt_path_value = (
                    root / "model_validation" / ("recipe-" + model_recipe_sha[:16])
                    / current_id / "independent_validation_receipt.json"
                )
            receipt = _build_candidate_validation_receipt(
                project_id=str(run_info["project_id"]),
                project_run_id=run_id,
                run_root=root,
                candidate_id=current_id,
                artifact_id=str(current.get("artifact_id") or ""),
                structure_path=str(current.get("structure_path") or ""),
                structure_sha256=str(current.get("structure_sha256") or ""),
                candidate_sha256=str(current.get("candidate_sha256") or ""),
                builder_request_id=str(current.get("builder_request_id") or ""),
                source_artifact_ids=list(current.get("source_artifact_ids") or []),
                independent_validation_reports=current_reports,
                manifest_sha256=manifest_sha,
                structure_inventory_sha256=str(pipeline_result.get("structure_inventory_sha256") or ""),
                structure_selection_sha256=str(pipeline_result.get("structure_selection_sha256") or ""),
                model_recipe_id=str(pipeline_result.get("model_recipe_id") or ""),
                model_recipe_sha256=model_recipe_sha,
                receipt_path=receipt_path_value,
                model_type=str(pipeline_result.get("model_type") or ""),
            )
            stored_receipt = current.get("independent_validation_receipt")
            if isinstance(stored_receipt, Mapping):
                for field in ("receipt_sha256", "receipt_path", "receipt_file_sha256"):
                    if str(stored_receipt.get(field) or "") != str(receipt.get(field) or ""):
                        raise ValueError(
                            f"previously attached candidate validation receipt changed for {current_id!r}"
                        )
                if (
                    str(current.get("independent_validation_receipt_sha256") or "").lower()
                    != str(receipt.get("receipt_sha256") or "").lower()
                ):
                    raise ValueError(f"stored validation receipt digest changed for {current_id!r}")
            current["independent_validation_receipt"] = receipt
            current["independent_validation_receipt_path"] = receipt["receipt_path"]
            current["independent_validation_receipt_sha256"] = receipt["receipt_sha256"]
            verified_receipts.append({
                "candidate_id": current_id,
                "receipt_path": receipt["receipt_path"],
                "receipt_sha256": receipt["receipt_sha256"],
                "receipt_file_sha256": receipt["receipt_file_sha256"],
            })

        builder_result["candidate_structures"] = [
            dict(item) if not isinstance(item, dict) else item for item in builder_candidates
        ]
        pipeline_result["candidate_results"] = candidates
        if pending_candidate_ids:
            pipeline_result["status"] = "AWAITING_INDEPENDENT_VALIDATION"
            pipeline_result["pending_validation_candidate_ids"] = sorted(pending_candidate_ids)
            pipeline_result["validated_candidate_ids"] = sorted(
                item["candidate_id"] for item in verified_receipts
            )
            _write_json(builder_result_path, builder_result)
            _write_json(pipeline_path, pipeline_result)
            return {
                "status": "INDEPENDENT_VALIDATION_PENDING",
                "project_run_id": run_id,
                "validated_candidate_ids": pipeline_result["validated_candidate_ids"],
                "pending_candidate_ids": sorted(pending_candidate_ids),
                "next_action": "Attach the exact #169 Geometry and Topology reports for each remaining candidate in this Project Run.",
                "workflow_created": False,
                "calculation_plan_created": False,
            }

        # Build and validate the complete review package before advancing any
        # lifecycle stage, so a renderer/package failure leaves MODEL_VALIDATE
        # blocked and the caller can retry without rerunning Builder or registration.
        project_adapter = self._project_adapter_for_run(
            run_id, required_capabilities=("review_package_builder",),
        )
        from .integrations.ase_geometry_preview import render_geometry_preview
        if not callable(render_geometry_preview):
            raise RuntimeError("registered geometry preview renderer is unavailable")
        review_dir = root / "model_review" / ("recipe-" + model_recipe_sha[:16])
        review_candidates = []
        for current in candidates:
            validation = (
                current.get("validation_report")
                if isinstance(current.get("validation_report"), Mapping) else {}
            )
            review_candidates.append({
                "candidate_id": current["candidate_id"],
                "structure_path": current["structure_path"],
                "topology_path": current["topology_path"],
                "artifact": current["artifact_ref"],
                "validation_report": validation,
                "composition": dict(current.get("composition") or {}),
                "formula": validation.get("formula"),
                "atom_count": current.get("atom_count"),
                "charge": validation.get("charge"),
                "multiplicity": validation.get("multiplicity"),
                "coordination": copy.deepcopy(current.get("coordination") or []),
                "differences": [],
            })
        review_path = project_adapter.build_review_package(
            review_candidates, review_dir, preview_renderer=render_geometry_preview,
        )
        review_package = _load_json(review_path)
        if review_package.get("review_status") != "AWAITING_USER_REVIEW":
            raise RuntimeError("candidate review package did not reach AWAITING_USER_REVIEW")

        pipeline_result["status"] = "AWAITING_APPROVAL"
        pipeline_result["candidate_results"] = candidates
        pipeline_result["review_package"] = review_package
        pipeline_result["review_package_path"] = str(review_path)
        pipeline_result["review_status"] = review_package.get("review_status")
        pipeline_result["validation_receipts"] = verified_receipts
        _write_json(builder_result_path, builder_result)
        _write_json(pipeline_path, pipeline_result)

        self.lifecycle.transition(
            run_id, "MODEL_VALIDATE", "COMPLETED",
            outputs={
                "candidate_ids": [str(item.get("candidate_id")) for item in candidates],
                "validation_receipts": verified_receipts,
                "required_validators": (
                    ["validate_coordination_complex_build"]
                    if str(pipeline_result.get("model_type") or "").upper() == "COORDINATION_COMPLEX"
                    else ["validate_candidate_geometry", "validate_candidate_topology"]
                ),
                "pipeline_result": str(pipeline_path),
            },
        )
        self.lifecycle.transition(
            run_id, "MODEL_REVIEW", "COMPLETED",
            outputs={
                "review_package_path": str(review_path),
                "review_status": review_package.get("review_status"),
                "candidate_ids": [str(item.get("candidate_id")) for item in candidates],
                "validation_receipts": verified_receipts,
            },
        )
        selected_candidate_id = candidate_id
        self.lifecycle.transition(
            run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL",
            outputs={
                "pipeline_result": str(pipeline_path),
                "candidate_ids": [str(item.get("candidate_id")) for item in candidates],
                "candidate_id": selected_candidate_id,
                "review_package_path": str(review_path),
                "review_package": review_package,
                "planning_mode": "scientific_planning_core",
                "model_recipe_sha256": model_recipe_sha,
                "data_analysis_project_root": str(
                    pipeline_result.get("data_analysis_project_root") or (root / "model_candidates")
                ),
                "validation_receipts": verified_receipts,
            },
        )
        self.store.event(run_id, None, "INDEPENDENT_MODEL_VALIDATION_COMPLETED", {
            "candidate_ids": [str(item.get("candidate_id")) for item in candidates],
            "validation_receipts": verified_receipts,
            "review_package_path": str(review_path),
        })
        return {
            "status": "AWAITING_APPROVAL",
            "project_run_id": run_id,
            "candidate_id": selected_candidate_id,
            "validation_receipts": verified_receipts,
            "review_package_path": str(review_path),
            "next_action": "The same Project Run is now awaiting explicit model approval. Supply the approver, rationale and EvidenceRef IDs from this Run.",
            "workflow_created": False,
            "calculation_plan_created": False,
        }

    def _validated_candidate_approval_context(
        self, run_id: str, pipeline_result: Mapping[str, Any],
        candidate: Mapping[str, Any], *,
        approver: str, rationale: str, evidence_ids: Sequence[str],
    ) -> tuple[dict, dict]:
        """Re-verify current same-Run scientific evidence before approval/freeze."""
        from .scientific_planning.bundle import canonical_sha256

        if not str(approver or "").strip() or not str(rationale or "").strip():
            raise ValueError("explicit model approval requires approver and rationale")
        selected_evidence_ids = sorted({str(value).strip() for value in evidence_ids if str(value).strip()})
        if not selected_evidence_ids:
            raise ValueError("explicit model approval requires at least one EvidenceRef from this Project Run")

        root = self._run_root(run_id).resolve(strict=True)
        run_info = self.lifecycle.run_info(run_id)
        project_id = str(run_info.get("project_id") or "")
        if not project_id:
            raise ValueError("Project Run has no project_id")
        if str(pipeline_result.get("project_run_id") or run_id) != run_id:
            raise ValueError("candidate pipeline result belongs to a different Project Run")

        manifest_path = root / "manifest.json"
        manifest_sha = _sha256(manifest_path).lower()
        receipt_seed = candidate.get("independent_validation_receipt")
        if not isinstance(receipt_seed, Mapping):
            raise ValueError("candidate has no same-Run independent validation receipt")
        expected_manifest_sha = str(receipt_seed.get("manifest_sha256") or "").lower()
        if manifest_sha != expected_manifest_sha:
            raise ValueError("Project Manifest changed after independent validation; approval is stale")

        generate_stage = self.lifecycle.stage(run_id, "MODEL_GENERATE")
        candidate_target_id = str(candidate.get("target_id") or pipeline_result.get("target_id") or "").strip()
        target_recipe = (
            (pipeline_result.get("target_recipes") or {}).get(candidate_target_id)
            if isinstance(pipeline_result.get("target_recipes"), Mapping) and candidate_target_id else None
        )
        model_recipe_path_value = (
            candidate.get("model_recipe_path")
            or (target_recipe.get("model_recipe_path") if isinstance(target_recipe, Mapping) else None)
            or generate_stage.get("outputs", {}).get("model_recipe_path")
        )
        model_recipe_sha = str(
            candidate.get("model_recipe_sha256")
            or (target_recipe.get("model_recipe_sha256") if isinstance(target_recipe, Mapping) else None)
            or pipeline_result.get("model_recipe_sha256") or ""
        ).lower()
        if not model_recipe_path_value or not Path(model_recipe_path_value).is_file():
            raise ValueError("ModelRecipe bytes changed or are unavailable; approval is stale")
        # Persisted planning objects are pretty-printed, so their raw file SHA
        # differs from the sealed object digest. Recompute the sealed digest
        # from the document body whenever the file declares one and require it
        # to match the declaration; a metadata field alone is never trusted.
        # Legacy unsealed recipe documents remain pinned by their exact file
        # bytes, which is the identity they were approved against.
        from .scientific_planning.bundle import canonical_sha256
        try:
            recipe_raw = Path(model_recipe_path_value).read_bytes()
            recipe_document = json.loads(recipe_raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("ModelRecipe bytes changed or are unavailable; approval is stale") from exc
        if not isinstance(recipe_document, dict):
            raise ValueError("ModelRecipe bytes changed or are unavailable; approval is stale")
        raw_file_sha = hashlib.sha256(recipe_raw).hexdigest()
        metadata = recipe_document.get("planning_metadata")
        if isinstance(metadata, Mapping):
            recipe_object_sha = canonical_sha256({
                key: value for key, value in recipe_document.items()
                if key != "planning_metadata"
            })
            declared_object_sha = str(metadata.get("object_sha256") or "").lower()
            if recipe_object_sha != declared_object_sha:
                raise ValueError("ModelRecipe bytes changed or are unavailable; approval is stale")
            accepted_shas = {raw_file_sha, recipe_object_sha}
        else:
            accepted_shas = {raw_file_sha}
        if model_recipe_sha not in accepted_shas:
            raise ValueError("ModelRecipe bytes changed or are unavailable; approval is stale")
        if str(receipt_seed.get("model_recipe_sha256") or "").lower() != model_recipe_sha:
            raise ValueError("independent validation receipt is not bound to the current ModelRecipe")

        scope = self._single_target_structure_selection_gate(
            run_id,
            expected_model_family=str(candidate.get("model_type") or pipeline_result.get("model_type") or ""),
            target_id=candidate_target_id or None,
            model_recipe=recipe_document,
        )
        if scope.get("status") != "READY":
            raise RuntimeError(
                "current target selection is not READY: "
                + json.dumps(scope.get("diagnostics") or [], ensure_ascii=False)
            )
        inventory_sha = str(scope.get("structure_inventory_sha256") or "").lower()
        selection_sha = str(scope.get("structure_selection_sha256") or "").lower()
        if (inventory_sha != str(receipt_seed.get("structure_inventory_sha256") or "").lower()
                or selection_sha != str(receipt_seed.get("structure_selection_sha256") or "").lower()):
            raise ValueError("Structure Inventory or Selection changed after independent validation; approval is stale")

        planning_path_value = (
            candidate.get("manifest_planning_input_path")
            or (target_recipe.get("manifest_planning_input_path") if isinstance(target_recipe, Mapping) else None)
            or pipeline_result.get("manifest_planning_input_path")
        )
        planning_sha = str(
            candidate.get("manifest_planning_input_sha256")
            or (target_recipe.get("manifest_planning_input_sha256") if isinstance(target_recipe, Mapping) else None)
            or pipeline_result.get("manifest_planning_input_sha256") or ""
        ).lower()
        planning_file_sha = str(
            candidate.get("manifest_planning_input_file_sha256")
            or (target_recipe.get("manifest_planning_input_file_sha256") if isinstance(target_recipe, Mapping) else None)
            or ""
        ).lower()
        if not planning_path_value:
            raise ValueError("same-Run Manifest Planning Input path is missing")
        raw_planning_path = Path(str(planning_path_value)).expanduser()
        if raw_planning_path.is_symlink():
            raise ValueError("Manifest Planning Input must not be a symlink")
        planning_path = raw_planning_path.resolve(strict=True)
        try:
            planning_path.relative_to(root)
        except ValueError as exc:
            raise ValueError("Manifest Planning Input is outside this Project Run") from exc
        planning_file_digest = _sha256(planning_path).lower()
        if planning_file_sha and planning_file_digest != planning_file_sha:
            raise ValueError("Manifest Planning Input bytes changed after candidate generation")
        planning_input = _load_json_mapping(planning_path, label="same-Run Manifest Planning Input")
        # Both digest forms exist in retained same-Run receipts: current
        # Manifest-first runs carry canonical JSON SHA plus a separate file SHA;
        # earlier single-target receipts used the exact file SHA in this field.
        # Accept either only when it matches the bytes read from this exact path.
        canonical_planning_digest = canonical_sha256(planning_input).lower()
        if planning_sha not in {canonical_planning_digest, planning_file_digest}:
            raise ValueError("Manifest Planning Input canonical/file SHA-256 changed after candidate generation")
        planning_run_id = str(planning_input.get("project_run_id") or "")
        if not planning_run_id and isinstance(planning_input.get("project"), dict):
            planning_run_id = str(planning_input["project"].get("project_run_id") or "")
        if planning_run_id != run_id:
            raise ValueError("Manifest Planning Input belongs to a different Project Run")
        if candidate_target_id and str((planning_input.get("project") or {}).get("target_id") or "") != candidate_target_id:
            raise ValueError("Manifest Planning Input target_id differs from the explicitly selected candidate target_id")
        raw_refs = planning_input.get("evidence_refs")
        if not isinstance(raw_refs, list):
            raise ValueError("same-Run Manifest Planning Input has no EvidenceRef array")
        refs_by_id = {
            str(item.get("evidence_id")): dict(item)
            for item in raw_refs
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
        missing_ids = sorted(set(selected_evidence_ids) - set(refs_by_id))
        if missing_ids:
            raise ValueError(
                "approval Evidence IDs are not present in this Run's Manifest Planning Input: "
                + ", ".join(missing_ids)
            )
        selected_refs = [refs_by_id[evidence_id] for evidence_id in selected_evidence_ids]
        planning_provenance = planning_input.get("provenance") or {}
        if (
            str(planning_provenance.get("manifest_sha256") or "").lower() != manifest_sha
            or str(planning_provenance.get("structure_inventory_sha256") or "").lower() != inventory_sha
            or str(planning_provenance.get("structure_selection_sha256") or "").lower() != selection_sha
        ):
            raise ValueError("Manifest Planning Input parent SHA lineage differs from the approved candidate")
        evidence_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        expected_source_type = str(evidence_stage.get("outputs", {}).get("evidence_review_source_type") or (
            "owner_intake" if isinstance(self.lifecycle.manifest(run_id).get("intake_source"), Mapping) else "document"
        ))
        expected_source_sha = str(evidence_stage.get("outputs", {}).get("evidence_review_source_sha256") or "").lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_source_sha):
            raise ValueError("same-Run Evidence Review has no retained source SHA-256")
        for ref in selected_refs:
            if (not ref.get("source_sha256") or not ref.get("source_type")
                    or str(ref.get("source_type")) != expected_source_type
                    or str(ref.get("source_sha256")).lower() != expected_source_sha):
                raise ValueError("approval EvidenceRef does not bind the exact same-Run retained source type/SHA-256")

        artifact_ref = candidate.get("artifact_ref")
        if not isinstance(artifact_ref, Mapping):
            raise ValueError("candidate Data_analysis ArtifactRef is missing")
        artifact_id = str(candidate.get("artifact_id") or "")
        structure_sha = str(candidate.get("structure_sha256") or "").lower()
        if (not artifact_id or artifact_ref.get("artifact_id") != artifact_id
                or str(artifact_ref.get("sha256") or "").lower() != structure_sha
                or artifact_ref.get("source_system") != "Data_analysis"
                or artifact_ref.get("verified") is not True):
            raise ValueError("candidate Data_analysis ArtifactRef is not bound to the exact candidate structure SHA")
        raw_structure_path = Path(str(candidate.get("structure_path") or "")).expanduser()
        if raw_structure_path.is_symlink():
            raise ValueError("candidate structure Artifact must not be a symlink")
        structure_path = raw_structure_path.resolve(strict=True)
        if not structure_path.is_file() or _sha256(structure_path).lower() != structure_sha:
            raise ValueError("candidate structure Artifact bytes changed before model approval")

        report_receipts = candidate.get("independent_validation_reports")
        if not isinstance(report_receipts, list):
            raise ValueError("candidate independent_validation_reports array is missing")
        receipt_path = Path(str(
            candidate.get("independent_validation_receipt_path") or (
                root / "model_validation" / ("recipe-" + model_recipe_sha[:16])
                / str(candidate.get("candidate_id") or "") / "independent_validation_receipt.json"
            )
        )).expanduser()
        receipt = _build_candidate_validation_receipt(
            project_id=project_id,
            project_run_id=run_id,
            run_root=root,
            candidate_id=str(candidate.get("candidate_id") or ""),
            artifact_id=artifact_id,
            structure_path=structure_path,
            structure_sha256=structure_sha,
            candidate_sha256=str(candidate.get("candidate_sha256") or ""),
            builder_request_id=str(candidate.get("builder_request_id") or ""),
            source_artifact_ids=list(candidate.get("source_artifact_ids") or []),
            independent_validation_reports=report_receipts,
            manifest_sha256=manifest_sha,
            structure_inventory_sha256=inventory_sha,
            structure_selection_sha256=selection_sha,
            model_recipe_id=str(
                candidate.get("model_recipe_id")
                or (target_recipe.get("model_recipe_id") if isinstance(target_recipe, Mapping) else None)
                or pipeline_result.get("model_recipe_id") or ""
            ),
            model_recipe_sha256=model_recipe_sha,
            receipt_path=receipt_path,
            target_id=candidate_target_id or None,
            model_type=str(pipeline_result.get("model_type") or ""),
        )
        if (str(candidate.get("independent_validation_receipt_sha256") or "").lower()
                != str(receipt.get("receipt_sha256") or "").lower()
                or str(candidate.get("independent_validation_receipt_path") or "") != str(receipt.get("receipt_path") or "")
                or str(receipt_seed.get("receipt_sha256") or "").lower() != str(receipt.get("receipt_sha256") or "").lower()):
            raise ValueError("candidate's persisted independent validation receipt is stale or has changed")

        review_path_value = pipeline_result.get("review_package_path")
        raw_review_path = Path(str(review_path_value)).expanduser() if review_path_value else None
        if raw_review_path is not None and raw_review_path.is_symlink():
            raise ValueError("candidate Review package must not be a symlink")
        review_path = raw_review_path.resolve(strict=True) if raw_review_path else None
        if review_path is None or not review_path.is_file():
            raise FileNotFoundError("same-Run candidate Review package is unavailable")
        try:
            review_path.relative_to(root)
        except ValueError as exc:
            raise ValueError("candidate Review package is outside this Project Run") from exc
        review_package = _load_json_mapping(review_path, label="candidate Review package")
        if review_package.get("review_status") != "AWAITING_USER_REVIEW":
            raise ValueError("candidate Review package is not awaiting explicit user review")

        source_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        source_type = str(source_stage.get("outputs", {}).get("evidence_review_source_type") or (
            "owner_intake" if isinstance(self.lifecycle.manifest(run_id).get("intake_source"), Mapping) else "document"
        ))
        context = {
            "schema_version": "ProjectModelApprovalContext/1.0.0",
            "project_id": project_id,
            "project_run_id": run_id,
            "candidate_id": str(candidate.get("candidate_id") or ""),
            "target_id": candidate_target_id or None,
            "artifact_id": artifact_id,
            "candidate_artifact_sha256": structure_sha,
            "source_type": source_type,
            "manifest_sha256": manifest_sha,
            "manifest_planning_input_sha256": planning_sha,
            "structure_inventory_sha256": inventory_sha,
            "structure_selection_sha256": selection_sha,
            "model_recipe_id": str(
                candidate.get("model_recipe_id")
                or (target_recipe.get("model_recipe_id") if isinstance(target_recipe, Mapping) else None)
                or pipeline_result.get("model_recipe_id") or ""
            ),
            "model_recipe_sha256": model_recipe_sha,
            "validation_receipt_path": receipt["receipt_path"],
            "validation_receipt_sha256": receipt["receipt_sha256"],
            "validation_receipt_file_sha256": receipt["receipt_file_sha256"],
            "review_package_path": str(review_path),
            "review_package_sha256": _sha256(review_path),
            "evidence_ids": selected_evidence_ids,
            "evidence_refs": selected_refs,
            "approver": str(approver).strip(),
            "rationale": str(rationale).strip(),
            "decision": "APPROVED",
        }
        context["context_sha256"] = canonical_sha256(context)
        return context, receipt

    def approve_model(self, run_id: str, *, candidate_id: str, approver: str,
                      approved: bool, rationale: str | None = None,
                      evidence_ids: Sequence[str] | None = None,
                      approval_record_path: str | Path | None = None) -> dict:
        if approved is not True:
            raise ValueError("only an explicit affirmative approval is supported; no implicit approval")
        stage = self.lifecycle.stage(run_id, "MODEL_APPROVAL")
        if stage["status"] != "AWAITING_APPROVAL":
            raise RuntimeError("project is not awaiting explicit model approval")
        result_path = Path(stage["outputs"]["pipeline_result"])
        pipeline_result = _load_json(result_path)
        record_path = Path(approval_record_path) if approval_record_path else self._run_root(run_id) / "approval" / "approval_record.json"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        # The stricter receipt-backed approval route is for the Manifest-first
        # ProjectLifecycle flow only. Legacy Scientific Planning and DOCX/ModelSpec
        # approvals retain their established compatibility path.
        if (pipeline_result.get("planning_mode") == "scientific_planning_core"
                and pipeline_result.get("review_status") == "AWAITING_USER_REVIEW"
                and (pipeline_result.get("manifest_planning_input_path")
                     or pipeline_result.get("target_recipes"))):
            project_adapter = self._project_adapter_for_run(
                run_id, required_capabilities=("approval_record_creation",),
            )
            candidate = next((item for item in pipeline_result.get("candidate_results", [])
                              if item.get("candidate_id") == candidate_id), None)
            if candidate is None:
                raise KeyError(f"unknown Planning Core model candidate {candidate_id!r}")
            if _stage_status(self.lifecycle, run_id, "MODEL_VALIDATE") != "COMPLETED":
                raise RuntimeError("model approval requires completed independent model-structure validation")
            if _stage_status(self.lifecycle, run_id, "MODEL_REVIEW") != "COMPLETED":
                raise RuntimeError("model approval requires a completed target-scoped Review package")
            context, receipt = self._validated_candidate_approval_context(
                run_id, pipeline_result, candidate,
                approver=approver,
                rationale=rationale or "",
                evidence_ids=evidence_ids or [],
            )
            context_path = self._run_root(run_id) / "approval" / f"model_approval_context_{candidate_id}.json"
            context_path.parent.mkdir(parents=True, exist_ok=True)
            context_payload = json.dumps(context, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
            if context_path.exists():
                if context_path.is_symlink() or context_path.read_text(encoding="utf-8") != context_payload:
                    raise FileExistsError("same-Run model approval context already exists with different content")
            else:
                context_path.write_text(context_payload, encoding="utf-8")
                context_path.chmod(0o444)
            validation_envelope = {
                "status": "PASS",
                "structure_sha256": str(candidate["structure_sha256"]).lower(),
                "validation_receipt_sha256": receipt["receipt_sha256"],
                "approval_context_sha256": context["context_sha256"],
                "approval_context": context,
                "validator_reports": list(receipt["validator_reports"]),
            }
            record = project_adapter.create_approval_record(
                record_path, approver=approver, candidate_id=candidate_id,
                artifact_ref=candidate["artifact_ref"], structure_path=candidate["structure_path"],
                validation_report=validation_envelope, approved=True,
            )
            self.lifecycle.freeze_approval(
                run_id,
                record,
                additional_outputs={
                    "approval_record": str(record_path),
                    "approval_record_sha256": _sha256(record_path),
                    "approval_context_path": str(context_path),
                    "approval_context_file_sha256": _sha256(context_path),
                    "approval_context_sha256": context["context_sha256"],
                    "validation_receipt_path": receipt["receipt_path"],
                    "validation_receipt_sha256": receipt["receipt_sha256"],
                    "validation_receipt_file_sha256": receipt["receipt_file_sha256"],
                    "evidence_ids": context["evidence_ids"],
                    "approver": context["approver"],
                    "rationale": context["rationale"],
                },
            )
            candidate["approval_context_path"] = str(context_path)
            candidate["approval_context_sha256"] = context["context_sha256"]
            pipeline_result["candidate_results"] = [
                dict(item) if item.get("candidate_id") != candidate_id else candidate
                for item in pipeline_result.get("candidate_results", [])
            ]
            _write_json(result_path, pipeline_result)
            self.store.event(run_id, None, "MODEL_ARTIFACT_FROZEN_WITH_VALIDATION_RECEIPT", {
                "candidate_id": candidate_id,
                "artifact_id": record["artifact_id"],
                "structure_sha256": record["structure_sha256"],
                "validation_receipt_sha256": receipt["receipt_sha256"],
                "approval_context_sha256": context["context_sha256"],
                "approval_record_sha256": _sha256(record_path),
            })
            return record

        if pipeline_result.get("planning_mode") == "scientific_planning_core":
            # Historical Planning Core runs predate the Manifest-first
            # EvidenceRef/independent-receipt contract. Preserve their original
            # explicit approval record path; do not silently route them through
            # the legacy registrations-based approve_candidate helper.
            project_adapter = self._project_adapter_for_run(
                run_id, required_capabilities=("approval_record_creation",),
            )
            candidate = next((
                item for item in pipeline_result.get("candidate_results", [])
                if item.get("candidate_id") == candidate_id
            ), None)
            if candidate is None:
                raise KeyError(f"unknown Planning Core model candidate {candidate_id!r}")
            record = project_adapter.create_approval_record(
                record_path,
                approver=approver,
                candidate_id=candidate_id,
                artifact_ref=candidate["artifact_ref"],
                structure_path=candidate["structure_path"],
                validation_report=candidate["validation_report"],
                approved=True,
            )
            self.lifecycle.freeze_approval(
                run_id,
                record,
                additional_outputs={
                    "approval_record": str(record_path),
                    "approval_record_sha256": _sha256(record_path),
                },
            )
            return record

        project_adapter = self._project_adapter_for_run(
            run_id, required_capabilities=("legacy_candidate_approval",),
        )
        record = project_adapter.approve_candidate(
            pipeline_result, candidate_id, approver=approver,
            approval_record_path=record_path, lifecycle=self.lifecycle,
            project_run_id=run_id, approved=True,
        )
        self.lifecycle.transition(run_id, "MODEL_ARTIFACT_FREEZE", "COMPLETED",
                                   outputs={"approval_record": str(record_path),
                                            "approval_record_sha256": _sha256(record_path),
                                            "artifact_id": record["artifact_id"],
                                            "structure_sha256": record["structure_sha256"]})
        return record

    def _bind_approved_calculation_plan(self, run_id: str, raw_plan: Mapping[str, Any],
                                        approval: Mapping[str, Any]) -> CalculationPlan:
        if not isinstance(raw_plan, Mapping):
            raise ValueError("CalculationPlan input must be a JSON object")
        bound = dict(raw_plan)
        structure = dict(bound.get("structure") or {})
        structure.pop("path", None)
        structure["artifact_id"] = approval["artifact_id"]
        structure["sha256"] = approval["structure_sha256"]
        bound["structure"] = structure
        return compile_confirmed_manifest(self.lifecycle.manifest(run_id), bound)

    def _approved_model_inputs(self, run_id: str, data_analysis_api, data_analysis_project_root=None):
        approval_stage = self.lifecycle.stage(run_id, "MODEL_APPROVAL")
        freeze_stage = self.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")
        if approval_stage["status"] != "COMPLETED" or freeze_stage["status"] != "COMPLETED":
            raise RuntimeError("CP2K input preparation requires explicit model approval and a frozen model Artifact")
        candidate_id = str(approval_stage["outputs"].get("candidate_id") or "")
        if not candidate_id:
            raise ValueError("completed model approval has no candidate_id")
        approval = self.lifecycle.approval(run_id, candidate_id)
        project_adapter = self._project_adapter_for_run(
            run_id,
            required_capabilities=("approval_record_integrity", "approved_structure_verification"),
        )
        if not project_adapter.verify_approval_record_integrity(approval):
            raise ValueError("approved model record integrity is invalid")
        if approval.get("approval_status") != "APPROVED":
            raise RuntimeError("model Artifact is not explicitly APPROVED")
        pipeline_result_path = approval_stage["outputs"].get("pipeline_result")
        if not pipeline_result_path or not Path(pipeline_result_path).is_file():
            raise FileNotFoundError("approved model pipeline result is unavailable")
        pipeline_result = _load_json(pipeline_result_path)
        candidate = next(
            (item for item in pipeline_result.get("candidate_results", [])
             if item.get("candidate_id") == candidate_id),
            None,
        )
        if not isinstance(candidate, Mapping):
            raise ValueError("approved candidate is absent from the persisted model pipeline result")

        # Freeze is valid only while the exact approval context and independent
        # validation receipt remain byte-identical to what the owner approved.
        context_path_value = freeze_stage["outputs"].get("approval_context_path")
        if context_path_value:
            context_file_sha = str(freeze_stage["outputs"].get("approval_context_file_sha256") or "").lower()
            raw_context_path = Path(context_path_value).expanduser()
            if raw_context_path.is_symlink():
                raise ValueError("immutable model approval context must not be a symlink")
            context_path = raw_context_path.resolve(strict=True)
            if not context_path.is_file() or _sha256(context_path).lower() != context_file_sha:
                raise ValueError("immutable model approval context file changed after freeze")
            context = _load_json_mapping(context_path, label="Project Model Approval Context")
            from .scientific_planning.bundle import canonical_sha256
            context_body = dict(context)
            context_sha = str(context_body.pop("context_sha256", "")).lower()
            if canonical_sha256(context_body).lower() != context_sha:
                raise ValueError("Project Model Approval Context content SHA-256 is invalid")
            if (context.get("schema_version") != "ProjectModelApprovalContext/1.0.0"
                    or context.get("project_run_id") != run_id
                    or context.get("project_id") != str(self.lifecycle.run_info(run_id).get("project_id") or "")
                    or context.get("candidate_id") != candidate_id
                    or context.get("artifact_id") != str(approval.get("artifact_id") or "")
                    or str(context.get("candidate_artifact_sha256") or "").lower() != str(approval.get("structure_sha256") or "").lower()
                    or context_sha != str(freeze_stage["outputs"].get("approval_context_sha256") or "").lower()):
                raise ValueError("frozen model approval context is not bound to this Project Run/candidate/Artifact")
            if (str(freeze_stage["outputs"].get("validation_receipt_sha256") or "").lower()
                    != str(context.get("validation_receipt_sha256") or "").lower()
                    or str(context.get("validation_receipt_path") or "") != str(freeze_stage["outputs"].get("validation_receipt_path") or "")):
                raise ValueError("frozen validation receipt reference differs from the approved context")

            current_context, current_receipt = self._validated_candidate_approval_context(
                run_id, pipeline_result, candidate,
                approver=str(context.get("approver") or ""),
                rationale=str(context.get("rationale") or ""),
                evidence_ids=list(context.get("evidence_ids") or []),
            )
            if (current_context.get("context_sha256") != context_sha
                    or current_receipt.get("receipt_sha256") != context.get("validation_receipt_sha256")):
                raise ValueError("current Run evidence, Selection, ModelRecipe or validator report differs from frozen approval context")

            validation_envelope = {
                "status": "PASS",
                "structure_sha256": str(candidate.get("structure_sha256") or "").lower(),
                "validation_receipt_sha256": current_receipt["receipt_sha256"],
                "approval_context_sha256": context_sha,
                "approval_context": current_context,
                "validator_reports": list(current_receipt["validator_reports"]),
            }
            expected_validation_report_sha = hashlib.sha256(
                json.dumps(dict(validation_envelope), sort_keys=True).encode("utf-8")
            ).hexdigest()
            if str(approval.get("validation_report_sha256") or "").lower() != expected_validation_report_sha:
                raise ValueError("immutable approval record does not pin the current validation/approval context")

            approval_record_path = freeze_stage["outputs"].get("approval_record")
            approval_record_file_sha = str(freeze_stage["outputs"].get("approval_record_sha256") or "").lower()
            if not approval_record_path or _sha256(approval_record_path).lower() != approval_record_file_sha:
                raise ValueError("immutable approval record file changed after freeze")


        structure_path = Path(candidate.get("structure_path") or "").resolve(strict=True)
        if not project_adapter.verify_approval_record(approval, structure_path):
            raise ValueError("approved structure bytes differ from the frozen approval SHA-256")
        artifact_id = str(approval.get("artifact_id") or "")
        artifact_sha = str(approval.get("structure_sha256") or "").lower()
        artifact_ref = approval.get("artifact_ref") or {}
        if (not artifact_id or artifact_ref.get("artifact_id") != artifact_id
                or str(artifact_ref.get("sha256") or "").lower() != artifact_sha
                or artifact_ref.get("verified") is not True
                or artifact_ref.get("source_system") != "Data_analysis"):
            raise ValueError("approval record does not bind the exact verified Data_analysis structure Artifact")
        if not callable(getattr(data_analysis_api, "resolve_artifact_path", None)):
            raise ValueError("Data_analysis resolve_artifact_path API is required")
        run_root = self._run_root(run_id)
        configured_artifact_root = (
            data_analysis_project_root
            or approval_stage["outputs"].get("data_analysis_project_root")
        )
        artifact_root = Path(configured_artifact_root).expanduser().resolve() if configured_artifact_root else (
            run_root / "model_candidates"
        )
        if not artifact_root.is_dir():
            raise NotADirectoryError(f"Data_analysis Artifact project root is not a directory: {artifact_root}")
        resolved = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), artifact_id)).resolve(strict=True)
        if not resolved.is_file() or _sha256(resolved).lower() != artifact_sha:
            raise ValueError("Data_analysis resolver did not return the exact approved structure Artifact bytes")
        if _sha256(structure_path).lower() != artifact_sha:
            raise ValueError("candidate structure bytes changed after explicit approval")
        return approval, candidate, resolved, artifact_root

    def input_generation_tier_options(
        self, run_id: str, *, data_analysis_api,
        data_analysis_project_root: str | Path | None = None,
        comparison_group: str | Mapping[str, Any] | None = None,
        group_policy: Mapping[str, Any] | None = None,
        resources: Mapping[str, Any] | None = None,
        spin_branch_id: str | None = None,
    ) -> dict:
        """Return structure- and frozen-Plan-derived CP2K tier proposals without generating input."""
        for stage_name in ("MODEL_APPROVAL", "MODEL_ARTIFACT_FREEZE", "CALCULATION_PLAN"):
            if _stage_status(self.lifecycle, run_id, stage_name) != "COMPLETED":
                raise RuntimeError("input-generation options require completed " + stage_name)
        execution_stage = self.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")
        if execution_stage["status"] != "PENDING" or execution_stage["outputs"].get("workflow_run_id"):
            raise RuntimeError("input-generation options are available only before Workflow Execution")
        outputs = self.lifecycle.stage(run_id, "CALCULATION_PLAN")["outputs"]
        plan_path = Path(outputs.get("plan_path") or "").resolve(strict=True)
        if _sha256(plan_path).lower() != str(outputs.get("plan_file_sha256") or "").lower():
            raise ValueError("on-disk CalculationPlan SHA-256 differs from its frozen lifecycle record")
        plan = CalculationPlan.from_mapping(_load_json(plan_path))
        plan.require_valid()
        if plan.plan_id != outputs.get("plan_id") or plan.sha256 != outputs.get("plan_sha256"):
            raise ValueError("on-disk CalculationPlan differs from the lifecycle-frozen Plan")
        _approval, candidate, structure_path, _artifact_root = self._approved_model_inputs(
            run_id, data_analysis_api, data_analysis_project_root
        )
        target_id = str(candidate.get("target_id") or "").strip() or None
        root_stages = [
            item for item in plan.calculations
            if item.get("operation") in {
                "cp2k.geo_opt", "cp2k.energy", "cp2k.vibrational_analysis",
            } and not item.get("depends_on", item.get("dependencies", []))
        ]
        geo_stages = [
            item for item in plan.calculations
            if item.get("operation") == "cp2k.geo_opt"
        ]
        plan_metadata = getattr(plan, "metadata", {}) or {}
        if not isinstance(plan_metadata, Mapping):
            plan_metadata = {}
        spin_contract = plan_metadata.get("spin_branch_contract")
        if spin_branch_id is None and len(geo_stages) > 1:
            if not isinstance(spin_contract, Mapping):
                raise ValueError("multiple cp2k.geo_opt stages require the frozen Owner spin_branch_contract")
            first_branch = next(iter(spin_contract.get("branches") or []), None)
            if not isinstance(first_branch, Mapping):
                raise ValueError("spin_branch_contract has no branch for input-generation tier preview")
            spin_branch_id = str(first_branch.get("spin_branch_id") or "")
        if spin_branch_id is not None:
            selected = [
                item for item in geo_stages
                if str(item.get("spin_branch_id") or "") == str(spin_branch_id)
            ]
            if len(selected) != 1 or not isinstance(spin_contract, Mapping):
                raise ValueError("spin_branch_id must resolve to one frozen CP2K tier-preview stage")
            calculation = selected[0]
            if calculation.get("adsorption_cycle_id") != spin_contract.get("cycle_id"):
                raise ValueError("selected tier preview stage is not bound to the frozen adsorption cycle")
        elif len(root_stages) == 1:
            calculation = root_stages[0]
        elif len(geo_stages) == 1:
            calculation = geo_stages[0]
        else:
            raise ValueError("CP2K tier preview requires one initial executable stage or an Owner spin_branch_id")
        method = dict(plan.method)
        overrides = calculation.get("method_overrides")
        if isinstance(overrides, Mapping):
            for key, value in overrides.items():
                if key == "scf" and isinstance(value, Mapping):
                    method["scf"] = {**dict(method.get("scf") or {}), **dict(value)}
                elif key == "smearing":
                    method["smearing_enabled"] = bool(value)
                elif key in {
                    "charge", "multiplicity", "uks", "open_shell", "is_metal",
                    "band_gap_ev", "strict_diagonalization", "added_mos",
                }:
                    method[key] = deepcopy(value)
                else:
                    raise ValueError(f"unsupported CP2K tier stage method override: {key}")
        scf = method.get("scf")
        if not isinstance(scf, Mapping):
            raise ValueError("CalculationPlan method.scf must explicitly define method, eps_scf and max_scf")
        try:
            from ase.io import read as ase_read
        except ImportError as exc:
            raise RuntimeError("ASE is required to inspect the approved structure for CP2K tier comparison") from exc
        atoms = ase_read(str(structure_path), index=0)
        symbols = list(atoms.get_chemical_symbols())
        positions = atoms.get_positions().tolist()
        optimization = method.get("optimization")
        if not isinstance(optimization, Mapping):
            optimization = calculation.get("optimization")
        if not isinstance(optimization, Mapping):
            optimization = {}
        from .input_generation_tiers import build_input_generation_tiers
        tier_context = {
            "atom_count": len(symbols),
            "elements": symbols,
            "target_id": target_id,
            "boundary_conditions": str(method["cell_periodicity"]),
            "center_coordinates": bool(method["center_coordinates"]),
            "system_type": str(method.get("system_type") or plan.structure.get("system_type") or ""),
            "cell": dict(plan.structure.get("cell") or {}),
            "positions": positions,
            "charge": method.get("charge", 0),
            "multiplicity": method.get("multiplicity", 1),
            "is_metal": method.get("is_metal"),
            "base_parameters": {
                "operation": str(calculation.get("operation") or "cp2k.geo_opt"),
                "cutoff_ry": method["cutoff_ry"],
                "rel_cutoff_ry": method["rel_cutoff_ry"],
                "scf": dict(scf),
                "smearing": deepcopy(method.get("smearing")),
                "poisson_solver": method.get("poisson_solver"),
                "poisson_periodicity": method.get("poisson_periodicity"),
                "max_opt_steps": optimization.get(
                    "max_opt_steps",
                    optimization.get("max_steps", calculation.get("max_opt_steps", calculation.get("max_steps"))),
                ),
                "max_force_hartree_per_bohr": optimization.get(
                    "max_force_hartree_per_bohr",
                    optimization.get("max_force", calculation.get("max_force_hartree_per_bohr")),
                ),
            },
        }
        comparison_group = comparison_group or plan_metadata.get("comparison_group")
        group_policy = group_policy or plan_metadata.get("cp2k_comparison_group_policy")
        resources = resources or plan_metadata.get("resources") or method.get("resources") or {}
        result = build_input_generation_tiers(
            tier_context,
            comparison_group=comparison_group,
            group_policy=group_policy,
            resources=resources,
        )
        if isinstance(spin_contract, Mapping) and spin_branch_id is not None:
            result["spin_cycle_contract"] = deepcopy(dict(spin_contract))
            result["spin_branch_id_for_tier_preview"] = str(spin_branch_id)
            result["tier_selection_applies_to_branches"] = [
                str(item.get("spin_branch_id"))
                for item in spin_contract.get("branches", [])
                if isinstance(item, Mapping)
            ]
        return result

    def freeze_calculation_plan(self, run_id: str, raw_plan: Mapping[str, Any]) -> dict:
        """Validate and freeze a CalculationPlan without creating a Workflow Run."""
        if _stage_status(self.lifecycle, run_id, "MODEL_APPROVAL") != "COMPLETED":
            raise RuntimeError("CalculationPlan freeze requires completed explicit model approval")
        if _stage_status(self.lifecycle, run_id, "MODEL_ARTIFACT_FREEZE") != "COMPLETED":
            raise RuntimeError("CalculationPlan freeze requires a frozen approved structure Artifact")
        approval = self.lifecycle.approval(
            run_id, str(self.lifecycle.stage(run_id, "MODEL_APPROVAL")["outputs"].get("candidate_id") or "")
        )
        project_adapter = self._project_adapter_for_run(
            run_id, required_capabilities=("approval_record_integrity",),
        )
        if not project_adapter.verify_approval_record_integrity(approval):
            raise ValueError("approved structure record failed integrity validation")
        plan = self._bind_approved_calculation_plan(run_id, raw_plan, approval)
        # Preserve the already-approved profile decision in the existing
        # CalculationPlan metadata; do not introduce a parallel Plan object.
        generate_outputs = self.lifecycle.stage(run_id, "MODEL_GENERATE")["outputs"]
        planning_bundle_path = generate_outputs.get("planning_bundle_path")
        if planning_bundle_path and Path(planning_bundle_path).is_file():
            planning_bundle = _load_json(planning_bundle_path)
            method_plan_record = planning_bundle.get("method_plan") or {}
            dft_decision = next((
                item for item in method_plan_record.get("decision_records", [])
                if isinstance(item, Mapping)
                and item.get("subject") == "CP2K DFT configuration profile"
            ), None)
            if isinstance(dft_decision, Mapping) and dft_decision.get("status") == "APPROVED_BY_USER":
                selected_profile = dft_decision.get("selected_value")
                if isinstance(selected_profile, Mapping):
                    metadata = dict(plan.metadata or {})
                    metadata["dft_configuration_profile"] = deepcopy(dict(selected_profile))
                    plan = CalculationPlan.from_mapping({**plan.as_dict(), "metadata": metadata})

            # Expand only from the exact ModelRecipe and re-read every underlying
            # Lifecycle Owner record before accepting the normalized approval_ref.
            model_recipes = planning_bundle.get("model_recipes") or []
            if isinstance(model_recipes, list):
                approved_target_id = str(approval.get("target_id") or "")
                candidates = [
                    item for item in model_recipes
                    if isinstance(item, Mapping)
                    and (not approved_target_id or str(item.get("target_id") or "") == approved_target_id)
                    and isinstance(item.get("electronic_state"), Mapping)
                    and item["electronic_state"].get("multiplicities") is not None
                ]
                if candidates:
                    if len(candidates) != 1:
                        raise ValueError("Owner spin branching requires exactly one ModelRecipe bound to the approved target")
                    recipe = candidates[0]
                    recipe_target_id = str(recipe.get("target_id") or "")
                    if not recipe_target_id or recipe_target_id == "run-level":
                        raise ValueError("Owner spin branching requires an exact selected target_id")
                    if approved_target_id and approved_target_id != recipe_target_id:
                        raise ValueError("approved candidate target_id differs from the spin-branch ModelRecipe target_id")
                    project_id = str(self.lifecycle.run_info(run_id).get("project_id") or "")
                    records = [
                        item for item in (recipe.get("decision_records") or [])
                        if isinstance(item, Mapping)
                    ]
                    required_values = {
                        "model_recipe.construction_mode": "OWNER_APPROVED_BUILDER_GENERATION",
                        "model_recipe.electronic_state.charge": recipe["electronic_state"].get("charge"),
                        "model_recipe.electronic_state.multiplicities": recipe["electronic_state"].get("multiplicities"),
                    }
                    for subject, expected_value in required_values.items():
                        rows = [item for item in records if item.get("subject") == subject]
                        if len(rows) != 1:
                            raise ValueError(f"exactly one Owner DecisionRecord is required for {subject}")
                        row = rows[0]
                        ref = row.get("approval_ref")
                        if not isinstance(ref, Mapping) or ref.get("object_type") != "LifecycleOwnerDecisionRecord":
                            raise ValueError(f"{subject} lacks a Lifecycle Owner DecisionRecord reference")
                        stored = self.lifecycle.owner_scientific_decision_record(str(ref.get("object_id") or ""))
                        stored_payload = stored.get("record")
                        stored_sha = str(stored.get("record_sha256") or "").lower()
                        if (
                            stored.get("status") != "APPROVED"
                            or not isinstance(stored_payload, Mapping)
                            or stored_sha != str(ref.get("sha256") or "").lower()
                            or stored_sha != str(stored_payload.get("record_sha256") or "").lower()
                            or stored_payload.get("project_id") != project_id
                            or stored_payload.get("project_run_id") != run_id
                            or stored_payload.get("target_id") != recipe_target_id
                            or stored_payload.get("decision_key") != subject
                            or stored_payload.get("decision_value") != expected_value
                            or stored.get("selected_value") != expected_value
                            or stored.get("decision_id") != row.get("decision_id")
                            or stored.get("owner_identity") != row.get("owner_identity")
                            or stored.get("owner_authority") != row.get("owner_authority")
                        ):
                            raise ValueError(f"{subject} does not match the immutable Owner DecisionRecord in this Project Run")
                    from .scientific_planning.calculation_plan_compiler import (
                        expand_owner_approved_spin_branches,
                    )
                    plan = expand_owner_approved_spin_branches(
                        plan, recipe,
                        project_id=project_id,
                        project_run_id=run_id,
                        target_id=recipe_target_id,
                        approved_artifact=approval,
                    )
        plan.require_valid()
        structure = dict(plan.structure)
        if (str(structure.get("artifact_id") or "") != str(approval.get("artifact_id") or "")
                or str(structure.get("sha256") or "").lower() != str(approval.get("structure_sha256") or "").lower()):
            raise ValueError("CalculationPlan structure reference differs from the approved Artifact ID/SHA-256")
        stage = self.lifecycle.stage(run_id, "CALCULATION_PLAN")
        if stage["status"] == "COMPLETED":
            existing = stage["outputs"]
            if existing.get("plan_id") != plan.plan_id or existing.get("plan_sha256") != plan.sha256:
                raise FileExistsError("a different CalculationPlan is already frozen for this Project Run")
            return {"status": "FROZEN", **existing}
        if stage["status"] != "PENDING":
            raise RuntimeError(f"CalculationPlan cannot be frozen from lifecycle state {stage['status']!r}")
        workflow_stage = self.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")
        if workflow_stage["status"] != "PENDING" or workflow_stage["outputs"].get("workflow_run_id"):
            raise RuntimeError("CalculationPlan must be frozen before any Workflow Run exists")
        path = self._run_root(run_id) / "calculation_plan.json"
        if path.exists():
            previous = CalculationPlan.from_mapping(_load_json(path))
            self._require_same_calculation_plan(plan, previous, source="Existing CalculationPlan file")
        else:
            _write_json(path, plan.as_dict())
        digest = _sha256(path)
        outputs = {
            "plan_path": str(path),
            "plan_id": plan.plan_id,
            "plan_sha256": plan.sha256,
            "plan_file_sha256": digest,
            "approved_candidate_id": approval.get("candidate_id"),
            "approved_structure_artifact_id": approval.get("artifact_id"),
            "approved_structure_sha256": approval.get("structure_sha256"),
            "workflow_run_created": False,
        }
        self.lifecycle.transition(
            run_id, "CALCULATION_PLAN", "COMPLETED",
            inputs={"approved_artifact_id": approval["artifact_id"],
                    "approved_structure_sha256": approval["structure_sha256"]},
            outputs=outputs,
        )
        self.store.event(run_id, None, "CALCULATION_PLAN_FROZEN_NO_EXECUTION", outputs)
        return {"status": "FROZEN", **outputs}

    def prepare_cp2k_inputs(
        self,
        run_id: str,
        *,
        data_analysis_api,
        chem_scitoolkit: Mapping[str, Any],
        data_analysis_project_root: str | Path | None = None,
        input_generation_tier: str | None = None,
        input_generation_overrides: Mapping[str, Any] | None = None,
        comparison_group: str | Mapping[str, Any] | None = None,
        group_policy: Mapping[str, Any] | None = None,
        resources: Mapping[str, Any] | None = None,
        spin_branch_id: str | None = None,
        restart_bindings: Mapping[str, Any] | None = None,
        restart_local_paths: Mapping[str, str | Path] | None = None,
        expected_parent_run_id: str | None = None,
    ) -> dict:
        """Create and register local CP2K input decks from a frozen plan and approved structure.

        restart_local_paths supplies locally accessible files for digest verification;
        each binding's shared_filesystem_path remains the absolute POSIX path
        visible to the target CP2K runtime.

        This function does not create a Workflow Run, call a CP2K executable,
        connect to HPC, or submit/monitor a scheduler job.
        """
        if _stage_status(self.lifecycle, run_id, "MODEL_APPROVAL") != "COMPLETED":
            raise RuntimeError("CP2K input preparation requires explicit model approval")
        if _stage_status(self.lifecycle, run_id, "MODEL_ARTIFACT_FREEZE") != "COMPLETED":
            raise RuntimeError("CP2K input preparation requires a frozen model Artifact")
        if _stage_status(self.lifecycle, run_id, "CALCULATION_PLAN") != "COMPLETED":
            raise RuntimeError("CP2K input preparation requires a frozen, validated CalculationPlan")
        execution_stage = self.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")
        if execution_stage["status"] != "PENDING" or execution_stage["outputs"].get("workflow_run_id"):
            raise RuntimeError("CP2K input preparation must occur before Workflow Execution")
        calculation_outputs = self.lifecycle.stage(run_id, "CALCULATION_PLAN")["outputs"]
        plan_path = Path(calculation_outputs.get("plan_path") or "").resolve(strict=True)
        if _sha256(plan_path) != calculation_outputs.get("plan_file_sha256"):
            raise ValueError("on-disk CalculationPlan file SHA-256 differs from the frozen record")
        plan = CalculationPlan.from_mapping(_load_json(plan_path))
        plan.require_valid()
        dft_profile_metadata = plan.metadata.get("dft_configuration_profile")
        # The reviewed CP2K handoff has no legacy bypass: a frozen Plan without
        # source-backed DFT profile metadata (including BASIS/POTENTIAL paths,
        # SHA values and EvidenceRefs) is not executable as a prepared input.
        basis_potential_assets = _verify_cp2k_basis_potential_assets(dft_profile_metadata)
        if dft_profile_metadata is not None:
            if not isinstance(dft_profile_metadata, Mapping):
                raise ValueError("CalculationPlan DFT profile provenance must be an object")
            data_file_hashes = dft_profile_metadata.get("basis_potential_file_sha256")
            hash_pattern = re.compile(r"^[0-9a-fA-F]{64}$")
            if (
                str(dft_profile_metadata.get("status") or "") != "VALIDATED_FOR_SCOPE"
                or str(dft_profile_metadata.get("basis_potential_compatibility") or "") != "VERIFIED"
                or not dft_profile_metadata.get("basis_potential_compatibility_evidence_id")
                or not hash_pattern.fullmatch(
                    str(dft_profile_metadata.get("basis_potential_compatibility_evidence_sha256") or "")
                )
                or str(dft_profile_metadata.get("runtime_validation_status") or "") != "PASS"
                or not dft_profile_metadata.get("runtime_evidence_id")
                or not hash_pattern.fullmatch(str(dft_profile_metadata.get("runtime_evidence_sha256") or ""))
                or not str(dft_profile_metadata.get("runtime_cp2k_version") or "").strip()
                or dft_profile_metadata.get("runtime_cp2k_version") not in (
                    dft_profile_metadata.get("supported_cp2k_versions") or []
                )
                or not isinstance(data_file_hashes, Mapping)
                or any(
                    not _cp2k_sha_values_valid(data_file_hashes.get(role))
                    for role in ("basis", "potential")
                )
                or not isinstance(dft_profile_metadata.get("convergence_status"), Mapping)
                or not dft_profile_metadata["convergence_status"].get("evidence_id")
                or not hash_pattern.fullmatch(
                    str(dft_profile_metadata["convergence_status"].get("report_sha256") or "")
                )
            ):
                raise RuntimeError(
                    "CP2K input preparation is blocked: the approved DFT profile must be validated "
                    "for this exact family/task, carry VERIFIED basis/potential-XC compatibility, "
                    "an exact CP2K runtime version, BASIS/POTENTIAL file SHA-256 values, and "
                    "scope-specific convergence evidence"
                )
        if plan.plan_id != calculation_outputs.get("plan_id") or plan.sha256 != calculation_outputs.get("plan_sha256"):
            raise ValueError("on-disk CalculationPlan differs from the lifecycle-frozen Plan")
        approval, candidate, resolved_structure, artifact_root = self._approved_model_inputs(
            run_id, data_analysis_api, data_analysis_project_root
        )
        target_id = str(candidate.get("target_id") or "").strip() or None
        if (str(plan.structure.get("artifact_id") or "") != str(approval["artifact_id"])
                or str(plan.structure.get("sha256") or "").lower() != str(approval["structure_sha256"]).lower()):
            raise ValueError("frozen CalculationPlan does not reference the exact approved structure Artifact")

        supported_initial_operations = {
            "cp2k.geo_opt", "cp2k.energy", "cp2k.vibrational_analysis",
        }
        root_stages = [
            item for item in plan.calculations
            if item.get("operation") in supported_initial_operations
            and not item.get("depends_on", item.get("dependencies", []))
        ]
        geo_stages = [
            item for item in plan.calculations
            if item.get("operation") == "cp2k.geo_opt"
        ]
        stages = geo_stages or root_stages
        if not stages:
            raise ValueError("CalculationPlan must declare an initial root CP2K executable stage")
        spin_contract = plan.metadata.get("spin_branch_contract")
        if len(geo_stages) > 1 and spin_branch_id is None:
            if not isinstance(spin_contract, Mapping):
                raise ValueError("multiple cp2k.geo_opt stages require the immutable Owner spin_branch_contract")
            cycle_id = str(spin_contract.get("cycle_id") or "")
            cycle = plan.metadata.get("adsorption_cycle")
            if (
                not cycle_id or not isinstance(cycle, Mapping)
                or cycle.get("cycle_id") != cycle_id
                or cycle.get("project_run_id") != run_id
                or cycle.get("target_id") != target_id
                or cycle.get("structure_artifact_id") != str(approval["artifact_id"])
                or str(cycle.get("structure_sha256") or "").lower()
                != str(approval["structure_sha256"]).lower()
            ):
                raise ValueError("spin branch cycle is not bound to this Run/target/approved structure SHA-256")
            ordered_branches = spin_contract.get("branches") or []
            if not isinstance(ordered_branches, list) or not ordered_branches:
                raise ValueError("spin_branch_contract must contain its frozen branch list")
            branch_results = []
            for branch in ordered_branches:
                if not isinstance(branch, Mapping):
                    raise ValueError("spin_branch_contract contains an invalid branch row")
                branch_id = str(branch.get("spin_branch_id") or "")
                if not branch_id:
                    raise ValueError("spin branch requires an explicit stable spin_branch_id")
                result = self.prepare_cp2k_inputs(
                    run_id,
                    data_analysis_api=data_analysis_api,
                    chem_scitoolkit=chem_scitoolkit,
                    data_analysis_project_root=data_analysis_project_root,
                    input_generation_tier=input_generation_tier,
                    input_generation_overrides=input_generation_overrides,
                    comparison_group=comparison_group,
                    group_policy=group_policy,
                    resources=resources,
                    spin_branch_id=branch_id,
                )
                record_path = str(result.get("record_path") or "")
                branch_results.append({
                    "spin_branch_id": branch_id,
                    "multiplicity": branch.get("multiplicity"),
                    "geo_opt_stage_id": branch.get("geo_opt_stage_id"),
                    "energy_stage_id": branch.get("energy_stage_id"),
                    "status": result.get("status"),
                    "input_artifact_id": result.get("input_artifact_id"),
                    "input_sha256": result.get("input_sha256"),
                    "record_path": record_path,
                    "record_sha256": _sha256(record_path) if record_path and Path(record_path).is_file() else None,
                    "resource_overrides": deepcopy(result.get("resource_overrides") or {}),
                    "diagnostics": deepcopy(result.get("diagnostics") or []),
                })
            complete = all(item.get("status") == "PREPARED_AND_REGISTERED" for item in branch_results)
            waiting_owner = any(item.get("status") == "NEEDS_OWNER_DECISION" for item in branch_results)
            report = {
                "status": (
                    "PREPARED_AND_REGISTERED" if complete
                    else "NEEDS_OWNER_DECISION" if waiting_owner else "BLOCKED"
                ),
                "project_run_id": run_id,
                "target_id": target_id,
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
                "approved_structure_artifact_id": approval["artifact_id"],
                "approved_structure_sha256": approval["structure_sha256"],
                "adsorption_cycle_id": cycle_id,
                "spin_branch_contract": deepcopy(dict(spin_contract)),
                "prepared_inputs": branch_results,
                "all_branches_prepared": complete,
                "input_artifact_registered": complete,
                "execution_status": "NOT_STARTED",
                "workflow_run_created": False,
                "scheduler_submission": "NOT_REQUESTED",
                "execution_started": False,
                "diagnostics": [
                    diagnostic for item in branch_results
                    for diagnostic in item.get("diagnostics", [])
                ],
                "resource_overrides": {
                    item["spin_branch_id"]: deepcopy(item.get("resource_overrides") or {})
                    for item in branch_results
                },
            }
            aggregate_path = self._run_root(run_id) / "cp2k_input_preparation.json"
            _write_json(aggregate_path, report)
            self.store.event(
                run_id, None,
                "CP2K_SPIN_BRANCH_INPUTS_PREPARED" if complete
                else "CP2K_SPIN_BRANCH_INPUT_PREPARATION_BLOCKED",
                report,
            )
            return {**report, "record_path": str(aggregate_path)}

        if spin_branch_id is not None:
            if not isinstance(spin_contract, Mapping):
                raise ValueError("spin_branch_id cannot be selected without a frozen Owner spin_branch_contract")
            selected_stages = [
                item for item in geo_stages
                if str(item.get("spin_branch_id") or "") == str(spin_branch_id)
            ]
            if len(selected_stages) != 1:
                raise ValueError("spin_branch_id must resolve to exactly one frozen cp2k.geo_opt stage")
            calculation = selected_stages[0]
            if (
                str(calculation.get("adsorption_cycle_id") or "") != str(spin_contract.get("cycle_id") or "")
                or calculation.get("spin_multiplicity") not in (spin_contract.get("multiplicities") or [])
            ):
                raise ValueError("selected CP2K stage does not match the frozen spin branch contract")
        else:
            if len(stages) != 1:
                raise ValueError("select one exact spin_branch_id from the multi-branch CalculationPlan")
            calculation = stages[0]
        run_root = self._run_root(run_id)
        if spin_branch_id is None:
            report_path = run_root / "cp2k_input_preparation.json"
        else:
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", str(spin_branch_id)):
                raise ValueError("spin_branch_id must be a safe single-token identifier")
            report_path = run_root / "derived" / "cp2k_input_preparation" / f"{spin_branch_id}.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
        # CalculationPlan.from_mapping()/require_valid() already enforce its full schema,
        # including method fields. Do not duplicate that schema in this integration layer.
        method = dict(plan.method)
        method_overrides = calculation.get("method_overrides")
        if method_overrides is not None:
            if not isinstance(method_overrides, Mapping):
                raise ValueError("CalculationPlan stage method_overrides must be a mapping")
            allowed_overrides = {
                "charge", "multiplicity", "uks", "open_shell", "is_metal",
                "band_gap_ev", "strict_diagonalization", "scf", "smearing", "added_mos",
            }
            unknown_overrides = sorted(set(method_overrides) - allowed_overrides)
            if unknown_overrides:
                raise ValueError("unsupported CalculationPlan stage method override(s): " + ", ".join(unknown_overrides))
            for key, value in method_overrides.items():
                if key == "scf":
                    if not isinstance(value, Mapping):
                        raise ValueError("stage method_overrides.scf must be a mapping")
                    method["scf"] = {**dict(method.get("scf") or {}), **dict(value)}
                elif key == "smearing":
                    method["smearing_enabled"] = bool(value)
                else:
                    method[key] = deepcopy(value)
            if spin_branch_id is not None:
                branch_rows = [
                    row for row in (spin_contract.get("branches") or [])
                    if isinstance(row, Mapping)
                    and str(row.get("spin_branch_id") or "") == str(spin_branch_id)
                ]
                if len(branch_rows) != 1:
                    raise ValueError("selected spin_branch_id must resolve to one frozen Owner solver-route row")
                branch = branch_rows[0]
                scf_method = str((method.get("scf") or {}).get("method") or "").upper()
                expected_method = str(branch.get("scf_method") or "").upper()
                if (
                    method.get("multiplicity") != branch.get("multiplicity")
                    or method.get("uks") is not branch.get("open_shell")
                    or method.get("open_shell", method.get("uks")) is not branch.get("open_shell")
                    or method.get("is_metal") is not branch.get("is_metal")
                    or method.get("strict_diagonalization") is not branch.get("strict_diagonalization")
                    or scf_method != expected_method
                    or method.get("smearing_enabled") is not branch.get("smearing")
                    or (
                        expected_method == "DIAGONALIZATION"
                        and (
                            isinstance(method.get("added_mos"), bool)
                            or method.get("added_mos") != branch.get("added_mos")
                            or not isinstance(method.get("added_mos"), int)
                            or method.get("added_mos") < 1
                        )
                    )
                ):
                    raise ValueError("Owner spin branch method_overrides do not match the exact frozen electronic-state/solver route")
        cell = plan.structure.get("cell")
        if not isinstance(cell, Mapping) or any(cell.get(key) is None for key in ("a", "b", "c", "alpha", "beta", "gamma")):
            raise ValueError("CalculationPlan structure.cell must explicitly contain all six cell values")
        kind_definitions = method.get("kind_definitions")
        if not isinstance(kind_definitions, Mapping) or not kind_definitions:
            raise ValueError("CalculationPlan must explicitly define KIND-specific basis and potential references")
        basis_file_name = " ".join(_normalise_cp2k_lookup_names(
            method.get("basis_set_file_name", method.get("basis_file_name")),
            "CalculationPlan method.basis_set_file_name",
        ))
        potential_file_name = " ".join(_normalise_cp2k_lookup_names(
            method.get("potential_file_name"),
            "CalculationPlan method.potential_file_name",
        ))
        for label, definition in kind_definitions.items():
            if not isinstance(definition, Mapping) or not all(
                isinstance(definition.get(key), str) and definition.get(key).strip()
                for key in ("element", "basis_set", "potential")
            ):
                raise ValueError(f"CalculationPlan KIND {label!r} requires explicit element, basis_set and potential")

        try:
            from ase.io import read as ase_read
        except ImportError as exc:
            raise RuntimeError("ASE is required to map the approved extxyz structure into CP2K coordinates") from exc
        atoms_object = ase_read(str(resolved_structure), index=0)
        symbols = atoms_object.get_chemical_symbols()
        positions = atoms_object.get_positions().tolist()
        raw_atom_ids = atoms_object.arrays.get("atom_id")
        if raw_atom_ids is None or len(raw_atom_ids) != len(symbols):
            raise ValueError("approved structure has no complete atom_id mapping; refusing ambiguous KIND mapping")
        atom_ids = [
            value.decode("utf-8") if isinstance(value, bytes) else str(value)
            for value in raw_atom_ids.tolist()
        ]
        if len(set(atom_ids)) != len(atom_ids) or any(not item for item in atom_ids):
            raise ValueError("approved structure atom IDs must be non-empty and unique")
        optimization = method.get("optimization")
        if not isinstance(optimization, Mapping):
            optimization = calculation.get("optimization")
        if not isinstance(optimization, Mapping):
            optimization = {}
        scf_source = method.get("scf")
        if not isinstance(scf_source, Mapping):
            raise ValueError("CalculationPlan method.scf must explicitly define method, eps_scf and max_scf")
        from .input_generation_tiers import (
            apply_cp2k_optimization_parameters,
            build_input_generation_tiers,
            resolve_input_generation_selection,
        )
        if input_generation_tier is None:
            raise ValueError("an explicit input_generation_tier selection is required before CP2K input generation")
        plan_metadata = getattr(plan, "metadata", {})
        plan_metadata = plan_metadata if isinstance(plan_metadata, Mapping) else {}
        execution_resources = (
            plan.execution.get("resources")
            if isinstance(getattr(plan, "execution", None), Mapping) else None
        )
        resource_context = deepcopy(dict(
            resources or plan_metadata.get("resources")
            or execution_resources or method.get("resources") or {}
        ))
        comparison_group = comparison_group or plan_metadata.get("comparison_group")
        group_policy = group_policy or plan_metadata.get("cp2k_comparison_group_policy")
        tier_context = {
            "atom_count": len(symbols),
            "elements": symbols,
            "target_id": target_id,
            "boundary_conditions": str(method["cell_periodicity"]),
            "center_coordinates": bool(method["center_coordinates"]),
            "system_type": str(method.get("system_type") or plan.structure.get("system_type") or ""),
            "cell": dict(cell),
            "positions": positions,
            "charge": method.get("charge", 0),
            "multiplicity": method.get("multiplicity", 1),
            "is_metal": method.get("is_metal"),
            "base_parameters": {
                "operation": str(calculation.get("operation") or "cp2k.geo_opt"),
                "cutoff_ry": method["cutoff_ry"],
                "rel_cutoff_ry": method["rel_cutoff_ry"],
                "scf": dict(scf_source),
                "smearing": deepcopy(method.get("smearing")),
                "poisson_solver": method.get("poisson_solver"),
                "poisson_periodicity": method.get("poisson_periodicity"),
                "max_opt_steps": optimization.get(
                    "max_opt_steps",
                    optimization.get("max_steps", calculation.get("max_opt_steps", calculation.get("max_steps"))),
                ),
                "max_force_hartree_per_bohr": optimization.get(
                    "max_force_hartree_per_bohr",
                    optimization.get("max_force", calculation.get("max_force_hartree_per_bohr")),
                ),
            },
        }
        requested_resource_context = deepcopy(resource_context)
        tier_catalog = build_input_generation_tiers(
            tier_context,
            comparison_group=comparison_group,
            group_policy=group_policy,
            resources=resource_context,
        )
        comparison_context = tier_catalog.get("comparison") or {}
        comparability_check = comparison_context.get("comparability_check") or {}
        if comparability_check.get("status") != "PASS":
            comparison_receipt = {
                "schema_version": "1.0.0",
                "status": "NEEDS_OWNER_DECISION",
                "revision_count": 0,
                "rewrite_before_summary": None,
                "rewrite_after_summary": None,
                "change_summary": [],
                "grid_memory_estimate": {},
                "comparison_group_id": comparison_context.get("group_id"),
                "locked_fields": list(comparison_context.get("group_locked_fields") or []),
                "owner_options": deepcopy(comparison_context.get("owner_options") or []),
                "comparability_check": deepcopy(comparability_check),
            }
            run_root = self._run_root(run_id)
            decision_record = {
                "status": "NEEDS_OWNER_DECISION",
                "project_run_id": run_id,
                "candidate_id": approval["candidate_id"],
                "target_id": target_id,
                "approved_structure_artifact_id": approval["artifact_id"],
                "approved_structure_sha256": approval["structure_sha256"],
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
                "cp2k_advisor_receipt": comparison_receipt,
                "input_written": False,
                "input_artifact_registered": False,
                "execution_status": "BLOCKED_PENDING_OWNER_DECISION",
                "workflow_run_created": False,
                "scheduler_submission": "NOT_REQUESTED",
                "diagnostics": [{
                    "code": "CP2K_COMPARISON_GROUP_UNRESOLVED",
                    "message": "The declared energy-comparison group has missing roles or inconsistent group-locked scientific settings.",
                    "blocks_execution": True,
                    "comparability_check": deepcopy(comparability_check),
                    "owner_options": deepcopy(comparison_receipt["owner_options"]),
                }],
                "execution_started": False,
            }

            _write_json(report_path, decision_record)
            self.store.event(run_id, None, "CP2K_INPUT_PREPARATION_OWNER_DECISION_REQUIRED", decision_record)
            return {**decision_record, "record_path": str(report_path)}
        input_generation = resolve_input_generation_selection(
            tier_catalog,
            input_generation_tier,
            input_generation_overrides,
            system_context=tier_context,
        )
        effective_parameters = input_generation["effective_parameters"]
        method = deepcopy(method)
        method["cutoff_ry"] = effective_parameters["cutoff_ry"]
        method["rel_cutoff_ry"] = effective_parameters["rel_cutoff_ry"]
        method["scf"] = {
            **dict(method["scf"]),
            "eps_scf": effective_parameters["eps_scf"],
            "max_scf": effective_parameters["max_scf"],
        }
        cell = dict(effective_parameters["cell"])
        kind_labels_by_atom_id = (
            plan.structure.get("kind_labels_by_atom_id")
            or plan.structure.get("atom_kind_labels")
            or method.get("kind_labels_by_atom_id")
        )
        if kind_labels_by_atom_id is None:
            by_element: dict[str, list[str]] = {}
            for label, definition in kind_definitions.items():
                by_element.setdefault(str(definition["element"]), []).append(str(label))
            if any(len(by_element.get(symbol, [])) != 1 for symbol in set(symbols)):
                raise ValueError(
                    "multiple KIND labels can represent the same element; provide explicit kind_labels_by_atom_id"
                )
            kind_labels_by_atom_id = {
                atom_id: by_element[symbol][0] for atom_id, symbol in zip(atom_ids, symbols)
            }
        if not isinstance(kind_labels_by_atom_id, Mapping):
            raise ValueError("kind_labels_by_atom_id must be an explicit atom_id-to-KIND mapping")
        missing_atom_labels = [atom_id for atom_id in atom_ids if not kind_labels_by_atom_id.get(atom_id)]
        if missing_atom_labels:
            raise ValueError("CalculationPlan lacks KIND labels for atom IDs: " + ", ".join(missing_atom_labels))
        cp2k_atoms = []
        for atom_id, symbol, position in zip(atom_ids, symbols, positions):
            label = str(kind_labels_by_atom_id[atom_id])
            definition = kind_definitions.get(label)
            if not isinstance(definition, Mapping) or str(definition.get("element")) != symbol:
                raise ValueError(f"atom {atom_id!r} maps to inconsistent CP2K KIND {label!r}/{symbol!r}")
            cp2k_atoms.append((label, float(position[0]), float(position[1]), float(position[2])))

        builder_class = chem_scitoolkit.get("builder_class")
        validator = chem_scitoolkit.get("validator")
        expected_builder_commit = "2f5a65d62529ba1477a185dd6d13c9a233fbdf06"
        if (chem_scitoolkit.get("status") != "AVAILABLE"
                or str(chem_scitoolkit.get("api_commit") or "").lower() != expected_builder_commit):
            raise ValueError("local input preparation requires the exact reviewed chem-scitoolkit PR #1 Builder commit 2f5a65d62529ba1477a185dd6d13c9a233fbdf06")
        if not callable(builder_class) or not callable(validator):
            raise ValueError("pinned chem-scitoolkit Builder and parser/linter APIs are required")
        scf = method.get("scf")
        if not isinstance(scf, Mapping):
            raise ValueError("CalculationPlan method.scf must explicitly define method, eps_scf and max_scf")
        operation = str(calculation.get("operation") or "")
        run_type = {
            "cp2k.geo_opt": "GEO_OPT",
            "cp2k.energy": "ENERGY",
            "cp2k.vibrational_analysis": "VIBRATIONAL_ANALYSIS",
        }.get(operation)
        if run_type is None:
            raise ValueError(f"local CP2K input preparation does not support operation {operation!r}")
        builder_run_type = "ENERGY" if operation == "cp2k.vibrational_analysis" else run_type
        from .input_backends.cp2k import (
            _cp2k_dispersion_configuration,
            _inject_cp2k_d3bj,
        )
        dispersion_configuration = _cp2k_dispersion_configuration(method)
        builder = builder_class(
            project_name=f"{run_id}-{calculation['id']}",
            run_type=builder_run_type,
            functional=str(method["xc"]),
            cutoff_ry=float(method["cutoff_ry"]),
            rel_cutoff_ry=float(method["rel_cutoff_ry"]),
            ot_method=str(scf["method"]).upper() == "OT",
            periodic=str(method["cell_periodicity"]),
        )
        builder_parameters = {
            "atoms": cp2k_atoms,
            "cell": dict(cell),
            "kind_definitions": {str(key): dict(value) for key, value in kind_definitions.items()},
            "total_charge": int(method["charge"]),
            "multiplicity": int(method["multiplicity"]),
            "uks": bool(method["uks"]),
            "cell_periodicity": str(method["cell_periodicity"]),
            "poisson_periodicity": str(method["poisson_periodicity"]),
            "poisson_solver": str(method["poisson_solver"]),
            "center_coordinates": bool(method["center_coordinates"]),
            "basis_file_name": basis_file_name,
            "potential_file_name": potential_file_name,
            "xc_functional": str(method["xc"]),
            "cutoff_ry": float(method["cutoff_ry"]),
            "rel_cutoff_ry": float(method["rel_cutoff_ry"]),
            "run_type": builder_run_type,
            "scf_method": str(scf["method"]),
            "eps_scf": float(scf["eps_scf"]),
            "max_scf": int(scf["max_scf"]),
            "smearing": dict(method["smearing"]) if isinstance(method.get("smearing"), Mapping) else None,
            "added_mos": method.get("added_mos"),
            "mixing": dict(method["mixing"]) if isinstance(method.get("mixing"), Mapping) else None,
            "dispersion_model": (
                dispersion_configuration["model"] if dispersion_configuration
                else method.get("dispersion_model")
            ),
            "dispersion_reference_functional": (
                dispersion_configuration["reference_functional"] if dispersion_configuration
                else method.get("dispersion_reference_functional")
            ),
            "dispersion_parameter_file": (
                dispersion_configuration["parameter_file"] if dispersion_configuration
                else method.get("dispersion_parameter_file")
            ),
            "print_sections": list(method["print_sections"]) if isinstance(method.get("print_sections"), list) else None,
        }
        input_text = builder.build_finite_system(**builder_parameters)
        # The project prepare-inputs path must use the same complete, idempotent
        # D3(BJ) translation as CP2KCalculationInputBackend; Builder arguments
        # alone are not a reliable source of the required CP2K pair-potential deck.
        if dispersion_configuration is not None:
            input_text = _inject_cp2k_d3bj(input_text, dispersion_configuration)
        if operation == "cp2k.geo_opt":
            input_text = apply_cp2k_optimization_parameters(input_text, effective_parameters)
        elif operation == "cp2k.vibrational_analysis":
            from .input_backends.cp2k import add_cp2k_vibrational_analysis_section
            input_text = add_cp2k_vibrational_analysis_section(input_text, plan, calculation)
        if not isinstance(input_text, str) or "&GLOBAL" not in input_text or "&COORD" not in input_text or "&KIND " not in input_text:
            raise ValueError("chem-scitoolkit Builder did not return a complete finite-system CP2K input deck")

        from .input_backends.cp2k import refine_cp2k_generated_input
        comparison_context = tier_catalog.get("comparison") or {}
        advisor_geometry = {
            "elements": symbols,
            "positions": positions,
            "atom_count": len(symbols),
            "cell": dict(cell),
            "boundary_conditions": str(method.get("cell_periodicity") or "NONE"),
            "system_type": str(method.get("system_type") or plan.structure.get("system_type") or ""),
            "charge": method.get("charge", 0),
            "multiplicity": method.get("multiplicity", 1),
            "is_metallic": method.get("is_metal"),
            "open_shell": method.get("open_shell", method.get("uks")),
            "psolver": method.get("poisson_solver"),
            "band_gap_ev": method.get("band_gap_ev", method.get("band_gap")),
            "strict_diagonalization": method.get("strict_diagonalization") is True,
        }
        advisor_result = refine_cp2k_generated_input(
            input_text,
            geometry=advisor_geometry,
            resources=resource_context,
            group_policy=comparison_context.get("advisor_group_policy"),
            comparison_group_id=comparison_context.get("group_id"),
            method=method,
            task_type=builder_run_type,
            restart_bindings=restart_bindings,
            local_paths=restart_local_paths,
            expected_parent_run_id=expected_parent_run_id,
        )
        advisor_receipt = advisor_result["cp2k_advisor_receipt"]
        if advisor_result.get("owner_decision_required"):
            run_root = self._run_root(run_id)
            decision_record = {
                "status": "NEEDS_OWNER_DECISION",
                "project_run_id": run_id,
                "candidate_id": approval["candidate_id"],
                "target_id": target_id,
                "approved_structure_artifact_id": approval["artifact_id"],
                "approved_structure_sha256": approval["structure_sha256"],
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
                "spin_branch_id": calculation.get("spin_branch_id"),
                "spin_multiplicity": calculation.get("spin_multiplicity"),
                "adsorption_cycle_id": calculation.get("adsorption_cycle_id"),
                "input_generation": deepcopy(input_generation),
                "cp2k_advisor_receipt": deepcopy(advisor_receipt),
                "input_written": False,
                "input_artifact_registered": False,
                "execution_status": "BLOCKED_PENDING_OWNER_DECISION",
                "workflow_run_created": False,
                "scheduler_submission": "NOT_REQUESTED",
                "diagnostics": [{
                    "code": "CP2K_ADVISOR_NEEDS_OWNER_DECISION",
                    "message": "The single CP2K generation-time advisor pass left a scientific or hardware trade-off for the Owner.",
                    "blocks_execution": True,
                    "owner_options": deepcopy(advisor_receipt.get("owner_options") or []),
                }],
                "execution_started": False,
            }

            _write_json(report_path, decision_record)
            self.store.event(run_id, None, "CP2K_INPUT_PREPARATION_OWNER_DECISION_REQUIRED", decision_record)
            return {**decision_record, "record_path": str(report_path)}
        input_text = str(advisor_result["draft"])
        cell = dict(advisor_result.get("geometry", {}).get("cell") or cell)
        # Keep Artifact provenance aligned with the actual Advisor-approved deck,
        # while the frozen tier preset remains a Plan-derived proposal.
        builder_parameters["cell"] = deepcopy(cell)
        resource_context = dict(advisor_result.get("resources") or resource_context)
        resource_overrides = {
            key: deepcopy(value)
            for key, value in resource_context.items()
            if key not in requested_resource_context or requested_resource_context.get(key) != value
        }
        if spin_branch_id is not None:
            mpi_ranks = resource_context.get("mpi_ranks")
            if isinstance(mpi_ranks, bool) or not isinstance(mpi_ranks, int) or mpi_ranks < 1:
                raise ValueError("open-shell finite-cluster Advisor must return an explicit positive mpi_ranks value")
            root_ranks = int(round(mpi_ranks ** 0.5))
            if root_ranks * root_ranks != mpi_ranks:
                raise ValueError(f"open-shell finite-cluster MPI rank count must be square; received {mpi_ranks}")
            # Preserve the effective per-branch MPI choice explicitly in
            # the prepared-input receipt even when it equals the Plan request.
            resource_overrides["mpi_ranks"] = mpi_ranks

        run_root = self._run_root(run_id)
        stage_id = str(calculation["id"])
        safe_stage_id = "".join(char if char.isalnum() or char in "._-" else "_" for char in stage_id)
        input_path = run_root / "derived" / "cp2k_inputs" / f"{safe_stage_id}.inp"
        if input_path.exists():
            raise FileExistsError(f"refusing to overwrite prepared CP2K input: {input_path}")
        input_path.parent.mkdir(parents=True, exist_ok=True)
        input_path.write_text(input_text, encoding="utf-8", newline="\n")
        linter_result = None
        staged_path = None
        registered_result = None
        try:
            linter_result = validator(input_path=str(input_path), base_dir=str(input_path.parent))
            if not isinstance(linter_result, Mapping) or linter_result.get("status") != "passed":
                raise ValueError(
                    "chem-scitoolkit/CP2K input parser-linter did not pass: "
                    + json.dumps(dict(linter_result or {}), ensure_ascii=False, sort_keys=True)
                )
            input_sha = _sha256(input_path)
            destination_root = artifact_root / "data" / "derived" / "pipeline_cp2k_inputs" / run_id
            destination_root.mkdir(parents=True, exist_ok=True)
            staged_path = destination_root / input_path.name
            if staged_path.exists():
                raise FileExistsError(f"refusing to overwrite Data_analysis staging file: {staged_path}")
            shutil.copyfile(input_path, staged_path)
            if _sha256(staged_path) != input_sha:
                raise ValueError("Data_analysis staging copy differs from generated CP2K input SHA-256")
            register = getattr(data_analysis_api, "register_derived_artifact", None)
            if not callable(register):
                raise ValueError("Data_analysis register_derived_artifact API is required")
            registered_result = register(
                str(artifact_root), str(staged_path),
                source_artifact_ids=[str(approval["artifact_id"])],
                format_id="cp2k_input",
                source_class="other",
                parser_id="chem-scitoolkit.cp2k-input-builder",
                parser_version=str(chem_scitoolkit.get("library_version") or "unknown"),
                provenance={
                    "component": "Computation--pipeline",
                    "operation": "local_cp2k_input_preparation",
                    "project_run_id": run_id,
                    "target_id": target_id,
                    "builder_repository": chem_scitoolkit.get("api_repository"),
                    "builder_commit": chem_scitoolkit.get("api_commit"),
                    "builder_version": chem_scitoolkit.get("library_version"),
                    "calculation_plan_id": plan.plan_id,
                    "calculation_plan_sha256": plan.sha256,
                    "spin_branch_id": calculation.get("spin_branch_id"),
                    "spin_multiplicity": calculation.get("spin_multiplicity"),
                    "adsorption_cycle_id": calculation.get("adsorption_cycle_id"),
                    "resource_overrides": deepcopy(resource_overrides),
                    "source_structure_artifact_id": approval["artifact_id"],
                    "source_structure_sha256": approval["structure_sha256"],
                    "input_sha256": input_sha,
                    "basis_potential_assets": basis_potential_assets,
                    "input_parameters": builder_parameters,
                    "input_generation": deepcopy(input_generation),
                    "cp2k_advisor_receipt": deepcopy(advisor_receipt),
                    "comparison_group": deepcopy(comparison_context),
                    "parser_linter_result": dict(linter_result),
                    "remote_basis_potential_module_check": "DEFERRED_TO_EXISTING_HPC_SKILL",
                    "dft_configuration_profile": (
                        deepcopy(dict(dft_profile_metadata)) if isinstance(dft_profile_metadata, Mapping) else None
                    ),
                },
                parse_status="parsed",
                parse_assurance="structurally_validated",
                quality_status="not_assessed",
                analysis_eligibility="not_assessed",
                use_status="undecided",
                warnings=[],
                limitations=[
                    "Local input preparation only; no CP2K executable or calculation was run.",
                    "Remote CP2K module and KIND basis/potential availability must be checked by UCAS_HPC or BeiLong_HPC before submission.",
                ],
            )
            input_size_bytes = input_path.stat().st_size
            artifact_id, artifact_record = _verify_cp2k_input_artifact_registration(
                registered_result,
                expected_sha256=input_sha,
                expected_size_bytes=input_size_bytes,
                project_run_id=run_id,
                calculation_plan_id=plan.plan_id,
                calculation_plan_sha256=plan.sha256,
                source_structure_artifact_id=str(approval["artifact_id"]),
                source_structure_sha256=str(approval["structure_sha256"]),
            )
            from .prepared_input import canonical_json_sha256
            input_artifact_record = dict(artifact_record)
            input_artifact_record_sha256 = canonical_json_sha256(input_artifact_record)
            resolved_value = Path(data_analysis_api.resolve_artifact_path(
                str(artifact_root), artifact_id
            )).expanduser()
            if resolved_value.is_symlink():
                raise ValueError("Data_analysis resolver returned a symlink for the CP2K input Artifact")
            resolved_input = resolved_value.resolve(strict=True)
            if (not resolved_input.is_file() or resolved_input.stat().st_size != input_size_bytes
                    or _sha256(resolved_input).lower() != input_sha.lower()):
                raise ValueError("Data_analysis resolver did not return the exact generated CP2K input bytes and size")
            record = {
                "status": "PREPARED_AND_REGISTERED",
                "input_size_bytes": input_size_bytes,
                "basis_potential_assets": basis_potential_assets,
                "project_run_id": run_id,
                "candidate_id": approval["candidate_id"],
                "target_id": target_id,
                "approved_structure_artifact_id": approval["artifact_id"],
                "approved_structure_sha256": approval["structure_sha256"],
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
                "spin_branch_id": calculation.get("spin_branch_id"),
                "spin_multiplicity": calculation.get("spin_multiplicity"),
                "adsorption_cycle_id": calculation.get("adsorption_cycle_id"),
                "resource_overrides": deepcopy(resource_overrides),
                "builder_repository": chem_scitoolkit.get("api_repository"),
                "builder_commit": chem_scitoolkit.get("api_commit"),
                "builder_version": chem_scitoolkit.get("library_version"),
                "input_path": str(input_path),
                "data_analysis_staged_path": str(staged_path),
                "input_artifact_id": artifact_id,
                "input_sha256": input_sha,
                "input_parent_artifact_ids": [str(approval["artifact_id"])],
                "input_artifact_record": input_artifact_record,
                "input_artifact_record_sha256": input_artifact_record_sha256,
                "resolved_path": str(resolved_input),
                "parser_linter_result": dict(linter_result),
                "builder_parameters": builder_parameters,
                "input_generation": deepcopy(input_generation),
                "cp2k_advisor_receipt": deepcopy(advisor_receipt),
                "comparison_group": deepcopy(comparison_context),
                "resource_context": deepcopy(resource_context),
                "execution_status": "NOT_STARTED",
                "workflow_run_created": False,
                "scheduler_submission": "NOT_REQUESTED",
                "remote_basis_potential_module_check": "DEFERRED_TO_EXISTING_HPC_SKILL",
                "dft_configuration_profile": (
                    deepcopy(dict(dft_profile_metadata)) if isinstance(dft_profile_metadata, Mapping) else None
                ),
                "diagnostics": [],
            }

            _write_json(report_path, record)
            self.store.event(run_id, None, "CP2K_INPUTS_PREPARED", {
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
                "source_structure_artifact_id": approval["artifact_id"],
                "source_structure_sha256": approval["structure_sha256"],
                "target_id": target_id,
                "input_artifact_id": artifact_id,
                "input_sha256": input_sha,
                "input_parent_artifact_ids": [str(approval["artifact_id"])],
                "input_artifact_record_sha256": input_artifact_record_sha256,
                "input_generation_tier": input_generation["selected_tier"],
                "input_generation": deepcopy(input_generation),
                "cp2k_advisor_receipt": deepcopy(advisor_receipt),
                "preparation_report_sha256": _sha256(report_path),
                "input_path": str(input_path),
                "parser_linter_result": dict(linter_result),
                "execution_started": False,
            })
            return {**record, "record_path": str(report_path)}
        except Exception as exc:
            # A failed parse/lint has no Artifact record, so remove both local
            # copies. Once Data_analysis has accepted a registration, preserve
            # its bytes so its immutable registry row is never left dangling.
            if not registered_result:
                input_path.unlink(missing_ok=True)
                if staged_path is not None:
                    staged_path.unlink(missing_ok=True)
            record = {
                "status": "BLOCKED",
                "project_run_id": run_id,
                "approved_structure_artifact_id": approval["artifact_id"],
                "target_id": target_id,
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
                "spin_branch_id": calculation.get("spin_branch_id"),
                "spin_multiplicity": calculation.get("spin_multiplicity"),
                "adsorption_cycle_id": calculation.get("adsorption_cycle_id"),
                "resource_overrides": deepcopy(resource_overrides),
                "input_artifact_registered": bool(registered_result),
                "registered_input_artifact_id": (
                    str(registered_result.get("artifact_id")) if isinstance(registered_result, Mapping) else None
                ),
                "registered_input_sha256": (
                    str(registered_result.get("sha256")) if isinstance(registered_result, Mapping) else None
                ),
                "local_input_preserved_for_registry_custody": bool(registered_result),
                "diagnostics": [{
                    "code": "CP2K_INPUT_PREPARATION_BLOCKED",
                    "message": f"{type(exc).__name__}: {exc}",
                    "blocks_execution": True,
                }],
                "execution_started": False,
            }

            _write_json(report_path, record)
            self.store.event(run_id, None, "CP2K_INPUT_PREPARATION_BLOCKED", record)
            raise

    def execute_prepared_cp2k_inputs(
        self,
        run_id: str,
        *,
        data_analysis_api,
        data_analysis_project_root: str | Path,
        runtime_config: str | Path,
        authorize_submission: bool = False,
        authorization_ref: str | None = None,
    ) -> dict:
        """Preflight or execute a registered CP2K input without rebuilding it.

        Submission additionally requires an authorization_ref issued by the
        selected backend's existing explicit authorization path and bound here
        to the exact immutable package digest and calculation operation.
        The preflight-only path creates no Workflow Run and never stages/submits.
        """
        from .prepared_input import canonical_json_sha256
        from .runtime_config import load_runtime_config, validate_runtime_for_backend
        from .real_workflow import build_real_workflow_adapter, UnavailableWorkflowAdapter
        from .workflow import WorkflowController
        from .hpc_callable import package_identity

        for stage_name in ("MODEL_APPROVAL", "MODEL_ARTIFACT_FREEZE", "CALCULATION_PLAN"):
            if _stage_status(self.lifecycle, run_id, stage_name) != "COMPLETED":
                raise RuntimeError(f"prepared execution requires completed {stage_name}")
        workflow_stage = self.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")
        if workflow_stage["status"] not in {"PENDING", "RUNNING"}:
            raise RuntimeError(f"prepared execution cannot continue from WORKFLOW_EXECUTION={workflow_stage['status']}")

        calculation_outputs = self.lifecycle.stage(run_id, "CALCULATION_PLAN")["outputs"]
        plan_path = Path(calculation_outputs.get("plan_path") or "").resolve(strict=True)
        if _sha256(plan_path).lower() != str(calculation_outputs.get("plan_file_sha256") or "").lower():
            raise ValueError("on-disk CalculationPlan file SHA-256 differs from its frozen lifecycle record")
        plan = CalculationPlan.from_mapping(_load_json(plan_path))
        plan.require_valid()
        dft_profile_metadata = plan.metadata.get("dft_configuration_profile")
        basis_potential_assets = _verify_cp2k_basis_potential_assets(dft_profile_metadata)
        if plan.plan_id != calculation_outputs.get("plan_id") or plan.sha256 != calculation_outputs.get("plan_sha256"):
            raise ValueError("on-disk CalculationPlan differs from the frozen lifecycle Plan")
        run_root = self._run_root(run_id)
        report_path = run_root / "cp2k_input_preparation.json"
        if not report_path.is_file() or report_path.is_symlink():
            raise FileNotFoundError("the immutable CP2K input preparation report is unavailable")
        report = _load_json(report_path)
        report_sha = _sha256(report_path)
        input_generation = report.get("input_generation")
        if (
            isinstance(input_generation, Mapping)
            and input_generation.get("requires_scientific_revalidation")
        ):
            raise RuntimeError(
                "prepared CP2K input differs from the frozen CalculationPlan; scientific revalidation "
                "and a newly reviewed/frozen Plan are required before execution"
            )
        if report.get("status") != "PREPARED_AND_REGISTERED" or report.get("execution_status") != "NOT_STARTED":
            if report.get("status") == "NEEDS_OWNER_DECISION":
                raise RuntimeError(
                    "CP2K input preparation is waiting for an explicit Owner decision; "
                    "no input was written or Artifact registered"
                )
            raise RuntimeError("only a newly prepared, registered CP2K input can enter prepared execution")
        advisor_receipt = report.get("cp2k_advisor_receipt")
        if advisor_receipt is not None and (
            not isinstance(advisor_receipt, Mapping)
            or str(advisor_receipt.get("status") or "").upper() not in {"PASS", "PASS_AFTER_REWRITE"}
        ):
            raise ValueError("prepared CP2K input has no passing generation-time advisor receipt")
        if (
            report.get("project_run_id") != run_id
            or report.get("calculation_plan_id") != plan.plan_id
            or report.get("calculation_plan_sha256") != plan.sha256
        ):
            raise ValueError("prepared input report is not bound to this Project Run's frozen CalculationPlan")

        approval_stage = self.lifecycle.stage(run_id, "MODEL_APPROVAL")
        approval = self.lifecycle.approval(run_id, str(approval_stage["outputs"].get("candidate_id") or ""))
        structure_id = str(approval.get("artifact_id") or "")
        structure_sha = str(approval.get("structure_sha256") or "").lower()
        if (
            report.get("approved_structure_artifact_id") != structure_id
            or str(report.get("approved_structure_sha256") or "").lower() != structure_sha
            or plan.structure.get("artifact_id") != structure_id
            or str(plan.structure.get("sha256") or "").lower() != structure_sha
        ):
            raise ValueError("prepared input, frozen Plan and approved structure Artifact identities differ")

        artifact_root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        recorded_root = Path(
            approval_stage["outputs"].get("data_analysis_project_root") or artifact_root
        ).expanduser().resolve(strict=True)
        if artifact_root != recorded_root or Path(plan.project_root).expanduser().resolve(strict=True) != artifact_root:
            raise ValueError("prepared execution must use the same Data_analysis project root bound at model approval and in the Plan")
        if not callable(getattr(data_analysis_api, "resolve_artifact_path", None)):
            raise ValueError("Data_analysis official resolve_artifact_path API is required")

        record = report.get("input_artifact_record")
        record_sha = str(report.get("input_artifact_record_sha256") or "").lower()
        if not isinstance(record, Mapping) or canonical_json_sha256(dict(record)) != record_sha:
            raise ValueError("persisted Data_analysis Artifact registration receipt is missing or has changed")
        input_id = str(report.get("input_artifact_id") or "")
        input_sha = str(report.get("input_sha256") or "").lower()
        if (
            record.get("artifact_id") != input_id
            or str(record.get("sha256") or "").lower() != input_sha
            or record.get("format_id") != "cp2k_input"
            or record.get("parent_artifact_ids") != [structure_id]
            or report.get("input_parent_artifact_ids") != [structure_id]
        ):
            raise ValueError("registered CP2K input Artifact ID/SHA/format/parent relation is inconsistent")
        events = self.store.events(run_id)
        receipt_event = None
        for event in events:
            if event.get("event") != "CP2K_INPUTS_PREPARED":
                continue
            try:
                payload = json.loads(event.get("payload_json") or "{}")
            except json.JSONDecodeError:
                continue
            if payload.get("preparation_report_sha256") == report_sha:
                receipt_event = payload
        if not isinstance(receipt_event, Mapping) or (
            receipt_event.get("input_artifact_id") != input_id
            or str(receipt_event.get("input_sha256") or "").lower() != input_sha
            or receipt_event.get("input_parent_artifact_ids") != [structure_id]
            or receipt_event.get("input_artifact_record_sha256") != record_sha
            or receipt_event.get("cp2k_advisor_receipt") != advisor_receipt
        ):
            raise ValueError("WorkflowStore has no matching durable CP2K registration/parent-lineage receipt")

        resolved_input = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), input_id)).resolve(strict=True)
        resolved_structure = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), structure_id)).resolve(strict=True)
        if (
            not resolved_input.is_file() or _sha256(resolved_input).lower() != input_sha
            or not resolved_structure.is_file() or _sha256(resolved_structure).lower() != structure_sha
        ):
            raise ValueError("Data_analysis official resolver did not return the exact prepared input and approved structure bytes")
        if Path(report.get("resolved_path") or "").expanduser().resolve(strict=True) != resolved_input:
            raise ValueError("Data_analysis resolver path differs from the path recorded at input preparation")
        if not isinstance(report.get("parser_linter_result"), Mapping) or report["parser_linter_result"].get("status") != "passed":
            raise ValueError("prepared CP2K input has no passing pinned chem-scitoolkit parser/linter result")

        runtime = load_runtime_config(runtime_config)
        backend_id = str(plan.execution.get("backend") or "")
        resources_ref = str(plan.execution.get("resources", {}).get("profile") or "")
        _backend_config, resources = validate_runtime_for_backend(runtime, backend_id, resources_ref)
        # The preparation report records the Advisor's post-rewrite resource
        # selection. Keep the frozen resource profile and package identity intact;
        # pass only scheduler overrides as a separate handoff contract.
        advisor_resources = report.get("resource_context")
        resource_overrides: dict[str, Any] = {}
        if isinstance(advisor_resources, Mapping):
            task_count = advisor_resources.get("ntasks", advisor_resources.get("mpi_ranks"))
            if isinstance(task_count, int) and not isinstance(task_count, bool) and task_count > 0:
                resource_overrides["ntasks"] = task_count
            cpu_count = advisor_resources.get("cpus_per_task")
            if isinstance(cpu_count, int) and not isinstance(cpu_count, bool) and cpu_count > 0:
                resource_overrides["cpus_per_task"] = cpu_count
            memory_value = next((
                advisor_resources[key] for key in ("memory", "mem", "memory_gb", "total_mem_gb", "total_memory_gb", "mem_gb")
                if advisor_resources.get(key) not in (None, "")
            ), None)
            if isinstance(memory_value, (int, float)) and not isinstance(memory_value, bool) and memory_value > 0:
                memory_key = next((key for key in ("memory", "mem") if advisor_resources.get(key) == memory_value), None)
                resource_overrides["memory"] = memory_value if memory_key else f"{memory_value:g}G"
            elif isinstance(memory_value, str) and memory_value.strip():
                resource_overrides["memory"] = memory_value.strip()
        dependencies = []
        runtime_files = dict(runtime.get("input_files") or {})
        for role, declared_names in (
            ("basis", _normalise_cp2k_lookup_names(
                plan.method.get("basis_set_file_name", plan.method.get("basis_file_name")),
                "CalculationPlan method.basis_set_file_name",
            )),
            ("potential", _normalise_cp2k_lookup_names(
                plan.method.get("potential_file_name"),
                "CalculationPlan method.potential_file_name",
            )),
        ):
            supplied = runtime_files.get(role)
            supplied_paths = list(supplied) if isinstance(supplied, (list, tuple)) else [supplied]
            if any(not isinstance(item, str) or not item.strip() for item in supplied_paths):
                raise ValueError(f"runtime input_files.{role} must supply each declared file path")
            if len(supplied_paths) != len(declared_names):
                raise ValueError(
                    f"runtime input_files.{role} file count does not match the declared CP2K lookup file list"
                )
            verified_role_assets = basis_potential_assets.get(role)
            verified_role_assets = (
                verified_role_assets if isinstance(verified_role_assets, list)
                else [verified_role_assets]
            )
            if len(verified_role_assets) != len(declared_names):
                raise ValueError(
                    f"{role} runtime dependency count differs from the individually verified source asset count"
                )
            for index, (supplied_item, expected_name, verified_asset) in enumerate(
                zip(supplied_paths, declared_names, verified_role_assets), start=1
            ):
                if not isinstance(verified_asset, Mapping):
                    raise ValueError(f"{role} dependency #{index} has no per-file source verification record")
                supplied_path = Path(supplied_item).expanduser()
                if supplied_path.is_symlink():
                    raise ValueError(f"{role} dependency #{index} must not be a symlink")
                dependency_path = supplied_path.resolve(strict=True)
                if (
                    not dependency_path.is_file()
                    or dependency_path.name != Path(expected_name).name
                ):
                    raise ValueError(
                        f"{role} dependency #{index} is not a regular file with the declared CP2K lookup filename"
                    )
                dependency_sha = _sha256(dependency_path)
                evidence_id = str(verified_asset.get("evidence_id") or "").strip()
                if (
                    dependency_sha.lower() != str(verified_asset.get("sha256") or "").lower()
                    or not evidence_id
                ):
                    raise ValueError(
                        f"{role} dependency #{index} bytes or EvidenceRef differ from the frozen source asset verification"
                    )
                dependencies.append({
                    "role": role, "path": str(dependency_path), "basename": dependency_path.name,
                    "size_bytes": dependency_path.stat().st_size, "sha256": dependency_sha,
                    "source_evidence_id": evidence_id,
                })

        stages = [
            item for item in plan.calculations
            if item.get("operation") in {
                "cp2k.geo_opt", "cp2k.energy", "cp2k.vibrational_analysis",
            } and not item.get("depends_on", item.get("dependencies", []))
        ]
        if len(stages) != 1:
            raise ValueError("prepared real execution requires exactly one initial CP2K executable stage")
        task = compile_initial_tasks(plan)[0]
        # The WorkflowController invokes the same-project reuse coordinator
        # before backend preflight and any scheduler submission.
        project_info = self.lifecycle.run_info(run_id)
        project_id = str(project_info.get("project_id") or "")
        handoff = {
            "schema_version": "1.0.0",
            "project_run_id": run_id,
            "workflow_run_id": workflow_stage["outputs"].get("workflow_run_id"),
            "task_id": str(task["task_id"]),
            "stage_id": str(task["stage_id"]),
            "plan_id": plan.plan_id,
            "plan_sha256": plan.sha256,
            "plan_path": str(plan_path),
            "plan_file_sha256": _sha256(plan_path),
            "structure_artifact_id": structure_id,
            "structure_sha256": structure_sha,
            "input_artifact_id": input_id,
            "input_sha256": input_sha,
            "input_format_id": "cp2k_input",
            "input_parent_artifact_ids": [structure_id],
            "input_resolved_path": str(resolved_input),
            "input_artifact_record": dict(record),
            "input_artifact_record_sha256": record_sha,
            "preparation_report_sha256": report_sha,
            "input_linter_result": dict(report["parser_linter_result"]),
            "data_analysis_project_root": str(artifact_root),
            "backend_id": backend_id,
            "resource_profile": resources_ref,
            "resource_profile_sha256": canonical_json_sha256(resources),
            "resource_overrides": resource_overrides,
            "dependencies": dependencies,
            "cp2k_advisor_receipt": deepcopy(advisor_receipt),
        }
        from .prepared_input import validate_prepared_input_handoff
        handoff = validate_prepared_input_handoff(handoff)
        requested_outputs = list(stages[0].get("output_files") or [])
        if "cp2k_output" not in requested_outputs:
            requested_outputs.insert(0, "cp2k_output")
        operation = str(task.get("operation") or "")
        if operation == "cp2k.geo_opt" and "optimized_structure" not in requested_outputs:
            requested_outputs.append("optimized_structure")
        elif operation == "cp2k.vibrational_analysis" and "vibrational_analysis" not in requested_outputs:
            requested_outputs.append("vibrational_analysis")
        backend_package = {
            "calculation_operation": str(task["operation"]),
            "resource_profile": resources_ref,
            "inputs": [{
                "artifact_id": input_id,
                "sha256": input_sha,
                "format_id": "cp2k_input",
                "role": "primary_input",
            }],
            "dependencies": [{
                "reference": "sha256:" + item["sha256"],
                "sha256": item["sha256"],
                "format_id": None,
                "role": item["role"],
                "name": item["basename"],
            } for item in dependencies],
            "requested_outputs": requested_outputs,
        }
        package_id, package_sha256 = package_identity(backend_package)
        backend_package["package_id"] = package_id
        backend_package["package_sha256"] = package_sha256
        handoff["backend_package"] = backend_package
        if authorize_submission:
            if not isinstance(authorization_ref, str) or not authorization_ref.strip():
                return {
                    "status": "BLOCKED",
                    "reason": "authorize_submission=True requires authorization_ref from the selected backend's existing authorization flow",
                    "workflow_run_created": False,
                    "submission_authorized": False,
                    "package_sha256": package_sha256,
                }
            handoff["authorization_source"] = "backend_existing_user_authorization"
            handoff["authorization"] = {
                "authorization_ref": authorization_ref.strip(),
                "package_sha256": package_sha256,
                "calculation_operation": str(task["operation"]),
                "authorization_source": handoff["authorization_source"],
            }
        adapter = build_real_workflow_adapter(plan, plan.project_root, runtime_config)
        if isinstance(adapter, UnavailableWorkflowAdapter):
            return {"status": "UNAVAILABLE", "reason": adapter.reason, "workflow_run_created": False}
        preflight = adapter.preflight_prepared(task, handoff, hpc_preflight=True)
        if not preflight.get("ready"):
            return {
                "status": "BLOCKED", "preflight": dict(preflight),
                "workflow_run_created": False, "submission_authorized": False,
            }
        if not authorize_submission:
            return {
                "status": "PREFLIGHT_READY", "preflight": dict(preflight),
                "workflow_run_created": False, "submission_authorized": False,
                "input_artifact_id": input_id, "input_sha256": input_sha,
                "backend": backend_id, "resource_profile": resources_ref,
            }

        from .project_task_integration import (
            coordinate_workflow_task_reuse,
            synchronize_workflow_plan_progress,
        )

        def reuse_task(active_plan, active_task):
            return coordinate_workflow_task_reuse(
                active_plan, project_id, active_task,
                data_analysis_api, artifact_root, self.store,
            )

        def sync_progress(active_workflow_run_id, active_task, active_plan):
            return synchronize_workflow_plan_progress(
                self.store, active_workflow_run_id, active_plan,
                data_analysis_api, artifact_root,
            )

        controller = WorkflowController(
            self.store, adapter,
            task_reuse_callback=reuse_task,
            after_task_callback=sync_progress,
        )
        existing_workflow = None
        self.store._db.execute("BEGIN IMMEDIATE")
        try:
            # Serialize first-time Workflow Run creation for this Project Run. A
            # concurrent CLI invocation must reuse the same durable Workflow Run,
            # never create a second run that could independently submit the task.
            latest_workflow_stage = self.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")
            latest_stage_status = latest_workflow_stage["status"]
            existing_workflow = latest_workflow_stage["outputs"].get("workflow_run_id")
            if latest_stage_status not in {"PENDING", "RUNNING"}:
                raise RuntimeError(
                    f"WORKFLOW_EXECUTION changed to {latest_stage_status} during prepared execution"
                )
            if existing_workflow:
                if latest_stage_status != "RUNNING":
                    raise RuntimeError("persisted Workflow Run ID is inconsistent with Project lifecycle state")
                workflow_run_id = str(existing_workflow)
                workflow_info = self.store.run_info(workflow_run_id)
                if (
                    workflow_info.get("execution_mode") != "real"
                    or workflow_info.get("plan_id") != plan.plan_id
                    or workflow_info.get("plan_hash") != plan.sha256
                ):
                    raise ValueError("existing Workflow Run is not the exact real-mode frozen CalculationPlan")
            else:
                if latest_stage_status != "PENDING":
                    raise RuntimeError(
                        "WORKFLOW_EXECUTION is RUNNING without a durable Workflow Run ID; refusing duplicate creation"
                    )
                workflow_run_id = controller.create(plan)

            handoff["workflow_run_id"] = workflow_run_id
            task_row = self.store.task(workflow_run_id, str(task["task_id"]))
            try:
                runtime_state = json.loads(task_row.get("result_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                runtime_state = {}
            if not isinstance(runtime_state, dict):
                runtime_state = {}
            runtime_state["prepared_input_handoff"] = handoff
            self.store.update_task(
                workflow_run_id, str(task["task_id"]), str(task_row["status"]),
                result=runtime_state, merge_result=False,
            )
            plan_outputs = dict(calculation_outputs)
            plan_outputs.update({"workflow_run_id": workflow_run_id, "workflow_run_created": not bool(existing_workflow)})
            self.lifecycle.transition(run_id, "CALCULATION_PLAN", "COMPLETED", outputs=plan_outputs)
            self.lifecycle.transition(run_id, "WORKFLOW_EXECUTION", "RUNNING", outputs={
                "workflow_run_id": workflow_run_id, "execution_mode": "real",
                "calculation_plan_id": plan.plan_id, "calculation_plan_sha256": plan.sha256,
                "input_artifact_id": input_id, "input_sha256": input_sha,
                "prepared_input_handoff_schema": "1.0.0", "submission_authorized": True,
            })
            self.store._db.execute("COMMIT")
        except Exception:
            if self.store._db.in_transaction:
                self.store._db.execute("ROLLBACK")
            raise
        workflow_status = controller.resume(workflow_run_id, plan) if existing_workflow else controller.run(workflow_run_id, plan)
        workflow_report = controller.report(workflow_run_id)
        workflow_report_path = _write_json(run_root / "workflow_report.json", workflow_report)
        terminal = (
            "COMPLETED" if workflow_status == "COMPLETED"
            else "RUNNING" if workflow_status in {
                "SUBMITTED", "QUEUED", "RUNNING", "SUBMISSION_UNKNOWN", "INTERRUPTED_RECOVERY",
            }
            else "BLOCKED" if workflow_status in {"BLOCKED", "UNAVAILABLE", "LOCKED"}
            else "FAILED"
        )
        self.lifecycle.transition(run_id, "WORKFLOW_EXECUTION", terminal, outputs={
            "workflow_run_id": workflow_run_id, "execution_mode": "real",
            "workflow_status": workflow_status, "workflow_report": str(workflow_report_path),
            "input_artifact_id": input_id, "input_sha256": input_sha,
            "submission_authorized": True,
        }, error=None if terminal in {"COMPLETED", "RUNNING"} else f"Real Workflow ended as {workflow_status}")
        execution_record = {
            "status": workflow_status, "project_run_id": run_id,
            "workflow_run_id": workflow_run_id, "input_artifact_id": input_id,
            "input_sha256": input_sha, "backend": backend_id,
            "resource_profile": resources_ref, "submission_authorized": True,
            "workflow_report": str(workflow_report_path),
            "workflow_report_sha256": _sha256(workflow_report_path),
        }
        execution_path = _write_json(run_root / "cp2k_execution_status.json", execution_record)
        execution_record["record_path"] = str(execution_path)
        return execution_record

    @staticmethod
    def _require_same_calculation_plan(candidate: CalculationPlan, frozen: CalculationPlan,
                                       *, source: str) -> None:
        if (candidate.plan_id != frozen.plan_id
                or candidate.sha256 != frozen.sha256
                or candidate.as_dict() != frozen.as_dict()):
            raise ValueError(
                f"{source} CalculationPlan differs from the WorkflowStore-frozen Plan "
                f"(plan_id={frozen.plan_id}, sha256={frozen.sha256})"
            )

    def _load_frozen_workflow_plan(self, workflow_run_id: str) -> tuple[CalculationPlan, dict]:
        info = self.store.run_info(workflow_run_id)
        try:
            persisted_json = json.loads(info["plan_json"])
            frozen = CalculationPlan.from_mapping(persisted_json)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError("WorkflowStore contains an unreadable frozen CalculationPlan") from exc
        normalized = frozen.as_dict()
        if (persisted_json != normalized
                or frozen.plan_id != info["plan_id"]
                or frozen.sha256 != info["plan_hash"]):
            raise ValueError(
                "WorkflowStore frozen CalculationPlan integrity failed: plan_json, plan_id and plan_hash disagree"
            )
        frozen.require_valid()
        return frozen, info

    def resume_mock(self, run_id: str, *, data_analysis_api,
                    model_config: Mapping[str, Any] | None = None,
                    calculation_plan_data: Mapping[str, Any] | None = None,
                    preview_renderer=None, structure_writer=None, validator=None) -> dict:
        """Resume a project using Mock workflow only; production execution is not exposed here."""
        if _stage_status(self.lifecycle, run_id, "PLAN_COMPILE") != "COMPLETED":
            return self.status(run_id)
        if _stage_status(self.lifecycle, run_id, "EVIDENCE_REVIEW") != "COMPLETED":
            return self.status(run_id)
        root = self._run_root(run_id)
        root.mkdir(parents=True, exist_ok=True)
        model_config_path = root / "model_spec_bundle.json"
        plan_path = root / "calculation_plan_input.json"
        model_generation_pending = _stage_status(self.lifecycle, run_id, "MODEL_GENERATE") == "PENDING"
        if model_config is not None and model_generation_pending:
            _write_json(model_config_path, model_config)
        if _stage_status(self.lifecycle, run_id, "MODEL_GENERATE") == "PENDING":
            if calculation_plan_data is not None:
                _write_json(plan_path, calculation_plan_data)
            if not model_config_path.is_file() or preview_renderer is None:
                raise ValueError("first project resume requires a ModelSpec bundle and a 3D preview renderer")
            self.generate_models(run_id, _load_json(model_config_path),
                                 data_analysis_api=data_analysis_api,
                                 preview_renderer=preview_renderer,
                                 structure_writer=structure_writer, validator=validator)
            return self.status(run_id)
        approval_stage = _stage_status(self.lifecycle, run_id, "MODEL_APPROVAL")
        if approval_stage == "AWAITING_APPROVAL":
            # Before a Workflow Run exists the owner may still provide the
            # complete Plan that will be compiled after explicit approval.
            if calculation_plan_data is not None:
                _write_json(plan_path, calculation_plan_data)
            return self.status(run_id)
        if approval_stage != "COMPLETED" or _stage_status(self.lifecycle, run_id, "MODEL_ARTIFACT_FREEZE") != "COMPLETED":
            return self.status(run_id)

        approval = self.lifecycle.approval(
            run_id, self.lifecycle.stage(run_id, "MODEL_APPROVAL")["outputs"]["candidate_id"]
        )
        candidate_id = approval["candidate_id"]
        pipeline_result = _load_json(
            self.lifecycle.stage(run_id, "MODEL_APPROVAL")["outputs"]["pipeline_result"]
        )
        candidate = next(item for item in pipeline_result["candidate_results"]
                         if item["candidate_id"] == candidate_id)
        structure_path = Path(candidate["structure_path"])
        if not verify_frozen_structure(
            approval, structure_path,
            project_adapter_id=self._project_adapter_reference(run_id)[0],
        ):
            raise ValueError("approved structure changed after freeze")

        calculation_stage_outputs = self.lifecycle.stage(run_id, "CALCULATION_PLAN")["outputs"]
        existing_workflow = calculation_stage_outputs.get("workflow_run_id")
        if existing_workflow:
            # Once a Workflow Run exists, its WorkflowStore plan_json/plan_hash
            # is the only executable Plan. Check every supplied representation
            # before any input/final Plan file can be overwritten.
            frozen_plan, workflow_info = self._load_frozen_workflow_plan(existing_workflow)
            if (calculation_stage_outputs.get("plan_id") != frozen_plan.plan_id
                    or calculation_stage_outputs.get("plan_sha256") != frozen_plan.sha256):
                raise ValueError("ProjectLifecycle CalculationPlan reference differs from WorkflowStore frozen Plan")

            if not plan_path.is_file():
                raise ValueError("frozen Workflow Run is missing its original calculation_plan_input.json")
            disk_plan = self._bind_approved_calculation_plan(
                run_id, _load_json(plan_path), approval
            )
            self._require_same_calculation_plan(disk_plan, frozen_plan, source="On-disk input")
            if calculation_plan_data is not None:
                supplied_plan = self._bind_approved_calculation_plan(
                    run_id, calculation_plan_data, approval
                )
                self._require_same_calculation_plan(
                    supplied_plan, frozen_plan, source="Newly supplied"
                )

            plan_file = root / "calculation_plan.json"
            if not plan_file.is_file():
                raise ValueError("frozen Workflow Run is missing its final calculation_plan.json")
            frozen_file_plan = CalculationPlan.from_mapping(_load_json(plan_file))
            self._require_same_calculation_plan(
                frozen_file_plan, frozen_plan, source="Persisted final"
            )
            plan_hash = _sha256(plan_file)
            workflow_stage_outputs = self.lifecycle.stage(run_id, "WORKFLOW_EXECUTION")["outputs"]
            recorded_file_hash = workflow_stage_outputs.get("calculation_plan_sha256")
            if recorded_file_hash and recorded_file_hash != plan_hash:
                raise ValueError("Persisted final CalculationPlan file SHA-256 differs from its recorded value")
            # Resume with the exact object reconstructed from the WorkflowStore,
            # never with a caller-provided or disk-recompiled replacement.
            plan = frozen_plan
            workflow_run_id = existing_workflow
        else:
            # First Workflow Run: the complete input is still editable only
            # until this point. Persist it once, bind the approved Artifact ID/SHA,
            # validate and freeze the compiled Plan before creating the Run.
            approval_outputs = self.lifecycle.stage(run_id, "MODEL_APPROVAL")["outputs"]
            pipeline_result_path = approval_outputs.get("pipeline_result")
            planning_mode = bool(
                pipeline_result_path and Path(pipeline_result_path).is_file()
                and _load_json(pipeline_result_path).get("planning_mode") == "scientific_planning_core"
            )
            if planning_mode:
                if calculation_plan_data is not None:
                    raise ValueError("Scientific Planning Core owns CalculationPlan compilation; caller-supplied Plan JSON is rejected")
                planner_context_path = self.lifecycle.stage(run_id, "MODEL_GENERATE")["outputs"].get("planner_context_path")
                bundle_path = self.lifecycle.stage(run_id, "MODEL_GENERATE")["outputs"].get("planning_bundle_path")
                if not planner_context_path or not bundle_path:
                    raise ValueError("Planning Core bundle/context references are missing from MODEL_GENERATE")
                context = _load_json(planner_context_path)
                bundle = _load_json(bundle_path)
                from .scientific_planning.calculation_plan_compiler import compile_runtime_calculation_plan
                approval_stage_outputs = self.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["outputs"]
                approval_record_path = Path(approval_stage_outputs["approval_record"])
                approval_ref = {
                    "object_type": "ModelApproval",
                    "object_id": str(approval["candidate_id"]),
                    "schema_version": "1.0.0",
                    "sha256": _sha256(approval_record_path),
                }
                from .scientific_planning.calculation_plan_compiler import (
                    compile_runtime_calculation_plan, build_frozen_calculation_plan_object,
                )
                runtime_plan = compile_runtime_calculation_plan(
                    project_id=str(context["project_id"]), project_root=str(root),
                    title=str(context["planning_config"].get("title") or bundle["scientific_intent"]["research_question"]),
                    scientific_question=str(bundle["scientific_intent"]["research_question"]),
                    model_recipe=bundle["model_recipes"][0], method_plan=bundle["method_plan"],
                    execution_plan=bundle["execution_plan"], qc_plan=bundle["qc_plan"],
                    runtime_config=context["runtime_config"],
                    runtime_execution=context["runtime_execution"],
                    approved_artifact={"artifact_id": approval["artifact_id"],
                                        "structure_sha256": approval["structure_sha256"]},
                    approval_ref=approval_ref,
                )
                # The existing CalculationPlan metadata carries the approved
                # profile identity into the immutable runtime projection.
                dft_decision = next((
                    item for item in (bundle.get("method_plan") or {}).get("decision_records", [])
                    if isinstance(item, Mapping)
                    and item.get("subject") == "CP2K DFT configuration profile"
                ), None)
                if isinstance(dft_decision, Mapping) and dft_decision.get("status") == "APPROVED_BY_USER":
                    selected_profile = dft_decision.get("selected_value")
                    if isinstance(selected_profile, Mapping):
                        runtime_plan = CalculationPlan.from_mapping({
                            **runtime_plan.as_dict(),
                            "metadata": {
                                **dict(runtime_plan.metadata or {}),
                                "dft_configuration_profile": deepcopy(dict(selected_profile)),
                            },
                        })
                runtime_plan.require_valid()
                frozen_plan_object = build_frozen_calculation_plan_object(
                    bundle=bundle, runtime_plan=runtime_plan, approval_ref=approval_ref,
                    frozen_at=str(approval.get("approved_at") or ""),
                )
                planning_directory = Path(planner_context_path).parent
                frozen_object_path = planning_directory / "calculation_plan_object.json"
                from .scientific_planning.bundle import write_immutable_json
                write_immutable_json(frozen_object_path, frozen_plan_object)
                calculation_index_entry = {
                    "object_type": "CalculationPlan",
                    "object_id": frozen_plan_object["plan_id"],
                    "schema_version": frozen_plan_object["schema_version"],
                    "sha256": frozen_plan_object["sha256"],
                    "approval_ref": approval_ref,
                    "runtime_projection_sha256": runtime_plan.sha256,
                }
                write_immutable_json(
                    planning_directory / "calculation_plan_object.index.json",
                    calculation_index_entry,
                )
                if plan_path.exists():
                    existing = CalculationPlan.from_mapping(_load_json(plan_path))
                    self._require_same_calculation_plan(existing, runtime_plan, source="Existing generated input")
                else:
                    _write_json(plan_path, runtime_plan.as_dict())
            else:
                if calculation_plan_data is not None:
                    _write_json(plan_path, calculation_plan_data)
                if not plan_path.is_file():
                    raise ValueError("approved model is frozen; an explicit complete CalculationPlan JSON is required")
            plan = self._bind_approved_calculation_plan(
                run_id, _load_json(plan_path), approval
            )
            plan.require_valid()
            plan_file = _write_json(root / "calculation_plan.json", plan.as_dict())
            plan_hash = _sha256(plan_file)

            controller = WorkflowController(self.store, MockCP2KWorkflowAdapter())
            workflow_run_id = self.lifecycle.create_calculation_run(
                run_id, candidate_id, structure_path, plan, controller,
            )
            if planning_mode:
                calculation_outputs = self.lifecycle.stage(run_id, "CALCULATION_PLAN")["outputs"]
                calculation_outputs.update({
                    "planning_calculation_plan_object_path": str(frozen_object_path),
                    "planning_calculation_plan_object_sha256": frozen_plan_object["sha256"],
                    "runtime_calculation_plan_sha256": runtime_plan.sha256,
                })
                self.lifecycle.transition(run_id, "CALCULATION_PLAN", "COMPLETED",
                                          outputs=calculation_outputs)

        # Candidate package registration already bound Data_analysis to this
        # project root. All subsequent derived Artifacts and Analysis Runs must
        # use that same registry root and namespace.
        data_analysis_project_root = root / "model_candidates"
        if pipeline_result.get("planning_mode") == "scientific_planning_core":
            planner_context_path = self.lifecycle.stage(run_id, "MODEL_GENERATE")["outputs"].get("planner_context_path")
            if planner_context_path:
                planner_context = _load_json(planner_context_path)
                configured_root = planner_context.get("data_analysis_project_root")
                if configured_root:
                    data_analysis_project_root = Path(configured_root)
        adapter = _RegisteredMockAdapter(
            MockCP2KWorkflowAdapter(), data_analysis_api, data_analysis_project_root,
            approval["artifact_id"], structure_path,
        )
        controller = WorkflowController(self.store, adapter)
        self.lifecycle.transition(run_id, "WORKFLOW_EXECUTION", "RUNNING",
                                   outputs={"workflow_run_id": workflow_run_id,
                                            "execution_mode": "mock", "calculation_plan_sha256": plan_hash})
        workflow_status = (
            controller.resume(workflow_run_id, plan) if existing_workflow
            else controller.run(workflow_run_id, plan)
        )
        workflow_report = controller.report(workflow_run_id)
        _write_json(root / "workflow_report.json", workflow_report)
        if workflow_status != "COMPLETED":
            terminal = "BLOCKED" if workflow_status in {"BLOCKED", "UNAVAILABLE", "LOCKED",
                                                         "INTERRUPTED_RECOVERY", "SUBMISSION_UNKNOWN"} else "FAILED"
            self.lifecycle.transition(run_id, "WORKFLOW_EXECUTION", terminal,
                outputs={"workflow_run_id": workflow_run_id, "workflow_status": workflow_status,
                         "workflow_report": str(root / "workflow_report.json")},
                error=f"Mock Workflow ended as {workflow_status}")
            return self.status(run_id)
        self.lifecycle.transition(run_id, "WORKFLOW_EXECUTION", "COMPLETED",
            outputs={"workflow_run_id": workflow_run_id, "workflow_status": workflow_status,
                     "workflow_report": str(root / "workflow_report.json")})
        self.lifecycle.transition(run_id, "RESULT_DELIVERY", "RUNNING")
        final_path = root / "final_project_report.json"
        self.lifecycle.transition(run_id, "RESULT_DELIVERY", "COMPLETED",
                                  outputs={"final_report": str(final_path)})
        final_report = self.report(run_id, write=False)
        _write_json(final_path, final_report)
        delivery_outputs = self.lifecycle.stage(run_id, "RESULT_DELIVERY")["outputs"]
        delivery_outputs["final_report_sha256"] = _sha256(final_path)
        self.lifecycle.transition(run_id, "RESULT_DELIVERY", "COMPLETED",
                                  outputs=delivery_outputs)
        return self.status(run_id)

    def status(self, run_id: str) -> dict:
        info = self.lifecycle.run_info(run_id)
        stages = self.lifecycle.stages(run_id)
        cp2k_path = self._run_root(run_id) / "cp2k_input_preparation.json"
        cp2k_preparation = _load_json(cp2k_path) if cp2k_path.is_file() else None
        return {
            "project_run_id": run_id, "project_id": info["project_id"], "status": info["status"],
            "compilation_status": info["manifest"].get("compilation_status"),
            "review_status": next((x["status"] for x in stages if x["stage"] == "EVIDENCE_REVIEW"), "PENDING"),
            "source_lineage": self._source_lineage(run_id),
            "created_at": info["created_at"], "updated_at": info["updated_at"],
            "stages": [{"stage": x["stage"], "status": x["status"], "error": x["error"],
                        "outputs": x["outputs"]} for x in stages],
            "blocking_diagnostics": [x for x in info["manifest"].get("diagnostics", [])
                                     if x.get("blocks_execution")],
            "workflow_run_id": next((x["outputs"].get("workflow_run_id") for x in stages
                                     if x["outputs"].get("workflow_run_id")), None),
            "cp2k_input_preparation": cp2k_preparation,
        }

    def report(self, run_id: str, *, write: bool = True) -> dict:
        info = self.lifecycle.run_info(run_id)
        manifest = info["manifest"]
        stages = self.lifecycle.stages(run_id)
        root = self._run_root(run_id)
        approval_stage = next(x for x in stages if x["stage"] == "MODEL_APPROVAL")
        freeze_stage = next(x for x in stages if x["stage"] == "MODEL_ARTIFACT_FREEZE")
        workflow_stage = next(x for x in stages if x["stage"] == "WORKFLOW_EXECUTION")
        workflow_report = None
        workflow_id = self.status(run_id)["workflow_run_id"]
        if workflow_id:
            try:
                plan_info = self.store.run_info(workflow_id)
                plan_controller = WorkflowController(self.store, MockCP2KWorkflowAdapter())
                workflow_report = plan_controller.report(workflow_id)
                workflow_report["calculation_plan"] = json.loads(plan_info["plan_json"])
            except KeyError:
                workflow_report = {"workflow_run_id": workflow_id, "diagnostic": "Workflow Run not found"}
        candidate_pipeline = None
        pipeline_path = approval_stage["outputs"].get("pipeline_result")
        if pipeline_path and Path(pipeline_path).is_file():
            candidate_pipeline = _load_json(pipeline_path)
        approval_record = None
        if freeze_stage["outputs"].get("approval_record"):
            record_path = Path(freeze_stage["outputs"]["approval_record"])
            if record_path.is_file():
                approval_record = _load_json(record_path)
        approval_integrity = False
        structure_integrity = False
        if approval_record:
            try:
                project_adapter = self._project_adapter_for_run(
                    run_id,
                    required_capabilities=("approval_record_integrity", "approved_structure_verification"),
                )
                approval_integrity = project_adapter.verify_approval_record_integrity(approval_record)
            except Exception:
                # Reports remain readable, but missing/incompatible verifiers never pass.
                project_adapter = None
                approval_integrity = False
            if candidate_pipeline:
                candidate = next((item for item in candidate_pipeline.get("candidate_results", [])
                                  if item.get("candidate_id") == approval_record.get("candidate_id")), None)
                if candidate and candidate.get("structure_path"):
                    structure_integrity = bool(
                        project_adapter
                        and project_adapter.verify_approval_record(approval_record, candidate["structure_path"])
                    )
        planning_bundle = None
        planning_index = None
        planning_outputs = self.lifecycle.stage(run_id, "MODEL_GENERATE")["outputs"]
        planning_path = planning_outputs.get("planning_bundle_path")
        if planning_path and Path(planning_path).is_file():
            planning_bundle = _load_json(planning_path)
            index_path = Path(planning_path).with_name("planning_index.json")
            if index_path.is_file():
                planning_index = _load_json(index_path)
        calculation_plan_object = None
        calculation_plan_object_path = (
            self.lifecycle.stage(run_id, "CALCULATION_PLAN")["outputs"].get("planning_calculation_plan_object_path")
        )
        if calculation_plan_object_path and Path(calculation_plan_object_path).is_file():
            calculation_plan_object = _load_json(calculation_plan_object_path)
        result = {
            "schema_version": "1.0.0", "project_run_id": run_id, "project_id": info["project_id"],
            "project_status": info["status"],
            "compilation_status": manifest.get("compilation_status"),
            "review_status": _stage_status(self.lifecycle, run_id, "EVIDENCE_REVIEW"),
            "created_at": info["created_at"],
            "source_lineage": self._source_lineage(run_id),
            "source_document": manifest.get("source_document"),
            "manifest": manifest, "manifest_sha256": _sha256(root / "manifest.json") if (root / "manifest.json").is_file() else None,
            "confirmations": manifest.get("confirmations", []),
            "model_pipeline": candidate_pipeline, "scientific_planning_bundle": planning_bundle,
            "scientific_planning_index": planning_index,
            "scientific_calculation_plan": calculation_plan_object,
            "cp2k_input_preparation": (
                _load_json(root / "cp2k_input_preparation.json")
                if (root / "cp2k_input_preparation.json").is_file() else None
            ),
            "approval_record": approval_record,
            "approval_integrity_verified": approval_integrity,
            "approved_structure_current_sha_verified": structure_integrity,
            "approval_artifact_id": (approval_record or {}).get("artifact_id"),
            "approval_structure_sha256": (approval_record or {}).get("structure_sha256"),
            "approval_validation_report_sha256": (approval_record or {}).get("validation_report_sha256"),
            "workflow_run_id": workflow_id, "workflow": workflow_report,
            "stages": stages,
            "diagnostics": {
                "blocking": [x for x in manifest.get("diagnostics", []) if x.get("blocks_execution")],
                "unresolved": manifest.get("unresolved_structured_fields", []),
                "unconfirmed_claims": manifest.get("unresolved_definitions", []),
                "workflow_error": workflow_stage["error"],
            },
        }
        if write:
            final_path = root / "final_project_report.json"
            for item in result["stages"]:
                if item["stage"] == "RESULT_DELIVERY":
                    item["outputs"].pop("final_report_sha256", None)
            _write_json(final_path, result)
            digest = _sha256(final_path)
            delivery_stage = self.lifecycle.stage(run_id, "RESULT_DELIVERY")
            # A report is queryable while the Run is still under review. Do not
            # transition or mark RESULT_DELIVERY complete merely because a report
            # was requested before model approval and calculation stages.
            if delivery_stage["status"] != "PENDING":
                delivery_outputs = delivery_stage["outputs"]
                delivery_outputs.update({"final_report": str(final_path), "final_report_sha256": digest})
                self.lifecycle.transition(
                    run_id, "RESULT_DELIVERY", delivery_stage["status"],
                    outputs=delivery_outputs,
                )
            result["final_report_path"] = str(final_path)
            result["final_report_sha256"] = digest
        return result




    def check_dedup(
        self,
        project_run_id: str,
        *,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
        task_id: str | None = None,
    ) -> dict:
        """Read-only preflight for exact same-project reusable subtask results."""
        from .calculation_plan import CalculationPlan
        from .project_task_integration import check_dedup_targets

        stage = self.lifecycle.stage(project_run_id, "CALCULATION_PLAN")
        if stage["status"] != "COMPLETED":
            raise RuntimeError("check-dedup requires a frozen CalculationPlan")
        outputs = stage.get("outputs") or {}
        plan_path = Path(outputs.get("plan_path") or "").expanduser().resolve(strict=True)
        if _sha256(plan_path).lower() != str(outputs.get("plan_file_sha256") or "").lower():
            raise ValueError("CalculationPlan file SHA-256 differs from its frozen lifecycle record")
        plan = CalculationPlan.from_mapping(_load_json(plan_path))
        plan.require_valid()
        if plan.plan_id != outputs.get("plan_id") or plan.sha256 != outputs.get("plan_sha256"):
            raise ValueError("CalculationPlan differs from the frozen lifecycle identity")
        approval = self.lifecycle.stage(project_run_id, "MODEL_APPROVAL")
        recorded_root = Path(
            approval["outputs"].get("data_analysis_project_root") or data_analysis_project_root
        ).expanduser().resolve(strict=True)
        selected_root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        if selected_root != recorded_root or Path(plan.project_root).expanduser().resolve(strict=True) != selected_root:
            raise ValueError("check-dedup must use the exact Data_analysis project root bound to this frozen Plan")
        project = self.lifecycle.run_info(project_run_id)["project_id"]
        result = check_dedup_targets(
            plan, str(project), data_analysis_api, selected_root, self.store,
            task_id=task_id,
        )
        self.store.event(project_run_id, None, "SUBTASK_DEDUP_PREFLIGHT", {
            "status": result.get("status"),
            "reusable_task_count": result.get("reusable_task_count", 0),
            "task_id": task_id,
        })
        return result

    def recovery_brief(
        self,
        project_run_id: str,
        *,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
    ) -> dict:
        """Return read-back QC briefs and plan DAG progress for a recovered Run."""
        workflow_run_id = self.status(project_run_id).get("workflow_run_id")
        if not workflow_run_id:
            return {
                "status": "BLOCKED_NO_WORKFLOW_RUN",
                "project_run_id": project_run_id,
                "subtask_briefs": [],
                "plan_progress": {
                    "total_tasks": 0, "completed_tasks": 0,
                    "completion_ratio": 0.0, "ready_to_submit_task_ids": [],
                },
            }
        workflow_info = self.store.run_info(str(workflow_run_id))
        persisted = json.loads(workflow_info["plan_json"])
        if persisted.get("source_kind") == "USER_SUPPLIED":
            from .user_supplied import UserSuppliedWorkflowPlan
            plan = UserSuppliedWorkflowPlan.from_mapping(persisted)
        else:
            plan, _ = self._load_frozen_workflow_plan(str(workflow_run_id))
        project_id = str(self.lifecycle.run_info(project_run_id).get("project_id") or "")
        from .project_task_integration import evaluate_workflow_recovery
        return evaluate_workflow_recovery(
            self.store, str(workflow_run_id), plan, data_analysis_api,
            data_analysis_project_root, project_id=project_id,
        )

    def deliver_final_report(
        self,
        project_run_id: str,
        *,
        data_analysis_api: Any,
        data_analysis_project_root: str | Path,
        force_partial_report: bool = False,
        data_analysis_source_root: str | Path | None = None,
        requested_visualizations: Sequence[Any] = (),
        visualization_executor: Any | None = None,
        auto_discover_visualizations: bool = False,
    ) -> dict:
        """Gate and register the four provenance-first final Project deliverables."""
        from .calculation_plan import CalculationPlan
        from .final_project_report import (
            BLOCKED_WAITING_FOR_SUBTASKS, evaluate_final_report_gate,
        )
        from .project_task_integration import generate_project_final_report

        calculation_stage = self.lifecycle.stage(project_run_id, "CALCULATION_PLAN")
        if calculation_stage["status"] != "COMPLETED":
            missing = [{
                "task_id": "[CALCULATION_PLAN]",
                "status": calculation_stage["status"],
                "quality_status": "MISSING",
                "reason": "CalculationPlan is not frozen",
            }]
            return {
                "status": BLOCKED_WAITING_FOR_SUBTASKS,
                "project_run_id": project_run_id,
                "gate": {
                    "status": BLOCKED_WAITING_FOR_SUBTASKS,
                    "allowed": False, "report_mode": None,
                    "missing_subtasks": missing,
                },
                "missing_subtasks": missing,
            }
        outputs = calculation_stage.get("outputs") or {}
        plan_path = Path(outputs.get("plan_path") or "").expanduser().resolve(strict=True)
        if _sha256(plan_path).lower() != str(outputs.get("plan_file_sha256") or "").lower():
            raise ValueError("CalculationPlan file SHA-256 differs from its frozen lifecycle record")
        plan = CalculationPlan.from_mapping(_load_json(plan_path))
        plan.require_valid()
        if plan.plan_id != outputs.get("plan_id") or plan.sha256 != outputs.get("plan_sha256"):
            raise ValueError("CalculationPlan differs from the frozen lifecycle identity")
        approval = self.lifecycle.stage(project_run_id, "MODEL_APPROVAL")
        recorded_root = Path(
            approval["outputs"].get("data_analysis_project_root") or data_analysis_project_root
        ).expanduser().resolve(strict=True)
        selected_root = Path(data_analysis_project_root).expanduser().resolve(strict=True)
        if selected_root != recorded_root or Path(plan.project_root).expanduser().resolve(strict=True) != selected_root:
            raise ValueError("final report must use the Data_analysis project root bound to the frozen Plan")
        workflow_run_id = self.lifecycle.stage(
            project_run_id, "WORKFLOW_EXECUTION"
        )["outputs"].get("workflow_run_id")
        if not workflow_run_id:
            pending_tasks = [{
                "task_id": str(item.get("task_id") or item.get("id") or f"subtask-{index + 1}"),
                "status": "PENDING",
                "qc": {"status": "NOT_ASSESSED"},
                "reason": "no Workflow Run has been created for this calculation task",
            } for index, item in enumerate(plan.calculations)]
            gate = evaluate_final_report_gate(
                all_tasks_completed=False,
                explicit_user_request=force_partial_report,
                subtasks=pending_tasks,
            )
            missing = [dict(item) for item in gate.missing_subtasks]
            payload = {
                "status": (
                    BLOCKED_WAITING_FOR_SUBTASKS
                    if not force_partial_report else "BLOCKED_NO_QC_PASSED_RESULTS"
                ),
                "project_run_id": project_run_id,
                "gate": gate.to_dict(),
                "missing_subtasks": missing,
                "reason": (
                    "no Workflow Run exists; there are no registered calculation outputs "
                    "from which to build even an interim report"
                    if force_partial_report else None
                ),
            }
        else:
            project_info = self.lifecycle.run_info(project_run_id)
            payload = generate_project_final_report(
                self.store, str(workflow_run_id),
                project_id=str(project_info["project_id"]),
                project_run_id=project_run_id,
                calculation_plan=plan, calculation_plan_frozen=True,
                data_analysis_api=data_analysis_api,
                project_root=selected_root,
                force_partial_report=force_partial_report,
                data_analysis_source_root=data_analysis_source_root,
                requested_visualizations=requested_visualizations,
                visualization_executor=visualization_executor,
                auto_discover_visualizations=auto_discover_visualizations,
            )
        self.store.event(project_run_id, None, "FINAL_PROJECT_REPORT_GATE_AND_DELIVERY", {
            "status": payload.get("status"),
            "workflow_run_id": workflow_run_id,
            "force_partial_report": bool(force_partial_report),
            "deliverables": sorted((payload.get("deliverables") or {}).keys()),
        })
        return payload

def validate_user_supplied_package(
    package, *, runtime_config: Mapping[str, Any], cp2k_version: str,
    structure_target_id: str, report_path: str | Path,
) -> dict[str, Any]:
    """Validate an immutable USER_SUPPLIED package against the selected native backend."""
    from .user_supplied import build_real_cp2k_input_linter

    project_root = Path(
        str((runtime_config.get("data_analysis") or {}).get("project_root") or "")
    ).expanduser().resolve(strict=True)
    linter = build_real_cp2k_input_linter(
        runtime_config, project_root, package_root=package.package_path,
    )
    report = package.validate(
        cp2k_version=cp2k_version,
        linter=linter,
        execution_target=runtime_config.get("execution") or {},
        structure_target_id=structure_target_id,
    )
    output = Path(report_path).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    _write_json(output, report)
    return report


def confirm_user_supplied_package(
    package, report: Mapping[str, Any], *, runtime_config: Mapping[str, Any],
    actor: str, confirm_exact_package: bool,
) -> dict[str, Any]:
    """Persist explicit authorization for the exact report/package/runtime tuple."""
    return package.confirm_execution(
        report,
        runtime_config=runtime_config,
        actor=actor,
        confirm_exact_package=confirm_exact_package,
    )


def _user_supplied_workspace(
    runtime_config: Mapping[str, Any], data_analysis_project_root: str | Path,
) -> Path:
    workspace = Path(data_analysis_project_root).expanduser().resolve(strict=True)
    configured = Path(
        str((runtime_config.get("data_analysis") or {}).get("project_root") or "")
    ).expanduser().resolve(strict=True)
    if workspace != configured:
        raise ValueError(
            "--data-analysis-project-root must equal runtime.local.json data_analysis.project_root"
        )
    return workspace


def execute_user_supplied_workflow(
    package, report: Mapping[str, Any], authorization: Mapping[str, Any], *,
    runtime_config: Mapping[str, Any], data_analysis_api: Any,
    data_analysis_project_root: str | Path, structure_custody_root: str | Path,
    state_db: str | Path | None = None, authorize_submit: bool = False,
) -> dict[str, Any]:
    """Register the exact confirmed package and execute it through the real callable adapter."""
    if authorize_submit is not True:
        raise ValueError("USER_SUPPLIED run requires explicit --authorize-submit")
    workspace = _user_supplied_workspace(runtime_config, data_analysis_project_root)

    # Verify before any custody or Data_analysis registration side effect.
    package.verify_execution_authorization(
        authorization, runtime_config=runtime_config, report=report,
    )
    try:
        from .model_plugins.structure.user_supplied_structure import (
            intake_validate_and_bind_structure,
        )
        from .model_plugins.structure.data_analysis_artifact_bridge import (
            make_structure_artifact_registrar,
        )
    except ImportError as exc:
        raise ValueError(
            "USER_SUPPLIED execution requires the canonical StructureArtifact intake "
            "and DataAnalysisArtifact ObjectRef bridge; no parallel registration fallback is permitted"
        ) from exc

    structure_source = package.package_path / package.manifest["structure_path"]
    structure_handoff = intake_validate_and_bind_structure(
        {
            "schema_version": "structure_input/1.0.0",
            "source_type": "USER_SUPPLIED",
            "source_path": str(structure_source),
            "expected_sha256": report["structure"]["sha256"],
            "original_filename": structure_source.name,
            "project_id": package.manifest["project_id"],
            "project_run_id": package.manifest["run_id"],
            "target_id": report["structure_target_id"],
            "imported_by": authorization.get("actor"),
        },
        custody_root=structure_custody_root,
    )
    structure_registrar = make_structure_artifact_registrar(
        custody_root=structure_custody_root,
        data_analysis_api=data_analysis_api,
        data_analysis_project_root=workspace,
    )
    artifact_registration = package.register_package_artifacts(
        data_analysis_api=data_analysis_api,
        data_analysis_project_root=workspace,
        structure_registrar=structure_registrar,
        structure_handoff=structure_handoff,
        structure_target_id=report["structure_target_id"],
        structure_custody_root=structure_custody_root,
    )
    # build_workflow repeats the package/report/authorization checks as it creates
    # the immutable, digest-bound per-case task handoffs.
    plan, tasks = package.build_workflow(
        report, authorization, runtime_config=runtime_config,
        project_root=workspace, artifact_registration=artifact_registration,
    )

    from .real_workflow import UserSuppliedRealCP2KWorkflowAdapter

    state_path = (
        Path(state_db).expanduser().resolve()
        if state_db else workspace / ".pipeline" / "workflow.sqlite"
    )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    store = WorkflowStore(state_path)
    try:
        adapter = UserSuppliedRealCP2KWorkflowAdapter(
            plan, workspace, runtime_config=runtime_config,
            data_analysis_api=data_analysis_api,
        )
        controller = WorkflowController(store, adapter)
        workflow_run_id = controller.create_user_supplied(plan, tasks)
        from .project_task_integration import (
            apply_user_supplied_dedup_hits, evaluate_workflow_recovery,
        )
        reusable_subtasks = apply_user_supplied_dedup_hits(
            store, workflow_run_id, plan, tasks, data_analysis_api, workspace,
        )
        status = controller.run(workflow_run_id, plan)
        recovery = evaluate_workflow_recovery(
            store, workflow_run_id, plan, data_analysis_api, workspace,
            project_id=str(package.manifest.get("project_id") or ""),
        )
    finally:
        store.close()
    return {
        "workflow_run_id": workflow_run_id,
        "status": status,
        "reusable_subtasks": reusable_subtasks,
        "recovery": recovery,
        "state_db": str(state_path),
        "execution_mode": "real",
        "source_kind": "USER_SUPPLIED",
        "package_id": package.package_path.name,
        "package_digest": package.package_digest,
        "independent_tasks": len(tasks),
        "structure_object_ref": dict(artifact_registration.structure_object_ref),
        "structure_provenance": dict(artifact_registration.structure_provenance),
        "scientific_review": "NOT_ASSESSED",
        "scientific_approval": "NOT_CLAIMED",
    }


def resume_user_supplied_workflow(
    workflow_run_id: str, *, runtime_config: Mapping[str, Any],
    data_analysis_api: Any, data_analysis_project_root: str | Path,
    state_db: str | Path, authorize_submit: bool = False,
) -> dict[str, Any]:
    """Resume one persisted USER_SUPPLIED Workflow Run without creating a new run."""
    if authorize_submit is not True:
        raise ValueError("USER_SUPPLIED resume requires explicit --authorize-submit")
    workspace = _user_supplied_workspace(runtime_config, data_analysis_project_root)
    from .real_workflow import UserSuppliedRealCP2KWorkflowAdapter
    from .user_supplied import UserSuppliedWorkflowPlan

    state_path = Path(state_db).expanduser().resolve(strict=True)
    store = WorkflowStore(state_path)
    try:
        info = store.run_info(workflow_run_id)
        plan = UserSuppliedWorkflowPlan.from_mapping(json.loads(info["plan_json"]))
        if plan.metadata.get("source_kind") != "USER_SUPPLIED":
            raise ValueError("the selected Workflow Run is not USER_SUPPLIED")
        adapter = UserSuppliedRealCP2KWorkflowAdapter(
            plan, workspace, runtime_config=runtime_config,
            data_analysis_api=data_analysis_api,
        )
        controller = WorkflowController(store, adapter)
        status = controller.resume(workflow_run_id, plan)
        from .project_task_integration import evaluate_workflow_recovery
        recovery = evaluate_workflow_recovery(
            store, workflow_run_id, plan, data_analysis_api, workspace,
        )
    finally:
        store.close()
    return {
        "workflow_run_id": workflow_run_id,
        "status": status,
        "recovery": recovery,
        "state_db": str(state_path),
        "execution_mode": "real",
        "source_kind": "USER_SUPPLIED",
        "scientific_review": "NOT_ASSESSED",
        "scientific_approval": "NOT_CLAIMED",
    }


def verify_frozen_structure(
    approval: Mapping[str, Any],
    structure_path: str | Path,
    *,
    project_adapter_id: str,
) -> bool:
    """Verify frozen structure bytes through the Run's selected adapter."""
    adapter = get_project_adapter(
        project_adapter_id,
        required_capabilities=("approved_structure_verification",),
    )
    return adapter.verify_approval_record(approval, structure_path)


def load_integration_factory(
    spec: str, *, project_root: str | Path, run_root: str | Path,
    factory_options: Mapping[str, Any] | None = None,
    required_keys: Sequence[str] = ("data_analysis_api",),
) -> dict:
    """Load an explicit integration factory and validate its caller-declared return contract."""
    if ":" not in spec:
        raise ValueError("integration factory must use module:function syntax")
    module_name, function_name = spec.split(":", 1)
    factory = getattr(importlib.import_module(module_name), function_name)
    kwargs = {
        "project_root": str(Path(project_root).resolve()),
        "run_root": str(Path(run_root).resolve()),
    }
    try:
        signature = inspect.signature(factory)
    except (TypeError, ValueError) as exc:
        raise ValueError("integration factory must expose an inspectable signature") from exc
    accepts_kwargs = any(item.kind == inspect.Parameter.VAR_KEYWORD
                         for item in signature.parameters.values())
    for key, value in dict(factory_options or {}).items():
        if value is not None and (key in signature.parameters or accepts_kwargs):
            kwargs[key] = value
    supplied = factory(**kwargs)
    if not isinstance(supplied, Mapping):
        raise ValueError("integration factory must return a mapping")
    missing = [key for key in required_keys if supplied.get(key) is None]
    if missing:
        raise ValueError(
            "integration factory is missing required return value(s): " + ", ".join(missing)
        )
    return dict(supplied)
