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
from projects.corr_dft_v4_1.model_plugin.pipeline import (
    generate_validate_review, approve_candidate,
)


def _sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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

    topology = recipe.get("topology")
    if not isinstance(topology, Mapping) or not isinstance(topology.get("bonds"), list):
        raise ValueError("ModelRecipe has no explicit atom-indexed topology bond list for candidate review")

    expected_validators = {"validate_candidate_geometry", "validate_candidate_topology"}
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
            raise ValueError(f"{candidate_id}: both independent Geometry and Topology PASS reports are required")
        if len(builder_request_ids) != 1 or len(candidate_definition_hashes) != 1:
            raise ValueError(f"{candidate_id}: Geometry and Topology reports do not share candidate/Builder identity")
        source_ids = report_source_ids or []
        missing_parents = sorted(set(source_ids) - set(refs_by_id))
        if missing_parents:
            raise ValueError(f"{candidate_id}: validator reports reference ModelRecipe parents that are not declared: {missing_parents}")
        source_artifacts = [
            {"artifact_id": artifact_id, "sha256": refs_by_id[artifact_id]["sha256"],
             "object_type": "DataAnalysisArtifact"}
            for artifact_id in source_ids
        ]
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
            "topology_path": raw.get("topology_path"),
            "independent_validation_reports": [
                reports_by_id["validate_candidate_geometry"],
                reports_by_id["validate_candidate_topology"],
            ],
            "candidate_sha256": next(iter(candidate_definition_hashes)),
            "builder_request_id": next(iter(builder_request_ids)),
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
) -> dict:
    """Re-open #169 Geometry/Topology report bytes and bind them to one Run/Artifact."""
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

    expected_validators = {"validate_candidate_geometry", "validate_candidate_topology"}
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
        raise ValueError("both independent Geometry and Topology PASS reports are required; missing: " + ", ".join(missing))
    if len(candidate_hashes) != 1 or len(builder_request_ids) != 1:
        raise ValueError("Geometry and Topology reports do not describe the same candidate definition and Builder request")

    payload = {
        "schema_version": "ProjectCandidateValidationReceipt/1.0.0",
        "project_id": project_id,
        "project_run_id": project_run_id,
        "manifest_sha256": str(manifest_sha256).lower(),
        "structure_inventory_sha256": str(structure_inventory_sha256).lower(),
        "structure_selection_sha256": str(structure_selection_sha256).lower(),
        "model_recipe_id": model_recipe_id,
        "model_recipe_sha256": str(model_recipe_sha256).lower(),
        "candidate_id": candidate_id,
        "artifact_id": artifact_id,
        "candidate_artifact_sha256": expected_structure_sha,
        "source_artifact_ids": source_ids,
        "candidate_definition_sha256": next(iter(candidate_hashes)),
        "builder_request_id": next(iter(builder_request_ids)),
        "validator_reports": [seen[key] for key in ("validate_candidate_geometry", "validate_candidate_topology")],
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


def _verify_cp2k_basis_potential_assets(profile_metadata: Mapping[str, Any]) -> dict[str, dict[str, str]]:
    """Verify exact local BASIS/POTENTIAL bytes against explicit source-linked Plan metadata."""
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
    verified: dict[str, dict[str, str]] = {}
    for role in ("basis", "potential"):
        raw_path = paths.get(role)
        expected_sha = str(hashes.get(role) or "").lower()
        evidence_id = str(evidence_ids.get(role) or "").strip()
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise RuntimeError(f"CP2K input preparation is blocked: {role} asset path is missing")
        if not digest_pattern.fullmatch(expected_sha):
            raise RuntimeError(f"CP2K input preparation is blocked: {role} asset SHA-256 is missing or invalid")
        if not evidence_id or evidence_id not in source_evidence_ids:
            raise RuntimeError(
                f"CP2K input preparation is blocked: {role} asset Evidence ID is not in the frozen source evidence set"
            )
        source_path = Path(raw_path).expanduser()
        if source_path.is_symlink():
            raise RuntimeError(f"CP2K input preparation is blocked: {role} asset path must not be a symlink")
        try:
            resolved = source_path.resolve(strict=True)
        except OSError as exc:
            raise RuntimeError(f"CP2K input preparation is blocked: {role} asset file is unavailable") from exc
        if not resolved.is_file():
            raise RuntimeError(f"CP2K input preparation is blocked: {role} asset path is not a regular file")
        actual_sha = hashlib.sha256(resolved.read_bytes()).hexdigest()
        if actual_sha.lower() != expected_sha:
            raise RuntimeError(
                f"CP2K input preparation is blocked: {role} asset bytes do not match the frozen SHA-256"
            )
        verified[role] = {
            "path": str(resolved),
            "sha256": actual_sha,
            "evidence_id": evidence_id,
        }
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

    def start_docx(self, docx_path: str | Path, *, project_id: str,
                   compiler: str = "generic", plan_version: str | None = None) -> dict:
        source = Path(docx_path).expanduser().resolve(strict=True)
        if compiler == "corr_dft_v4_1":
            from projects.corr_dft_v4_1.plan_compiler import compile_v41_docx
            compilation = compile_v41_docx(source, plan_version=plan_version)
        elif compiler == "generic":
            from .plan_compiler.compiler import compile_docx
            compilation = compile_docx(source, project_id=project_id, plan_version=plan_version)
        else:
            raise ValueError("compiler must be generic or corr_dft_v4_1")
        return self.start_from_compilation(source, project_id=project_id,
                                           compilation=compilation, compiler=compiler)

    def start_from_compilation(self, source_path: str | Path, *, project_id: str,
                               compilation: CompilationResult, compiler: str) -> dict:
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
        self.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED",
            outputs={source_record_key: str(source_copy), "source_sha256": source_hash,
                     "source_size_bytes": source.stat().st_size})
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
    ) -> dict:
        """Create a new immutable Project Run from a verified WP1-resolved Manifest.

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

        # The supplied Profile must be the same versioned v4.1 overlay used by
        # the existing compiler. Never silently substitute a different profile.
        from projects.corr_dft_v4_1.plan_rules import (
            confirm_v41_resolutions, load_v41_profile,
        )
        canonical_profile = load_v41_profile()
        if profile != canonical_profile:
            raise ValueError("Project Profile content/version differs from the repository v4.1 Profile")
        overlay = resolved.get("profile_overlay") or {}
        if overlay.get("source_kind") != "profile":
            raise ValueError("resolved Manifest is missing its profile overlay provenance")
        if overlay.get("profile_source") != "projects/corr_dft_v4_1/project_profile.json":
            raise ValueError("resolved Manifest profile_source is not the v4.1 project Profile")
        if overlay.get("profile_version") != profile.get("schema_version"):
            raise ValueError("resolved Manifest profile_version differs from supplied Project Profile")
        if overlay.get("values") != profile:
            raise ValueError("resolved Manifest profile_overlay.values differ from supplied Project Profile")
        if resolved.get("project", {}).get("profile_version") != profile.get("schema_version"):
            raise ValueError("resolved Manifest project.profile_version differs from supplied Project Profile")

        # Prove the resolved file is exactly the deterministic result of applying
        # the two approved WP1 resolutions to the supplied parent Manifest.
        required_parent_blockers = {
            "WP1_ORIENTATION_SCOPE_UNRESOLVED",
            "WP1_FRAGMENT_SPIN_COUNT_MISMATCH",
        }
        parent_blockers = {
            str(item.get("code")) for item in parent.get("diagnostics", [])
            if isinstance(item, Mapping)
        }
        if not required_parent_blockers.issubset(parent_blockers):
            raise ValueError("parent Manifest is not the unresolved WP1 parent required for this resolution")
        resolutions = resolved.get("confirmed_resolutions") or {}
        if resolutions.get("wp1_orientation_scope") != "per_catalyst":
            raise ValueError("resolved Manifest does not retain the approved orientation_scope=per_catalyst")
        if resolutions.get("wp1_fragment_spin_count_resolution") != "retain_all_six":
            raise ValueError("resolved Manifest does not retain the approved fragment_spin_resolution=retain_all_six")

        spins = profile.get("tasks", {}).get("WP1", {}).get("isolated_fragment_spin_candidates", {})
        expected_candidates = [
            f"{fragment}:M{int(multiplicity)}"
            for fragment, values in spins.items()
            for multiplicity in values
        ]
        selected_candidates = resolutions.get("wp1_selected_fragment_spin_candidates")
        if (
            len(expected_candidates) != 6
            or len(set(expected_candidates)) != 6
            or selected_candidates != expected_candidates
            or len(selected_candidates or []) != 6
            or len(set(selected_candidates or [])) != 6
        ):
            raise ValueError(
                "resolved Manifest must preserve all six unique Profile fragment-spin candidates in Profile order"
            )

        parent_decisions = list(parent.get("project_decision_records") or [])
        resolved_decisions = list(resolved.get("project_decision_records") or [])
        matching_records = [
            item for item in resolved_decisions
            if isinstance(item, Mapping) and item.get("resolutions") == resolutions
        ]
        if len(matching_records) != 1:
            raise ValueError("resolved Manifest must contain exactly one auditable WP1 confirmation record")
        confirmation = matching_records[0]
        if confirmation in parent_decisions:
            raise ValueError("WP1 confirmation record is not new relative to the original Manifest")
        confirmer = str(confirmation.get("confirmed_by") or "").strip()
        rationale = str(confirmation.get("rationale") or "").strip()
        if not confirmer or not rationale:
            raise ValueError("WP1 confirmation record must retain confirmed_by and rationale")
        reconstructed = confirm_v41_resolutions(
            copy.deepcopy(parent),
            orientation_scope=str(resolutions["wp1_orientation_scope"]),
            fragment_spin_resolution=str(resolutions["wp1_fragment_spin_count_resolution"]),
            selected_fragment_spin_candidates=list(selected_candidates),
            confirmed_by=confirmer,
            rationale=rationale,
        )
        if reconstructed != resolved:
            raise ValueError(
                "resolved Manifest is not the exact result of the recorded WP1 decisions applied to the parent Manifest"
            )

        parent_evidence_ids = [
            str(item.get("evidence_id")) for item in parent.get("evidence", [])
        ]
        resolved_evidence_ids = [
            str(item.get("evidence_id")) for item in resolved.get("evidence", [])
        ]
        if (
            len(parent_evidence_ids) != len(set(parent_evidence_ids))
            or parent_evidence_ids != resolved_evidence_ids
        ):
            raise ValueError("resolved Manifest lost, reordered or duplicated original Evidence IDs")

        # The active Manifest status and all remaining diagnostics are immutable.
        compilation_status = str(resolved.get("compilation_status") or "")
        if compilation_status not in {"BLOCKED", "NEEDS_REVIEW", "READY_FOR_APPROVAL"}:
            raise ValueError(f"unsupported resolved Manifest compilation_status: {compilation_status}")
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

            wp1_confirmations = [
                {
                    "field": "orientation_scope",
                    "value": resolutions["wp1_orientation_scope"],
                    "confirmed_by": confirmer,
                    "rationale": rationale,
                },
                {
                    "field": "fragment_spin_resolution",
                    "value": resolutions["wp1_fragment_spin_count_resolution"],
                    "candidate_ids": list(selected_candidates),
                    "confirmed_by": confirmer,
                    "rationale": rationale,
                },
            ]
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
                        "profile_source": overlay.get("profile_source"),
                    },
                },
                "manifest_parent_relation": {
                    "verification": "RECONSTRUCTED_CONFIRM_V41_RESOLUTIONS_EXACT_MATCH",
                    "parent_manifest_sha256": parent_sha,
                    "resolved_manifest_sha256": resolved_sha,
                    "source_document_sha256": docx_sha,
                },
                "wp1_confirmations": wp1_confirmations,
                "wp1_original_project_decision_record": dict(confirmation),
                "evidence_ids": list(parent_evidence_ids),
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
        prebuilt_imports = self.lifecycle.prebuilt_candidate_imports(run_id)
        prebuilt_reviews = self.lifecycle.prebuilt_candidate_reviews(run_id)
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
            "prebuilt_candidate_import_status": (
                "IMPORTED_PENDING_UNAPPROVED" if prebuilt_imports else "NOT_IMPORTED"
            ),
            "prebuilt_candidate_review_status": (
                "AWAITING_USER_REVIEW" if prebuilt_reviews else "NOT_AVAILABLE"
            ),
            "prebuilt_candidate_imports": prebuilt_imports,
            "prebuilt_candidate_reviews": prebuilt_reviews,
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
        if (
            review_outputs.get("secondary_evidence_binding_revision") != binding.get("revision")
            or str(review_outputs.get("secondary_evidence_binding_sha256") or "").lower()
                != str(binding.get("binding_sha256") or "").lower()
            or review_outputs.get("secondary_evidence_binding_path")
                != f"secondary_evidence_bindings/binding_revision_{int(binding['revision']):04d}.json"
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
            if source_id in source_ids or source_id == "manifest-primary":
                raise ValueError("secondary Evidence binding source_id conflicts with a Manifest source declaration")
            artifact = dict(source["artifact"])
            if (
                artifact.get("artifact_id") != artifact_id
                or canonical_sha256(artifact) != source.get("artifact_snapshot_sha256")
                or str(artifact.get("sha256") or "").lower() != str(source.get("sha256") or "").lower()
            ):
                raise ValueError("secondary Evidence binding Artifact snapshot integrity check failed")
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
        """Register custody-backed DOCX/PDF Evidence rows in one Owner Intake Run.

        Existing Manifest Evidence IDs remain supported. A claim_bindings request
        instead supplies exact same-Run Inventory target/field pairs; the official
        parser derives the claim value, true locator and bounded excerpt from the
        reverified Artifact bytes. Generated rows are stored in an append-only,
        hash-chained Run-local registry and replayed into an in-memory Manifest
        overlay. Source-document bytes, the retained TOML/Manifest and the
        Data_analysis registry are never copied or modified.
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
        if source_type != "owner_intake":
            raise ValueError("this binding entry is specifically for Owner Intake Project Runs")
        if str(((manifest.get("intake_source") or {}).get("sha256") or "")).lower() != primary_sha.lower():
            raise ValueError("Owner Intake TOML identity differs from the retained Project Run source bytes")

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
        if (
            len(request_ids) != len(set(request_ids))
            or len(request_artifacts) != len(set(request_artifacts))
            or prior_ids.intersection(request_ids)
            or prior_artifacts.intersection(request_artifacts)
            or manifest_artifact_ids.intersection(prior_artifacts | set(request_artifacts))
            or manifest_source_ids.intersection(prior_ids | set(request_ids))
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
        if binding_path.exists():
            raise FileExistsError("refusing to overwrite an immutable secondary Evidence binding revision")
        _write_json(binding_path, binding)

        # A new binding invalidates the prior Review result until it is rebuilt.
        review_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        review_outputs = dict(review_stage.get("outputs") or {})
        review_outputs.update({
            "secondary_evidence_binding_revision": revision,
            "secondary_evidence_binding_sha256": binding["binding_sha256"],
            "secondary_evidence_binding_path": str(binding_path.relative_to(run_root)),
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
            "binding_path": str(binding_path.relative_to(run_root)),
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

            package = build_manifest_evidence_review(
                planning_manifest, planning_input,
                expected_manifest_sha256=manifest_sha,
                expected_source_sha256=source_sha,
                source_type=source_type,
                capability_routes=capability_routes,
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

            ready = package_gate.get("status") == "EVIDENCE_REVIEW_READY" and package_gate.get("ready") is True
            outputs = dict(stage_outputs)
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
                "no_builder_invoked": True, "no_artifact_registered": True,
                "workflow_created": False, "calculation_plan_created": False,
            }
        except (KeyError, OSError, TypeError, ValueError, RuntimeError, ImportError) as exc:
            category = "IMPLEMENTATION_GAP" if isinstance(exc, ImportError) else "SOURCE_CONFLICT"
            return blocked(
                category, "EVIDENCE_REVIEW_BUILD_FAILED",
                f"{type(exc).__name__}: {exc}",
            )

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
        }
        if decision_key not in allowed_keys:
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
            from .scientific_planning.model_recipe_planner import _MODEL_TYPES
            if not isinstance(decision_value, str) or decision_value.strip().upper() not in _MODEL_TYPES:
                raise ValueError(
                    "model_recipe.model_type must be one explicit registered ModelRecipe family; "
                    "no family is inferred or defaulted"
                )
            decision_value = decision_value.strip().upper()
        elif not isinstance(decision_value, str) or not decision_value.strip():
            raise ValueError("model_recipe.target_definition.scientific_role must be explicit non-empty text")
        else:
            decision_value = decision_value.strip()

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
        requested_ids = sorted(set(str(item) for item in source_evidence_ids))
        if not requested_ids or any(not item for item in requested_ids):
            raise ValueError("Owner DecisionRecord must cite at least one exact same-Run source EvidenceRef")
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

        authorization = owner_authorizer(
            project_id=project_id,
            project_run_id=run_id,
            target_id=target_id,
            decision_key=decision_key,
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
        }
        if (
            not isinstance(authorization, Mapping)
            or authorization.get("authorized") is not True
            or any(str(authorization.get(key) or "") != value for key, value in expected_auth.items())
            or not str(authorization.get("authorization_id") or "").strip()
            or not str(authorization.get("provider") or "").strip()
            or not str(authorization.get("verified_at") or "").strip()
        ):
            raise PermissionError(
                "OWNER_AUTHORIZATION_DENIED: verifier did not authorize this principal for the exact Project/Run/target"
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
        """Revoke future Planner use after the same owner-scoped authorization check."""
        return self.lifecycle.revoke_owner_scientific_decision_record(
            project_run_id, decision_record_id, revoked_by=revoked_by, owner_authority=owner_authority,
            authorization_ref=authorization_ref, reason=reason,
            owner_authorizer=owner_authorizer,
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
        items = [
            item for item in package.get("review_items", [])
            if isinstance(item, Mapping)
            and item.get("field_path") == field_path
            and item.get("category") == "OWNER_CONFIRMATION_REQUIRED"
            and item.get("blocks_evidence_review") is True
        ]
        if len(items) != 1:
            raise ValueError(
                f"field_path {field_path!r} must resolve exactly one blocking OWNER_CONFIRMATION_REQUIRED item in the current package"
            )
        if selected_value is None or canonical_sha256(selected_value) != canonical_sha256(items[0].get("raw_value")):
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


    def import_existing_structure_candidate(
        self,
        run_id: str,
        *,
        source_run_id: str,
        source_structure_path: str | Path,
        source_validator_receipt_path: str | Path,
        expected_source_manifest_sha256: str,
        expected_source_inventory_sha256: str,
        expected_source_selection_sha256: str,
        expected_candidate_set_id: str,
        expected_candidate_set_sha256: str,
        candidate_id: str,
        expected_candidate_sha256: str,
        expected_structure_sha256: str,
        expected_structure_size_bytes: int,
        expected_validator_receipt_file_sha256: str,
        target_id: str,
    ) -> dict:
        """Import an existing, validated structure as an immutable cross-Run reference.

        This method never invokes a Builder, registers a Data_analysis Artifact,
        marks MODEL_GENERATE/MODEL_VALIDATE complete, or grants approval/freeze.
        The source CandidateSet/Manifest/Inventory/Selection remain Run-scoped.
        The read-only structure and Validator receipt may be explicit external
        files, but their embedded report/structure provenance must bind the
        exact producer Run. Neither source file is ever modified.
        """
        from .scientific_planning.prebuilt_candidate_import import (
            build_prebuilt_candidate_review,
            prepare_prebuilt_candidate_import,
        )

        if source_run_id == run_id:
            raise ValueError("prebuilt candidate import requires a distinct producer and consumer Run")
        source_info = self.lifecycle.run_info(source_run_id)
        target_info = self.lifecycle.run_info(run_id)
        if str(source_info.get("project_id") or "") != str(target_info.get("project_id") or ""):
            raise ValueError("prebuilt candidate import cannot cross Project identities")
        target_stages = {item["stage"]: item for item in self.lifecycle.stages(run_id)}
        for stage_name in (
            "MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW",
            "MODEL_APPROVAL", "MODEL_ARTIFACT_FREEZE",
            "CALCULATION_PLAN", "WORKFLOW_EXECUTION",
        ):
            stage = target_stages.get(stage_name)
            if stage is None or stage.get("status") != "PENDING":
                raise RuntimeError(
                    "prebuilt import must be attached before consumer model execution/review begins; "
                    f"{stage_name} is {stage.get('status') if stage else 'missing'}"
                )
        if target_stages.get("DOCX_INGEST", {}).get("status") != "COMPLETED":
            raise RuntimeError("consumer Run must have a completed retained source-ingest record")
        if target_stages.get("PLAN_COMPILE", {}).get("status") not in {"COMPLETED", "BLOCKED"}:
            raise RuntimeError("consumer Run must have a persisted Manifest from PLAN_COMPILE")
        if target_stages.get("EVIDENCE_REVIEW", {}).get("status") not in {"COMPLETED", "BLOCKED"}:
            raise RuntimeError("consumer Run Evidence Review must have an explicit completed or blocked state")

        source_root = self._run_root(source_run_id).resolve(strict=True)
        target_root = self._run_root(run_id).resolve(strict=True)
        source_scope = self.validate_structure_selection(source_run_id)
        target_scope = self.validate_structure_selection(run_id)
        source_selection = source_scope["selection"]
        target_selection = target_scope["selection"]
        source_candidate_set = source_scope.get("candidate_set")
        target_candidate_set = target_scope.get("candidate_set")
        if not isinstance(source_candidate_set, Mapping) or not isinstance(target_candidate_set, Mapping):
            raise ValueError("both producer and consumer must retain an official candidate-bound Selection/CandidateSet")
        if target_selection.get("selected_target_id") != target_id:
            raise ValueError("requested target_id is not the consumer Run's exact official Selection target")
        source_candidate_set_path = source_root / str(source_selection.get("candidate_set_path") or "")
        target_candidate_set_path = target_root / str(target_selection.get("candidate_set_path") or "")
        source_manifest_path = source_root / "manifest.json"
        target_manifest_path = target_root / "manifest.json"

        import_record, structure_bytes = prepare_prebuilt_candidate_import(
            project_id=str(target_info["project_id"]),
            source_run_id=source_run_id,
            target_run_id=run_id,
            source_run_root=source_root,
            target_run_root=target_root,
            source_manifest_path=source_manifest_path,
            target_manifest_path=target_manifest_path,
            source_inventory=source_scope["inventory"],
            source_selection=source_selection,
            source_candidate_set=source_candidate_set,
            target_inventory=target_scope["inventory"],
            target_selection=target_selection,
            target_candidate_set=target_candidate_set,
            source_candidate_set_path=source_candidate_set_path,
            target_candidate_set_path=target_candidate_set_path,
            source_structure_path=source_structure_path,
            source_validator_receipt_path=source_validator_receipt_path,
            target_id=target_id,
            expected_source_manifest_sha256=expected_source_manifest_sha256,
            expected_source_inventory_sha256=expected_source_inventory_sha256,
            expected_source_selection_sha256=expected_source_selection_sha256,
            expected_candidate_set_id=expected_candidate_set_id,
            expected_candidate_set_sha256=expected_candidate_set_sha256,
            expected_candidate_id=candidate_id,
            expected_candidate_sha256=expected_candidate_sha256,
            expected_structure_sha256=expected_structure_sha256,
            expected_structure_size_bytes=expected_structure_size_bytes,
            expected_validator_receipt_file_sha256=expected_validator_receipt_file_sha256,
        )

        def safe_consumer_path(relative_value: str, label: str) -> Path:
            relative_path = Path(relative_value)
            if relative_path.is_absolute() or ".." in relative_path.parts:
                raise ValueError(f"{label} must be a contained Project Run-relative path")
            current = target_root
            for part in relative_path.parts:
                current = current / part
                if current.is_symlink():
                    raise ValueError(f"{label} and its parent directories must not be symlinks")
            resolved = current.resolve()
            try:
                resolved.relative_to(target_root)
            except ValueError as exc:
                raise ValueError(f"{label} escapes the consumer Project Run") from exc
            return resolved

        relative_structure = str(import_record["consumer"]["imported_structure_relative_path"])
        destination = safe_consumer_path(relative_structure, "consumer prebuilt structure")
        try:
            destination.relative_to(target_root)
        except ValueError as exc:
            raise ValueError("consumer prebuilt structure destination escapes its Project Run") from exc
        if destination.is_symlink():
            raise ValueError("consumer prebuilt structure destination must not be a symlink")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if not destination.is_file() or destination.read_bytes() != structure_bytes:
                raise FileExistsError("consumer prebuilt structure path already contains different bytes")
        else:
            temporary = destination.with_name("." + destination.name + ".importing")
            if temporary.exists() or temporary.is_symlink():
                raise FileExistsError("consumer prebuilt structure temporary path already exists")
            temporary.write_bytes(structure_bytes)
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != import_record["producer"]["structure"]["sha256"]:
                temporary.unlink(missing_ok=True)
                raise ValueError("consumer byte-identical structure copy failed SHA-256 verification")
            temporary.replace(destination)
            destination.chmod(0o444)

        record_relative = f"prebuilt_candidate_imports/{candidate_id}/import_record.json"
        record_path = safe_consumer_path(record_relative, "prebuilt import record")
        record_path.parent.mkdir(parents=True, exist_ok=True)
        serialized_record = json.dumps(import_record, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if record_path.is_symlink():
            raise FileExistsError("prebuilt import record path must not be a symlink")
        if record_path.exists():
            if record_path.read_text(encoding="utf-8") != serialized_record:
                raise FileExistsError("consumer import record path already contains different content")
        else:
            record_path.write_text(serialized_record, encoding="utf-8")
            record_path.chmod(0o444)
        self.lifecycle.record_prebuilt_candidate_import(run_id, candidate_id, import_record)

        review_record = build_prebuilt_candidate_review(import_record)
        review_relative = f"prebuilt_candidate_reviews/{candidate_id}.json"
        review_path = safe_consumer_path(review_relative, "prebuilt candidate Review")
        review_path.parent.mkdir(parents=True, exist_ok=True)
        serialized_review = json.dumps(review_record, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if review_path.is_symlink():
            raise FileExistsError("prebuilt candidate Review path must not be a symlink")
        if review_path.exists():
            if review_path.read_text(encoding="utf-8") != serialized_review:
                raise FileExistsError("consumer prebuilt Review path already contains different content")
        else:
            review_path.write_text(serialized_review, encoding="utf-8")
            review_path.chmod(0o444)
        self.lifecycle.record_prebuilt_candidate_review(run_id, candidate_id, review_record)

        self.store.event(run_id, None, "PREBUILT_CANDIDATE_IMPORT_REFERENCE_VERIFIED", {
            "stage": "PREBUILT_CANDIDATE_IMPORT",
            "status": "CONSUMER_REFERENCE_VERIFIED",
            "import_id": import_record["import_id"],
            "record_sha256": import_record["record_sha256"],
            "producer_project_run_id": source_run_id,
            "consumer_project_run_id": run_id,
            "candidate_id": candidate_id,
            "structure_sha256": import_record["producer"]["structure"]["sha256"],
            "source_validator_report_id": import_record["producer"]["validator_receipt_reference"]["report_id"],
            "model_generate_stage_unchanged": True,
            "builder_invoked": False,
        })
        return {
            "status": "IMPORTED_PENDING_UNAPPROVED",
            "project_run_id": run_id,
            "producer_project_run_id": source_run_id,
            "consumer_project_run_id": run_id,
            "import_id": import_record["import_id"],
            "import_record_sha256": import_record["record_sha256"],
            "review_id": review_record["review_id"],
            "review_record_sha256": review_record["review_record_sha256"],
            "review_status": review_record["review_status"],
            "candidate_id": candidate_id,
            "structure_sha256": import_record["producer"]["structure"]["sha256"],
            "structure_size_bytes": import_record["producer"]["structure"]["size_bytes"],
            "structure_relative_path": relative_structure,
            "validator_report_id": import_record["producer"]["validator_receipt_reference"]["report_id"],
            "producer_validator_status": "PASS_SOURCE_RUN_ONLY",
            "consumer_run_validation_status": "NOT_PERFORMED",
            "candidate_status": "PENDING_UNAPPROVED",
            "builder_invoked": False,
            "prebuilt_candidate_reference_registered": True,
            "data_analysis_artifact_registered": False,
            "artifact_registered": False,
            "model_generate_completed": False,
            "artifact_approval": False,
            "scientific_approval": False,
            "freeze": False,
            "calculation_plan_created": False,
            "workflow_created": False,
        }


    def attest_legacy_producer_candidate(
        self,
        source_run_id: str,
        *,
        target_id: str,
        candidate_set_path: str | Path,
        source_structure_path: str | Path,
        original_validator_receipt_path: str | Path,
        local_binding_receipt_path: str | Path,
        expected_local_binding_receipt_file_sha256: str,
        expected_candidate_set_id: str,
        expected_candidate_set_sha256: str,
        candidate_id: str,
        expected_candidate_sha256: str,
        expected_structure_sha256: str,
        expected_structure_size_bytes: int,
        expected_original_validator_receipt_file_sha256: str,
        trust_store_path: str | Path | None = None,
        authorization_signer=None,
        provider_id: str | None = None,
        key_id: str | None = None,
        signer_identity: str | None = None,
        signer_authority: str | None = None,
        authorization_ref: str | None = None,
        expires_at: str | None = None,
    ) -> dict:
        """Create a separate, signed post-hoc sidecar for a historical target-only Selection.

        This never edits historical Run files. A new read-back receipt is generated
        through the registered Validator only after all original source EvidenceRefs
        can be reconstructed exactly. Authorization is accepted only when a signer
        produces an Ed25519 proof which verifies against an operator-provisioned,
        exact-scope trust store. Missing trust or evidence leaves an ineligible record.
        """
        from datetime import datetime, timezone
        import uuid
        from .scientific_planning.finite_cluster_candidates import validate_finite_cluster_candidate_set
        from .scientific_planning.legacy_producer_attestation import (
            ATTESTATION_SCHEMA_VERSION,
            canonical_json as legacy_canonical_json,
            canonical_sha256 as legacy_canonical_sha256,
            safe_run_file,
            validate_local_binding_receipt,
            make_legacy_producer_binding,
            verify_authorization_envelope,
            verify_validator_report_bytes,
            persist_attestation_append_only,
        )
        from .scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY

        if not source_run_id or not target_id or not candidate_id:
            raise ValueError("source_run_id, target_id and candidate_id are required")
        source_info = self.lifecycle.run_info(source_run_id)
        project_id = str(source_info.get("project_id") or "")
        if not project_id:
            raise ValueError("historical producer Run has no Project identity")
        source_root = self._run_root(source_run_id).resolve(strict=True)
        scope = self.validate_structure_selection(source_run_id)
        inventory = scope["inventory"]
        selection = scope["selection"]
        if (
            selection.get("schema_version") != "structure-selection/v1"
            or selection.get("status") != "CONFIRMED"
            or selection.get("selected_target_ids") != [target_id]
            or selection.get("candidate_selection_status") not in (None, "NOT_SELECTED")
            or any(key in selection for key in (
                "candidate_set_id", "candidate_set_sha256", "candidate_set_path",
                "selected_candidate_id", "selected_candidate_sha256",
            ))
        ):
            raise ValueError("legacy attestation is permitted only for the exact unchanged target-only historical Selection")
        target_rows = [
            row for row in inventory.get("targets", [])
            if isinstance(row, Mapping) and row.get("target_id") == target_id
        ]
        if len(target_rows) != 1:
            raise ValueError("historical Inventory must contain the exact target exactly once")
        inventory_target = dict(target_rows[0])

        manifest_path, manifest_rel, manifest_bytes = safe_run_file(
            source_root, "manifest.json", "historical Manifest",
        )
        inventory_path, inventory_rel, inventory_bytes = safe_run_file(
            source_root, "structure_inventory.json", "historical Inventory",
        )
        selection_path, selection_rel, selection_bytes = safe_run_file(
            source_root, "structure_selection.json", "historical target-only Selection",
        )
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
        inventory_file_sha = hashlib.sha256(inventory_bytes).hexdigest()
        selection_file_sha = hashlib.sha256(selection_bytes).hexdigest()
        inventory_sha = str(inventory.get("inventory_sha256") or "").lower()
        selection_sha = str(selection.get("selection_sha256") or "").lower()
        if (
            manifest_sha != str(selection.get("manifest_sha256") or "").lower()
            or inventory_sha != str(selection.get("inventory_sha256") or "").lower()
            or selection_sha != legacy_canonical_sha256({
                key: value for key, value in selection.items() if key != "selection_sha256"
            })
        ):
            raise ValueError("historical Manifest/Inventory/Selection content identities are stale")
        manifest = _load_json_mapping(manifest_path, label="historical Manifest")
        if dict(source_info.get("manifest") or {}) != manifest:
            raise ValueError("historical Manifest differs from the same Run WorkflowStore snapshot")

        set_path, set_rel, set_bytes = safe_run_file(
            source_root, candidate_set_path, "historical CandidateSet",
        )
        candidate_set = json.loads(set_bytes.decode("utf-8"))
        if not isinstance(candidate_set, Mapping):
            raise ValueError("historical CandidateSet must be a JSON object")
        candidate_set = dict(candidate_set)
        validate_finite_cluster_candidate_set(candidate_set)
        if (
            candidate_set.get("candidate_set_id") != expected_candidate_set_id
            or candidate_set.get("candidate_set_sha256") != expected_candidate_set_sha256
        ):
            raise ValueError("historical CandidateSet ID/SHA differs from the explicitly supplied pin")
        candidates = [
            row for row in candidate_set.get("geometry_candidates", [])
            if isinstance(row, Mapping) and row.get("candidate_id") == candidate_id
        ]
        if len(candidates) != 1 or candidates[0].get("candidate_sha256") != expected_candidate_sha256:
            raise ValueError("historical CandidateSet candidate fingerprint does not match the explicit pin")
        candidate = dict(candidates[0])

        structure_path, structure_rel, structure_bytes = safe_run_file(
            source_root, source_structure_path, "historical producer structure",
        )
        structure_sha = hashlib.sha256(structure_bytes).hexdigest()
        if (
            structure_sha != str(expected_structure_sha256).lower()
            or len(structure_bytes) != expected_structure_size_bytes
        ):
            raise ValueError("historical structure bytes do not match the explicit SHA-256/size pin")
        try:
            from ase.io import read as ase_read
            import io
            frames = ase_read(
                io.StringIO(structure_bytes.decode("utf-8")),
                index=":", format="extxyz",
            )
        except Exception as exc:
            raise ValueError(f"historical extxyz cannot be independently parsed: {type(exc).__name__}: {exc}") from exc
        if not isinstance(frames, list) or len(frames) != 1:
            raise ValueError("historical extxyz must contain exactly one structure frame")
        atoms = frames[0]
        if (
            len(atoms) != 13
            or dict(sorted(__import__("collections").Counter(atoms.get_chemical_symbols()).items())) != {"Cu": 13}
            or atoms.pbc.tolist() != [False, False, False]
        ):
            raise ValueError("historical structure is not the exact isolated Cu13 finite-cluster contract")
        embedded_text = atoms.info.get("pipeline_finite_cluster_provenance_json")
        if not isinstance(embedded_text, str):
            raise ValueError("historical extxyz lacks embedded finite-cluster producer provenance")
        embedded_provenance = json.loads(embedded_text)
        if not isinstance(embedded_provenance, Mapping):
            raise ValueError("historical extxyz embedded producer provenance must be an object")
        embedded_provenance = dict(embedded_provenance)
        embedded_binding = embedded_provenance.get("project_run_binding")
        if not isinstance(embedded_binding, Mapping):
            raise ValueError("historical extxyz lacks embedded original Project Run binding")
        if (
            embedded_provenance.get("candidate_set_id") != expected_candidate_set_id
            or embedded_provenance.get("candidate_set_sha256") != expected_candidate_set_sha256
            or embedded_provenance.get("selected_candidate_id") != candidate_id
            or embedded_provenance.get("scientific_approval") is not False
            or embedded_provenance.get("seed_status") != "IDEALIZED_UNRELAXED_NOT_APPROVED"
        ):
            raise ValueError("historical extxyz candidate or approval provenance differs from the exact source CandidateSet")
        construction_parameters = embedded_provenance.get("construction_parameters")
        source_refs = embedded_provenance.get("source_evidence_refs")
        pre_validation_blockers = []
        if not isinstance(construction_parameters, Mapping):
            pre_validation_blockers.append("HISTORICAL_CONSTRUCTION_PARAMETERS_MISSING")
            construction_parameters = {}
        if not isinstance(source_refs, list):
            pre_validation_blockers.append("HISTORICAL_SOURCE_EVIDENCEREFS_MISSING_OR_INVALID")
            source_refs = []
        elif not source_refs:
            pre_validation_blockers.append("HISTORICAL_SOURCE_EVIDENCEREFS_EMPTY")

        local_receipt_input = Path(local_binding_receipt_path).expanduser()
        if local_receipt_input.is_symlink():
            raise ValueError("raw local binding receipt must not be a symlink")
        local_receipt_path = local_receipt_input.resolve(strict=True)
        if not local_receipt_path.is_file():
            raise ValueError("raw local binding receipt must be a regular file")
        local_receipt_bytes = local_receipt_path.read_bytes()
        local_receipt = validate_local_binding_receipt(
            local_receipt_bytes,
            expected_file_sha256=expected_local_binding_receipt_file_sha256,
            project_id=project_id,
            project_run_id=source_run_id,
            target_id=target_id,
            manifest_sha256=manifest_sha,
            inventory_sha256=inventory_sha,
            selection_sha256=selection_sha,
            candidate_set_id=expected_candidate_set_id,
            candidate_set_sha256=expected_candidate_set_sha256,
            candidate_id=candidate_id,
        )

        old_receipt_path, old_receipt_rel, old_receipt_bytes = safe_run_file(
            source_root, original_validator_receipt_path, "original historical Validator receipt",
        )
        old_receipt_file_sha = hashlib.sha256(old_receipt_bytes).hexdigest()
        if old_receipt_file_sha != str(expected_original_validator_receipt_file_sha256).lower():
            raise ValueError("original historical Validator receipt file SHA-256 differs from the explicit pin")
        old_report = json.loads(old_receipt_bytes.decode("utf-8"))
        if not isinstance(old_report, Mapping):
            raise ValueError("original historical Validator receipt must be a JSON object")
        old_report = dict(old_report)
        recomputed_old_digest = legacy_canonical_sha256({
            key: value for key, value in old_report.items() if key != "output_report_sha256"
        })
        recomputed_old_report_id = "validation-report-" + legacy_canonical_sha256({
            key: value for key, value in old_report.items()
            if key not in {"report_id", "output_report_sha256"}
        })[:24]
        old_report_self_consistency = (
            "SELF_CONSISTENT"
            if (
                old_report.get("output_report_sha256") == recomputed_old_digest
                and old_report.get("report_id") == recomputed_old_report_id
            )
            else "RECORDED_DIGEST_MISMATCH"
        )

        # The original receipt is retained as historical evidence only. It must
        # still identify the exact Producer Run/candidate/structure/source records;
        # its old self-digest may be mismatched and is never reused as a new PASS.
        old_inputs = old_report.get("input_sha256s") or {}
        old_outputs = old_report.get("output_sha256s") or {}
        old_input_ids = old_report.get("input_ids") or {}
        old_report_identity_matches = (
            old_report.get("schema_version") == "StructureValidationReport/1.0.0"
            and old_report.get("validator_id") == "validate_finite_cluster_build_readback"
            and old_report.get("operation_id") == "validate_finite_cluster_build_readback"
            and old_report.get("status") == "PASS"
            and old_report.get("candidate_id") == candidate_id
            and old_input_ids.get("project_run_id") == source_run_id
            and old_input_ids.get("candidate_id") == candidate_id
            and old_inputs.get("manifest") == manifest_sha
            and old_inputs.get("inventory") == inventory_sha
            and old_inputs.get("selection") == selection_sha
            and old_inputs.get("candidate_set") == expected_candidate_set_sha256
            and old_outputs.get("builder_structure") == structure_sha
        )

        # Do not infer source custody from the local QA receipt. CandidateSet
        # EvidenceRefs must be independently present, unchanged, in the official
        # Inventory target (the #219 mismatch therefore fails closed here).
        target_refs = {
            row.get("evidence_id"): dict(row)
            for row in inventory_target.get("source_evidence_refs", [])
            if isinstance(row, Mapping) and isinstance(row.get("evidence_id"), str)
        }
        candidate_refs = candidate_set.get("source_evidence_refs")
        evidence_blockers = list(pre_validation_blockers)
        if not old_report_identity_matches:
            evidence_blockers.append("ORIGINAL_VALIDATOR_RECEIPT_SOURCE_IDENTITY_MISMATCH")
        if not isinstance(candidate_refs, list) or not candidate_refs:
            evidence_blockers.append("CANDIDATE_SET_SOURCE_EVIDENCE_REFS_MISSING")
        else:
            for raw_ref in candidate_refs:
                if (
                    not isinstance(raw_ref, Mapping)
                    or target_refs.get(raw_ref.get("evidence_id")) != dict(raw_ref)
                ):
                    evidence_blockers.append(
                        "CANDIDATE_SET_EVIDENCEREF_NOT_RETAINED_BY_OFFICIAL_INVENTORY_TARGET"
                    )
                    break
        for raw_ref in source_refs:
            if (
                not isinstance(raw_ref, Mapping)
                or target_refs.get(raw_ref.get("evidence_id")) != dict(raw_ref)
            ):
                evidence_blockers.append(
                    "STRUCTURE_EVIDENCEREF_NOT_RETAINED_BY_OFFICIAL_INVENTORY_TARGET"
                )
                break
        embedded_refs_by_id = {
            row.get("evidence_id"): dict(row)
            for row in source_refs
            if isinstance(row, Mapping) and isinstance(row.get("evidence_id"), str)
        }
        if (
            len(embedded_refs_by_id) != len(source_refs)
            or any(
                not isinstance(row, Mapping)
                or not all(key in row for key in ("evidence_id", "source_type", "source_uri", "source_sha256", "locator"))
                for row in source_refs
            )
        ):
            evidence_blockers.append("EMBEDDED_SOURCE_EVIDENCEREFS_INVALID_OR_DUPLICATED")
        if not isinstance(candidate_refs, list) or any(
            not isinstance(row, Mapping) or embedded_refs_by_id.get(row.get("evidence_id")) != dict(row)
            for row in candidate_refs
        ):
            evidence_blockers.append("CANDIDATE_SET_EVIDENCEREFS_DIFFER_FROM_EMBEDDED_STRUCTURE_PROVENANCE")

        import uuid as _uuid
        attestation_id = "legacy-cu13-attestation-" + _uuid.uuid4().hex[:20]
        created_at = datetime.now(timezone.utc).isoformat()
        manifest_status = str(manifest.get("compilation_status") or "PERSISTED")
        inventory_status = str(inventory.get("status") or "PERSISTED")
        original_selection = {
            "schema_version": selection.get("schema_version"),
            "status": selection.get("status"),
            "sha256": selection_sha,
            "file_sha256": selection_file_sha,
            "selected_target_ids": list(selection.get("selected_target_ids") or []),
            "candidate_bound": False,
            "selection_revision": selection.get("selection_revision"),
            "mode": selection.get("mode"),
            "selected_by": selection.get("selected_by"),
            "created_at": selection.get("created_at"),
        }
        attestation = {
            "schema_version": ATTESTATION_SCHEMA_VERSION,
            "attestation_id": attestation_id,
            "attestation_kind": "POST_HOC_LEGACY_BINDING",
            "attestation_status": "INCOMPLETE",
            "created_at": created_at,
            "producer": {
                "project_id": project_id,
                "project_run_id": source_run_id,
                "target_id": target_id,
            },
            "historical_records": {
                "manifest": {
                    "schema_version": str(manifest.get("schema_version") or "unknown"),
                    "status": manifest_status,
                    "sha256": manifest_sha,
                    "relative_path": manifest_rel,
                },
                "inventory": {
                    "schema_version": str(inventory.get("schema_version") or "unknown"),
                    "status": inventory_status,
                    "sha256": inventory_sha,
                    "file_sha256": inventory_file_sha,
                    "relative_path": inventory_rel,
                },
                "selection": original_selection,
            },
            "original_local_binding_receipt": local_receipt,
            "candidate_set": {
                "candidate_set_id": expected_candidate_set_id,
                "candidate_set_sha256": expected_candidate_set_sha256,
                "relative_path": set_rel,
                "file_sha256": hashlib.sha256(set_bytes).hexdigest(),
            },
            "candidate": {
                "candidate_id": candidate_id,
                "candidate_sha256": expected_candidate_sha256,
                "composition": dict(candidate.get("composition") or {}),
                "atom_count": int(candidate.get("actual_atom_count") or 0),
                "geometry_family": candidate.get("geometry_family"),
            },
            "structure": {
                "relative_path": structure_rel,
                "path_scope": "PRODUCER_RUN",
                "sha256": structure_sha,
                "size_bytes": len(structure_bytes),
                "format_id": "extxyz",
                "embedded_project_run_binding": dict(embedded_binding),
            },
            "original_validator_receipt": {
                "relative_path": old_receipt_rel,
                "file_sha256": old_receipt_file_sha,
                "recorded_report_id": old_report.get("report_id"),
                "recorded_output_report_sha256": old_report.get("output_report_sha256"),
                "recomputed_report_id": recomputed_old_report_id,
                "recomputed_output_report_sha256": recomputed_old_digest,
                "self_consistency": old_report_self_consistency,
            },
            "independent_validator": {
                "status": "BLOCKED" if evidence_blockers else "NOT_RUN",
                "validator_id": "validate_finite_cluster_build_readback",
                "linked_original_validator_receipt_file_sha256": old_receipt_file_sha,
                "report_id": None,
                "output_report_sha256": None,
                "report_file_sha256": None,
                "relative_path": None,
            },
            "source_evidence_refs": [
                dict(row) for row in source_refs
                if isinstance(row, Mapping)
                and all(key in row for key in ("evidence_id", "source_type", "source_uri", "source_sha256", "locator"))
            ],
            "verification": {
                "software": "Computation--pipeline registered finite-cluster read-back Validator",
                "pipeline_commit": str(
                    subprocess.run(
                        ["git", "rev-parse", "HEAD"],
                        cwd=Path(__file__).resolve().parents[1],
                        capture_output=True, text=True, check=True,
                    ).stdout.strip()
                ),
                "verified_at": datetime.now(timezone.utc).isoformat(),
                "blockers": list(evidence_blockers),
            },
            "eligibility": {
                "import_eligible": False,
                "reasons": list(evidence_blockers),
            },
            "approval_state": {
                "official_historical_candidate_selection": False,
                "scientific_approval": False,
                "artifact_approval": False,
                "freeze": False,
            },
            "authorization": None,
            "attestation_payload_sha256": "",
        }

        # Build the new Validator's official same-Run binding from the untouched
        # historical objects. Candidate fields are intentionally absent from the
        # official Selection projection; they remain only in LegacyProducerBinding.
        receipt_binding = json.loads(local_receipt_bytes.decode("utf-8")).get("project_run_binding") or {}
        official_binding = {
            "project_run_id": source_run_id,
            "manifest": {
                "manifest_id": (receipt_binding.get("manifest") or {}).get("manifest_id"),
                "project_run_id": source_run_id,
                "sha256": manifest_sha,
            },
            "inventory": {
                "inventory_id": (receipt_binding.get("inventory") or {}).get("inventory_id"),
                "project_run_id": source_run_id,
                "sha256": inventory_sha,
                "selected_target_id": target_id,
            },
            "selection": {
                "selection_id": (receipt_binding.get("selection") or {}).get("selection_id"),
                "project_run_id": source_run_id,
                "sha256": selection_sha,
                "selection_sha256": selection_sha,
                "selected_target_ids": [target_id],
                "selected_target_id": target_id,
                "schema_version": selection.get("schema_version"),
                "status": selection.get("status"),
                "mode": selection.get("mode"),
            },
        }
        if any(not (official_binding[name].get(id_key) or "").strip() for name, id_key in (
            ("manifest", "manifest_id"), ("inventory", "inventory_id"), ("selection", "selection_id"),
        )):
            raise ValueError("local receipt does not provide the original derived IDs needed to reconstruct the exact Validator binding")
        legacy_binding = make_legacy_producer_binding(attestation)

        if not evidence_blockers:
            report_dir = (
                source_root / "legacy_producer_attestations"
                / "validator_reports" / attestation_id
            )
            if report_dir.exists() or report_dir.is_symlink():
                raise FileExistsError("new independent Validator sidecar path already exists")
            validator_request = {
                "project_id": project_id,
                "construction_parameters": dict(construction_parameters),
                "geometry_candidate_set": candidate_set,
                "selected_candidate_id": candidate_id,
                "project_run_binding": official_binding,
                "legacy_producer_binding": legacy_binding,
                "source_evidence_refs": [dict(row) for row in source_refs],
                "output_record": {
                    "format_id": "extxyz",
                    "path": str(structure_path),
                    "sha256": structure_sha,
                    "size_bytes": len(structure_bytes),
                },
                "project_root": str(source_root),
                "output_root": str(source_root),
            }
            try:
                report = MODEL_PLUGIN_REGISTRY.invoke(
                    "validate_finite_cluster_build_readback",
                    validator_request,
                    output_dir=report_dir,
                )
                if report.get("status") == "PASS":
                    report_path = Path(str(report.get("report_path") or "")).resolve(strict=True)
                    report_rel = report_path.relative_to(source_root).as_posix()
                    report_bytes = report_path.read_bytes()
                    independent = verify_validator_report_bytes(
                        report_bytes,
                        expected_file_sha256=str(report.get("report_file_sha256") or ""),
                        expected_structure_sha256=structure_sha,
                        expected_candidate_id=candidate_id,
                        expected_manifest_sha256=manifest_sha,
                        expected_inventory_sha256=inventory_sha,
                        expected_selection_sha256=selection_sha,
                        expected_candidate_set_sha256=expected_candidate_set_sha256,
                        legacy_binding_sha256=legacy_binding["binding_sha256"],
                    )
                    attestation["independent_validator"] = {
                        "status": "PASS",
                        "validator_id": "validate_finite_cluster_build_readback",
                        "report_id": independent["report_id"],
                        "output_report_sha256": independent["output_report_sha256"],
                        "report_file_sha256": independent["report_file_sha256"],
                        "relative_path": report_rel,
                        "linked_original_validator_receipt_file_sha256": old_receipt_file_sha,
                    }
                else:
                    validator_status = str(report.get("status") or "BLOCKED")
                    attestation["independent_validator"].update({
                        "status": validator_status,
                        "report_id": report.get("report_id"),
                        "output_report_sha256": report.get("output_report_sha256"),
                        "report_file_sha256": report.get("report_file_sha256"),
                        "relative_path": (
                            Path(str(report["report_path"])).resolve().relative_to(source_root).as_posix()
                            if report.get("report_path") and Path(str(report["report_path"])).is_file()
                            else None
                        ),
                    })
                    attestation["verification"]["blockers"].append(
                        "INDEPENDENT_VALIDATOR_" + validator_status
                    )
                    attestation["eligibility"]["reasons"].append(
                        "INDEPENDENT_VALIDATOR_" + validator_status
                    )
            except Exception as exc:
                attestation["independent_validator"].update({
                    "status": "BLOCKED",
                    "error_type": type(exc).__name__,
                    "error_message": str(exc)[:1000],
                })
                blocker = "INDEPENDENT_VALIDATOR_EXCEPTION:" + type(exc).__name__
                attestation["verification"]["blockers"].append(blocker)
                attestation["eligibility"]["reasons"].append(blocker)

        independent_pass = attestation["independent_validator"]["status"] == "PASS"
        can_request_signature = (
            independent_pass
            and not evidence_blockers
            and bool(trust_store_path)
            and callable(authorization_signer)
            and all(isinstance(value, str) and value.strip() for value in (
                provider_id, key_id, signer_identity, signer_authority, authorization_ref, expires_at,
            ))
        )
        if can_request_signature:
            attestation["attestation_status"] = "COMPLETE"
            attestation["eligibility"] = {"import_eligible": True, "reasons": []}
            payload_body = {
                key: value for key, value in attestation.items()
                if key not in {
                    "authorization", "attestation_payload_sha256", "attestation_sha256",
                    "ledger_revision", "previous_attestation_sha256",
                }
            }
            payload_sha = legacy_canonical_sha256(payload_body)
            attestation["attestation_payload_sha256"] = payload_sha
            issued_at = datetime.now(timezone.utc).isoformat()
            claim = {
                "schema_version": "LegacyProducerAttestationAuthorization/1.0.0",
                "provider_id": provider_id,
                "key_id": key_id,
                "signer_identity": signer_identity,
                "signer_authority": signer_authority,
                "authorization_ref": authorization_ref,
                "project_id": project_id,
                "producer_project_run_id": source_run_id,
                "target_id": target_id,
                "attestation_id": attestation_id,
                "attestation_payload_sha256": payload_sha,
                "issued_at": issued_at,
                "expires_at": expires_at,
            }
            try:
                trust_file = Path(trust_store_path).expanduser()
                if trust_file.is_symlink() or not trust_file.is_file():
                    raise PermissionError("operator trust store must be a regular non-symlink file")
                trust_file = trust_file.resolve(strict=True)
                try:
                    trust_file.relative_to(source_root)
                except ValueError:
                    pass
                else:
                    raise PermissionError("operator trust store must be provisioned outside the producer Project Run")
                signature = authorization_signer(dict(claim))
                if not isinstance(signature, str) or not signature.strip():
                    raise PermissionError("trusted Owner signer did not return an Ed25519 signature")
                envelope = {**claim, "signature_ed25519_base64": signature}
                verify_authorization_envelope(
                    envelope,
                    trust_store_path=trust_store_path,
                    expected_payload_sha256=payload_sha,
                    project_id=project_id,
                    producer_project_run_id=source_run_id,
                    target_id=target_id,
                    attestation_id=attestation_id,
                )
                attestation["authorization"] = envelope
            except Exception as exc:
                attestation["authorization"] = None
                attestation["attestation_status"] = "INCOMPLETE"
                attestation["eligibility"] = {
                    "import_eligible": False,
                    "reasons": ["OWNER_AUTHORIZATION_SIGNATURE_OR_TRUST_VERIFICATION_FAILED"],
                }
                attestation["verification"]["blockers"].append(
                    "OWNER_AUTHORIZATION_SIGNATURE_OR_TRUST_VERIFICATION_FAILED:"
                    + type(exc).__name__
                )
                attestation["attestation_payload_sha256"] = legacy_canonical_sha256({
                    key: value for key, value in attestation.items()
                    if key not in {
                        "authorization", "attestation_payload_sha256", "attestation_sha256",
                        "ledger_revision", "previous_attestation_sha256",
                    }
                })
        else:
            reasons = []
            if not independent_pass:
                reasons.append("INDEPENDENT_VALIDATOR_PASS_REQUIRED")
            if not trust_store_path:
                reasons.append("TRUST_STORE_NOT_CONFIGURED")
            if not callable(authorization_signer):
                reasons.append("TRUSTED_ED25519_SIGNER_NOT_CONFIGURED")
            if not (provider_id and key_id and signer_identity and signer_authority in {"PROJECT_OWNER", "AUTHORIZED_DELEGATE"} and authorization_ref and expires_at):
                reasons.append("EXACT_SCOPE_OWNER_AUTHORIZATION_METADATA_MISSING")
            attestation["verification"]["blockers"].extend(reasons)
            attestation["eligibility"]["reasons"].extend(reasons)
            attestation["attestation_status"] = "INCOMPLETE"
            attestation["attestation_payload_sha256"] = legacy_canonical_sha256({
                key: value for key, value in attestation.items()
                if key not in {
                    "authorization", "attestation_payload_sha256", "attestation_sha256",
                    "ledger_revision", "previous_attestation_sha256",
                }
            })

        sidecar_path = persist_attestation_append_only(source_root, attestation)
        persisted_attestation_bytes = (source_root / sidecar_path).read_bytes()
        attestation_file_sha = hashlib.sha256(persisted_attestation_bytes).hexdigest()
        if attestation["attestation_status"] == "COMPLETE":
            persisted_bytes = (source_root / sidecar_path).read_bytes()
            persisted_record = json.loads(persisted_bytes.decode("utf-8"))
            from .scientific_planning.legacy_producer_attestation import verify_legacy_attestation_record
            verify_legacy_attestation_record(
                persisted_record, trust_store_path=trust_store_path,
            )
        return {
            "status": "LEGACY_ATTESTATION_COMPLETE" if attestation["attestation_status"] == "COMPLETE" else "LEGACY_ATTESTATION_INCOMPLETE",
            "attestation_id": attestation_id,
            "attestation_path": sidecar_path,
            "attestation_sha256": attestation["attestation_sha256"],
            "attestation_file_sha256": attestation_file_sha,
            "attestation_payload_sha256": attestation["attestation_payload_sha256"],
            "producer_project_run_id": source_run_id,
            "target_id": target_id,
            "candidate_id": candidate_id,
            "candidate_set_id": expected_candidate_set_id,
            "structure_sha256": structure_sha,
            "original_validator_receipt_file_sha256": old_receipt_file_sha,
            "original_validator_receipt_self_consistency": old_report_self_consistency,
            "independent_validator": dict(attestation["independent_validator"]),
            "authorization_verified": attestation["authorization"] is not None,
            "official_historical_candidate_selection": False,
            "scientific_approval": False,
            "artifact_approval": False,
            "freeze": False,
            "eligibility": dict(attestation["eligibility"]),
            "blockers": list(attestation["verification"]["blockers"]),
        }



    def import_legacy_attested_structure_candidate(
        self,
        run_id: str,
        *,
        source_run_id: str,
        attestation_path: str | Path,
        expected_attestation_sha256: str,
        trust_store_path: str | Path,
    ) -> dict:
        """Import only a COMPLETE, trusted, post-hoc legacy attestation into a modern target Run."""
        from .scientific_planning.legacy_producer_attestation import (
            safe_run_file,
            make_legacy_producer_binding,
            verify_legacy_attestation_record,
            verify_legacy_binding_for_validator,
            verify_validator_report_bytes,
        )
        from .scientific_planning.finite_cluster_candidates import validate_finite_cluster_candidate_set
        from .scientific_planning.prebuilt_candidate_import import (
            build_prebuilt_candidate_review,
            prepare_prebuilt_candidate_import,
        )

        if source_run_id == run_id:
            raise ValueError("legacy prebuilt import requires distinct producer and consumer Project Runs")
        source_info = self.lifecycle.run_info(source_run_id)
        target_info = self.lifecycle.run_info(run_id)
        project_id = str(target_info.get("project_id") or "")
        if not project_id or str(source_info.get("project_id") or "") != project_id:
            raise ValueError("legacy prebuilt import cannot cross Project identities")
        target_stages = {item["stage"]: item for item in self.lifecycle.stages(run_id)}
        for stage_name in (
            "MODEL_GENERATE", "MODEL_VALIDATE", "MODEL_REVIEW",
            "MODEL_APPROVAL", "MODEL_ARTIFACT_FREEZE",
            "CALCULATION_PLAN", "WORKFLOW_EXECUTION",
        ):
            stage = target_stages.get(stage_name)
            if stage is None or stage.get("status") != "PENDING":
                raise RuntimeError(
                    "legacy prebuilt import must be attached before consumer model execution/review begins; "
                    f"{stage_name} is {stage.get('status') if stage else 'missing'}"
                )
        if target_stages.get("DOCX_INGEST", {}).get("status") != "COMPLETED":
            raise RuntimeError("consumer Run must have a completed retained source-ingest record")
        if target_stages.get("PLAN_COMPILE", {}).get("status") != "COMPLETED":
            raise RuntimeError("consumer Run PLAN_COMPILE must be COMPLETED before a legacy-attested import")
        if target_stages.get("EVIDENCE_REVIEW", {}).get("status") != "COMPLETED":
            raise RuntimeError("consumer Run Evidence Review must be COMPLETED before a legacy-attested import")

        source_root = self._run_root(source_run_id).resolve(strict=True)
        target_root = self._run_root(run_id).resolve(strict=True)
        attestation_file, attestation_rel, attestation_bytes = safe_run_file(
            source_root, attestation_path, "LegacyProducerAttestation",
        )
        actual_attestation_file_sha = hashlib.sha256(attestation_bytes).hexdigest()
        if actual_attestation_file_sha != str(expected_attestation_sha256).lower():
            raise ValueError("LegacyProducerAttestation sidecar file SHA-256 mismatch")
        attestation = _load_json_mapping(attestation_file, label="LegacyProducerAttestation")
        trust_file = Path(trust_store_path).expanduser()
        if trust_file.is_symlink() or not trust_file.is_file():
            raise PermissionError("operator trust store must be a regular non-symlink file")
        trust_file = trust_file.resolve(strict=True)
        for run_root in (source_root, target_root):
            try:
                trust_file.relative_to(run_root)
            except ValueError:
                continue
            raise PermissionError("operator trust store must be provisioned outside producer and consumer Project Runs")
        verified = verify_legacy_attestation_record(
            attestation, trust_store_path=trust_file,
        )
        producer = attestation.get("producer") or {}
        if (
            producer.get("project_id") != project_id
            or producer.get("project_run_id") != source_run_id
        ):
            raise ValueError("signed LegacyProducerAttestation Project/producer Run identity mismatch")
        if verified.get("producer_binding_mode") != "LEGACY_ATTESTED":
            raise PermissionError("legacy producer authorization did not verify")

        source_scope = self.validate_structure_selection(source_run_id)
        target_scope = self.validate_structure_selection(run_id)
        source_inventory = source_scope["inventory"]
        source_selection = source_scope["selection"]
        target_inventory = target_scope["inventory"]
        target_selection = target_scope["selection"]
        target_candidate_set = target_scope.get("candidate_set")
        if not isinstance(target_candidate_set, Mapping):
            raise ValueError("consumer Run must retain an official candidate-bound CandidateSet/Selection")
        target_id = str(producer.get("target_id") or "")
        candidate_id = str((attestation.get("candidate") or {}).get("candidate_id") or "")
        if target_selection.get("selected_target_id") != target_id:
            raise ValueError("consumer official Selection does not select the exact legacy producer target")
        if target_selection.get("selected_candidate_id") != candidate_id:
            raise ValueError("consumer official Selection does not select the exact attested candidate")
        if (
            source_selection.get("status") != "CONFIRMED"
            or source_selection.get("selected_target_ids") != [target_id]
            or source_selection.get("candidate_selection_status") not in (None, "NOT_SELECTED")
            or any(key in source_selection for key in (
                "candidate_set_id", "candidate_set_sha256", "candidate_set_path",
                "selected_candidate_id", "selected_candidate_sha256",
            ))
        ):
            raise ValueError("historical producer Selection must remain target-only and unchanged")

        historical = attestation.get("historical_records") or {}
        expected_source_manifest_sha = str((historical.get("manifest") or {}).get("sha256") or "")
        expected_source_inventory_sha = str((historical.get("inventory") or {}).get("sha256") or "")
        expected_source_selection_sha = str((historical.get("selection") or {}).get("sha256") or "")
        if (
            source_selection.get("selection_sha256") != expected_source_selection_sha
            or source_selection.get("manifest_sha256") != expected_source_manifest_sha
            or source_selection.get("inventory_sha256") != expected_source_inventory_sha
            or source_inventory.get("inventory_sha256") != expected_source_inventory_sha
        ):
            raise ValueError("current historical Manifest/Inventory/target-only Selection differs from signed attestation")
        _, _, current_manifest_bytes = safe_run_file(source_root, "manifest.json", "current historical Manifest")
        _, _, current_inventory_bytes = safe_run_file(source_root, "structure_inventory.json", "current historical Inventory")
        _, _, current_selection_bytes = safe_run_file(source_root, "structure_selection.json", "current historical Selection")
        for label, raw, expected in (
            ("Manifest", current_manifest_bytes, expected_source_manifest_sha),
            ("Inventory file", current_inventory_bytes, str((historical.get("inventory") or {}).get("file_sha256") or "")),
            ("Selection file", current_selection_bytes, str((historical.get("selection") or {}).get("file_sha256") or "")),
        ):
            actual = hashlib.sha256(raw).hexdigest()
            if expected and actual != expected:
                raise ValueError(f"current historical {label} bytes differ from the signed attestation")

        candidate_set_ref = attestation.get("candidate_set") or {}
        candidate_set_rel = str(candidate_set_ref.get("relative_path") or "")
        set_path, set_rel, set_bytes = safe_run_file(
            source_root, candidate_set_rel, "attested producer CandidateSet",
        )
        candidate_set = json.loads(set_bytes.decode("utf-8"))
        if not isinstance(candidate_set, Mapping):
            raise ValueError("attested producer CandidateSet must be a JSON object")
        candidate_set = dict(candidate_set)
        validate_finite_cluster_candidate_set(candidate_set)
        if (
            candidate_set.get("candidate_set_id") != candidate_set_ref.get("candidate_set_id")
            or candidate_set.get("candidate_set_sha256") != candidate_set_ref.get("candidate_set_sha256")
            or (
                candidate_set_ref.get("file_sha256")
                and hashlib.sha256(set_bytes).hexdigest() != candidate_set_ref.get("file_sha256")
            )
        ):
            raise ValueError("current producer CandidateSet identity/file bytes differ from the signed attestation")
        candidate = (attestation.get("candidate") or {})
        structure_ref = attestation.get("structure") or {}
        structure_path, structure_rel, structure_bytes = safe_run_file(
            source_root, str(structure_ref.get("relative_path") or ""), "attested producer structure",
        )
        structure_sha = hashlib.sha256(structure_bytes).hexdigest()
        if (
            structure_sha != structure_ref.get("sha256")
            or len(structure_bytes) != int(structure_ref.get("size_bytes") or 0)
        ):
            raise ValueError("current producer structure bytes differ from the signed attestation")
        original_binding = structure_ref.get("embedded_project_run_binding")
        refs = attestation.get("source_evidence_refs")
        if not isinstance(refs, list) or not refs:
            raise ValueError("signed legacy attestation has no source EvidenceRefs")
        candidate_refs = candidate_set.get("source_evidence_refs")
        refs_by_id = {
            item.get("evidence_id"): dict(item)
            for item in refs
            if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
        }
        if len(refs_by_id) != len(refs):
            raise ValueError("signed legacy attestation source EvidenceRefs are duplicated or malformed")
        if (
            not isinstance(candidate_refs, list)
            or not candidate_refs
            or any(
                not isinstance(item, Mapping)
                or refs_by_id.get(item.get("evidence_id")) != dict(item)
                for item in candidate_refs
            )
        ):
            raise ValueError("current CandidateSet source EvidenceRefs are not preserved by the attested structure provenance")
        legacy_binding = make_legacy_producer_binding(attestation)
        binding_check = verify_legacy_binding_for_validator(
            legacy_binding,
            project_id=project_id,
            project_run_id=source_run_id,
            target_id=target_id,
            candidate_set=candidate_set,
            candidate_id=candidate_id,
            structure_sha256=structure_sha,
            structure_size_bytes=len(structure_bytes),
            source_evidence_refs=refs if isinstance(refs, list) else [],
            official_selection=source_selection,
        )
        if not isinstance(original_binding, Mapping):
            raise ValueError("signed attestation lacks original embedded producer binding")
        source_target_rows = [
            item for item in source_inventory.get("targets", [])
            if isinstance(item, Mapping) and item.get("target_id") == target_id
        ]
        consumer_target_rows = [
            item for item in target_inventory.get("targets", [])
            if isinstance(item, Mapping) and item.get("target_id") == target_id
        ]
        if len(source_target_rows) != 1 or len(consumer_target_rows) != 1:
            raise ValueError("both producer and consumer Inventories must retain the exact same target")
        source_target_refs = {
            item.get("evidence_id"): dict(item)
            for item in source_target_rows[0].get("source_evidence_refs", [])
            if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
        }
        consumer_target_refs = {
            item.get("evidence_id"): dict(item)
            for item in consumer_target_rows[0].get("source_evidence_refs", [])
            if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
        }
        if not isinstance(refs, list) or not refs:
            raise ValueError("signed attestation has no source EvidenceRefs")
        for raw_ref in refs:
            if (
                not isinstance(raw_ref, Mapping)
                or source_target_refs.get(raw_ref.get("evidence_id")) != dict(raw_ref)
                or consumer_target_refs.get(raw_ref.get("evidence_id")) != dict(raw_ref)
            ):
                raise ValueError(
                    "producer/consumer target EvidenceRefs do not preserve the exact attested source locator"
                )

        old_validator_ref = attestation.get("original_validator_receipt") or {}
        old_path, old_rel, old_bytes = safe_run_file(
            source_root, str(old_validator_ref.get("relative_path") or ""),
            "original historical Validator receipt",
        )
        old_file_sha = hashlib.sha256(old_bytes).hexdigest()
        if old_file_sha != old_validator_ref.get("file_sha256"):
            raise ValueError("original historical Validator receipt bytes differ from signed attestation")
        old_report = json.loads(old_bytes.decode("utf-8"))
        if not isinstance(old_report, Mapping):
            raise ValueError("original historical Validator receipt is not a JSON object")
        old_report = dict(old_report)
        old_digest = __import__("hashlib").sha256(
            __import__("json").dumps(
                old_report, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
        ).hexdigest()
        old_digest = __import__(
            "pipeline_contracts.scientific_planning.legacy_producer_attestation",
            fromlist=["canonical_sha256"],
        ).canonical_sha256({
            key: value for key, value in old_report.items() if key != "output_report_sha256"
        })
        old_id = "validation-report-" + __import__(
            "pipeline_contracts.scientific_planning.legacy_producer_attestation",
            fromlist=["canonical_sha256"],
        ).canonical_sha256({
            key: value for key, value in old_report.items()
            if key not in {"report_id", "output_report_sha256"}
        })[:24]
        if (
            old_id != old_validator_ref.get("recomputed_report_id")
            or old_digest != old_validator_ref.get("recomputed_output_report_sha256")
        ):
            raise ValueError("original historical Validator receipt recomputation differs from signed attestation")

        independent = attestation.get("independent_validator") or {}
        validator_relative = str(independent.get("relative_path") or "")
        validator_path, validator_rel, validator_bytes = safe_run_file(
            source_root, validator_relative, "new independent Validator report",
        )
        validator_sha = hashlib.sha256(validator_bytes).hexdigest()
        if validator_sha != independent.get("report_file_sha256"):
            raise ValueError("new independent Validator report file SHA differs from signed attestation")
        new_validator_summary = verify_validator_report_bytes(
            validator_bytes,
            expected_file_sha256=validator_sha,
            expected_structure_sha256=structure_sha,
            expected_candidate_id=candidate_id,
            expected_manifest_sha256=expected_source_manifest_sha,
            expected_inventory_sha256=expected_source_inventory_sha,
            expected_selection_sha256=expected_source_selection_sha,
            expected_candidate_set_sha256=str(candidate_set_ref.get("candidate_set_sha256") or ""),
            legacy_binding_sha256=binding_check["binding_sha256"],
        )

        target_candidate_set_path = target_root / str(target_selection.get("candidate_set_path") or "")
        if not target_candidate_set_path.is_file():
            raise FileNotFoundError("consumer CandidateSet file is missing")
        target_manifest_path = target_root / "manifest.json"
        source_manifest_path = source_root / "manifest.json"
        legacy_attestation_ref = {
            "attestation_id": attestation.get("attestation_id"),
            "attestation_sha256": attestation.get("attestation_sha256"),
            "attestation_payload_sha256": attestation.get("attestation_payload_sha256"),
            "relative_path": attestation_rel,
            "attestation_file_sha256": actual_attestation_file_sha,
            "original_validator_receipt": {
                "relative_path": old_validator_ref.get("relative_path"),
                "file_sha256": old_validator_ref.get("file_sha256"),
                "recorded_report_id": old_validator_ref.get("recorded_report_id"),
                "recorded_output_report_sha256": old_validator_ref.get("recorded_output_report_sha256"),
                "recomputed_report_id": old_validator_ref.get("recomputed_report_id"),
                "recomputed_output_report_sha256": old_validator_ref.get("recomputed_output_report_sha256"),
                "self_consistency": old_validator_ref.get("self_consistency"),
            },
        }
        import_record, imported_structure_bytes = prepare_prebuilt_candidate_import(
            project_id=project_id,
            source_run_id=source_run_id,
            target_run_id=run_id,
            source_run_root=source_root,
            target_run_root=target_root,
            source_manifest_path=source_manifest_path,
            target_manifest_path=target_manifest_path,
            source_inventory=source_inventory,
            source_selection=source_selection,
            source_candidate_set=candidate_set,
            target_inventory=target_inventory,
            target_selection=target_selection,
            target_candidate_set=target_candidate_set,
            source_candidate_set_path=set_path,
            target_candidate_set_path=target_candidate_set_path,
            source_structure_path=structure_path,
            source_validator_receipt_path=validator_path,
            target_id=target_id,
            expected_source_manifest_sha256=expected_source_manifest_sha,
            expected_source_inventory_sha256=expected_source_inventory_sha,
            expected_source_selection_sha256=expected_source_selection_sha,
            expected_candidate_set_id=str(candidate_set_ref.get("candidate_set_id") or ""),
            expected_candidate_set_sha256=str(candidate_set_ref.get("candidate_set_sha256") or ""),
            expected_candidate_id=candidate_id,
            expected_candidate_sha256=str(candidate.get("candidate_sha256") or ""),
            expected_structure_sha256=structure_sha,
            expected_structure_size_bytes=len(structure_bytes),
            expected_validator_receipt_file_sha256=validator_sha,
            legacy_producer_binding=legacy_binding,
            legacy_attestation_ref=legacy_attestation_ref,
        )

        def safe_consumer_path(relative_value: str, label: str) -> Path:
            relative_path = Path(relative_value)
            if relative_path.is_absolute() or ".." in relative_path.parts:
                raise ValueError(f"{label} must be a contained Project Run-relative path")
            current = target_root
            for part in relative_path.parts:
                current = current / part
                if current.is_symlink():
                    raise ValueError(f"{label} and its parent directories must not be symlinks")
            resolved = current.resolve()
            try:
                resolved.relative_to(target_root)
            except ValueError as exc:
                raise ValueError(f"{label} escapes the consumer Project Run") from exc
            return resolved

        candidate_ref = import_record["consumer"]["candidate_id"]
        relative_structure = str(import_record["consumer"]["imported_structure_relative_path"])
        destination = safe_consumer_path(relative_structure, "consumer legacy-attested structure")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            if not destination.is_file() or destination.read_bytes() != imported_structure_bytes:
                raise FileExistsError("consumer legacy-attested structure path already contains different bytes")
        else:
            temporary = destination.with_name("." + destination.name + ".importing")
            if temporary.exists() or temporary.is_symlink():
                raise FileExistsError("consumer legacy-attested structure temporary path already exists")
            temporary.write_bytes(imported_structure_bytes)
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != structure_sha:
                temporary.unlink(missing_ok=True)
                raise ValueError("consumer byte-identical legacy-attested structure copy failed SHA-256 verification")
            temporary.replace(destination)
            destination.chmod(0o444)

        record_relative = f"prebuilt_candidate_imports/{candidate_ref}/import_record.json"
        record_path = safe_consumer_path(record_relative, "legacy-attested import record")
        record_path.parent.mkdir(parents=True, exist_ok=True)
        serialized_record = json.dumps(import_record, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if record_path.is_symlink():
            raise FileExistsError("legacy-attested import record path must not be a symlink")
        if record_path.exists():
            if record_path.read_text(encoding="utf-8") != serialized_record:
                raise FileExistsError("consumer import record path already contains different content")
        else:
            record_path.write_text(serialized_record, encoding="utf-8")
            record_path.chmod(0o444)
        self.lifecycle.record_prebuilt_candidate_import(run_id, candidate_ref, import_record)

        review_record = build_prebuilt_candidate_review(import_record)
        review_relative = f"prebuilt_candidate_reviews/{candidate_ref}.json"
        review_path = safe_consumer_path(review_relative, "legacy-attested candidate Review")
        review_path.parent.mkdir(parents=True, exist_ok=True)
        serialized_review = json.dumps(review_record, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        if review_path.is_symlink():
            raise FileExistsError("legacy-attested Review path must not be a symlink")
        if review_path.exists():
            if review_path.read_text(encoding="utf-8") != serialized_review:
                raise FileExistsError("consumer prebuilt Review path already contains different content")
        else:
            review_path.write_text(serialized_review, encoding="utf-8")
            review_path.chmod(0o444)
        self.lifecycle.record_prebuilt_candidate_review(run_id, candidate_ref, review_record)

        self.store.event(run_id, None, "LEGACY_ATTESTED_PREBUILT_CANDIDATE_IMPORTED", {
            "stage": "PREBUILT_CANDIDATE_IMPORT",
            "status": "CONSUMER_REFERENCE_VERIFIED",
            "producer_binding_mode": "LEGACY_ATTESTED",
            "attestation_id": verified["attestation_id"],
            "attestation_sha256": verified["attestation_sha256"],
            "import_id": import_record["import_id"],
            "record_sha256": import_record["record_sha256"],
            "producer_project_run_id": source_run_id,
            "consumer_project_run_id": run_id,
            "candidate_id": candidate_ref,
            "structure_sha256": structure_sha,
            "source_validator_report_id": new_validator_summary["report_id"],
            "model_generate_stage_unchanged": True,
            "builder_invoked": False,
            "artifact_registered": False,
            "scientific_approval": False,
            "freeze": False,
        })
        return {
            "status": "IMPORTED_PENDING_UNAPPROVED",
            "producer_binding_mode": "LEGACY_ATTESTED",
            "project_run_id": run_id,
            "producer_project_run_id": source_run_id,
            "consumer_project_run_id": run_id,
            "attestation_id": verified["attestation_id"],
            "attestation_sha256": verified["attestation_sha256"],
            "import_id": import_record["import_id"],
            "import_record_sha256": import_record["record_sha256"],
            "review_id": review_record["review_id"],
            "review_record_sha256": review_record["review_record_sha256"],
            "review_status": review_record["review_status"],
            "candidate_id": candidate_ref,
            "structure_sha256": structure_sha,
            "structure_size_bytes": len(imported_structure_bytes),
            "structure_relative_path": relative_structure,
            "validator_report_id": new_validator_summary["report_id"],
            "producer_validator_status": "PASS_SOURCE_RUN_ONLY",
            "consumer_run_validation_status": "NOT_PERFORMED",
            "candidate_status": "PENDING_UNAPPROVED",
            "builder_invoked": False,
            "prebuilt_candidate_reference_registered": True,
            "data_analysis_artifact_registered": False,
            "artifact_registered": False,
            "model_generate_completed": False,
            "artifact_approval": False,
            "scientific_approval": False,
            "freeze": False,
            "calculation_plan_created": False,
            "workflow_created": False,
        }


    def _single_target_structure_selection_gate(
        self, run_id: str, *, expected_model_family: str | None = None,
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
        selected_ids = list(scope["selection"].get("selected_target_ids") or [])
        targets = list(scope["inventory"].get("targets") or [])
        if len(targets) != 1 or len(selected_ids) != 1 or selected_ids[0] != targets[0].get("target_id"):
            return {
                "status": "BLOCKED",
                "stage": "TARGET_SCOPED_EXECUTOR",
                "structure_inventory_sha256": scope["inventory"].get("inventory_sha256"),
                "structure_selection_sha256": scope["selection"].get("selection_sha256"),
                "diagnostics": [{
                    "code": "TARGET_SCOPED_EXECUTOR_NOT_IMPLEMENTED",
                    "message": (
                        "This execution route is not yet target-isolated. It may not pass a multi-target Manifest "
                        "or a selected subset to the single-target Task 2/Builder path; no structure was built."
                    ),
                    "inventory_target_count": len(targets),
                    "selected_target_ids": selected_ids,
                }],
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
        target = targets[0]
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
                    "code": "PLANNED_MODEL_FAMILY_NOT_BOUND_TO_SELECTED_TARGET",
                    "message": "The Task 2 READY ModelRecipe has no model family that can be matched to the selected target.",
                }],
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
        if target.get("status") != "READY":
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
            "structure_inventory_sha256": scope["inventory"]["inventory_sha256"],
            "structure_selection_sha256": scope["selection"]["selection_sha256"],
        }

    def generate_models(self, run_id: str, model_config: Mapping[str, Any] | None = None, *,
                        data_analysis_api, preview_renderer, structure_writer=None,
                        validator=None, calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
                        project_profile: Mapping[str, Any] | None = None,
                        project_profile_path: str | Path | None = None,
                        data_analysis_project_root: str | Path | None = None) -> dict:
        """Build/register/review candidates from a Project Run.

        The default path is Manifest-first ModelRecipe planning. Existing callers that
        supply the legacy plugin_config retain the published Manifest ModelSpec
        compiler/build contract; an explicit model_specs list remains a direct
        compatibility override.
        """
        imported_candidates = self.lifecycle.prebuilt_candidate_imports(run_id)
        if imported_candidates:
            imported_ids = sorted(str(item.get("candidate_id") or "") for item in imported_candidates)
            raise RuntimeError(
                "this Run contains pending cross-Run prebuilt candidate(s) "
                + ", ".join(imported_ids)
                + "; generate_models would invoke a Builder and is not the import/review route"
            )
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
        # Validate every complete spec before the ASE Builder creates any candidate directory.
        from projects.corr_dft_v4_1.model_plugin.spec import ModelSpec
        for raw_spec in specs:
            ModelSpec.from_mapping(raw_spec)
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
            result = generate_validate_review(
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

    def _generate_models_from_manifest_planning(
        self, run_id: str, *, model_config: Mapping[str, Any] | None,
        data_analysis_api, preview_renderer,
        calculator_bindings: Mapping[str, Mapping[str, Any]] | None = None,
        project_profile: Mapping[str, Any] | None = None,
        project_profile_path: str | Path | None = None,
        data_analysis_project_root: str | Path | None = None,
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
        flow_status_path = root / "manifest_model_flow_status.json"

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
            payload = {
                "schema_version": "1.0.0",
                "project_run_id": run_id,
                "status": status,
                **details,
            }
            _write_json(flow_status_path, payload)
            self.store.event(run_id, None, "MANIFEST_MODEL_FLOW_" + status, {
                "status_path": str(flow_status_path),
                "details": details,
            })
            return {
                "status": status,
                "flow_status_path": str(flow_status_path),
                **details,
            }

        if data_analysis_api is None or not callable(getattr(data_analysis_api, "register_derived_artifact", None)) or not callable(
            getattr(data_analysis_api, "resolve_artifact_path", None)
        ):
            return persist_status(
                "IMPLEMENTATION_GAP",
                stage="DATA_ANALYSIS_INTEGRATION",
                diagnostics=[{
                    "code": "DATA_ANALYSIS_ARTIFACT_API_UNAVAILABLE",
                    "message": "The existing Data_analysis register_derived_artifact / resolve_artifact_path API is required.",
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
            run_id, expected_model_family=expected_model_family,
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

        structure_root = root / "structures" / ("recipe-" + recipe_sha[:16])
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
            builder_result = structure_builder(
                recipe,
                output_dir=output_dir,
                external_inputs=external_inputs,
                calculator_bindings=calculator_bindings,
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
            from projects.corr_dft_v4_1.model_plugin.review import build_review_package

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
                        raise ValueError(f"{candidate_id}: ModelRecipe contains no explicit topology for review")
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
                    "independent_validation_reports": copy.deepcopy(independent_reports),
                    "candidate_sha256": candidate.get("candidate_sha256"),
                    "builder_request_id": (candidate.get("builder_request") or {}).get("request_id")
                        if isinstance(candidate.get("builder_request"), Mapping) else None,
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
                source_path = Path(item["source_path"])
                candidate_id = item["candidate_id"]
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
                        register_inputs = getattr(data_analysis_api, "register_inputs", None)
                        if not callable(register_inputs):
                            raise RuntimeError("Data_analysis register_inputs is required to establish a Project source Artifact parent")
                        _write_json(source_marker, {
                            "registration_status": "REGISTERING",
                            "source_system": "Data_analysis",
                            "source_type": source_type,
                            "expected_sha256": expected_source_sha,
                            "project_run_id": run_id,
                        })
                        source_class = "literature_document" if source_type == "document" else "other"
                        intake = register_inputs(
                            str(artifact_root), str(retained_source_path),
                            source_class=source_class,
                            received_from=f"Project Run {run_id} retained {source_type} source",
                        )
                        ids = list(intake.get("artifact_ids") or []) if isinstance(intake, Mapping) else []
                        if len(ids) != 1:
                            raise RuntimeError(f"Data_analysis {source_type} intake did not return exactly one Artifact ID")
                        source_id = str(ids[0])
                        source_resolved = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), source_id)).resolve(strict=True)
                        if _sha256(source_resolved).lower() != expected_source_sha:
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
                    if (not isinstance(source_artifact, Mapping)
                            or source_artifact.get("registration_status") != "REGISTERED"
                            or source_artifact.get("source_system") != "Data_analysis"
                            or source_artifact.get("source_type") != source_type
                            or source_artifact.get("verified") is not True
                            or str(source_artifact.get("sha256") or "").lower() != expected_source_sha):
                        raise RuntimeError("persisted Project source parent Artifact reference is invalid")
                    source_id = str(source_artifact.get("artifact_id") or "")
                    source_resolved = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), source_id)).resolve(strict=True)
                    if _sha256(source_resolved).lower() != expected_source_sha:
                        raise RuntimeError("persisted Project source parent Artifact SHA-256 mismatch")
                    item["parent_artifact_ids"] = [source_id]
                else:
                    for parent_id in item["parent_artifact_ids"]:
                        parent_path = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), parent_id)).resolve(strict=True)
                        expected_parent_sha = next(
                            (str(ref.get("sha256") or "").lower()
                             for ref in recipe_refs if isinstance(ref, Mapping)
                             and str(ref.get("object_id") or "") == parent_id),
                            None,
                        )
                        if expected_parent_sha and _sha256(parent_path).lower() != expected_parent_sha:
                            raise ValueError(f"{candidate_id}: Data_analysis parent Artifact SHA-256 mismatch for {parent_id}")
                destination = (
                    artifact_root / "data" / "derived" / "pipeline_model_candidates"
                    / re.sub(r"[^A-Za-z0-9_.-]", "_", run_id)
                    / candidate_id / source_path.name
                )
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    if destination.is_symlink() or _sha256(destination) != item["structure_sha256"]:
                        raise FileExistsError(f"staged Data_analysis candidate differs: {destination}")
                else:
                    shutil.copy2(source_path, destination)
                provenance = {
                    "project_run_id": run_id,
                    "manifest_sha256": _sha256(root / "manifest.json"),
                    "manifest_planning_input_sha256": planning_flow.get("planning_input_sha256"),
                    "model_recipe_id": recipe.get("recipe_id"),
                    "model_recipe_sha256": recipe_sha,
                    "candidate_id": candidate_id,
                    "builder_id": item["builder_metadata"]["builder_id"],
                    "builder_version": item["builder_metadata"]["builder_version"],
                    "builder_parameters": item["builder_metadata"]["parameters"],
                    "random_seed": item["builder_metadata"]["random_seed"],
                    "source_artifact_ids": list(item["parent_artifact_ids"]),
                    "project_source_artifact": source_artifact,
                    "source_type": source_type,
                    "source_sha256": expected_source_sha,
                    "source_artifacts": item["builder_metadata"]["source_artifacts"],
                    "source_evidence_refs": list((planning_flow.get("planning_input") or {}).get("evidence_refs") or []),
                    "structure_sha256": item["structure_sha256"],
                    "validation_report_sha256": _sha256(item["validation_report_path"]),
                    "generated_by": "pipeline_contracts.scientific_planning.structure_generation_adapter",
                    "builder_provenance": item["builder_metadata"]["builder_provenance"],
                    "validation_scope": item["validation_report"]["validation_scope"],
                    "scientific_validity": "REQUIRES_EXPLICIT_HUMAN_REVIEW",
                }
                if source_type == "document":
                    provenance["frozen_docx_artifact"] = source_artifact
                handoff_root = root / "model_artifact_handoff" / ("recipe-" + recipe_sha[:16]) / candidate_id
                handoff_root.mkdir(parents=True, exist_ok=True)
                handoff_marker = handoff_root / "artifact_registration.json"
                if handoff_marker.is_file():
                    handoff_state = _load_json(handoff_marker)
                    if handoff_state.get("registration_status") == "REGISTERING":
                        raise RuntimeError(
                            f"{candidate_id}: a prior Data_analysis registration is in an indeterminate state; "
                            "refusing to submit a duplicate registration. Reconcile the Artifact registry first."
                        )
                    if handoff_state.get("registration_status") != "REGISTERED":
                        raise ValueError(f"{candidate_id}: invalid persisted Artifact handoff state")
                    if (handoff_state.get("candidate_id") != candidate_id
                            or handoff_state.get("model_recipe_sha256") != recipe_sha):
                        raise ValueError(f"{candidate_id}: persisted Artifact handoff belongs to a different candidate or ModelRecipe")
                    artifact_ref = dict(handoff_state.get("artifact_ref") or {})
                    registered = dict(handoff_state.get("registration_record") or {})
                    artifact_id = str(artifact_ref.get("artifact_id") or "")
                    if (not artifact_id
                            or str(artifact_ref.get("sha256") or "").lower() != item["structure_sha256"].lower()
                            or str(registered.get("sha256") or "").lower() != item["structure_sha256"].lower()):
                        raise ValueError(f"{candidate_id}: persisted Artifact handoff does not match current structure bytes")
                else:
                    _write_json(handoff_marker, {
                        "registration_status": "REGISTERING",
                        "candidate_id": candidate_id,
                        "expected_structure_sha256": item["structure_sha256"],
                        "source_artifact_ids": list(item["parent_artifact_ids"]),
                        "model_recipe_sha256": recipe_sha,
                    })
                    registered = data_analysis_api.register_derived_artifact(
                        str(artifact_root), str(destination),
                        source_artifact_ids=list(item["parent_artifact_ids"]),
                        format_id=item["format_id"],
                        provenance=provenance,
                    )
                    if not isinstance(registered, Mapping):
                        raise RuntimeError(f"{candidate_id}: Data_analysis registration returned no object")
                    registered = dict(registered)
                    artifact_id = str(registered.get("artifact_id") or "")
                    registered_sha = str(registered.get("sha256") or "").lower()
                    if not artifact_id or registered_sha != item["structure_sha256"].lower():
                        raise RuntimeError(f"{candidate_id}: Data_analysis registration ID/SHA verification failed")
                    resolved = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), artifact_id)).resolve(strict=True)
                    if not resolved.is_file() or _sha256(resolved).lower() != item["structure_sha256"].lower():
                        raise RuntimeError(f"{candidate_id}: Data_analysis resolver returned different candidate bytes")
                    artifact_ref = {
                        "artifact_id": artifact_id,
                        "sha256": item["structure_sha256"],
                        "artifact_sha256": item["structure_sha256"],
                        "format_id": item["format_id"],
                        "source_system": "Data_analysis",
                        "verified": True,
                        "uri": resolved.as_uri(),
                    }
                    _write_json(handoff_marker, {
                        "registration_status": "REGISTERED",
                        "candidate_id": candidate_id,
                        "artifact_ref": artifact_ref,
                        "registration_record": registered,
                        "model_recipe_sha256": recipe_sha,
                    })
                resolved = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), artifact_id)).resolve(strict=True)
                if not resolved.is_file() or _sha256(resolved).lower() != item["structure_sha256"].lower():
                    raise RuntimeError(f"{candidate_id}: Data_analysis resolver returned different candidate bytes")
                registrations[candidate_id] = {
                    "structure_artifact": artifact_ref,
                    "registration_record": registered,
                    "resolved_path": str(resolved),
                }
                candidate_results.append({
                    "candidate_id": candidate_id,
                    "structure_path": str(resolved),
                    "generated_structure_path": item["source_path"],
                    "artifact_id": artifact_id,
                    "structure_sha256": item["structure_sha256"],
                    "artifact_ref": artifact_ref,
                    "source_artifact_ids": list(item["parent_artifact_ids"]),
                    "candidate_sha256": item.get("candidate_sha256"),
                    "builder_request_id": item.get("builder_request_id"),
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
                diagnostics=[{"code": "DATA_ANALYSIS_ARTIFACT_HANDOFF_FAILED",
                              "error_type": type(exc).__name__, "message": str(exc)}],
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
                root / "model_validation" / ("recipe-" + recipe_sha[:16])
                / candidate_id / "independent_validation_receipt.json"
            )
            try:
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
                )
                candidate_result["independent_validation_receipt"] = receipt
                candidate_result["independent_validation_receipt_path"] = receipt["receipt_path"]
                candidate_result["independent_validation_receipt_sha256"] = receipt["receipt_sha256"]
            except (OSError, TypeError, ValueError, FileExistsError) as exc:
                independent_validation_diagnostics.append({
                    "code": "INDEPENDENT_VALIDATION_RECEIPT_BLOCKED",
                    "candidate_id": candidate_id,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                })

        if independent_validation_diagnostics:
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
                    "required_validators": [
                        "validate_candidate_geometry", "validate_candidate_topology",
                    ],
                    "pipeline_result": str(pending_path),
                    "no_approval_created": True,
                },
                error="Independent Geometry + Topology PASS reports are missing or invalid for one or more exact candidate Artifacts.",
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
        review_dir = root / "model_review" / ("recipe-" + recipe_sha[:16])
        review_path = build_review_package(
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
        """Compile the Scientific Planning Bundle using existing lifecycle and Artifact APIs."""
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
        child_id = self.lifecycle.create(str(parent["project_id"]), parent["manifest"])
        child_root = self._run_root(child_id)
        child_root.mkdir(parents=True, exist_ok=False)
        child_docx = child_root / "source" / source_docx.name
        child_docx.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_docx, child_docx)
        if _sha256(child_docx) != expected_sha:
            raise ValueError("source-resolution revision did not preserve the Frozen DOCX bytes")
        manifest_path = _write_json(child_root / "manifest.json", parent["manifest"])
        overrides = []
        for issue in source_issues:
            resolution = issue["source_resolution"]
            references = []
            for location in resolution.get("evidence_locations", []):
                evidence_id = str(location.get("evidence_id") or "")
                source_sha = str(location.get("source_sha256") or "")
                locator = location.get("locator") or {"kind": "record", "value": evidence_id}
                if not evidence_id or len(source_sha) != 64:
                    continue
                references.append({
                    "evidence_id": evidence_id, "source_type": "document",
                    "source_uri": str((parent["manifest"].get("source_document") or {}).get("file_name") or "Frozen DOCX"),
                    "source_sha256": source_sha,
                    "locator": {"kind": locator.get("kind", "record"), "value": str(locator.get("value") or evidence_id)},
                    "captured_at": dossier.get("created_at"),
                    "scope": str(issue.get("affected_fields", [""])[0]),
                    "notes": "Unique authoritative source claim; hash-pinned Frozen DOCX evidence.",
                })
            overrides.append({
                "issue_id": issue["issue_id"],
                "field_path": str(issue.get("affected_fields", [""])[0]),
                "value": resolution.get("resolved_value"),
                "source_evidence_refs": references,
                "dossier_sha256": dossier.get("dossier_sha256"),
            })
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
        from projects.corr_dft_v4_1.model_plugin.review import build_review_package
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
        review_path = build_review_package(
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
                "required_validators": ["validate_candidate_geometry", "validate_candidate_topology"],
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
        model_recipe_path_value = generate_stage.get("outputs", {}).get("model_recipe_path")
        model_recipe_sha = str(pipeline_result.get("model_recipe_sha256") or "").lower()
        if (not model_recipe_path_value or not Path(model_recipe_path_value).is_file()
                or _sha256(model_recipe_path_value).lower() != model_recipe_sha):
            raise ValueError("ModelRecipe bytes changed or are unavailable; approval is stale")
        if str(receipt_seed.get("model_recipe_sha256") or "").lower() != model_recipe_sha:
            raise ValueError("independent validation receipt is not bound to the current ModelRecipe")

        scope = self._single_target_structure_selection_gate(
            run_id,
            expected_model_family=str(pipeline_result.get("model_type") or ""),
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

        planning_path_value = pipeline_result.get("manifest_planning_input_path")
        planning_sha = str(pipeline_result.get("manifest_planning_input_sha256") or "").lower()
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
        if _sha256(planning_path).lower() != planning_sha:
            raise ValueError("Manifest Planning Input bytes changed after candidate generation")
        planning_input = _load_json_mapping(planning_path, label="same-Run Manifest Planning Input")
        if str(planning_input.get("project_run_id") or "") != run_id:
            raise ValueError("Manifest Planning Input belongs to a different Project Run")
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
        receipt_path = (
            root / "model_validation" / ("recipe-" + model_recipe_sha[:16])
            / str(candidate.get("candidate_id") or "") / "independent_validation_receipt.json"
        )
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
            model_recipe_id=str(pipeline_result.get("model_recipe_id") or ""),
            model_recipe_sha256=model_recipe_sha,
            receipt_path=receipt_path,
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
            "artifact_id": artifact_id,
            "candidate_artifact_sha256": structure_sha,
            "source_type": source_type,
            "manifest_sha256": manifest_sha,
            "manifest_planning_input_sha256": planning_sha,
            "structure_inventory_sha256": inventory_sha,
            "structure_selection_sha256": selection_sha,
            "model_recipe_id": str(pipeline_result.get("model_recipe_id") or ""),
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
        if self.lifecycle.prebuilt_candidate_import(run_id, candidate_id) is not None:
            raise RuntimeError(
                "cross-Run prebuilt candidate remains pending/unapproved: its producer Validator receipt "
                "is a source-Run reference, not consumer-Run MODEL_VALIDATE evidence"
            )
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
                and pipeline_result.get("manifest_planning_input_path")):
            from projects.corr_dft_v4_1.model_plugin.approval import create_approval_record
            candidate = next((item for item in pipeline_result.get("candidate_results", [])
                              if item.get("candidate_id") == candidate_id), None)
            if candidate is None:
                raise KeyError(f"unknown Planning Core model candidate {candidate_id!r}")
            if _stage_status(self.lifecycle, run_id, "MODEL_VALIDATE") != "COMPLETED":
                raise RuntimeError("model approval requires completed independent Geometry + Topology validation")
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
            record = create_approval_record(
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
            from projects.corr_dft_v4_1.model_plugin.approval import create_approval_record
            candidate = next((
                item for item in pipeline_result.get("candidate_results", [])
                if item.get("candidate_id") == candidate_id
            ), None)
            if candidate is None:
                raise KeyError(f"unknown Planning Core model candidate {candidate_id!r}")
            record = create_approval_record(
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

        record = approve_candidate(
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
        from projects.corr_dft_v4_1.model_plugin.approval import (
            verify_approval_record, verify_approval_record_integrity,
        )
        if not verify_approval_record_integrity(approval):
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
        if not verify_approval_record(approval, structure_path):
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

    def freeze_calculation_plan(self, run_id: str, raw_plan: Mapping[str, Any]) -> dict:
        """Validate and freeze a CalculationPlan without creating a Workflow Run."""
        if _stage_status(self.lifecycle, run_id, "MODEL_APPROVAL") != "COMPLETED":
            raise RuntimeError("CalculationPlan freeze requires completed explicit model approval")
        if _stage_status(self.lifecycle, run_id, "MODEL_ARTIFACT_FREEZE") != "COMPLETED":
            raise RuntimeError("CalculationPlan freeze requires a frozen approved structure Artifact")
        approval = self.lifecycle.approval(
            run_id, str(self.lifecycle.stage(run_id, "MODEL_APPROVAL")["outputs"].get("candidate_id") or "")
        )
        from projects.corr_dft_v4_1.model_plugin.approval import verify_approval_record_integrity
        if not verify_approval_record_integrity(approval):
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
    ) -> dict:
        """Create and register local CP2K input decks from a frozen plan and approved structure.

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
                or any(not hash_pattern.fullmatch(str(data_file_hashes.get(role) or ""))
                       for role in ("basis", "potential"))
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
        if (str(plan.structure.get("artifact_id") or "") != str(approval["artifact_id"])
                or str(plan.structure.get("sha256") or "").lower() != str(approval["structure_sha256"]).lower()):
            raise ValueError("frozen CalculationPlan does not reference the exact approved structure Artifact")

        stages = [item for item in plan.calculations if item.get("operation") == "cp2k.geo_opt"]
        if len(stages) != 1:
            raise ValueError("local MVP input preparation requires exactly one declared initial cp2k.geo_opt stage")
        calculation = stages[0]
        # CalculationPlan.from_mapping()/require_valid() already enforce its full schema,
        # including method fields. Do not duplicate that schema in this integration layer.
        method = dict(plan.method)
        cell = plan.structure.get("cell")
        if not isinstance(cell, Mapping) or any(cell.get(key) is None for key in ("a", "b", "c", "alpha", "beta", "gamma")):
            raise ValueError("CalculationPlan structure.cell must explicitly contain all six cell values")
        kind_definitions = method.get("kind_definitions")
        if not isinstance(kind_definitions, Mapping) or not kind_definitions:
            raise ValueError("CalculationPlan must explicitly define KIND-specific basis and potential references")
        basis_file_name = method.get("basis_file_name")
        potential_file_name = method.get("potential_file_name")
        if not isinstance(basis_file_name, str) or not basis_file_name.strip():
            raise ValueError("CalculationPlan method.basis_file_name is missing")
        if not isinstance(potential_file_name, str) or not potential_file_name.strip():
            raise ValueError("CalculationPlan method.potential_file_name is missing")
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
        run_type = "GEO_OPT"
        builder = builder_class(
            project_name=f"{run_id}-{calculation['id']}",
            run_type=run_type,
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
            "run_type": run_type,
            "scf_method": str(scf["method"]),
            "eps_scf": float(scf["eps_scf"]),
            "max_scf": int(scf["max_scf"]),
            "smearing": dict(method["smearing"]) if isinstance(method.get("smearing"), Mapping) else None,
            "added_mos": method.get("added_mos"),
            "mixing": dict(method["mixing"]) if isinstance(method.get("mixing"), Mapping) else None,
            "dispersion_model": method.get("dispersion_model"),
            "dispersion_reference_functional": method.get("dispersion_reference_functional"),
            "dispersion_parameter_file": method.get("dispersion_parameter_file"),
            "print_sections": list(method["print_sections"]) if isinstance(method.get("print_sections"), list) else None,
        }
        input_text = builder.build_finite_system(**builder_parameters)
        if not isinstance(input_text, str) or "&GLOBAL" not in input_text or "&COORD" not in input_text or "&KIND " not in input_text:
            raise ValueError("chem-scitoolkit Builder did not return a complete finite-system CP2K input deck")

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
                    "builder_repository": chem_scitoolkit.get("api_repository"),
                    "builder_commit": chem_scitoolkit.get("api_commit"),
                    "builder_version": chem_scitoolkit.get("library_version"),
                    "calculation_plan_id": plan.plan_id,
                    "calculation_plan_sha256": plan.sha256,
                    "source_structure_artifact_id": approval["artifact_id"],
                    "source_structure_sha256": approval["structure_sha256"],
                    "input_sha256": input_sha,
                    "basis_potential_assets": basis_potential_assets,
                    "input_parameters": builder_parameters,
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
                "approved_structure_artifact_id": approval["artifact_id"],
                "approved_structure_sha256": approval["structure_sha256"],
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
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
                "execution_status": "NOT_STARTED",
                "workflow_run_created": False,
                "scheduler_submission": "NOT_REQUESTED",
                "remote_basis_potential_module_check": "DEFERRED_TO_EXISTING_HPC_SKILL",
                "dft_configuration_profile": (
                    deepcopy(dict(dft_profile_metadata)) if isinstance(dft_profile_metadata, Mapping) else None
                ),
                "diagnostics": [],
            }
            report_path = run_root / "cp2k_input_preparation.json"
            _write_json(report_path, record)
            self.store.event(run_id, None, "CP2K_INPUTS_PREPARED", {
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
                "source_structure_artifact_id": approval["artifact_id"],
                "source_structure_sha256": approval["structure_sha256"],
                "input_artifact_id": artifact_id,
                "input_sha256": input_sha,
                "input_parent_artifact_ids": [str(approval["artifact_id"])],
                "input_artifact_record_sha256": input_artifact_record_sha256,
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
                "calculation_plan_id": plan.plan_id,
                "calculation_plan_sha256": plan.sha256,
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
            report_path = run_root / "cp2k_input_preparation.json"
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
    ) -> dict:
        """Preflight or execute the already registered CP2K input without rebuilding it.

        The submission path is entered only when authorize_submission=True. The
        preflight-only path creates no Workflow Run and never stages or submits.
        """
        from .prepared_input import canonical_json_sha256
        from .runtime_config import load_runtime_config, validate_runtime_for_backend
        from .real_workflow import build_real_workflow_adapter, UnavailableWorkflowAdapter
        from .workflow import WorkflowController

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
        if plan.plan_id != calculation_outputs.get("plan_id") or plan.sha256 != calculation_outputs.get("plan_sha256"):
            raise ValueError("on-disk CalculationPlan differs from the frozen lifecycle Plan")
        run_root = self._run_root(run_id)
        report_path = run_root / "cp2k_input_preparation.json"
        if not report_path.is_file() or report_path.is_symlink():
            raise FileNotFoundError("the immutable CP2K input preparation report is unavailable")
        report = _load_json(report_path)
        report_sha = _sha256(report_path)
        if report.get("status") != "PREPARED_AND_REGISTERED" or report.get("execution_status") != "NOT_STARTED":
            raise RuntimeError("only a newly prepared, registered CP2K input can enter prepared execution")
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
        dependencies = []
        runtime_files = dict(runtime.get("input_files") or {})
        for role, name_key in (("basis", "basis_file_name"), ("potential", "potential_file_name")):
            supplied = runtime_files.get(role)
            if not supplied:
                raise ValueError(f"runtime input_files.{role} is required")
            supplied_path = Path(str(supplied)).expanduser()
            if supplied_path.is_symlink():
                raise ValueError(f"{role} dependency must not be a symlink")
            dependency_path = supplied_path.resolve(strict=True)
            if not dependency_path.is_file() or dependency_path.name != str(plan.method[name_key]):
                raise ValueError(f"{role} dependency is not a regular file with the exact CalculationPlan basename")
            dependencies.append({
                "role": role, "path": str(dependency_path), "basename": dependency_path.name,
                "size_bytes": dependency_path.stat().st_size, "sha256": _sha256(dependency_path),
            })

        stages = [item for item in plan.calculations if item.get("operation") == "cp2k.geo_opt"]
        if len(stages) != 1:
            raise ValueError("prepared real execution currently requires exactly one initial cp2k.geo_opt stage")
        task = compile_initial_tasks(plan)[0]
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
            "dependencies": dependencies,
        }
        from .prepared_input import validate_prepared_input_handoff
        handoff = validate_prepared_input_handoff(handoff)
        adapter = build_real_workflow_adapter(plan, plan.project_root, runtime_config)
        if isinstance(adapter, UnavailableWorkflowAdapter):
            return {"status": "UNAVAILABLE", "reason": adapter.reason, "workflow_run_created": False}
        preflight = adapter.preflight_prepared(task, handoff, hpc_preflight=False)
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

        controller = WorkflowController(self.store, adapter)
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
        if not verify_frozen_structure(approval, structure_path):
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
        prebuilt_imports = self.lifecycle.prebuilt_candidate_imports(run_id)
        prebuilt_reviews = self.lifecycle.prebuilt_candidate_reviews(run_id)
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
            "prebuilt_candidate_import_status": (
                "IMPORTED_PENDING_UNAPPROVED" if prebuilt_imports else "NOT_IMPORTED"
            ),
            "prebuilt_candidate_review_status": (
                "AWAITING_USER_REVIEW" if prebuilt_reviews else "NOT_AVAILABLE"
            ),
            "prebuilt_candidate_imports": prebuilt_imports,
            "prebuilt_candidate_reviews": prebuilt_reviews,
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
            from projects.corr_dft_v4_1.model_plugin.approval import (
                verify_approval_record_integrity, verify_approval_record,
            )
            approval_integrity = verify_approval_record_integrity(approval_record)
            if candidate_pipeline:
                candidate = next((item for item in candidate_pipeline.get("candidate_results", [])
                                  if item.get("candidate_id") == approval_record.get("candidate_id")), None)
                if candidate and candidate.get("structure_path"):
                    structure_integrity = verify_approval_record(approval_record, candidate["structure_path"])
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


def verify_frozen_structure(approval: Mapping[str, Any], structure_path: str | Path) -> bool:
    from projects.corr_dft_v4_1.model_plugin.approval import verify_approval_record
    return verify_approval_record(approval, structure_path)


def load_integration_factory(
    spec: str, *, project_root: str | Path, run_root: str | Path,
    factory_options: Mapping[str, Any] | None = None,
) -> dict:
    """Load an explicit external integration factory without inventing a local store."""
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
    if not isinstance(supplied, Mapping) or supplied.get("data_analysis_api") is None:
        raise ValueError("factory must return a mapping with the existing data_analysis_api object")
    return dict(supplied)
