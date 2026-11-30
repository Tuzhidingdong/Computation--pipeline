"""End-to-end project orchestration over existing compiler, lifecycle and workflow APIs.

This module owns sequencing and provenance links only. Data_analysis remains the
Artifact/Evidence owner; WorkflowStore remains the sole persistent control ledger.
"""
from __future__ import annotations

from dataclasses import asdict, replace
import copy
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


def _write_json(path: str | Path, payload: Any) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
                      encoding="utf-8")
    return target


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
            raise ValueError("retained Frozen DOCX copy failed SHA-256 verification")
        manifest_path = write_manifest(manifest, root / "manifest.json")
        manifest_hash = _sha256(manifest_path)
        diagnostics_path = _write_json(root / "compile_diagnostics.json",
                                       list(manifest.get("diagnostics", [])))
        self.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED",
            outputs={"source_docx": str(source_copy), "source_sha256": source_hash,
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
        # Evidence IDs must remain references to the original DOCX evidence set.
        known = {str(item.get("evidence_id")) for item in manifest.get("evidence", [])
                 if isinstance(item, Mapping) and item.get("evidence_id")}
        requested = {str(value) for value in evidence_ids}
        if not requested.issubset(known):
            raise ValueError("confirmation references an evidence ID outside this Manifest")

        # The legacy labelled-Claim confirmer intentionally accepts only refs
        # attached to an unconfirmed Claim. A user may also select a valid DOCX
        # EvidenceRef that supports a structured task/model/system record but is
        # not itself a labelled Claim. Route only Claim refs through the legacy
        # helper, and retain every selected, known ref in this lifecycle audit.
        claim_evidence_ids = {
            str(evidence_id)
            for claim in manifest.get("claims", [])
            if isinstance(claim, Mapping)
            and claim.get("status") == "requires_confirmation"
            for evidence_id in (
                claim.get("evidence_ids")
                if isinstance(claim.get("evidence_ids"), list)
                else [claim.get("evidence_id")]
            )
            if evidence_id
        }
        selected_claim_refs = sorted(requested & claim_evidence_ids)
        if selected_claim_refs:
            confirmed = confirm_manifest_claims(
                manifest, evidence_ids=selected_claim_refs,
                confirmer=confirmer, rationale=rationale,
            )
        else:
            confirmed = dict(manifest)
            confirmations = list(confirmed.get("confirmations") or [])
            confirmations.append({
                "evidence_ids": sorted(requested),
                "confirmed_by": confirmer,
                "rationale": rationale,
            })
            confirmed["confirmations"] = confirmations
        confirmed["confirmations"][-1]["evidence_ids"] = sorted(requested)
        confirmed["confirmations"][-1]["changes"] = dict(changes)
        confirmed["confirmations"][-1]["recorded_at_unix"] = time.time()

        # The same explicit source-confirmation action also updates structured
        # records and parser-preserved structured fields whose complete EvidenceRef
        # set the user selected. This confirms only that the exact source excerpt
        # supports the preserved record; it does not assign missing field semantics,
        # resolve owner/profile fields or approve scientific alternatives.
        structured_collections = (
            "systems", "models", "tasks", "scientific_constraints", "task_count_claims",
            "unresolved_structured_fields",
        )
        for collection in structured_collections:
            records = confirmed.get(collection)
            if not isinstance(records, list):
                continue
            for record in records:
                if not isinstance(record, dict):
                    continue
                raw_ids = record.get("evidence_ids")
                if not isinstance(raw_ids, list):
                    single_id = record.get("evidence_id")
                    raw_ids = [single_id] if single_id else []
                record_ids = {str(value) for value in raw_ids if value}
                if record_ids and record_ids.issubset(known) and record_ids.issubset(requested):
                    record["status"] = "CONFIRMED"
                    record["source_confirmation"] = {
                        "confirmed_by": confirmer,
                        "rationale": rationale,
                        "evidence_ids": sorted(record_ids),
                        "recorded_at_unix": confirmed["confirmations"][-1]["recorded_at_unix"],
                    }
        self.lifecycle.update_manifest(run_id, confirmed)
        path = _write_json(self._run_root(run_id) / "manifest.json", confirmed)
        self.lifecycle.transition(
            run_id, "EVIDENCE_REVIEW", "BLOCKED",
            inputs={
                **(self.lifecycle.stage(run_id, "EVIDENCE_REVIEW").get("inputs") or {}),
                "last_confirmation": {
                    "evidence_ids": list(evidence_ids),
                    "confirmed_by": confirmer,
                    "rationale": rationale,
                    "changes": dict(changes),
                },
            },
            outputs={
                **(self.lifecycle.stage(run_id, "EVIDENCE_REVIEW").get("outputs") or {}),
                "manifest_path": str(path),
                "manifest_sha256": _sha256(path),
            },
            error="Source confirmation was recorded; the integrated Manifest Evidence Review gate must now be rebuilt.",
        )
        evidence_review = self.build_manifest_evidence_review(run_id)
        return {**self.status(run_id), "evidence_review": evidence_review}

    def _inherit_source_identity_owner_approvals(self, parent_run_id: str, child_run_id: str) -> list[dict]:
        """Rebind only unchanged source-identity/Profile-baseline approvals to a direct child Run."""
        from .scientific_planning.bundle import canonical_sha256

        parent_stage = self.lifecycle.stage(parent_run_id, "EVIDENCE_REVIEW")
        parent_outputs = parent_stage.get("outputs") or {}
        parent_manifest_path = self._run_root(parent_run_id) / "manifest.json"
        child_manifest_path = self._run_root(child_run_id) / "manifest.json"
        if not parent_manifest_path.is_file() or not child_manifest_path.is_file():
            return []
        parent_manifest = _load_json_mapping(parent_manifest_path, label="parent Manifest")
        child_manifest = _load_json_mapping(child_manifest_path, label="child Manifest")
        parent_source = parent_manifest.get("source_document")
        child_source = child_manifest.get("source_document")
        if not isinstance(parent_source, Mapping) or not isinstance(child_source, Mapping):
            return []
        parent_sha = _sha256(parent_manifest_path)
        child_sha = _sha256(child_manifest_path)
        parent_docx_stage = self.lifecycle.stage(parent_run_id, "DOCX_INGEST")
        child_docx_stage = self.lifecycle.stage(child_run_id, "DOCX_INGEST")
        parent_docx_outputs = parent_docx_stage.get("outputs") or {}
        child_docx_outputs = child_docx_stage.get("outputs") or {}
        if str(child_docx_outputs.get("parent_project_run_id") or "") != parent_run_id:
            return []
        parent_docx = Path(str(parent_docx_outputs.get("source_docx") or ""))
        child_docx = Path(str(child_docx_outputs.get("source_docx") or ""))
        if not parent_docx.is_file() or not child_docx.is_file():
            return []
        parent_docx_sha = _sha256(parent_docx)
        child_docx_sha = _sha256(child_docx)
        if (
            parent_docx_sha != child_docx_sha
            or str(parent_source.get("sha256") or "").lower() != parent_docx_sha
            or str(child_source.get("sha256") or "").lower() != child_docx_sha
            or str(parent_source.get("file_name") or "") != str(child_source.get("file_name") or "")
        ):
            return []

        parent_overlay = parent_manifest.get("profile_overlay")
        child_overlay = child_manifest.get("profile_overlay")
        parent_overlay = parent_overlay if isinstance(parent_overlay, Mapping) else {}
        child_overlay = child_overlay if isinstance(child_overlay, Mapping) else {}
        parent_profile_values = parent_overlay.get("values")
        child_profile_values = child_overlay.get("values")
        parent_profile_values = parent_profile_values if isinstance(parent_profile_values, Mapping) else {}
        child_profile_values = child_profile_values if isinstance(child_profile_values, Mapping) else {}
        same_profile_identity = (
            parent_overlay.get("source_kind") == "profile"
            and child_overlay.get("source_kind") == "profile"
            and str(parent_overlay.get("profile_source") or "") == str(child_overlay.get("profile_source") or "")
            and str(parent_overlay.get("profile_version") or "") == str(child_overlay.get("profile_version") or "")
            and bool(parent_overlay.get("profile_version"))
        )

        inherited = []
        parent_approvals = parent_outputs.get("owner_approvals", [])
        for raw in parent_approvals if isinstance(parent_approvals, list) else []:
            if not isinstance(raw, Mapping):
                continue
            if (
                str(raw.get("project_run_id") or "") != parent_run_id
                or str(raw.get("status") or "").upper() != "OWNER_APPROVED"
                or str(raw.get("manifest_sha256") or "").lower() != parent_sha
                or str(raw.get("frozen_docx_sha256") or "").lower() != parent_docx_sha
            ):
                continue

            field_path = str(raw.get("field_path") or "")
            selected_value = raw.get("selected_value")
            if field_path == "source_document.identity":
                expected_value = {
                    "file_name": parent_source.get("file_name"),
                    "sha256": parent_docx_sha,
                }
                if canonical_sha256(selected_value) != canonical_sha256(expected_value):
                    continue
                source_kind = "inherited_source_identity"
            elif field_path.startswith("profile_overlay.values.") and same_profile_identity:
                profile_field = field_path[len("profile_overlay.values."):]
                if (
                    not profile_field
                    or profile_field not in parent_profile_values
                    or profile_field not in child_profile_values
                    or canonical_sha256(parent_profile_values[profile_field])
                       != canonical_sha256(child_profile_values[profile_field])
                    or canonical_sha256(selected_value)
                       != canonical_sha256(child_profile_values[profile_field])
                ):
                    continue
                source_kind = "inherited_profile_baseline"
            else:
                # Scientific decisions, target scope, arbitrary Manifest edits and
                # unrelated Owner approvals are never implicitly carried to a child.
                continue

            record = dict(raw)
            record["manifest_sha256"] = child_sha
            record["frozen_docx_sha256"] = child_docx_sha
            record["project_run_id"] = child_run_id
            record["approval_id"] = "inherited-owner-" + canonical_sha256({
                "parent_project_run_id": parent_run_id,
                "child_project_run_id": child_run_id,
                "field_path": field_path,
                "parent_approval_id": raw.get("approval_id"),
                "manifest_sha256": child_sha,
                "frozen_docx_sha256": child_docx_sha,
            })[:20]
            record["source_kind"] = f"project_lifecycle.EVIDENCE_REVIEW.{source_kind}"
            record["inherited_from_project_run_id"] = parent_run_id
            record["inherited_from_approval_id"] = str(raw.get("approval_id") or "")
            inherited.append(record)
        return inherited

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

            docx_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
            docx_value = (docx_stage.get("outputs") or {}).get("source_docx")
            if not isinstance(docx_value, str) or not docx_value.strip():
                return blocked(
                    "SOURCE_EVIDENCE_MISSING", "FROZEN_DOCX_REFERENCE_MISSING",
                    "DOCX_INGEST has no retained Frozen DOCX path.",
                    field_path="source_document.identity",
                )
            docx_path = Path(docx_value).expanduser().resolve()
            if not docx_path.is_file():
                return blocked(
                    "SOURCE_EVIDENCE_MISSING", "FROZEN_DOCX_MISSING",
                    f"Retained Frozen DOCX is missing: {docx_path}",
                    field_path="source_document.identity",
                )
            frozen_docx_sha = _sha256(docx_path)
            source_document = manifest.get("source_document")
            if not isinstance(source_document, Mapping):
                return blocked(
                    "SOURCE_EVIDENCE_MISSING", "SOURCE_DOCUMENT_RECORD_MISSING",
                    "Manifest.source_document is missing or malformed.",
                    field_path="source_document",
                )
            declared_docx_sha = str(source_document.get("sha256") or "").lower()
            if not declared_docx_sha or declared_docx_sha != frozen_docx_sha:
                return blocked(
                    "SOURCE_CONFLICT", "FROZEN_DOCX_SHA_MISMATCH",
                    "The retained Frozen DOCX bytes do not match Manifest.source_document.sha256.",
                    field_path="source_document.sha256",
                )

            planning_input = adapt_manifest_for_scientific_planning(
                manifest, project_id=project_id, project_run_id=run_id,
                manifest_sha256=manifest_sha,
            )
            if not isinstance(planning_input, Mapping):
                return blocked(
                    "IMPLEMENTATION_GAP", "MANIFEST_ADAPTER_INVALID_OUTPUT",
                    "Manifest adapter did not return a mapping.",
                )
            planning_input = dict(planning_input)
            identity = planning_input.get("project") or {}
            provenance = planning_input.get("provenance") or {}
            if (
                planning_input.get("schema_version") != "manifest-planning-input/v1"
                or str(identity.get("project_id") or "") != project_id
                or str(identity.get("project_run_id") or "") != run_id
                or str(provenance.get("manifest_sha256") or "").lower() != manifest_sha
                or str(provenance.get("frozen_docx_sha256") or "").lower() != frozen_docx_sha
            ):
                return blocked(
                    "SOURCE_CONFLICT", "MANIFEST_ADAPTER_LINEAGE_MISMATCH",
                    "Manifest adapter output does not match the exact Project ID, Project Run ID, Manifest bytes and Frozen DOCX SHA.",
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
            # Frozen DOCX and is never polluted with literature source hashes.
            planning_input["decision_evidence_refs"] = decision_evidence_refs
            planning_input["approved_decisions"] = approved_decisions

            package = build_manifest_evidence_review(
                manifest, planning_input,
                expected_manifest_sha256=manifest_sha,
                expected_frozen_docx_sha256=frozen_docx_sha,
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
                or str(package_lineage.get("frozen_docx_sha256") or "").lower() != frozen_docx_sha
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
                "evidence_review_frozen_docx_sha256": frozen_docx_sha,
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
            "frozen_docx_sha256": str(source_lineage.get("frozen_docx_sha256") or ""),
        }
        approval = {
            **approval_body,
            "approval_id": "owner-approval-" + canonical_sha256({
                **approval_body, "project_run_id": run_id,
            })[:20],
            "project_run_id": run_id,
            "source_kind": "project_lifecycle.EVIDENCE_REVIEW",
        }
        outputs = dict(stage.get("outputs") or {})
        approvals = list(outputs.get("owner_approvals") or [])
        duplicate = next((
            item for item in approvals
            if isinstance(item, Mapping)
            and item.get("field_path") == field_path
            and canonical_sha256(item.get("selected_value")) == canonical_sha256(selected_value)
            and str(item.get("manifest_sha256") or "").lower() == approval["manifest_sha256"].lower()
            and str(item.get("frozen_docx_sha256") or "").lower() == approval["frozen_docx_sha256"].lower()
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
            validate_structure_inventory,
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

        docx_outputs = docx_stage.get("outputs") or {}
        docx_value = docx_outputs.get("source_docx")
        if not isinstance(docx_value, str) or not docx_value.strip():
            raise ValueError("DOCX_INGEST has no retained Frozen DOCX path; source bytes cannot be verified")
        docx_path = Path(docx_value).expanduser().resolve(strict=True)
        frozen_docx_sha = _sha256(docx_path)
        expected_docx_sha = str(docx_outputs.get("source_sha256") or "").lower()
        manifest_docx_sha = str((manifest.get("source_document") or {}).get("sha256") or "").lower()
        if not expected_docx_sha or frozen_docx_sha != expected_docx_sha:
            raise ValueError("retained Frozen DOCX bytes do not match the Project Run DOCX_INGEST SHA")
        if not manifest_docx_sha or frozen_docx_sha != manifest_docx_sha:
            raise ValueError("retained Frozen DOCX bytes do not match Manifest.source_document.sha256")

        lineage_path = root / "source_lineage.json"
        if lineage_path.is_file():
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
        task1 = adapt_manifest_for_scientific_planning(
            manifest, project_id=project_id, project_run_id=run_id,
            manifest_sha256=manifest_sha,
        )
        task1_identity = task1.get("project") or {}
        task1_provenance = task1.get("provenance") or {}
        if (task1.get("schema_version") != "manifest-planning-input/v1"
                or task1_identity.get("project_id") != project_id
                or task1_identity.get("project_run_id") != run_id
                or str(task1_provenance.get("manifest_sha256") or "").lower() != manifest_sha
                or str(task1_provenance.get("frozen_docx_sha256") or "").lower() != frozen_docx_sha):
            raise ValueError("Task 1 planning input does not preserve exact Project/Run/Manifest/DOCX identity")

        from pipeline_contracts.model_plugins.structure import plugin_routes
        inventory = build_structure_inventory(
            manifest, profile, task1, project_id=project_id, project_run_id=run_id,
            manifest_sha256=manifest_sha, frozen_docx_sha256=frozen_docx_sha,
            profile_sha256=profile_sha, profile_source=profile_origin,
            profile_path=str(profile_path) if profile_path is not None else None,
            builder_routes=plugin_routes(),
        )
        # A target-scoped child Run may retain nested source records because
        # they are part of the selected model (e.g. support/cluster/adsorbate).
        # Project its Inventory to the one exact selected parent record instead
        # of deleting those scientifically meaningful nested fields from the
        # Manifest merely to make the child Inventory appear single-target.
        revision_metadata_path = root / "revision.json"
        if revision_metadata_path.is_file():
            revision_metadata = _load_json_mapping(
                revision_metadata_path, label="Project Run revision metadata",
            )
            target_projection = revision_metadata.get("target_scope_projection")
            if isinstance(target_projection, Mapping):
                parent_run_id = str(target_projection.get("parent_project_run_id") or "")
                parent_project_id = str(target_projection.get("parent_project_id") or "")
                expected_parent_inventory_sha = str(
                    target_projection.get("parent_inventory_sha256") or ""
                )
                expected_parent_target_id = str(target_projection.get("target_id") or "")
                identity_projection = target_projection.get("target_identity")
                if (
                    not parent_run_id or not parent_project_id
                    or not expected_parent_inventory_sha or not expected_parent_target_id
                    or not isinstance(identity_projection, Mapping)
                ):
                    raise ValueError("target-scoped child revision is missing its parent Inventory identity projection")
                parent_inventory_path = (
                    self._run_root(parent_run_id) / "structure_inventory.json"
                ).resolve(strict=True)
                parent_inventory = _load_json_mapping(
                    parent_inventory_path, label="parent Structure Inventory",
                )
                validate_structure_inventory(parent_inventory)
                if (
                    parent_inventory.get("project_run_id") != parent_run_id
                    or parent_inventory.get("project_id") != parent_project_id
                    or parent_inventory.get("inventory_sha256") != expected_parent_inventory_sha
                ):
                    raise ValueError("target-scoped child parent Inventory identity/SHA does not match its projection")
                parent_targets = [
                    item for item in parent_inventory.get("targets", [])
                    if isinstance(item, Mapping)
                    and item.get("target_id") == expected_parent_target_id
                ]
                if len(parent_targets) != 1:
                    raise ValueError("target-scoped child projection does not resolve one exact parent target")
                parent_target = parent_targets[0]
                expected_identity = {
                    field: parent_target.get(field) for field in identity_projection
                }
                if canonical_sha256(expected_identity) != canonical_sha256(dict(identity_projection)):
                    raise ValueError("target-scoped child projected target identity differs from the parent Inventory")
                expected_record_sha = str(target_projection.get("source_record_sha256") or "")
                expected_source_path = str(target_projection.get("source_manifest_path") or "")
                parent_source_matches = [
                    source for source in parent_target.get("source_records", [])
                    if isinstance(source, Mapping)
                    and source.get("source_type") == "manifest"
                    and source.get("source_path") == expected_source_path
                    and isinstance(source.get("raw_record"), Mapping)
                    and canonical_sha256(source["raw_record"]) == expected_record_sha
                ]
                if len(parent_source_matches) != 1:
                    raise ValueError("target-scoped child source record does not match the exact parent Manifest target record")
                matches = [
                    item for item in inventory.get("targets", [])
                    if isinstance(item, Mapping) and any(
                        isinstance(source, Mapping)
                        and source.get("source_type") == "manifest"
                        and isinstance(source.get("raw_record"), Mapping)
                        and canonical_sha256(source["raw_record"]) == expected_record_sha
                        for source in item.get("source_records", [])
                    )
                ]
                if len(matches) != 1:
                    raise ValueError(
                        "target-scoped child Inventory must resolve exactly one source record matching its immutable revision projection"
                    )
                projected_target = dict(matches[0])
                # The selected record may have been discovered through a nested
                # Manifest path (for example systems[0].clusters[0]). The child
                # Manifest intentionally promotes that exact raw record to a
                # top-level entry, so path-derived role/family/identity must be
                # restored from the immutable parent Inventory projection.
                identity_projection = target_projection.get("target_identity")
                if isinstance(identity_projection, Mapping):
                    for field in (
                        "target_id", "identity_sha256", "role", "model_family",
                        "builder", "status", "evidence_status",
                        "blocking_reasons", "parameter_completeness", "conflicts",
                    ):
                        if field in identity_projection:
                            projected_target[field] = copy.deepcopy(identity_projection[field])
                inventory["targets"] = [projected_target]
                inventory["target_count"] = 1
                inventory.pop("inventory_sha256", None)
                inventory["inventory_sha256"] = canonical_sha256(inventory)
                validate_structure_inventory(inventory)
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
            "frozen_docx_sha256": frozen_docx_sha,
            "task1_planning_input_sha256": inventory["provenance"]["task1_planning_input_sha256"],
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
        project_profile_path: str | Path | None = None, append: bool = False,
    ) -> dict:
        """Append or replace an explicit execution-scope Selection Record; never starts a Builder."""
        from .scientific_planning.structure_inventory import create_selection_record

        # A frozen Run must be checked against its retained immutable Inventory
        # before invoking build_structure_inventory(), which may persist a new
        # revision when mutable source inputs have changed.
        if _stage_status(self.lifecycle, run_id, "MODEL_ARTIFACT_FREEZE") == "COMPLETED":
            frozen_scope = self.validate_structure_selection(run_id)
            frozen_inventory = frozen_scope["inventory"]
            frozen_selection = frozen_scope["selection"]
            if str(expected_inventory_sha256 or "").lower() != frozen_inventory["inventory_sha256"]:
                raise ValueError(
                    "expected_inventory_sha256 does not match the frozen Inventory; "
                    "start a new Project Run for changed source inputs"
                )
            all_ids = [str(item["target_id"]) for item in frozen_inventory.get("targets", [])]
            mode = str(mode).upper()
            if isinstance(target_ids, (str, bytes)) or not isinstance(target_ids, Sequence):
                raise ValueError("target_ids must be a sequence of target ID strings")
            requested_ids = list(target_ids)
            if append:
                if mode != "SPECIFIED":
                    raise ValueError("append selection requires mode='SPECIFIED'; use an explicit replacement for ALL")
                requested_ids = list(dict.fromkeys(
                    list(frozen_selection.get("selected_target_ids") or []) + requested_ids
                ))
                mode = "SPECIFIED"
            if mode == "ALL":
                if requested_ids:
                    raise ValueError("ALL selection must not also supply target_ids")
                proposed_ids = all_ids
            elif mode == "SPECIFIED":
                if not requested_ids:
                    raise ValueError("SPECIFIED selection requires one or more target_ids")
                if any(not isinstance(value, str) or not value for value in requested_ids):
                    raise ValueError("target_ids must be non-empty strings")
                if len(requested_ids) != len(set(requested_ids)):
                    raise ValueError("target_ids must be unique")
                unknown = sorted(set(requested_ids) - set(all_ids))
                if unknown:
                    raise ValueError(f"unknown target_ids: {unknown}")
                proposed_ids = [value for value in all_ids if value in set(requested_ids)]
            else:
                raise ValueError("selection mode must be ALL or SPECIFIED")
            if set(proposed_ids) != set(frozen_selection.get("selected_target_ids") or []):
                raise RuntimeError(
                    "Structure selection is immutable after MODEL_ARTIFACT_FREEZE; "
                    "start a new Project Run to change selected targets"
                )
            revision_root = self._run_root(run_id) / "structure_selections"
            prior_revisions = sorted(revision_root.glob("selection_revision_*.json"))
            if not prior_revisions:
                raise RuntimeError(
                    "MODEL_ARTIFACT_FREEZE is complete but no retained Selection revision exists"
                )
            selected = set(frozen_selection.get("selected_target_ids") or [])
            return {
                "status": "SELECTION_REUSED",
                "project_run_id": run_id,
                "selection_path": str(self._run_root(run_id) / "structure_selection.json"),
                "revision_path": str(prior_revisions[-1]),
                "selection": dict(frozen_selection),
                "selected_targets": [
                    {
                        "target_id": item["target_id"], "name": item["name"],
                        "role": item["role"], "model_family": item.get("model_family"),
                        "composition": item.get("composition"), "atom_count": item.get("atom_count"),
                        "status": item.get("status"), "blocking_reasons": item.get("blocking_reasons", []),
                    }
                    for item in frozen_inventory["targets"] if item["target_id"] in selected
                ],
                "builder_invoked": False,
                "artifact_registered": False,
                "idempotent_reuse": True,
            }

        current = self.build_structure_inventory(
            run_id, project_profile_path=project_profile_path,
        )
        inventory = current["inventory"]
        if str(expected_inventory_sha256 or "").lower() != inventory["inventory_sha256"]:
            raise ValueError("expected_inventory_sha256 does not match the current Inventory; review the updated list")
        revision_root = self._run_root(run_id) / "structure_selections"
        revision_root.mkdir(parents=True, exist_ok=True)
        prior_revisions = sorted(revision_root.glob("selection_revision_*.json"))
        mode = str(mode).upper()
        requested_ids = list(target_ids)

        def reuse_selection(selection: Mapping[str, Any]) -> dict:
            selected = set(selection.get("selected_target_ids") or [])
            return {
                "status": "SELECTION_REUSED",
                "project_run_id": run_id,
                "selection_path": str(self._run_root(run_id) / "structure_selection.json"),
                "revision_path": str(prior_revisions[-1]),
                "selection": dict(selection),
                "selected_targets": [
                    {
                        "target_id": item["target_id"], "name": item["name"],
                        "role": item["role"], "model_family": item.get("model_family"),
                        "composition": item.get("composition"), "atom_count": item.get("atom_count"),
                        "status": item.get("status"), "blocking_reasons": item.get("blocking_reasons", []),
                    }
                    for item in inventory["targets"] if item["target_id"] in selected
                ],
                "builder_invoked": False,
                "artifact_registered": False,
                "idempotent_reuse": True,
            }

        if append:
            if mode != "SPECIFIED":
                raise ValueError("append selection requires mode='SPECIFIED'; use an explicit replacement for ALL")
            if prior_revisions:
                current = self.validate_structure_selection(run_id)["selection"]
                requested_ids = list(dict.fromkeys(
                    list(current.get("selected_target_ids") or []) + requested_ids
                ))
                if requested_ids == list(current.get("selected_target_ids") or []):
                    return reuse_selection(current)
            mode = "SPECIFIED"
        if mode == "SPECIFIED" and set(requested_ids) == {
            str(item.get("target_id")) for item in inventory.get("targets", [])
        }:
            # Appending the final remaining target is semantically ALL; the
            # Selection schema intentionally forbids a redundant full SPECIFIED list.
            mode = "ALL"
            requested_ids = []

        if _stage_status(self.lifecycle, run_id, "MODEL_ARTIFACT_FREEZE") == "COMPLETED":
            if not prior_revisions:
                raise RuntimeError(
                    "MODEL_ARTIFACT_FREEZE is complete but no retained Selection exists; "
                    "refusing to create a new Selection lineage"
                )
            frozen_selection = self.validate_structure_selection(run_id)["selection"]
            proposed_ids = (
                [str(item.get("target_id")) for item in inventory.get("targets", [])]
                if mode == "ALL" else list(requested_ids)
            )
            if mode not in {"ALL", "SPECIFIED"}:
                raise ValueError("selection mode must be ALL or SPECIFIED")
            if set(proposed_ids) == set(frozen_selection.get("selected_target_ids") or []):
                return reuse_selection(frozen_selection)
            raise RuntimeError(
                "Structure selection is immutable after MODEL_ARTIFACT_FREEZE; "
                "start a new Project Run to change selected targets"
            )
        revision = int(prior_revisions[-1].stem.rsplit("_", 1)[-1]) + 1 if prior_revisions else 1
        selection = create_selection_record(
            inventory, mode=mode, target_ids=requested_ids,
            selected_by=selected_by, rationale=rationale,
            selection_revision=revision,
        )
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
            "excluded_target_ids": selection["excluded_target_ids"],
            "append": bool(append),
            "scientific_approval": "NOT_GRANTED_BY_SCOPE_SELECTION",
        })
        return {
            "status": "SELECTION_RECORDED",
            "project_run_id": run_id,
            "selection_path": str(latest_path),
            "revision_path": str(revision_path),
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
        docx_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
        docx_outputs = docx_stage.get("outputs") or {}
        docx_value = docx_outputs.get("source_docx")
        if not isinstance(docx_value, str) or not docx_value.strip():
            raise ValueError("current Project Run has no retained Frozen DOCX path")
        current_docx_sha = _sha256(Path(docx_value).expanduser().resolve(strict=True))
        if (current_docx_sha != str(provenance.get("frozen_docx_sha256") or "").lower()
                or current_docx_sha != str(docx_outputs.get("source_sha256") or "").lower()):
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

        validate_selection_record(selection, inventory, current_manifest_sha256=manifest_sha)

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
        return {"inventory": inventory, "selection": selection}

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
                    "code": "TARGET_SCOPE_REQUIRES_MULTI_TARGET_ORCHESTRATOR",
                    "message": (
                        "A multi-target Inventory or subset Selection must enter the target-isolated ProjectPipeline "
                        "orchestrator; it cannot be passed directly to the single-target Task 2/Builder path."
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
        return {"status": "READY", "scope": scope, "target": target}

    def generate_models(self, run_id: str, model_config: Mapping[str, Any] | None = None, *,
                        data_analysis_api, preview_renderer, structure_writer=None,
                        validator=None, project_profile: Mapping[str, Any] | None = None,
                        project_profile_path: str | Path | None = None,
                        data_analysis_project_root: str | Path | None = None) -> dict:
        """Build/register/review candidates from a Project Run.

        The default path is Manifest-first ModelRecipe planning. Existing callers that
        supply the legacy plugin_config retain the published Manifest ModelSpec
        compiler/build contract; an explicit model_specs list remains a direct
        compatibility override.
        """
        manifest = self.lifecycle.manifest(run_id)
        blocking = [x for x in manifest.get("diagnostics", []) if x.get("blocks_execution")]
        config = dict(model_config or {})

        def persist_evidence_review_block(evidence_review: Mapping[str, Any]) -> dict:
            """Persist an actionable pre-Builder gate result using the existing run status file."""
            diagnostics = list(
                evidence_review.get("diagnostics")
                or (evidence_review.get("gate") or {}).get("blockers")
                or [{
                    "code": "MANIFEST_EVIDENCE_REVIEW_BLOCKED",
                    "field_path": "evidence_review",
                    "message": "Evidence Review is not READY for this Project Run.",
                }]
            )
            status_doc = {
                "schema_version": "1.0.0",
                "status": "BLOCKED",
                "stage": "EVIDENCE_REVIEW",
                "project_run_id": run_id,
                "evidence_review_status": evidence_review.get("status"),
                "evidence_review_package_id": (
                    (evidence_review.get("package") or {}).get("package_id")
                    if isinstance(evidence_review.get("package"), Mapping) else None
                ),
                "diagnostics": diagnostics,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
            status_path = _write_json(
                self._run_root(run_id) / "manifest_model_flow_status.json",
                status_doc,
            )
            return {
                **status_doc,
                "evidence_review": dict(evidence_review),
                "flow_status": status_doc,
                "flow_status_path": str(status_path),
                "pipeline_result_path": str(status_path),
            }

        inventory_path = self._run_root(run_id) / "structure_inventory.json"
        selection_path = self._run_root(run_id) / "structure_selection.json"
        if inventory_path.is_file() and selection_path.is_file():
            selected_scope = self.validate_structure_selection(run_id)
            inventory_target_count = len(selected_scope["inventory"].get("targets") or [])
            selected_target_count = len(selected_scope["selection"].get("selected_target_ids") or [])
            if (
                (inventory_target_count > 1 or selected_target_count > 1)
                and ("model_specs" in config or "plugin_config" in config)
            ):
                # Enforce this at the public entry point: the legacy route below
                # otherwise bypasses the target-scoped orchestrator entirely.
                raise ValueError(
                    "target-scoped generation requires Manifest-first ModelRecipe planning; "
                    "legacy hand-authored ModelSpec/plugin_config overrides cannot be replayed across targets"
                )
        specs = config.get("model_specs")
        legacy_override = isinstance(specs, list) and bool(specs)
        # plugin_config is the pre-existing public route used by callers that
        # compile Manifest model_specifications into typed ModelSpecs. Keep it on
        # that route; only a normal call without either legacy input enters the new
        # Manifest -> ModelRecipe -> Builder flow by default.
        legacy_manifest_compilation = "plugin_config" in config
        if not legacy_override and not legacy_manifest_compilation:
            # A hard source/owner/conflict blocker must stop the normal path before
            # any planner work. Only a package blocked exclusively by explicit
            # scientific decisions may proceed to read-only Task 1/Task 2 so the
            # existing Decision Dossier flow can expose the source-backed choices.
            evidence_review = self.build_manifest_evidence_review(
                run_id,
                capability_routes=config.get("capability_routes"),
            )
            if evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
                review_blockers = list((evidence_review.get("gate") or {}).get("blockers") or [])
                scientific_decisions_only = bool(review_blockers) and all(
                    str(item.get("category") or "") == "SCIENTIFIC_DECISION_REQUIRED"
                    for item in review_blockers
                )
                if not scientific_decisions_only:
                    return persist_evidence_review_block(evidence_review)
            return self._generate_models_from_manifest_planning(
                run_id, model_config=config, data_analysis_api=data_analysis_api,
                preview_renderer=preview_renderer, project_profile=project_profile,
                project_profile_path=project_profile_path,
                data_analysis_project_root=data_analysis_project_root,
            )
        # The pre-existing plugin_config -> Manifest ModelSpec compiler is a
        # separate compatibility route, not the normal Manifest -> Task 1 ->
        # Task 2 flow integrated by Issue #62. Preserve its established compiler
        # and provenance gates; the new Project Evidence Review gate applies to
        # normal planning and explicit ad-hoc ModelSpec overrides.
        if not legacy_manifest_compilation:
            evidence_review = self.build_manifest_evidence_review(
                run_id,
                capability_routes=config.get("capability_routes"),
            )
            if evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
                return persist_evidence_review_block(evidence_review)
        if blocking:
            raise RuntimeError("model generation blocked by Manifest diagnostics that explicitly block execution")
        if manifest.get("unresolved_definitions") and legacy_override:
            raise RuntimeError("legacy explicit ModelSpec override remains blocked by unresolved Manifest definitions")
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

    def _generate_target_scoped_manifest_candidates(
        self, run_id: str, *, model_config: Mapping[str, Any] | None,
        data_analysis_api, preview_renderer,
        project_profile_path: str | Path | None = None,
        data_analysis_project_root: str | Path | None = None,
        scope: Mapping[str, Any],
    ) -> dict:
        """Run each selected Inventory target in its own immutable child Project Run."""
        from .scientific_planning.bundle import canonical_sha256
        from projects.corr_dft_v4_1.model_plugin.review import build_review_package

        root = self._run_root(run_id)
        inventory = dict(scope["inventory"])
        selection = dict(scope["selection"])
        config = dict(model_config or {})
        if "model_specs" in config or "plugin_config" in config:
            raise ValueError(
                "target-scoped generation requires Manifest-first ModelRecipe planning; "
                "legacy hand-authored ModelSpec/plugin_config overrides cannot be replayed across targets"
            )
        parent_manifest_path = (root / "manifest.json").resolve(strict=True)
        parent_manifest = _load_json_mapping(parent_manifest_path, label="parent Project Run Manifest")
        parent_manifest_sha = _sha256(parent_manifest_path)
        if parent_manifest_sha != str(inventory.get("provenance", {}).get("manifest_sha256") or ""):
            raise ValueError("target-scoped execution requires the exact current Inventory Manifest SHA")
        parent_info = self.lifecycle.run_info(run_id)
        project_id = str(parent_info.get("project_id") or "")
        if not project_id or str(inventory.get("project_id") or "") != project_id:
            raise ValueError("target-scoped Inventory project identity mismatch")

        docx_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
        docx_value = (docx_stage.get("outputs") or {}).get("source_docx")
        if not isinstance(docx_value, str) or not docx_value.strip():
            raise ValueError("target-scoped execution requires the parent's retained Frozen DOCX")
        parent_docx = Path(docx_value).expanduser().resolve(strict=True)
        parent_docx_sha = _sha256(parent_docx)
        if parent_docx_sha != str(inventory.get("provenance", {}).get("frozen_docx_sha256") or ""):
            raise ValueError("parent Frozen DOCX SHA differs from the selected Inventory")

        profile_value = project_profile_path or inventory.get("provenance", {}).get("project_profile_path")
        if not profile_value:
            profile_value = (docx_stage.get("outputs") or {}).get("project_profile_path")
        expected_profile_sha = str(inventory.get("provenance", {}).get("project_profile_sha256") or "")
        if profile_value:
            parent_profile_path = Path(profile_value).expanduser().resolve(strict=True)
            parent_profile = _load_json_mapping(parent_profile_path, label="parent Project Profile")
            parent_profile_sha = _sha256(parent_profile_path)
        else:
            overlay = parent_manifest.get("profile_overlay")
            embedded_profile = overlay.get("values") if isinstance(overlay, Mapping) else None
            if not isinstance(embedded_profile, Mapping):
                raise ValueError(
                    "target-scoped execution requires the retained Project Profile file "
                    "or exact Manifest.profile_overlay.values"
                )
            parent_profile = copy.deepcopy(dict(embedded_profile))
            parent_profile_sha = canonical_sha256(parent_profile)
        if expected_profile_sha and parent_profile_sha != expected_profile_sha:
            raise ValueError("parent Project Profile SHA differs from the selected Inventory")

        if _stage_status(self.lifecycle, run_id, "MODEL_ARTIFACT_FREEZE") == "COMPLETED":
            raise RuntimeError("target selection cannot be extended after a model Artifact has been approved/frozen")

        prior_pipeline_path = root / "target_scoped_model_pipeline_result.json"
        if prior_pipeline_path.is_file():
            prior_pipeline_result = _load_json_mapping(prior_pipeline_path, label="target-scoped model pipeline result")
            if (
                prior_pipeline_result.get("structure_selection_sha256") == selection.get("selection_sha256")
                and prior_pipeline_result.get("structure_inventory_sha256") == inventory.get("inventory_sha256")
            ):
                approval_state = self.lifecycle.stage(run_id, "MODEL_APPROVAL")
                if approval_state.get("status") == "AWAITING_APPROVAL":
                    return {
                        "status": prior_pipeline_result.get("status"),
                        "pipeline_result": prior_pipeline_result,
                        "pipeline_result_path": str(prior_pipeline_path),
                        "candidate_ids": [item.get("candidate_id") for item in prior_pipeline_result.get("candidate_results", [])],
                        "target_results": prior_pipeline_result.get("target_results", []),
                        "workflow_created": False,
                        "calculation_plan_created": False,
                        "idempotent_reuse": True,
                    }

        selected_ids = list(selection.get("selected_target_ids") or [])
        if not selected_ids:
            return {
                "status": "BLOCKED", "stage": "STRUCTURE_SELECTION",
                "diagnostics": [{"code": "EMPTY_STRUCTURE_SELECTION"}],
                "no_builder_invoked": True, "no_artifact_registered": True,
                "workflow_created": False, "calculation_plan_created": False,
            }
        targets_by_id = {
            str(item.get("target_id")): item
            for item in inventory.get("targets", []) if isinstance(item, Mapping)
        }
        unknown = [value for value in selected_ids if value not in targets_by_id]
        if unknown:
            raise ValueError("Selection Record references targets absent from the current Inventory: " + ", ".join(unknown))

        target_root = root / "target_lifecycle"
        target_root.mkdir(parents=True, exist_ok=True)
        target_results = []
        candidate_results = []
        reused_count = 0

        model_field_tokens = {
            "model_type", "model_family", "model_class", "structure_type", "model_origin",
            "composition", "chemical_composition", "formula", "topology", "connectivity",
            "bonding", "coordination_topology", "charge", "total_charge", "multiplicity",
            "spin_multiplicity", "spin_label", "shape", "element", "lattice_constant_angstrom",
            "vacuum_angstrom", "number_of_shells", "p", "q", "r", "length", "cutoff",
            "surfaces", "surface_energies_ev_angstrom2", "target_atom_count", "lattice_structure",
            "rounding", "smiles", "random_seed", "source_artifact_ref", "supercell_matrix",
            "miller_index", "min_slab_size_angstrom", "min_vacuum_size_angstrom",
            "slab_artifact_ref", "adsorbate", "solvents", "box", "initial_artifact_ref",
            "final_artifact_ref", "atom_mapping_initial_to_final", "number_of_images",
        }

        for target_id in selected_ids:
            target = targets_by_id[target_id]
            target_dir = target_root / re.sub(r"[^A-Za-z0-9_.-]", "_", target_id)
            target_dir.mkdir(parents=True, exist_ok=True)
            state_path = target_dir / "state.json"
            target_fingerprint = canonical_sha256({
                "project_run_id": run_id,
                "project_id": project_id,
                "parent_manifest_sha256": parent_manifest_sha,
                "frozen_docx_sha256": parent_docx_sha,
                "project_profile_sha256": parent_profile_sha,
                "inventory_sha256": inventory.get("inventory_sha256"),
                "target": target,
            })
            if state_path.is_file():
                prior_state = _load_json_mapping(state_path, label=f"target state {target_id}")
                if prior_state.get("input_fingerprint") != target_fingerprint:
                    target_results.append({
                        "target_id": target_id, "name": target.get("name"),
                        "status": "STALE_TARGET_STATE",
                        "diagnostics": [{
                            "code": "TARGET_INPUT_FINGERPRINT_CHANGED",
                            "message": "This target already has an immutable child Run under different input bytes; create a new parent Project Run instead of replaying its Builder.",
                        }],
                        "no_builder_invoked": True, "no_artifact_registered": True,
                    })
                    continue
                prior_result = prior_state.get("result") or {}
                target_summary = dict(prior_state.get("summary") or {})
                child_run_id = str(prior_state.get("child_project_run_id") or "")

                # A target child initially blocked by Evidence Review is resumable
                # after its own owner/decision review is completed. Reuse the same
                # immutable child Run; never create a replacement child or silently
                # replay a stale BLOCKED result.
                if target_summary.get("status") == "EVIDENCE_REVIEW_BLOCKED" and child_run_id:
                    child_review = self.build_manifest_evidence_review(
                        child_run_id,
                        capability_routes=config.get("capability_routes"),
                    )
                    if child_review.get("status") != "EVIDENCE_REVIEW_READY":
                        target_summary.update({
                            "evidence_review_package_id": child_review.get("package_id"),
                            "evidence_review_package_path": child_review.get("package_path"),
                            "blocking_diagnostics": child_review.get("diagnostics") or [],
                            "no_builder_invoked": True,
                            "no_artifact_registered": True,
                        })
                        prior_state["summary"] = target_summary
                        prior_state["result"] = {
                            "status": "BLOCKED",
                            "stage": "EVIDENCE_REVIEW",
                            "evidence_review": child_review,
                            "no_builder_invoked": True,
                            "no_artifact_registered": True,
                            "workflow_created": False,
                            "calculation_plan_created": False,
                        }
                        _write_json(state_path, prior_state)
                        target_results.append(target_summary)
                        reused_count += 1
                        continue

                    try:
                        child_docx_stage = self.lifecycle.stage(child_run_id, "DOCX_INGEST")
                        child_profile_value = (child_docx_stage.get("outputs") or {}).get("project_profile_path")
                        child_profile_path = Path(str(child_profile_value or ""))
                        if not child_profile_path.is_file():
                            raise FileNotFoundError(
                                "target child Run's retained Project Profile is unavailable for resume"
                            )
                        child_inventory = self.build_structure_inventory(
                            child_run_id, project_profile_path=child_profile_path,
                        )
                        child_targets = list(child_inventory["inventory"].get("targets") or [])
                        if len(child_targets) != 1:
                            raise ValueError(
                                f"target projection produced {len(child_targets)} child Inventory rows, expected exactly one"
                            )
                        child_target = child_targets[0]
                        if (
                            child_target.get("model_family") != target.get("model_family")
                            or child_target.get("composition") != target.get("composition")
                            or child_target.get("atom_count") != target.get("atom_count")
                        ):
                            raise ValueError(
                                "resumed child Inventory no longer matches the selected parent's target identity/composition"
                            )
                        self.select_structure_targets(
                            child_run_id, mode="SPECIFIED", target_ids=[child_target["target_id"]],
                            selected_by=f"Parent Run {run_id} target-scope projection",
                            rationale=f"Resume target {target_id} after its own Evidence Review became ready; original child Run and source lineage are retained.",
                            expected_inventory_sha256=child_inventory["inventory_sha256"],
                            project_profile_path=child_profile_path,
                        )
                        prior_result = self.generate_models(
                            child_run_id, model_config=model_config,
                            data_analysis_api=data_analysis_api,
                            preview_renderer=preview_renderer,
                            project_profile_path=child_profile_path,
                            data_analysis_project_root=data_analysis_project_root,
                        )
                        prior_pipeline = prior_result.get("pipeline_result") or {}
                        child_candidates = (
                            prior_pipeline.get("candidate_results", [])
                            if isinstance(prior_pipeline, Mapping) else []
                        )
                        target_summary.update({
                            "status": prior_result.get("status") or "UNKNOWN",
                            "child_project_run_id": child_run_id,
                            "child_pipeline_result_path": prior_result.get("pipeline_result_path"),
                            "candidate_count": len(child_candidates),
                            "candidate_ids": [
                                f"{target_id}--{item.get('candidate_id')}"
                                for item in child_candidates if item.get("candidate_id")
                            ],
                            "child_candidate_ids": [
                                item.get("candidate_id") for item in child_candidates
                                if item.get("candidate_id")
                            ],
                            "diagnostics": prior_result.get("diagnostics", []),
                            "no_builder_invoked": (
                                prior_pipeline.get("no_builder_invoked")
                                if isinstance(prior_pipeline, Mapping) else None
                            ),
                            "no_artifact_registered": (
                                prior_pipeline.get("no_artifact_registered")
                                if isinstance(prior_pipeline, Mapping) else None
                            ),
                        })
                        prior_state["summary"] = target_summary
                        prior_state["result"] = prior_result
                        _write_json(state_path, prior_state)
                    except Exception as exc:
                        target_summary.update({
                            "status": "FAILED",
                            "child_project_run_id": child_run_id,
                            "diagnostics": [{
                                "code": "TARGET_SCOPED_CHILD_RESUME_FAILED",
                                "error_type": type(exc).__name__,
                                "message": str(exc),
                            }],
                            "no_builder_invoked": (
                                _stage_status(self.lifecycle, child_run_id, "MODEL_GENERATE") == "PENDING"
                            ),
                            "no_artifact_registered": True,
                        })
                        prior_state["summary"] = target_summary
                        prior_state["result"] = {"status": "FAILED", "pipeline_result": None}
                        _write_json(state_path, prior_state)
                        target_results.append(target_summary)
                        reused_count += 1
                        continue

                prior_pipeline = prior_result.get("pipeline_result") or {}
                target_results.append(target_summary)
                for candidate in prior_pipeline.get("candidate_results", []):
                    candidate_item = dict(candidate)
                    original_candidate_id = str(candidate_item.get("candidate_id") or "")
                    candidate_item.update({
                        "candidate_id": f"{target_id}--{original_candidate_id}",
                        "child_candidate_id": original_candidate_id,
                        "target_id": target_id,
                        "target_project_run_id": child_run_id,
                        "target_scope_fingerprint": target_fingerprint,
                    })
                    candidate_results.append(candidate_item)
                reused_count += 1
                continue

            target_summary = {
                "target_id": target_id,
                "name": target.get("name"),
                "role": target.get("role"),
                "model_family": target.get("model_family"),
                "composition": target.get("composition"),
                "atom_count": target.get("atom_count"),
                "parent_manifest_sha256": parent_manifest_sha,
                "inventory_sha256": inventory.get("inventory_sha256"),
                "selection_sha256": selection.get("selection_sha256"),
                "input_fingerprint": target_fingerprint,
            }
            child_run_id = None
            result = {}
            try:
                if target.get("status") != "READY":
                    raise RuntimeError(
                        "selected target is not Builder-ready: "
                        + ", ".join(target.get("blocking_reasons") or [str(target.get("status"))])
                    )
                target_evidence_ids = {
                    str(value) for value in target.get("source_evidence_ids", []) if value
                }
                manifest_sources = [
                    item for item in target.get("source_records", [])
                    if isinstance(item, Mapping)
                    and item.get("source_type") == "manifest"
                    and isinstance(item.get("raw_record"), Mapping)
                ]
                if not manifest_sources or not target_evidence_ids:
                    raise RuntimeError(
                        "target has no target-local Manifest source record and verifiable DOCX Evidence IDs; "
                        "Profile-only facts cannot be promoted to source evidence"
                    )
                manifest_source = sorted(
                    manifest_sources,
                    key=lambda item: len(str(item.get("source_path") or "")),
                    reverse=True,
                )[0]
                raw_target = copy.deepcopy(dict(manifest_source["raw_record"]))
                source_path = str(manifest_source.get("source_path") or "")
                source_group = source_path.split(".", 1)[0].split("[", 1)[0]
                destination_group = "models" if source_group == "models" else "systems"

                target_manifest = copy.deepcopy(parent_manifest)
                target_manifest["systems"] = []
                target_manifest["models"] = []
                target_manifest[destination_group] = [raw_target]
                target_manifest["evidence"] = [
                    copy.deepcopy(dict(item))
                    for item in parent_manifest.get("evidence", [])
                    if isinstance(item, Mapping)
                    and str(item.get("evidence_id") or "") in target_evidence_ids
                ]
                filtered_claims = []
                for claim in parent_manifest.get("claims", []):
                    if not isinstance(claim, Mapping):
                        continue
                    field = re.sub(
                        r"[^a-z0-9_]+", "_",
                        str(claim.get("field") or "").casefold().rsplit(".", 1)[-1].split("[", 1)[0],
                    ).strip("_")
                    explicit_scope = next((
                        str(claim.get(key)) for key in ("target_id", "system_id", "model_id")
                        if claim.get(key) not in (None, "")
                    ), None)
                    if explicit_scope is not None:
                        if explicit_scope in {target_id, str(target.get("name") or "")}:
                            filtered_claims.append(copy.deepcopy(dict(claim)))
                        continue
                    raw_ids = claim.get("evidence_ids")
                    if not isinstance(raw_ids, list):
                        one = claim.get("evidence_id")
                        raw_ids = [one] if one else []
                    overlap = target_evidence_ids.intersection(
                        str(value) for value in raw_ids if value
                    )
                    if overlap or field not in model_field_tokens:
                        filtered_claims.append(copy.deepcopy(dict(claim)))
                target_manifest["claims"] = filtered_claims

                child_profile = copy.deepcopy(parent_profile)
                # Preserve source-backed Profile rows. The child Inventory is
                # projected to the exact selected Manifest record below, so
                # other Profile targets cannot enter this child execution scope.
                child_profile["systems"] = copy.deepcopy(parent_profile.get("systems") or {})
                child_profile.pop("tasks", None)
                child_profile.pop("scientific_scope", None)
                overlay = target_manifest.get("profile_overlay")
                if isinstance(overlay, Mapping) and isinstance(overlay.get("values"), Mapping):
                    target_manifest["profile_overlay"] = {
                        **dict(overlay), "values": copy.deepcopy(child_profile),
                    }

                projection = {
                    "parent_project_run_id": run_id,
                    "parent_project_id": project_id,
                    "parent_manifest_sha256": parent_manifest_sha,
                    "parent_frozen_docx_sha256": parent_docx_sha,
                    "parent_project_profile_sha256": parent_profile_sha,
                    "parent_inventory_sha256": inventory.get("inventory_sha256"),
                    "parent_selection_sha256": selection.get("selection_sha256"),
                    "target_id": target_id,
                    "target_fingerprint": target_fingerprint,
                    "target_identity": {
                        "target_id": target_id,
                        "identity_sha256": target.get("identity_sha256"),
                        "role": target.get("role"),
                        "model_family": target.get("model_family"),
                        "builder": copy.deepcopy(target.get("builder")),
                        "status": target.get("status"),
                        "evidence_status": target.get("evidence_status"),
                        "blocking_reasons": copy.deepcopy(target.get("blocking_reasons") or []),
                        "parameter_completeness": copy.deepcopy(target.get("parameter_completeness") or {}),
                        "conflicts": copy.deepcopy(target.get("conflicts") or []),
                    },
                    "source_manifest_path": source_path,
                    "source_record_sha256": canonical_sha256(raw_target),
                    "source_evidence_ids": sorted(target_evidence_ids),
                }
                child_run_id = self.lifecycle.create(project_id, target_manifest)
                child_root = self._run_root(child_run_id)
                child_root.mkdir(parents=True, exist_ok=False)
                child_docx = child_root / "source" / parent_docx.name
                child_docx.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(parent_docx, child_docx)
                if _sha256(child_docx) != parent_docx_sha:
                    raise ValueError("target child Run did not preserve the exact Frozen DOCX bytes")
                child_profile_path = child_root / "source" / "project_profile.json"
                _write_json(child_profile_path, child_profile)
                child_profile_sha = _sha256(child_profile_path)
                child_manifest_path = _write_json(child_root / "manifest.json", target_manifest)
                child_manifest_sha = _sha256(child_manifest_path)
                _write_json(child_root / "revision.json", {
                    "project_run_id": child_run_id,
                    "parent_project_run_id": run_id,
                    "revision_type": "TARGET_SCOPE_PROJECTION",
                    "target_scope_projection": projection,
                })
                _write_json(child_root / "source_lineage.json", {
                    "project_run_id": child_run_id,
                    "project_id": project_id,
                    "parent_project_run_id": run_id,
                    "created_from": {
                        "frozen_docx": {
                            "path": str(child_docx),
                            "sha256": parent_docx_sha,
                        },
                        "project_profile": {
                            "path": str(child_profile_path),
                            "sha256": child_profile_sha,
                        },
                    },
                    "target_scope_projection": projection,
                    "derived_manifest_sha256": child_manifest_sha,
                })
                self.lifecycle.transition(child_run_id, "DOCX_INGEST", "COMPLETED", outputs={
                    "source_docx": str(child_docx),
                    "source_sha256": parent_docx_sha,
                    "source_size_bytes": child_docx.stat().st_size,
                    "project_profile_path": str(child_profile_path),
                    "project_profile_sha256": child_profile_sha,
                    "parent_project_run_id": run_id,
                    "parent_manifest_sha256": parent_manifest_sha,
                })
                self.lifecycle.transition(child_run_id, "PLAN_COMPILE", "COMPLETED", outputs={
                    "manifest_path": str(child_manifest_path),
                    "manifest_sha256": child_manifest_sha,
                    "revision_of": run_id,
                    "target_id": target_id,
                })
                inherited_owner_approvals = self._inherit_source_identity_owner_approvals(
                    run_id, child_run_id,
                )
                self.lifecycle.transition(child_run_id, "EVIDENCE_REVIEW", "BLOCKED", outputs={
                    "inherited_confirmations": True,
                    "source_project_run_id": run_id,
                    "manifest_sha256": child_manifest_sha,
                    "parent_selection_sha256": selection.get("selection_sha256"),
                    "owner_approvals": inherited_owner_approvals,
                }, error="Target-projected child Run requires its own exact Manifest Evidence Review.")
                child_evidence_review = self.build_manifest_evidence_review(
                    child_run_id,
                    capability_routes=config.get("capability_routes"),
                )
                if child_evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
                    target_summary.update({
                        "child_project_run_id": child_run_id,
                        "status": "EVIDENCE_REVIEW_BLOCKED",
                        "evidence_review_package_id": child_evidence_review.get("package_id"),
                        "evidence_review_package_path": child_evidence_review.get("package_path"),
                        "blocking_diagnostics": child_evidence_review.get("diagnostics") or [],
                        "no_builder_invoked": True,
                        "no_artifact_registered": True,
                    })
                    result = {
                        "status": "BLOCKED",
                        "stage": "EVIDENCE_REVIEW",
                        "evidence_review": child_evidence_review,
                        "no_builder_invoked": True,
                        "no_artifact_registered": True,
                        "workflow_created": False,
                        "calculation_plan_created": False,
                    }
                    _write_json(state_path, {
                        "schema_version": "1.0.0",
                        "project_run_id": run_id,
                        "target_id": target_id,
                        "input_fingerprint": target_fingerprint,
                        "parent_manifest_sha256": parent_manifest_sha,
                        "inventory_sha256": inventory.get("inventory_sha256"),
                        "selection_sha256_at_first_execution": selection.get("selection_sha256"),
                        "child_project_run_id": child_run_id,
                        "summary": target_summary,
                        "result": result,
                    })
                    target_results.append(target_summary)
                    continue
                child_inventory = self.build_structure_inventory(
                    child_run_id, project_profile_path=child_profile_path,
                )
                child_targets = list(child_inventory["inventory"].get("targets") or [])
                if len(child_targets) != 1:
                    raise ValueError(
                        f"target projection produced {len(child_targets)} child Inventory rows, expected exactly one"
                    )
                child_target = child_targets[0]
                if (
                    child_target.get("model_family") != target.get("model_family")
                    or child_target.get("composition") != target.get("composition")
                    or child_target.get("atom_count") != target.get("atom_count")
                ):
                    raise ValueError("child Inventory no longer matches the selected parent's target identity/composition")
                self.select_structure_targets(
                    child_run_id, mode="SPECIFIED", target_ids=[child_target["target_id"]],
                    selected_by=f"Parent Run {run_id} target-scope projection",
                    rationale=f"Execute only parent Inventory target {target_id}; exact parent Manifest/Inventory/Selection lineage is retained.",
                    expected_inventory_sha256=child_inventory["inventory_sha256"],
                    project_profile_path=child_profile_path,
                )
                result = self.generate_models(
                    child_run_id, model_config=model_config,
                    data_analysis_api=data_analysis_api,
                    preview_renderer=preview_renderer,
                    project_profile_path=child_profile_path,
                    data_analysis_project_root=data_analysis_project_root,
                )
                child_pipeline_result = result.get("pipeline_result") if isinstance(result, Mapping) else None
                child_candidates = (
                    child_pipeline_result.get("candidate_results", [])
                    if isinstance(child_pipeline_result, Mapping) else []
                )
                for candidate in child_candidates:
                    candidate_item = dict(candidate)
                    original_candidate_id = str(candidate_item.get("candidate_id") or "")
                    candidate_item.update({
                        "candidate_id": f"{target_id}--{original_candidate_id}",
                        "child_candidate_id": original_candidate_id,
                        "target_id": target_id,
                        "target_project_run_id": child_run_id,
                        "target_scope_fingerprint": target_fingerprint,
                    })
                    candidate_results.append(candidate_item)
                target_summary.update({
                    "status": result.get("status") or "UNKNOWN",
                    "child_project_run_id": child_run_id,
                    "child_pipeline_result_path": result.get("pipeline_result_path"),
                    "candidate_count": len(child_candidates),
                    "candidate_ids": [x.get("candidate_id") for x in candidate_results if x.get("target_id") == target_id],
                    "child_candidate_ids": [x.get("child_candidate_id") for x in candidate_results if x.get("target_id") == target_id],
                    "diagnostics": result.get("diagnostics", []),
                    "no_builder_invoked": (
                        child_pipeline_result.get("no_builder_invoked")
                        if isinstance(child_pipeline_result, Mapping) else None
                    ),
                    "no_artifact_registered": (
                        child_pipeline_result.get("no_artifact_registered")
                        if isinstance(child_pipeline_result, Mapping) else None
                    ),
                })
            except Exception as exc:
                target_summary.update({
                    "status": "BLOCKED" if child_run_id is None else "FAILED",
                    "child_project_run_id": child_run_id,
                    "diagnostics": [{
                        "code": "TARGET_SCOPED_CHILD_RUN_FAILED",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }],
                    "no_builder_invoked": (
                        True if child_run_id is None
                        else _stage_status(self.lifecycle, child_run_id, "MODEL_GENERATE") == "PENDING"
                    ),
                    "no_artifact_registered": child_run_id is None,
                })
                result = {"status": target_summary["status"], "pipeline_result": None}
            state_payload = {
                "schema_version": "1.0.0",
                "project_run_id": run_id,
                "target_id": target_id,
                "input_fingerprint": target_fingerprint,
                "parent_manifest_sha256": parent_manifest_sha,
                "inventory_sha256": inventory.get("inventory_sha256"),
                "selection_sha256_at_first_execution": selection.get("selection_sha256"),
                "child_project_run_id": child_run_id,
                "summary": target_summary,
                "result": result,
            }
            _write_json(state_path, state_payload)
            target_results.append(target_summary)

        review_package = None
        review_package_path = None
        if candidate_results:
            review_candidates = []
            for item in candidate_results:
                validation_report = dict(item.get("validation_report") or {})
                review_candidates.append({
                    "candidate_id": item["candidate_id"],
                    "structure_path": item.get("structure_path"),
                    "topology_path": item.get("topology_path"),
                    "artifact": dict(item.get("artifact_ref") or {}),
                    "validation_report": validation_report,
                    "composition": item.get("composition") or validation_report.get("composition"),
                    "formula": validation_report.get("formula"),
                    "atom_count": item.get("atom_count") or validation_report.get("atom_count"),
                    "charge": validation_report.get("charge"),
                    "multiplicity": validation_report.get("multiplicity"),
                    "coordination": item.get("coordination", []),
                    "differences": [],
                })
            review_dir = root / "target_scoped_model_review" / str(selection.get("selection_sha256") or "")[:16]
            review_package_path = build_review_package(
                review_candidates, review_dir, preview_renderer=preview_renderer,
            )
            review_package = _load_json(review_package_path)
            pipeline_result = {
                "planning_mode": "target_scoped_children",
                "status": "AWAITING_APPROVAL",
                "project_run_id": run_id,
                "parent_manifest_sha256": parent_manifest_sha,
                "structure_inventory_sha256": inventory.get("inventory_sha256"),
                "structure_selection_sha256": selection.get("selection_sha256"),
                "target_results": target_results,
                "candidate_results": candidate_results,
                "approval_mode": "INDEPENDENT_CHILD_PROJECT_RUNS",
                "parent_run_is_orchestration_only": len(candidate_results) > 1,
                "review_package": review_package,
                "review_package_path": str(review_package_path),
                "review_status": review_package.get("review_status"),
                "explicit_user_approval_required": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
            pipeline_result_path = _write_json(root / "target_scoped_model_pipeline_result.json", pipeline_result)
            candidate_ids = [item["candidate_id"] for item in candidate_results]
            self.lifecycle.transition(run_id, "MODEL_GENERATE", "COMPLETED", outputs={
                "pipeline_result_path": str(pipeline_result_path),
                "candidate_ids": candidate_ids,
                "target_project_run_ids": [
                    item.get("child_project_run_id") for item in target_results if item.get("child_project_run_id")
                ],
                "inventory_sha256": inventory.get("inventory_sha256"),
                "selection_sha256": selection.get("selection_sha256"),
                "target_scoped": True,
            })
            self.lifecycle.transition(run_id, "MODEL_VALIDATE", "COMPLETED", outputs={
                "candidate_ids": candidate_ids,
                "target_results": target_results,
                "all_candidates_geometry_validated": True,
                "topology_approval_gate_required": any(
                    (item.get("validation_report") or {}).get("topology_status") != "ESTABLISHED"
                    for item in candidate_results
                ),
            })
            self.lifecycle.transition(run_id, "MODEL_REVIEW", "COMPLETED", outputs={
                "review_package_path": str(review_package_path),
                "review_status": review_package.get("review_status"),
                "candidate_ids": candidate_ids,
                "target_results": target_results,
            })
            self.lifecycle.transition(run_id, "MODEL_APPROVAL", "AWAITING_APPROVAL", outputs={
                "pipeline_result": str(pipeline_result_path),
                "candidate_ids": candidate_ids,
                "candidate_id": candidate_ids[0],
                "review_package_path": str(review_package_path),
                "review_package": review_package,
                "planning_mode": "target_scoped_children",
                "target_scoped": True,
                "inventory_sha256": inventory.get("inventory_sha256"),
                "selection_sha256": selection.get("selection_sha256"),
            })
            return {
                "status": "AWAITING_APPROVAL",
                "pipeline_result": pipeline_result,
                "pipeline_result_path": str(pipeline_result_path),
                "candidate_ids": candidate_ids,
                "target_results": target_results,
                "workflow_created": False,
                "calculation_plan_created": False,
                "idempotent_reuse": reused_count == len(selected_ids),
            }

        status = "BLOCKED"
        diagnostics = [{
            "code": "NO_TARGET_CANDIDATE_REACHED_REVIEW",
            "message": "No selected target produced a candidate for review; inspect the independent target result records.",
        }]
        blocked_result = {
            "planning_mode": "target_scoped_children",
            "status": status,
            "project_run_id": run_id,
            "parent_manifest_sha256": parent_manifest_sha,
            "structure_inventory_sha256": inventory.get("inventory_sha256"),
            "structure_selection_sha256": selection.get("selection_sha256"),
            "target_results": target_results,
            "candidate_results": [],
            "diagnostics": diagnostics,
            "no_builder_invoked": not any(item.get("child_project_run_id") for item in target_results),
            "no_artifact_registered": True,
            "workflow_created": False,
            "calculation_plan_created": False,
        }
        pipeline_result_path = _write_json(root / "target_scoped_model_pipeline_result.json", blocked_result)
        self.lifecycle.transition(run_id, "MODEL_GENERATE", "BLOCKED", outputs={
            "pipeline_result_path": str(pipeline_result_path),
            "target_results": target_results,
            "inventory_sha256": inventory.get("inventory_sha256"),
            "selection_sha256": selection.get("selection_sha256"),
            "target_scoped": True,
        }, error="No selected target reached human review.")
        return {
            "status": status,
            "pipeline_result": blocked_result,
            "pipeline_result_path": str(pipeline_result_path),
            "target_results": target_results,
            "workflow_created": False,
            "calculation_plan_created": False,
            "idempotent_reuse": reused_count == len(selected_ids),
        }

    def _generate_models_from_manifest_planning(
        self, run_id: str, *, model_config: Mapping[str, Any] | None,
        data_analysis_api, preview_renderer,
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
        from .scientific_planning.planning_orchestrator import (
            _candidate_topology_review_contract,
            prepare_manifest_model_planning,
        )

        root = self._run_root(run_id)
        root.mkdir(parents=True, exist_ok=True)
        flow_status_path = root / "manifest_model_flow_status.json"

        # Multi-target Inventory always enters the target-isolated orchestration,
        # including SPECIFIED selections containing only one target from a larger
        # Inventory. It must run before the ordinary single-target idempotency path.
        inventory_path = root / "structure_inventory.json"
        selection_path = root / "structure_selection.json"
        if inventory_path.is_file() and selection_path.is_file():
            selected_scope = self.validate_structure_selection(run_id)
            inventory_target_count = len(selected_scope["inventory"].get("targets") or [])
            selected_target_count = len(selected_scope["selection"].get("selected_target_ids") or [])
            if inventory_target_count > 1 or selected_target_count > 1:
                return self._generate_target_scoped_manifest_candidates(
                    run_id,
                    model_config=model_config,
                    data_analysis_api=data_analysis_api,
                    preview_renderer=preview_renderer,
                    project_profile_path=project_profile_path,
                    data_analysis_project_root=data_analysis_project_root,
                    scope=selected_scope,
                )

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
        evidence_review = self.build_manifest_evidence_review(
            run_id,
            capability_routes=(model_config or {}).get("capability_routes")
            if isinstance(model_config, Mapping) else None,
        )
        review_blockers = list((evidence_review.get("gate") or {}).get("blockers") or [])
        scientific_decisions_only = bool(review_blockers) and all(
            str(item.get("category") or "") == "SCIENTIFIC_DECISION_REQUIRED"
            for item in review_blockers
        )
        # T1/T2 may explain a genuine scientific choice, but must never conceal a
        # missing/conflicting source, missing owner approval, or stale approval.
        # Those hard blockers take precedence over planner status.
        if evidence_review.get("status") != "EVIDENCE_REVIEW_READY" and not scientific_decisions_only:
            return persist_status(
                "BLOCKED",
                stage="EVIDENCE_REVIEW",
                planning=planning_flow.get("planning"),
                model_recipe_planner_result=planning_flow.get("model_recipe_planner_result"),
                evidence_review=evidence_review,
                diagnostics=evidence_review.get("diagnostics") or review_blockers,
                no_builder_invoked=True,
                no_artifact_registered=True,
                workflow_created=False,
                calculation_plan_created=False,
            )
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
                evidence_review=evidence_review,
                no_builder_invoked=True,
                no_artifact_registered=True,
                workflow_created=False,
                calculation_plan_created=False,
            )
        if evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
            return persist_status(
                "BLOCKED",
                stage="EVIDENCE_REVIEW",
                planning=planning_flow.get("planning"),
                model_recipe_planner_result=planning_flow.get("model_recipe_planner_result"),
                evidence_review=evidence_review,
                diagnostics=evidence_review.get("diagnostics") or [
                    {"code": "MANIFEST_EVIDENCE_REVIEW_BLOCKED", "gate": evidence_review.get("gate")}
                ],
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
            builder_result = structure_builder(recipe, output_dir=output_dir)
            if not isinstance(builder_result, Mapping):
                raise TypeError("Task 3 execute_model_recipe must return a Mapping")
            builder_result = dict(builder_result)
            provenance_record = dict(builder_result.get("provenance") or {})
            provenance_record["task4_recipe_sha256"] = recipe_execution_sha
            provenance_record["task4_model_recipe_sha256"] = recipe_sha
            builder_result["provenance"] = provenance_record
            _write_json(builder_result_path, builder_result)
        builder_status = str(builder_result.get("status") or "").upper()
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
                supplied_topology = None
                if topology_path_value:
                    supplied_topology_path = Path(str(topology_path_value)).expanduser().resolve(strict=True)
                    try:
                        supplied_topology_path.relative_to(source_dir)
                    except ValueError as exc:
                        raise ValueError(f"{candidate_id}: topology output escaped the Builder output directory") from exc
                    supplied_topology = _load_json(supplied_topology_path)
                    if not isinstance(supplied_topology, Mapping):
                        raise ValueError(f"{candidate_id}: topology JSON must contain an object")
                elif isinstance(topology_record, Mapping):
                    supplied_topology = dict(topology_record)

                # Task 4 is the execution path used by target-scoped child Runs.
                # Reapply the same evidence + atom-identity contract used by the
                # non-deferred Planning path; a planner's CONFIRMED flag alone is
                # not sufficient to establish chemical topology.
                manifest = self.lifecycle.manifest(run_id)
                confirmed_evidence_ids = {
                    str(evidence_id)
                    for confirmation in manifest.get("confirmations", [])
                    if isinstance(confirmation, Mapping)
                    for evidence_id in confirmation.get("evidence_ids", [])
                    if evidence_id
                }
                planning_input = planning_flow.get("planning_input")
                if not isinstance(planning_input, Mapping):
                    raise ValueError("Task 1 planning input is required for topology evidence validation")
                raw_evidence_refs = planning_input.get("evidence_refs")
                if not isinstance(raw_evidence_refs, list):
                    raise ValueError("Task 1 planning input evidence_refs must be a list")
                confirmed_manifest_refs = [
                    dict(item) for item in raw_evidence_refs
                    if isinstance(item, Mapping)
                    and str(item.get("evidence_id") or "") in confirmed_evidence_ids
                ]
                topology_contract = _candidate_topology_review_contract(
                    recipe,
                    {"arrays": {"atom_id": atom_ids}, "species": symbols},
                    confirmed_manifest_refs,
                )
                topology_evidence_status = str(
                    topology_contract.get("topology_evidence_status") or "NOT_ESTABLISHED"
                ).upper()
                topology_confirmed = topology_contract.get("topology_status") == "ESTABLISHED"
                if topology_confirmed:
                    topology = dict(topology_record)
                    topology["source_evidence_refs"] = list(
                        topology_contract.get("topology_source_evidence_refs") or []
                    )
                    bonds = topology["bonds"]
                    topology_status = "ESTABLISHED"
                else:
                    # Coordinates do not establish chemical connectivity. A Builder
                    # sidecar is retained only as unverified review context; it is
                    # never promoted to an accepted bond graph or used for approval.
                    topology = {
                        "schema_version": "1.0.0",
                        "status": "NOT_ESTABLISHED",
                        "bonds": [],
                        "interpretation": "No bond graph is asserted; topology was not inferred from coordinates.",
                        "validation_diagnostics": list(
                            topology_contract.get("topology_review_diagnostics") or []
                        ),
                    }
                    if supplied_topology is not None:
                        topology["unverified_builder_output"] = dict(supplied_topology)
                    topology_status = "NOT_ESTABLISHED"
                topology_path = output_dir / candidate_id / "topology.json"
                _write_json(topology_path, topology)
                bonds = topology["bonds"]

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
                    "topology_status": topology_status,
                    "topology_evidence_status": topology_evidence_status,
                    "topology_review_required_before_approval": topology_status != "ESTABLISHED",
                    "validation_scope": (
                        "read-back, file SHA-256, atom count, element composition, finite coordinates and atom identity"
                        + ("; source-backed topology integrity" if topology_status == "ESTABLISHED"
                           else "; topology intentionally not established")
                    ),
                    "scientific_validity": "REQUIRES_EXPLICIT_HUMAN_REVIEW",
                    "charge": (recipe.get("electronic_state") or {}).get("charge"),
                    "multiplicity": (recipe.get("electronic_state") or {}).get("multiplicity"),
                }
                validation_path = candidate_dir / "validation_report.json"
                _write_json(validation_path, report)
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
                    "builder_metadata": metadata,
                    "atom_ids": atom_ids,
                    "composition": actual_composition,
                    "atom_count": actual_count,
                    "coordination": [
                        dict(bond) for bond in bonds
                        if str(bond.get("kind") or "").casefold() in {"coordination", "dative", "metal-ligand"}
                    ],
                    "topology_status": topology_status,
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
            frozen_docx_artifact = None
            for item in normalized:
                source_path = Path(item["source_path"])
                candidate_id = item["candidate_id"]
                if not item["parent_artifact_ids"]:
                    source_marker = root / "data_analysis_frozen_docx_artifact.json"
                    if source_marker.is_file():
                        frozen_docx_artifact = _load_json(source_marker)
                    else:
                        docx_stage = self.lifecycle.stage(run_id, "DOCX_INGEST")
                        docx_path_value = docx_stage["outputs"].get("source_docx")
                        if not docx_path_value:
                            raise RuntimeError("Frozen DOCX source path is absent from DOCX_INGEST")
                        docx_path = Path(docx_path_value).resolve(strict=True)
                        expected_docx_sha = str((self.lifecycle.manifest(run_id).get("source_document") or {}).get("sha256") or "").lower()
                        if len(expected_docx_sha) != 64 or _sha256(docx_path).lower() != expected_docx_sha:
                            raise ValueError("retained Frozen DOCX bytes do not match the Project Run Manifest")
                        register_inputs = getattr(data_analysis_api, "register_inputs", None)
                        if not callable(register_inputs):
                            raise RuntimeError("Data_analysis register_inputs is required to establish a source Artifact parent")
                        _write_json(source_marker, {
                            "registration_status": "REGISTERING",
                            "source_system": "Data_analysis",
                            "expected_sha256": expected_docx_sha,
                            "project_run_id": run_id,
                        })
                        intake = register_inputs(
                            str(artifact_root), str(docx_path),
                            source_class="literature_document",
                            received_from=f"Frozen Project Run {run_id}",
                        )
                        ids = list(intake.get("artifact_ids") or []) if isinstance(intake, Mapping) else []
                        if len(ids) != 1:
                            raise RuntimeError("Data_analysis Frozen DOCX intake did not return exactly one Artifact ID")
                        source_id = str(ids[0])
                        source_resolved = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), source_id)).resolve(strict=True)
                        if _sha256(source_resolved).lower() != expected_docx_sha:
                            raise RuntimeError("Data_analysis Frozen DOCX resolver SHA-256 mismatch")
                        frozen_docx_artifact = {
                            "registration_status": "REGISTERED",
                            "artifact_id": source_id, "sha256": expected_docx_sha,
                            "source_system": "Data_analysis", "verified": True,
                            "uri": source_resolved.as_uri(), "batch_id": intake.get("batch_id"),
                        }
                        _write_json(source_marker, frozen_docx_artifact)
                    if (not isinstance(frozen_docx_artifact, Mapping)
                            or frozen_docx_artifact.get("registration_status") == "REGISTERING"
                            or frozen_docx_artifact.get("source_system") != "Data_analysis"
                            or frozen_docx_artifact.get("verified") is not True):
                        raise RuntimeError("persisted Frozen DOCX parent Artifact reference is invalid")
                    source_id = str(frozen_docx_artifact.get("artifact_id") or "")
                    source_resolved = Path(data_analysis_api.resolve_artifact_path(str(artifact_root), source_id)).resolve(strict=True)
                    if _sha256(source_resolved).lower() != str(frozen_docx_artifact.get("sha256") or "").lower():
                        raise RuntimeError("persisted Frozen DOCX parent Artifact SHA-256 mismatch")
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
                    "frozen_docx_artifact": frozen_docx_artifact,
                    "source_artifacts": item["builder_metadata"]["source_artifacts"],
                    "source_evidence_refs": list((planning_flow.get("planning_input") or {}).get("evidence_refs") or []),
                    "structure_sha256": item["structure_sha256"],
                    "validation_report_sha256": _sha256(item["validation_report_path"]),
                    "generated_by": "pipeline_contracts.scientific_planning.structure_generation_adapter",
                    "builder_provenance": item["builder_metadata"]["builder_provenance"],
                    "validation_scope": item["validation_report"]["validation_scope"],
                    "scientific_validity": "REQUIRES_EXPLICIT_HUMAN_REVIEW",
                }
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
            "model_recipe_id": recipe.get("recipe_id"),
            "model_recipe_sha256": recipe_sha,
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
        from .scientific_planning.bundle import canonical_sha256
        """Automatically recompile source-resolved issues in a new immutable Project Run."""
        parent = self.lifecycle.run_info(run_id)
        stages = {x["stage"]: x for x in self.lifecycle.stages(run_id)}
        parent_evidence_review = self.build_manifest_evidence_review(run_id)
        if parent_evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
            return {
                "status": "DEFERRED_EVIDENCE_REVIEW_INCOMPLETE",
                "reason": "Source-resolution revision requires a READY parent Evidence Review package.",
                "evidence_review": parent_evidence_review,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
            }
        parent_package = parent_evidence_review.get("package") or {}
        parent_refs_by_id = {
            str(item.get("evidence_id")): item
            for item in parent_package.get("evidence_refs", [])
            if isinstance(item, Mapping) and item.get("evidence_id")
        }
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
                    raise ValueError("source-resolution EvidenceRef requires an exact evidence_id and SHA-256")
                if source_sha.lower() != expected_sha.lower():
                    raise ValueError(
                        f"source-resolution EvidenceRef {evidence_id!r} is not bound to the parent Frozen DOCX SHA-256"
                    )
                current_ref = parent_refs_by_id.get(evidence_id)
                expected_locator = {
                    "kind": str(locator.get("kind") or "record"),
                    "value": str(locator.get("value") or evidence_id),
                }
                if (
                    not isinstance(current_ref, Mapping)
                    or str(current_ref.get("source_sha256") or "").lower() != expected_sha.lower()
                    or canonical_sha256(current_ref.get("locator")) != canonical_sha256(expected_locator)
                ):
                    raise ValueError(
                        f"source-resolution EvidenceRef {evidence_id!r} does not exactly resolve in the parent Run's Frozen-DOCX EvidenceRefs"
                    )
                references.append({
                    "evidence_id": evidence_id, "source_type": "document",
                    "source_uri": str((parent["manifest"].get("source_document") or {}).get("file_name") or "Frozen DOCX"),
                    "source_sha256": source_sha.lower(),
                    "locator": expected_locator,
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
        inherited_owner_approvals = self._inherit_source_identity_owner_approvals(
            run_id, child_id,
        )
        self.lifecycle.transition(child_id, "EVIDENCE_REVIEW", "BLOCKED", outputs={
            "inherited_confirmations": True, "source_project_run_id": run_id,
            "manifest_sha256": _sha256(manifest_path),
            "owner_approvals": inherited_owner_approvals,
        }, error="Source-resolution child requires its own exact Manifest Evidence Review.")
        child_evidence_review = self.build_manifest_evidence_review(child_id)
        if child_evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
            return {
                "status": "BLOCKED_EVIDENCE_REVIEW",
                "new_project_run_id": child_id,
                "parent_project_run_id": run_id,
                "evidence_review": child_evidence_review,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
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
        parent_evidence_review = self.build_manifest_evidence_review(run_id)
        parent_review_stage = self.lifecycle.stage(run_id, "EVIDENCE_REVIEW")
        if parent_review_stage.get("status") != "COMPLETED":
            package = parent_evidence_review.get("package") or {}
            gate = package.get("gate") or {}
            blockers = list(gate.get("blockers") or [])
            # The immutable current-Run Dossier is authoritative for the decision
            # issue, alternatives and selected option. A Dossier issue may not yet
            # have a corresponding Manifest field/Claim, so it need not already be
            # listed as an Evidence Review blocker. Approval is permitted only when
            # the current package is READY, or every remaining blocker is itself a
            # scientific decision. Source, owner, SHA, evidence and lineage blockers
            # are never bypassed; the child Task 1/Task 2 pass must still validate
            # that the selected value exists in the current planning alternatives.
            science_only_blockers = bool(blockers) and all(
                str(item.get("category") or "") == "SCIENTIFIC_DECISION_REQUIRED"
                for item in blockers
            )
            review_allows_dossier_approval = (
                parent_evidence_review.get("status") == "EVIDENCE_REVIEW_READY"
                or (
                    parent_evidence_review.get("status") == "EVIDENCE_REVIEW_BLOCKED"
                    and science_only_blockers
                )
            )
            if not review_allows_dossier_approval:
                raise RuntimeError(
                    "scientific decision approval is blocked while the current Evidence Review package "
                    "contains source, owner, SHA, evidence or lineage blockers"
                )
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
        inherited_owner_approvals = self._inherit_source_identity_owner_approvals(
            run_id, child_id,
        )
        self.lifecycle.transition(child_id, "EVIDENCE_REVIEW", "BLOCKED", outputs={
            "inherited_confirmations": True, "source_project_run_id": run_id,
            "manifest_sha256": _sha256(manifest_path),
            "owner_approvals": inherited_owner_approvals,
        }, error="Decision-revision child requires its own exact Manifest Evidence Review.")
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
        child_evidence_review = self.build_manifest_evidence_review(child_id)
        if child_evidence_review.get("status") != "EVIDENCE_REVIEW_READY":
            plan_result = {
                "status": "BLOCKED",
                "stage": "EVIDENCE_REVIEW",
                "evidence_review": child_evidence_review,
                "no_builder_invoked": True,
                "no_artifact_registered": True,
                "workflow_created": False,
                "calculation_plan_created": False,
            }
            planning_status = "BLOCKED_EVIDENCE_REVIEW"
        elif str(decision.get("subject") or "").startswith("model_recipe."):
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

    def approve_model(self, run_id: str, *, candidate_id: str, approver: str,
                      approved: bool, approval_record_path: str | Path | None = None,
                      topology_review: Mapping[str, Any] | None = None) -> dict:
        if approved is not True:
            raise ValueError("only an explicit affirmative approval is supported; no implicit approval")
        stage = self.lifecycle.stage(run_id, "MODEL_APPROVAL")
        if stage["status"] != "AWAITING_APPROVAL":
            raise RuntimeError("project is not awaiting explicit model approval")
        result_path = Path(stage["outputs"]["pipeline_result"])
        pipeline_result = _load_json(result_path)
        if pipeline_result.get("planning_mode") == "target_scoped_children":
            target_candidates = list(pipeline_result.get("candidate_results") or [])
            if len(target_candidates) > 1:
                guidance = "; ".join(
                    f"{item.get('target_id')}: child Project Run "
                    f"{item.get('target_project_run_id')} / candidate {item.get('child_candidate_id')}"
                    for item in target_candidates
                )
                raise RuntimeError(
                    "This parent Run aggregates multiple independent target candidates and has no single "
                    "Artifact freeze. Approve each candidate on its child Project Run to preserve per-target "
                    f"approval and execution gates. Child candidates: {guidance}"
                )
            candidate = next((
                item for item in target_candidates
                if item.get("candidate_id") == candidate_id
            ), None)
            if candidate is None:
                raise KeyError(f"unknown target-scoped model candidate {candidate_id!r}")
            child_run_id = str(candidate.get("target_project_run_id") or "")
            child_candidate_id = str(candidate.get("child_candidate_id") or "")
            if not child_run_id or not child_candidate_id:
                raise ValueError("target-scoped candidate has no immutable child Run/candidate identity")
            child_record = self.approve_model(
                child_run_id, candidate_id=child_candidate_id, approver=approver,
                approved=True, topology_review=topology_review,
            )
            child_stage = self.lifecycle.stage(child_run_id, "MODEL_APPROVAL")
            child_result_path = Path(child_stage["outputs"].get("pipeline_result") or "").resolve(strict=True)
            child_result = _load_json(child_result_path)
            child_candidate = next((
                item for item in child_result.get("candidate_results", [])
                if item.get("candidate_id") == child_candidate_id
            ), None)
            if isinstance(child_candidate, Mapping):
                candidate["validation_report"] = dict(child_candidate.get("validation_report") or {})
                if child_candidate.get("topology_review"):
                    candidate["topology_review"] = dict(child_candidate["topology_review"])
            pipeline_result["approved_candidate_id"] = candidate_id
            pipeline_result["approved_target_project_run_id"] = child_run_id
            if candidate.get("topology_review"):
                aggregate_review_path = pipeline_result.get("review_package_path")
                if aggregate_review_path and Path(aggregate_review_path).is_file():
                    aggregate_review = _load_json(aggregate_review_path)
                    for review_candidate in aggregate_review.get("candidates", []):
                        if review_candidate.get("candidate_id") == candidate_id:
                            review_candidate["validation_report"] = dict(candidate.get("validation_report") or {})
                            review_candidate["topology_review"] = dict(candidate["topology_review"])
                    aggregate_review["unresolved_scientific_definitions"] = [
                        item for item in aggregate_review.get("unresolved_scientific_definitions", [])
                        if item.get("candidate_id") != candidate_id
                    ]
                    _write_json(aggregate_review_path, aggregate_review)
                    pipeline_result["review_package"] = aggregate_review
                    pipeline_result["review_status"] = aggregate_review.get("review_status")
            _write_json(result_path, pipeline_result)
            self.lifecycle.freeze_approval(run_id, child_record)
            freeze_outputs = self.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["outputs"]
            freeze_outputs.update({
                "approval_record": str(child_stage["outputs"].get("approval_record") or ""),
                "approval_record_sha256": str(child_stage["outputs"].get("approval_record_sha256") or ""),
                "target_project_run_id": child_run_id,
                "target_id": candidate.get("target_id"),
                "child_candidate_id": child_candidate_id,
            })
            self.lifecycle.transition(run_id, "MODEL_ARTIFACT_FREEZE", "COMPLETED",
                                      outputs=freeze_outputs)
            return {
                **child_record,
                "parent_project_run_id": run_id,
                "target_project_run_id": child_run_id,
                "target_id": candidate.get("target_id"),
                "aggregate_candidate_id": candidate_id,
            }

        record_path = Path(approval_record_path) if approval_record_path else self._run_root(run_id) / "approval" / "approval_record.json"
        record_path.parent.mkdir(parents=True, exist_ok=True)
        if pipeline_result.get("planning_mode") == "scientific_planning_core":
            from projects.corr_dft_v4_1.model_plugin.approval import create_approval_record
            candidate = next((item for item in pipeline_result.get("candidate_results", [])
                              if item.get("candidate_id") == candidate_id), None)
            if candidate is None:
                raise KeyError(f"unknown Planning Core model candidate {candidate_id!r}")
            validation_report = dict(candidate.get("validation_report") or {})
            topology_status = str(validation_report.get("topology_status") or "NOT_ESTABLISHED").upper()
            topology_review_path = None
            topology_review_sha256 = None
            if topology_status != "ESTABLISHED":
                if not isinstance(topology_review, Mapping):
                    raise RuntimeError(
                        "candidate topology is NOT_ESTABLISHED; approval is blocked. "
                        "Supply an evidence-backed topology_review with status='NOT_APPLICABLE' "
                        "only when the target genuinely has no applicable bond topology."
                    )
                if str(topology_review.get("status") or "").upper() != "NOT_APPLICABLE":
                    raise ValueError("user topology review may only resolve this gate as NOT_APPLICABLE; it cannot assert ESTABLISHED without trusted source topology")
                if str(topology_review.get("reviewed_by") or "").strip() != str(approver).strip():
                    raise ValueError("topology review reviewer must match the explicit model approver")
                rationale = str(topology_review.get("rationale") or "").strip()
                supplied_refs = topology_review.get("evidence_refs")
                if not rationale or not isinstance(supplied_refs, list) or not supplied_refs:
                    raise ValueError("NOT_APPLICABLE topology review requires a rationale and exact source EvidenceRefs")

                from .scientific_planning.manifest_adapter import adapt_manifest_for_scientific_planning
                from .scientific_planning.contracts import validate_object
                manifest_path = (self._run_root(run_id) / "manifest.json").resolve(strict=True)
                manifest = _load_json_mapping(manifest_path, label="Project Run Manifest")
                run_info = self.lifecycle.run_info(run_id)
                task1 = adapt_manifest_for_scientific_planning(
                    manifest,
                    project_id=str(run_info["project_id"]),
                    project_run_id=run_id,
                    manifest_sha256=_sha256(manifest_path),
                )
                target_evidence_ids = None
                inventory_path = self._run_root(run_id) / "structure_inventory.json"
                if inventory_path.is_file():
                    inventory = _load_json_mapping(inventory_path, label="candidate Structure Inventory")
                    inventory_targets = [
                        item for item in inventory.get("targets", [])
                        if isinstance(item, Mapping)
                    ]
                    if len(inventory_targets) == 1:
                        target_evidence_ids = {
                            str(value) for value in inventory_targets[0].get("source_evidence_ids", [])
                            if value
                        }
                confirmed_docx_evidence_ids = {
                    str(evidence_id)
                    for confirmation in manifest.get("confirmations", [])
                    if isinstance(confirmation, Mapping)
                    for evidence_id in confirmation.get("evidence_ids", [])
                    if evidence_id
                }
                trusted_refs = {
                    str(item.get("evidence_id")): dict(item)
                    for item in task1.get("evidence_refs", [])
                    if isinstance(item, Mapping) and item.get("evidence_id")
                    and str(item.get("evidence_id")) in confirmed_docx_evidence_ids
                    and (target_evidence_ids is None or str(item.get("evidence_id")) in target_evidence_ids)
                }
                accepted_refs = []
                seen_refs = set()
                for raw_ref in supplied_refs:
                    if not isinstance(raw_ref, Mapping):
                        raise TypeError("topology review evidence_refs must contain EvidenceRef objects")
                    ref = dict(raw_ref)
                    validate_object(ref, "EvidenceRef")
                    evidence_id = str(ref.get("evidence_id") or "")
                    if not evidence_id or evidence_id in seen_refs or trusted_refs.get(evidence_id) != ref:
                        raise ValueError("topology review EvidenceRef is not an exact, unique EvidenceRef from this Frozen DOCX Manifest")
                    seen_refs.add(evidence_id)
                    accepted_refs.append(ref)
                topology_review_record = {
                    "schema_version": "1.0.0",
                    "status": "NOT_APPLICABLE",
                    "project_run_id": run_id,
                    "candidate_id": candidate_id,
                    "reviewed_by": str(approver).strip(),
                    "rationale": rationale,
                    "manifest_sha256": _sha256(manifest_path),
                    "structure_sha256": str(candidate.get("structure_sha256") or ""),
                    "evidence_refs": accepted_refs,
                    "decision_boundary": "User-confirmed topology non-applicability; no bonds inferred from coordinates.",
                }
                from .scientific_planning.bundle import canonical_sha256
                topology_review_record["record_sha256"] = canonical_sha256(topology_review_record)
                topology_review_path_obj = (
                    self._run_root(run_id) / "model_review" / "topology_reviews"
                    / (re.sub(r"[^A-Za-z0-9_.-]", "_", candidate_id) + ".json")
                )
                if topology_review_path_obj.exists():
                    existing = _load_json_mapping(topology_review_path_obj, label="persisted topology review")
                    if existing != topology_review_record:
                        raise FileExistsError("a different immutable topology review already exists for this candidate")
                else:
                    _write_json(topology_review_path_obj, topology_review_record)
                topology_review_path = str(topology_review_path_obj)
                topology_review_sha256 = _sha256(topology_review_path_obj)
                validation_report["topology_status"] = "NOT_APPLICABLE"
                validation_report["topology_evidence_status"] = "USER_CONFIRMED_NOT_APPLICABLE"
                validation_report["topology_review_required_before_approval"] = False
                validation_report["topology_review_record_sha256"] = topology_review_sha256
                candidate["validation_report"] = validation_report
                candidate["topology_review"] = {
                    "path": topology_review_path,
                    "sha256": topology_review_sha256,
                    "status": "NOT_APPLICABLE",
                    "evidence_ids": sorted(seen_refs),
                }
                package_path_value = pipeline_result.get("review_package_path")
                if package_path_value and Path(package_path_value).is_file():
                    review_package = _load_json(package_path_value)
                    for review_candidate in review_package.get("candidates", []):
                        if review_candidate.get("candidate_id") == candidate_id:
                            review_candidate["validation_report"] = validation_report
                            review_candidate["topology_review"] = candidate["topology_review"]
                    _write_json(package_path_value, review_package)
                    pipeline_result["review_package"] = review_package
                _write_json(result_path, pipeline_result)
            elif topology_review is not None:
                raise ValueError("topology_review is accepted only for a candidate whose topology is NOT_ESTABLISHED")
            record = create_approval_record(
                record_path, approver=approver, candidate_id=candidate_id,
                artifact_ref=candidate["artifact_ref"], structure_path=candidate["structure_path"],
                validation_report=validation_report, approved=True,
            )
            self.lifecycle.freeze_approval(run_id, record)
            freeze_outputs = self.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE")["outputs"]
            freeze_outputs.update({
                "approval_record": str(record_path),
                "approval_record_sha256": _sha256(record_path),
                **({
                    "topology_review_record": topology_review_path,
                    "topology_review_sha256": topology_review_sha256,
                } if topology_review_path else {}),
            })
            self.lifecycle.transition(run_id, "MODEL_ARTIFACT_FREEZE", "COMPLETED",
                                      outputs=freeze_outputs)
            return record

        if topology_review is not None:
            raise ValueError("topology_review is supported only by the Manifest-first scientific planning flow")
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
        target_run_id = str((self.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE").get("outputs") or {}).get("target_project_run_id") or "")
        if target_run_id:
            return self.freeze_calculation_plan(target_run_id, raw_plan)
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
        target_run_id = str((self.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE").get("outputs") or {}).get("target_project_run_id") or "")
        if target_run_id:
            return self.prepare_cp2k_inputs(
                target_run_id, data_analysis_api=data_analysis_api,
                chem_scitoolkit=chem_scitoolkit,
                data_analysis_project_root=data_analysis_project_root,
            )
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
        expected_builder_commit = "fcdb0405b0336a50bab46947039a700505a2a00a"
        if (chem_scitoolkit.get("status") != "AVAILABLE"
                or str(chem_scitoolkit.get("api_commit") or "").lower() != expected_builder_commit):
            raise ValueError("local input preparation requires the exact reviewed chem-scitoolkit PR #1 Builder commit")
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
            if not isinstance(registered_result, Mapping):
                raise ValueError("Data_analysis derived registration returned a non-object response")
            artifact_id = str(registered_result.get("artifact_id") or "")
            registered_sha = str(registered_result.get("sha256") or "").lower()
            if not artifact_id or registered_sha != input_sha.lower():
                raise ValueError("Data_analysis registered CP2K input ID/SHA does not match the generated bytes")
            artifact_record = registered_result.get("artifact")
            if not isinstance(artifact_record, Mapping) or [str(x) for x in artifact_record.get("parent_artifact_ids", [])] != [str(approval["artifact_id"])]:
                raise ValueError("registered CP2K input Artifact must name the exact approved structure Artifact as its sole parent")
            from .prepared_input import canonical_json_sha256
            input_artifact_record = dict(artifact_record)
            input_artifact_record_sha256 = canonical_json_sha256(input_artifact_record)
            resolved_input = Path(data_analysis_api.resolve_artifact_path(
                str(artifact_root), artifact_id
            )).resolve(strict=True)
            if not resolved_input.is_file() or _sha256(resolved_input).lower() != input_sha.lower():
                raise ValueError("Data_analysis resolver did not return the exact generated CP2K input bytes")
            record = {
                "status": "PREPARED_AND_REGISTERED",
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
        target_run_id = str((self.lifecycle.stage(run_id, "MODEL_ARTIFACT_FREEZE").get("outputs") or {}).get("target_project_run_id") or "")
        if target_run_id:
            return self.execute_prepared_cp2k_inputs(
                target_run_id, data_analysis_api=data_analysis_api,
                data_analysis_project_root=data_analysis_project_root,
                runtime_config=runtime_config,
                authorize_submission=authorize_submission,
            )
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
