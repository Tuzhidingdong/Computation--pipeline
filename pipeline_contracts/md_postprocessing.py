"""Thin orchestration for post-processing already registered CP2K MD Artifacts.

This module deliberately delegates parsing, trajectory handling, MD algorithms,
plotting and scientific QC to Data_analysis and its selected upstream libraries.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence
from types import SimpleNamespace

from .models import (
    AnalysisOutcome,
    AnalysisRequest,
    ArtifactRef,
    Diagnostic,
    DiagnosticSeverity,
    EvidenceRef,
    ProvenanceRecord,
    TaskStatus,
)
from .runner import PipelineRunner, PipelineTaskManifest
from .workflow import WorkflowController, WorkflowStore


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _package_version(distribution: str) -> str:
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def load_data_analysis_md_api() -> SimpleNamespace:
    """Load the small public MD dispatcher and existing Artifact resolver APIs."""
    try:
        operations = importlib.import_module("data_analysis.md_operations")
        artifact_store = importlib.import_module("data_analysis.artifact_store")
    except (ImportError, ModuleNotFoundError) as exc:
        raise RuntimeError(
            "Data_analysis MD dispatcher is unavailable. The MD operations branch "
            "must be installed in the local runtime; Pipeline will not substitute "
            "DFT readers, Mock adapters, or a local MD implementation."
        ) from exc

    required = {
        "list_md_operations": getattr(operations, "list_md_operations", None),
        "run_md_operation": getattr(operations, "run_md_operation", None),
        "md_capabilities": getattr(operations, "md_capabilities", None),
        "resolve_artifact_path": getattr(artifact_store, "resolve_artifact_path", None),
    }
    missing = [name for name, function in required.items() if not callable(function)]
    if missing:
        raise RuntimeError(
            "Data_analysis MD API is missing callable(s): " + ", ".join(missing)
        )
    return SimpleNamespace(**required)


def _has_value(mapping: Mapping[str, Any], dotted_key: str) -> bool:
    current: Any = mapping
    for component in dotted_key.split("."):
        if not isinstance(current, Mapping) or component not in current:
            return False
        current = current[component]
    return current is not None and current != "" and current != [] and current != {}


def _metadata_requirements(*sources: Any) -> tuple[str, ...]:
    required: list[str] = []
    for source in sources:
        if not isinstance(source, Mapping):
            continue
        values = source.get("required_metadata", ())
        if isinstance(values, str):
            values = [values]
        if isinstance(values, Sequence):
            for value in values:
                if isinstance(value, str) and value.strip() and value not in required:
                    required.append(value)
    return tuple(required)


def _api_status_failure(status: str) -> tuple[str, bool]:
    value = str(status or "").strip().lower()
    if value in {"tool_unavailable", "operation_unavailable", "unavailable", "dependency_missing", "dependency_unavailable"}:
        return "MD_TOOL_UNAVAILABLE", True
    if value in {"implementation_gap", "not_implemented", "candidate", "planned"}:
        return "MD_IMPLEMENTATION_GAP", True
    if value in {"unsupported_operation", "unsupported_format", "unsupported", "ambiguous_input"}:
        code = "MD_INPUT_AMBIGUOUS" if value == "ambiguous_input" else "MD_INPUT_UNSUPPORTED"
        return code, False
    if value in {"blocked", "metadata_blocked", "missing_metadata"}:
        return "MD_METADATA_BLOCKED", False
    return "MD_OPERATION_FAILED", False


@dataclass(frozen=True)
class _MDWorkflowPlan:
    plan_id: str
    sha256: str
    payload: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return dict(self.payload)


class RealMDDataAnalysisAdapter:
    """Bridge Pipeline's ArtifactRefs to Data_analysis's registry-backed MD dispatcher."""

    execution_mode = "real"

    def __init__(
        self,
        project_root: str | Path,
        *,
        api: Any | None = None,
        data_analysis_version: str | None = None,
    ) -> None:
        self.project_root = Path(project_root).expanduser().resolve()
        self.api = api
        self.data_analysis_version = data_analysis_version or _package_version("scientific-data-analysis")

    def _api(self) -> Any:
        return self.api if self.api is not None else load_data_analysis_md_api()

    def _artifact_resolver(self) -> Any:
        if self.api is not None:
            return getattr(self.api, "resolve_artifact_path", None)
        try:
            artifact_store = importlib.import_module("data_analysis.artifact_store")
        except (ImportError, ModuleNotFoundError) as exc:
            raise RuntimeError("Data_analysis Artifact resolver is unavailable") from exc
        return getattr(artifact_store, "resolve_artifact_path", None)

    def resolve_artifact_path(self, artifact: ArtifactRef) -> Path:
        """Resolve only by registered Artifact ID and recheck the returned bytes."""
        if artifact.mock:
            raise ValueError("real MD adapter refuses Mock Artifact references")
        if not artifact.artifact_id.strip():
            raise ValueError("a registered Artifact ID is required")
        resolver = self._artifact_resolver()
        if not callable(resolver):
            raise RuntimeError("Data_analysis resolve_artifact_path() is unavailable")
        root = self.project_root.resolve(strict=True)
        path = Path(resolver(str(root), artifact.artifact_id)).expanduser().resolve(strict=True)
        if not path.is_file():
            raise FileNotFoundError(f"registered Artifact is not a file: {artifact.artifact_id}")
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ValueError("resolved Artifact path escapes the Data_analysis project") from exc
        actual = _sha256_file(path)
        if artifact.sha256 and actual.lower() != artifact.sha256.lower():
            raise ValueError(f"SHA-256 mismatch for source Artifact {artifact.artifact_id}")
        return path

    def _failure(
        self,
        request: AnalysisRequest,
        code: str,
        message: str,
        *,
        unavailable: bool = False,
        result: Mapping[str, Any] | None = None,
        diagnostics: tuple[Diagnostic, ...] = (),
    ) -> AnalysisOutcome:
        diagnostic = Diagnostic(code, message, DiagnosticSeverity.ERROR)
        provenance = ProvenanceRecord(
            task_id=request.task_id,
            component="Data_analysis",
            operation=request.operation,
            input_artifacts=request.input_artifacts,
            upstream_job_reference=request.upstream_job_reference,
            parameters={**dict(request.parameters), "source_metadata": dict(request.structure_metadata)},
            software={"pipeline_adapter": "real-md-v1", "data_analysis": self.data_analysis_version},
            warnings=(),
        )
        return AnalysisOutcome(
            task_id=request.task_id,
            analysis_run_id=None,
            status=TaskStatus.UNAVAILABLE if unavailable else TaskStatus.FAILED,
            output_artifacts=(),
            evidence_refs=(),
            provenance=provenance,
            qc_status="blocked",
            qc={"status": "blocked", "reason_code": code, "scientific_qc": "not_assessed"},
            error=message,
            execution_mode="real",
            result=dict(result or {}),
            diagnostics=(diagnostic, *diagnostics),
        )

    def analyze(self, request: AnalysisRequest) -> AnalysisOutcome:
        if any(item.mock for item in request.input_artifacts):
            return self._failure(
                request, "MOCK_ARTIFACT_REJECTED",
                "Real MD adapter refuses Mock Artifact references.",
            )
        try:
            api = self._api()
        except Exception as exc:
            return self._failure(
                request, "MD_TOOL_UNAVAILABLE", str(exc), unavailable=True,
            )

        try:
            operations = api.list_md_operations()
            if not isinstance(operations, Sequence) or isinstance(operations, (str, bytes)):
                raise TypeError("list_md_operations() must return a sequence of operation descriptors")
            descriptors = {
                str(item.get("operation_id")): item
                for item in operations if isinstance(item, Mapping)
            }
            descriptor = descriptors.get(request.operation)
            if descriptor is None:
                return self._failure(
                    request, "MD_OPERATION_UNSUPPORTED",
                    f"Data_analysis has no registered MD operation {request.operation!r}.",
                    unavailable=True,
                    result={"registered_operations": list(descriptors)},
                )
            if str(descriptor.get("status", "")).lower() != "implemented":
                code, unavailable = _api_status_failure(
                    descriptor.get("availability_status") or descriptor.get("status")
                )
                return self._failure(
                    request, code,
                    f"Data_analysis MD operation {request.operation!r} is not implemented/available "
                    f"(status={descriptor.get('status')!r}).",
                    unavailable=unavailable,
                    result={"operation": dict(descriptor)},
                )

            resolved: list[tuple[ArtifactRef, Path, str]] = []
            capabilities: dict[str, Any] = {}
            for artifact in request.input_artifacts:
                if not artifact.sha256:
                    return self._failure(
                        request, "MD_SOURCE_HASH_REQUIRED",
                        f"Source Artifact {artifact.artifact_id} has no verified SHA-256.",
                    )
                if not artifact.format_id:
                    return self._failure(
                        request, "MD_SOURCE_FORMAT_REQUIRED",
                        f"Source Artifact {artifact.artifact_id} needs an explicit Data_analysis format_id; "
                        "Pipeline does not infer formats from filenames.",
                    )
                path = self.resolve_artifact_path(artifact)
                format_id = str(artifact.format_id)
                if format_id not in capabilities:
                    capability = api.md_capabilities(format_id=format_id)
                    if not isinstance(capability, Mapping):
                        raise TypeError("md_capabilities(format_id=...) must return a mapping")
                    capabilities[format_id] = dict(capability)
                capability = capabilities[format_id]
                if capability.get("supported") is False or str(capability.get("status", "")).lower() in {
                    "unsupported", "unsupported_format"
                }:
                    return self._failure(
                        request, "MD_FORMAT_UNSUPPORTED",
                        f"Data_analysis does not support MD source format {format_id!r}.",
                        unavailable=True, result={"format_id": format_id, "capabilities": capability},
                    )
                if capability.get("available") is False or str(capability.get("status", "")).lower() in {
                    "unavailable", "tool_unavailable", "dependency_missing"
                }:
                    return self._failure(
                        request, "MD_TOOL_UNAVAILABLE",
                        f"MD reader/tool for format {format_id!r} is unavailable.",
                        unavailable=True, result={"format_id": format_id, "capabilities": capability},
                    )
                resolved.append((artifact, path, format_id))

            required_metadata = _metadata_requirements(
                descriptor, *capabilities.values()
            )
            missing_metadata = [
                key for key in required_metadata
                if not _has_value(request.structure_metadata, key)
            ]
            if missing_metadata:
                return self._failure(
                    request, "MD_METADATA_BLOCKED",
                    "Required MD metadata is missing; no scientific defaults were inferred: "
                    + ", ".join(missing_metadata),
                    result={
                        "required_metadata": list(required_metadata),
                        "missing_metadata": missing_metadata,
                        "scientific_qc": "not_assessed",
                    },
                )

            roles = request.metadata.get("artifact_roles", {})
            if not isinstance(roles, Mapping):
                roles = {}
            source_descriptors = [
                {
                    "artifact_id": artifact.artifact_id,
                    "sha256": artifact.sha256,
                    "format_id": format_id,
                    "role": str(roles.get(artifact.artifact_id) or "input"),
                    "path": str(path),
                }
                for artifact, path, format_id in resolved
            ]
            idempotency_key = request.metadata.get("idempotency_key")
            raw = api.run_md_operation(
                request.operation,
                project_root=str(self.project_root),
                input_artifacts=source_descriptors,
                parameters=dict(request.parameters),
                metadata=dict(request.structure_metadata),
                pipeline_task_id=request.task_id,
                idempotency_key=idempotency_key,
                upstream_job_reference=request.upstream_job_reference,
            )
            if not isinstance(raw, Mapping):
                raise TypeError("run_md_operation() must return a mapping")
            raw = dict(raw)
            returned_operation = raw.get("operation_id", request.operation)
            if returned_operation != request.operation:
                raise ValueError(
                    f"MD dispatcher operation mismatch: requested {request.operation!r}, "
                    f"returned {returned_operation!r}"
                )
            raw_status = str(raw.get("status", "")).lower()
            if raw_status in {
                "tool_unavailable", "operation_unavailable", "implementation_gap",
                "unsupported_operation", "unsupported_format", "ambiguous_input",
                "blocked", "metadata_blocked", "missing_metadata",
            }:
                code, unavailable = _api_status_failure(raw_status)
                details = raw.get("blockers") or raw.get("error") or raw_status
                return self._failure(
                    request, code, f"MD operation {request.operation!r}: {details}",
                    unavailable=unavailable, result={"dispatcher": raw},
                )
            if raw_status not in {"completed", "succeeded", "partial", "completed_with_warnings"}:
                return self._failure(
                    request, "MD_OPERATION_FAILED",
                    str(raw.get("error") or f"MD dispatcher returned status {raw_status!r}"),
                    result={"dispatcher": raw},
                )

            operation_version = raw.get("operation_version") or descriptor.get("operation_version")
            if not isinstance(operation_version, str) or not operation_version.strip():
                return self._failure(
                    request, "MD_OPERATION_VERSION_MISSING",
                    "Data_analysis MD dispatcher did not return a registered operation version.",
                    result={"dispatcher": raw, "operation": dict(descriptor)},
                )

            output_items = raw.get("output_artifacts")
            if not isinstance(output_items, Sequence) or isinstance(output_items, (str, bytes)) or not output_items:
                return self._failure(
                    request, "MD_OUTPUT_ARTIFACT_MISSING",
                    "A completed MD operation must return registered output Artifact descriptors.",
                    result={"dispatcher": raw},
                )
            output_refs: list[ArtifactRef] = []
            for item in output_items:
                if not isinstance(item, Mapping):
                    raise TypeError("each output_artifacts item must be a mapping")
                artifact_id = item.get("artifact_id")
                digest = item.get("sha256")
                if not isinstance(artifact_id, str) or not artifact_id.strip():
                    raise ValueError("MD output Artifact descriptor is missing artifact_id")
                if not isinstance(digest, str) or len(digest) != 64:
                    raise ValueError(f"MD output Artifact {artifact_id!r} has no valid SHA-256")
                reference = ArtifactRef(
                    artifact_id=artifact_id,
                    sha256=digest.lower(),
                    format_id=item.get("format_id"),
                    source_system="Data_analysis",
                )
                output_path = self.resolve_artifact_path(reference)
                verified_hash = _sha256_file(output_path)
                if verified_hash.lower() != digest.lower():
                    raise ValueError(f"registered MD output Artifact SHA mismatch: {artifact_id}")
                output_refs.append(reference)

            analysis_run = raw.get("analysis_run_record") or raw.get("analysis_run")
            if not isinstance(analysis_run, Mapping):
                return self._failure(
                    request, "MD_ANALYSIS_RUN_MISSING",
                    "Data_analysis MD dispatcher did not return the persisted Analysis Run record.",
                    result={"dispatcher": raw},
                )
            analysis_run = dict(analysis_run)
            analysis_run_id = raw.get("analysis_run_id") or analysis_run.get("analysis_run_id")
            if not isinstance(analysis_run_id, str) or not analysis_run_id.strip():
                return self._failure(
                    request, "MD_ANALYSIS_RUN_ID_MISSING",
                    "Data_analysis MD Analysis Run record has no analysis_run_id.",
                    result={"analysis_run": analysis_run},
                )
            expected_input_ids = [item.artifact_id for item in request.input_artifacts]
            expected_input_hashes = {
                item.artifact_id: str(item.sha256).lower() for item in request.input_artifacts
            }
            expected_output_ids = [item.artifact_id for item in output_refs]
            expected_output_hashes = {
                item.artifact_id: str(item.sha256).lower() for item in output_refs
            }
            if analysis_run.get("input_artifact_ids") != expected_input_ids:
                raise ValueError("MD Analysis Run does not preserve the exact source Artifact ID lineage")
            actual_input_hashes = analysis_run.get("input_hashes")
            if not isinstance(actual_input_hashes, Mapping) or {
                str(k): str(v).lower() for k, v in actual_input_hashes.items()
            } != expected_input_hashes:
                raise ValueError("MD Analysis Run input_hashes do not match the verified source Artifacts")
            if analysis_run.get("output_artifact_ids") != expected_output_ids:
                raise ValueError("MD Analysis Run does not preserve the registered output Artifact IDs")
            actual_output_hashes = analysis_run.get("output_hashes")
            if not isinstance(actual_output_hashes, Mapping) or {
                str(k): str(v).lower() for k, v in actual_output_hashes.items()
            } != expected_output_hashes:
                raise ValueError("MD Analysis Run output_hashes do not match the registered outputs")
            if analysis_run.get("operation_id") != request.operation:
                raise ValueError("MD Analysis Run operation_id does not match the requested operation")
            if str(analysis_run.get("operation_version")) != str(operation_version):
                raise ValueError("MD Analysis Run operation_version does not match the dispatcher")
            recorded_parameters = analysis_run.get("parameters")
            if not isinstance(recorded_parameters, Mapping) or any(
                recorded_parameters.get(key) != value for key, value in request.parameters.items()
            ):
                raise ValueError("MD Analysis Run does not preserve all supplied operation parameters")
            software = analysis_run.get("software")
            if not isinstance(software, Mapping) or not software:
                return self._failure(
                    request, "MD_LIBRARY_VERSION_MISSING",
                    "MD Analysis Run must record the operation/library versions in software provenance.",
                    result={"analysis_run": analysis_run},
                )
            md_provenance = analysis_run.get("md_provenance")
            recorded_metadata = analysis_run.get("metadata")
            if not isinstance(recorded_metadata, Mapping) and isinstance(md_provenance, Mapping):
                recorded_metadata = md_provenance.get("source_metadata")
            if not isinstance(recorded_metadata, Mapping) or any(
                recorded_metadata.get(key) != value
                for key, value in request.structure_metadata.items()
            ):
                return self._failure(
                    request, "MD_METADATA_PROVENANCE_MISSING",
                    "MD Analysis Run does not preserve all explicitly supplied source metadata.",
                    result={"analysis_run": analysis_run, "source_metadata": dict(request.structure_metadata)},
                )

            evidence_package = raw.get("evidence_package")
            if not isinstance(evidence_package, Mapping):
                return self._failure(
                    request, "MD_EVIDENCE_PACKAGE_MISSING",
                    "Data_analysis MD dispatcher did not return the Evidence Package.",
                    result={"dispatcher": raw, "analysis_run": analysis_run},
                )
            evidence_package = dict(evidence_package)
            evidence_id = raw.get("evidence_package_id") or evidence_package.get("evidence_package_id")
            if not isinstance(evidence_id, str) or not evidence_id.strip():
                return self._failure(
                    request, "MD_EVIDENCE_PACKAGE_ID_MISSING",
                    "MD Evidence Package has no evidence_package_id.",
                    result={"evidence_package": evidence_package},
                )

            raw_warnings = raw.get("warnings") or []
            if isinstance(raw_warnings, str):
                raw_warnings = [raw_warnings]
            if not isinstance(raw_warnings, Sequence):
                raise TypeError("MD dispatcher warnings must be a sequence of strings")
            warnings = tuple(str(item) for item in raw_warnings if str(item).strip())
            warning_status = raw_status in {"partial", "completed_with_warnings"} or bool(warnings)
            diagnostics = [
                Diagnostic(
                    "MD_SCIENTIFIC_QC_NOT_ASSESSED",
                    "Post-processing and provenance packaging are not scientific QC or interpretation.",
                    DiagnosticSeverity.INFO,
                )
            ]
            diagnostics.extend(
                Diagnostic("MD_OPERATION_WARNING", item, DiagnosticSeverity.WARNING)
                for item in warnings
            )
            input_output_hashes = {**expected_input_hashes, **expected_output_hashes}
            evidence = EvidenceRef(
                evidence_id=evidence_id,
                source_artifact_ids=tuple(expected_input_ids + expected_output_ids),
                source_hashes=input_output_hashes,
            )
            provenance = ProvenanceRecord(
                task_id=request.task_id,
                component="Data_analysis",
                operation=request.operation,
                input_artifacts=request.input_artifacts,
                upstream_job_reference=request.upstream_job_reference,
                parameters={
                    **dict(request.parameters),
                    "source_metadata": dict(request.structure_metadata),
                    "artifact_roles": dict(roles),
                    "idempotency_key": idempotency_key,
                },
                software={
                    "pipeline_adapter": "real-md-v1",
                    "data_analysis": self.data_analysis_version,
                    **{str(k): str(v) for k, v in software.items()},
                },
                warnings=warnings,
            )
            result_payload = {
                "dispatcher": raw,
                "operation": dict(descriptor),
                "capabilities": capabilities,
                "source_artifacts": source_descriptors,
                "verified_output_artifacts": [
                    {"artifact_id": item.artifact_id, "sha256": item.sha256, "format_id": item.format_id}
                    for item in output_refs
                ],
                "analysis_run_id": analysis_run_id,
                "evidence_package_id": evidence_id,
                "source_metadata": dict(request.structure_metadata),
                "scientific_qc": "not_assessed",
            }
            return AnalysisOutcome(
                task_id=request.task_id,
                analysis_run_id=analysis_run_id,
                status=TaskStatus.WARNING if warning_status else TaskStatus.SUCCEEDED,
                output_artifacts=tuple(output_refs),
                evidence_refs=(evidence,),
                provenance=provenance,
                qc_status=str(analysis_run.get("qc_status") or "not_assessed"),
                qc={
                    "status": str(analysis_run.get("qc_status") or "not_assessed"),
                    "scientific_qc": "not_assessed",
                    "operation_version": operation_version,
                    "library_versions": dict(software),
                    "units": dict(request.structure_metadata.get("units", {}))
                    if isinstance(request.structure_metadata.get("units"), Mapping) else request.structure_metadata.get("units"),
                    "warnings": list(warnings),
                },
                warnings=warnings,
                execution_mode="real",
                result=result_payload,
                analysis_run_record=analysis_run,
                evidence_package=evidence_package,
                diagnostics=tuple(diagnostics),
            )
        except FileNotFoundError as exc:
            return self._failure(request, "MD_SOURCE_ARTIFACT_NOT_REGISTERED", str(exc))
        except ValueError as exc:
            code = "MD_ARTIFACT_LINEAGE_REJECTED" if any(
                token in str(exc).lower() for token in ("sha", "artifact", "lineage")
            ) else "MD_INPUT_INVALID"
            return self._failure(request, code, str(exc))
        except (ImportError, ModuleNotFoundError) as exc:
            return self._failure(
                request, "MD_TOOL_UNAVAILABLE", f"{type(exc).__name__}: {exc}", unavailable=True,
            )
        except Exception as exc:
            return self._failure(
                request, "MD_ADAPTER_ERROR", f"{type(exc).__name__}: {exc}",
            )


def _workflow_state(result: Any) -> tuple[str, str, str | None]:
    diagnostics = tuple(getattr(result, "diagnostics", ()))
    codes = {str(getattr(item, "code", "")).upper() for item in diagnostics}
    status = getattr(result, "status", None)
    status_value = getattr(status, "value", str(status)).lower()
    if status_value in {"succeeded", "warning"}:
        return "COMPLETED", "COMPLETED", None
    if status_value == "unavailable":
        return "UNAVAILABLE", "UNAVAILABLE", getattr(result, "error", None)
    if codes.intersection({"MD_METADATA_BLOCKED", "MD_INPUT_AMBIGUOUS", "MD_INPUT_UNSUPPORTED"}):
        return "BLOCKED", "BLOCKED", getattr(result, "error", None)
    return "FAILED_PERMANENT", "FAILED", getattr(result, "error", None) or status_value


def run_existing_md_analysis(
    store: WorkflowStore,
    project_root: str | Path,
    *,
    operation_id: str,
    input_artifacts: Sequence[Mapping[str, str]],
    parameters: Mapping[str, Any] | None = None,
    metadata: Mapping[str, Any] | None = None,
    artifact_roles: Mapping[str, str] | None = None,
    upstream_job_reference: str | None = None,
    api: Any | None = None,
) -> dict[str, Any]:
    """Run one MD operation over existing registered Artifacts and persist a Pipeline report.

    input_artifacts must provide explicit artifact_id and format_id values. No path or
    format is inferred from a filename. An identical request reuses its prior Workflow Run.
    """
    if not isinstance(operation_id, str) or not operation_id.startswith("md."):
        raise ValueError("operation_id must be a registered md.* operation")
    if not isinstance(input_artifacts, Sequence) or isinstance(input_artifacts, (str, bytes)) or not input_artifacts:
        raise ValueError("at least one registered input Artifact is required")
    normalized_inputs: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in input_artifacts:
        if not isinstance(item, Mapping):
            raise TypeError("each input_artifacts item must be a mapping")
        artifact_id, format_id = item.get("artifact_id"), item.get("format_id")
        if not isinstance(artifact_id, str) or not artifact_id.strip():
            raise ValueError("every input requires an existing Artifact ID")
        if not isinstance(format_id, str) or not format_id.strip():
            raise ValueError(f"input Artifact {artifact_id!r} requires an explicit format_id")
        if artifact_id in seen:
            raise ValueError(f"duplicate source Artifact ID: {artifact_id}")
        seen.add(artifact_id)
        normalized_inputs.append({"artifact_id": artifact_id, "format_id": format_id})
    params = dict(parameters or {})
    source_metadata = dict(metadata or {})
    roles = dict(artifact_roles or {})
    project = str(Path(project_root).expanduser().resolve())
    identity = {
        "schema_version": "1.0.0",
        "workflow": "md.existing_artifact_postprocess.v1",
        "project_root": project,
        "operation_id": operation_id,
        "input_artifacts": normalized_inputs,
        "parameters": params,
        "metadata": source_metadata,
        "artifact_roles": roles,
        "upstream_job_reference": upstream_job_reference,
        "md_dispatcher_contract": "1",
    }
    identity_hash = hashlib.sha256(_canonical(identity).encode("utf-8")).hexdigest()
    plan = _MDWorkflowPlan(
        plan_id="md-" + identity_hash[:16],
        sha256=identity_hash,
        payload=identity,
    )
    existing = store.find_run_by_plan_hash(identity_hash)
    if existing is not None:
        report = WorkflowController(store, None).report(existing["run_id"])
        report["reused_existing_run"] = True
        return report

    run_id = store.create_run(plan, "real")
    task_id = "md-" + identity_hash[:16]
    task = {
        "task_id": task_id,
        "stage_id": "existing_artifact_postprocess",
        "operation": operation_id,
        "dependencies": [],
        "status": "PENDING",
        **identity,
    }
    store.add_task(run_id, task)
    store.event(run_id, None, "MD_POSTPROCESS_REQUESTED", {
        "operation_id": operation_id,
        "input_artifact_ids": [item["artifact_id"] for item in normalized_inputs],
        "idempotency_key": identity_hash,
    })
    lock = store.acquire_run_lock(run_id)
    if lock is None:
        store.set_run_status(run_id, "LOCKED")
        store.event(run_id, None, "RUN_LOCKED", {})
        report = WorkflowController(store, None).report(run_id)
        report["reused_existing_run"] = False
        return report
    try:
        store.set_run_status(run_id, "RUNNING")
        attempt_id = store.attempt_start(run_id, task_id)
        manifest = PipelineTaskManifest(
            task_id=task_id,
            project_root=project,
            input_artifact_ids=tuple(item["artifact_id"] for item in normalized_inputs),
            operation=operation_id,
            parameters=params,
            input_artifact_formats={
                item["artifact_id"]: item["format_id"] for item in normalized_inputs
            },
            structure_metadata=source_metadata,
            metadata={
                "question": "Post-process already registered CP2K MD output",
                "workflow": "md.existing_artifact_postprocess.v1",
                "artifact_roles": roles,
                "upstream_job_reference": upstream_job_reference,
                "idempotency_key": identity_hash,
            },
        )
        adapter = RealMDDataAnalysisAdapter(project, api=api)
        pipeline_result = PipelineRunner(data_analysis_adapter=adapter).run(manifest)
        task_state, run_state, error = _workflow_state(pipeline_result)
        payload = {
            "pipeline_result": asdict(pipeline_result),
            "request_identity": identity,
            "idempotency_key": identity_hash,
            "execution_mode": "real",
        }
        store.update_task(
            run_id, task_id, task_state, result=payload, error=error,
        )
        store.attempt_finish(
            run_id, task_id, attempt_id, task_state, None,
            [str(getattr(item, "message", item)) for item in pipeline_result.diagnostics],
        )
        store.set_run_status(run_id, run_state)
        store.event(run_id, task_id, "MD_POSTPROCESS_FINISHED", {
            "status": run_state,
            "analysis_run_id": pipeline_result.analysis_run_id,
            "output_artifact_ids": [item.artifact_id for item in pipeline_result.output_artifacts],
            "evidence_package_id": (
                pipeline_result.evidence_package.get("evidence_package_id")
                if pipeline_result.evidence_package else None
            ),
        })
    except Exception as exc:
        message = f"{type(exc).__name__}: {exc}"
        store.update_task(run_id, task_id, "FAILED_PERMANENT", error=message)
        store.attempt_finish(run_id, task_id, attempt_id, "FAILED_PERMANENT", None, [message])
        store.set_run_status(run_id, "FAILED")
        store.event(run_id, task_id, "MD_POSTPROCESS_EXCEPTION", {"message": message})
    finally:
        store.release_run_lock(run_id, lock)

    report = WorkflowController(store, None).report(run_id)
    report["reused_existing_run"] = False
    return report
