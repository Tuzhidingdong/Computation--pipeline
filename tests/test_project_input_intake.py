from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import sys
import uuid
from enum import Enum
from types import SimpleNamespace

import pytest

from pipeline_contracts.project_input_intake import ProjectInputIntake, ProjectInputIntakeError


class FakeDataAnalysisAPI:
    """Synthetic contract double only; this is not evidence of private-repo integration."""

    def __init__(self):
        self.register_calls = 0

    def register_inputs(self, project_root, input_path, *, source_class, received_from):
        self.register_calls += 1
        root = Path(project_root)
        artifact_id = "ART-" + uuid.uuid4().hex[:16].upper()
        batch_id = "BATCH-" + uuid.uuid4().hex[:12].upper()
        relative = Path("data") / "original_received" / batch_id / Path(input_path).name
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(input_path, destination)
        digest = hashlib.sha256(destination.read_bytes()).hexdigest()
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "batch_id": batch_id,
            "custody_class": "original_as_received",
            "source_class": source_class,
            "original_name": Path(input_path).name,
            "stored_relative_path": relative.as_posix(),
            "relative_path": relative.as_posix(),
            "size_bytes": destination.stat().st_size,
            "sha256": digest,
            "format_id": Path(input_path).suffix.lstrip("."),
            "received_from": received_from,
        }
        artifact_dir = root / "registry" / "artifacts"
        artifact_dir.mkdir(parents=True, exist_ok=True)
        (artifact_dir / f"{artifact_id}.json").write_text(
            json.dumps(record, sort_keys=True, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return {"registered_count": 1, "failures": [], "artifact_ids": [artifact_id]}

    def read_artifact_record(self, project_root, artifact_id):
        path = Path(project_root) / "registry" / "artifacts" / f"{artifact_id}.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        assert value["artifact_id"] == artifact_id
        return value

    def resolve_artifact_path(self, project_root, artifact_id):
        record = self.read_artifact_record(project_root, artifact_id)
        return Path(project_root).joinpath(*Path(record["stored_relative_path"]).parts)


CP2K_DECK = """&GLOBAL
  PROJECT case-{case_name}
  RUN_TYPE ENERGY
&END GLOBAL
&FORCE_EVAL
  METHOD QS
  &DFT
    BASIS_SET_FILE_NAME ../basis/BASIS_{case_name}
    POTENTIAL_FILE_NAME ../basis/POTENTIAL_{case_name}
  &END DFT
  &SUBSYS
    &CELL
      A 10.0 0.0 0.0
      B 0.0 10.0 0.0
      C 0.0 0.0 10.0
      PERIODIC NONE
      UNIT ANGSTROM
    &END CELL
    @INCLUDE ../includes/kind_{case_name}.inc
    &COORD
      UNIT ANGSTROM
      X 5.0 5.0 5.0
    &END COORD
  &END SUBSYS
&END FORCE_EVAL
"""


def _source(root: Path) -> tuple[Path, Path, list[Path]]:
    source = root / "source"
    (source / "decks").mkdir(parents=True)
    (source / "includes").mkdir()
    (source / "basis").mkdir()
    structure = source / "structure.extxyz"
    structure.write_text(
        '1\nLattice="10 0 0 0 10 0 0 0 10" Properties=species:S:1:pos:R:3 pbc="F F F"\n'
        "X 5.0 5.0 5.0\n",
        encoding="utf-8",
    )
    decks = []
    for name in ("alpha", "beta"):
        (source / "includes" / f"kind_{name}.inc").write_text(
            "&KIND X\n"
            "  ELEMENT X\n"
            f"  BASIS_SET SYNTHETIC-BASIS-{name}\n"
            f"  POTENTIAL SYNTHETIC-POTENTIAL-{name}\n"
            "&END KIND\n",
            encoding="utf-8",
        )
        (source / "basis" / f"BASIS_{name}").write_text(
            f"X SYNTHETIC-BASIS-{name}\n", encoding="utf-8"
        )
        (source / "basis" / f"POTENTIAL_{name}").write_text(
            f"X SYNTHETIC-POTENTIAL-{name}\n", encoding="utf-8"
        )
        deck = source / "decks" / f"case-{name}.inp"
        deck.write_text(CP2K_DECK.format(case_name=name), encoding="utf-8")
        decks.append(deck)
    return source, structure, decks


def _service(tmp_path: Path) -> ProjectInputIntake:
    return ProjectInputIntake(
        tmp_path / "workflow.sqlite",
        tmp_path / "project-runs",
    )


def _data_analysis(tmp_path: Path):
    root = tmp_path / "data-analysis-project"
    root.mkdir(exist_ok=True)
    return FakeDataAnalysisAPI(), root


def test_structure_only_creates_project_run_and_canonical_structure_ref(tmp_path):
    source = tmp_path / "single.extxyz"
    source.write_text(
        '1\nLattice="10 0 0 0 10 0 0 0 10" Properties=species:S:1:pos:R:3 pbc="F F F"\n'
        "X 5.0 5.0 5.0\n",
        encoding="utf-8",
    )
    api, data_root = _data_analysis(tmp_path)
    with _service(tmp_path) as intake:
        receipt = intake.intake_structure(
            source,
            project_id="synthetic-project",
            data_analysis_api=api,
            data_analysis_project_root=data_root,
        )
        assert receipt["status"] == "COMPLETED"
        assert receipt["mode"] == "STRUCTURE_ONLY"
        assert receipt["project_run_id"].startswith("project-")
        assert receipt["structure"]["validation_status"] == "PASS"
        assert {
            "atom_count", "species", "composition", "positions_angstrom",
            "cell_angstrom", "periodic_boundary_conditions",
        }.issuperset(receipt["structure"]["parsed_facts"])
        assert "structure_fingerprint_sha256" not in receipt["structure"]["parsed_facts"]
        assert receipt["structure"]["artifact_ref"]["object_type"] == "DataAnalysisArtifact"
        assert set(receipt["structure"]["artifact_ref"]) == {
            "object_type", "object_id", "schema_version", "sha256"
        }
        assert receipt["builder_invocations"] == 0
        assert receipt["execution_authorized"] is False
        assert receipt["scientifically_approved"] is False
        assert receipt["workflow_created"] is False
        record = api.read_artifact_record(data_root, receipt["structure"]["artifact_ref"]["object_id"])
        resolved = api.resolve_artifact_path(data_root, record["artifact_id"])
        assert hashlib.sha256(resolved.read_bytes()).hexdigest() == receipt["structure"]["sha256"]
        assert (tmp_path / "project-runs" / receipt["project_run_id"] / "planning_input.json").is_file()
        assert receipt["planning"]["next_step_status"] in {
            "READY_TO_EXECUTE_NEXT_STEP", "WAITING_FOR_NEXT_STEP_INPUT",
            "BLOCKED_CAPABILITY", "BLOCKED_TECHNICAL",
            "BLOCKED_POLICY_UNAVAILABLE", "BLOCKED_INFORMATION_GAP_LOOP_UNAVAILABLE",
        }
        assert receipt["planning"]["profile_resolution_status"] in {"UNAVAILABLE", "MISSING", "FOUND"}
        assert receipt["planning"]["next_step_policy_status"] in {"UNAVAILABLE", "READY_TO_EXECUTE_NEXT_STEP", "BLOCKED_CAPABILITY"}


def test_exact_repeat_reuses_run_and_artifact_after_independent_readback(tmp_path):
    source = tmp_path / "single.extxyz"
    source.write_text("1\nfixture\nX 0 0 0\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)
    with _service(tmp_path) as intake:
        first = intake.intake_structure(
            source, project_id="idempotent-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        calls_after_first = api.register_calls
        second = intake.intake_structure(
            source, project_id="idempotent-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        assert second["project_run_id"] == first["project_run_id"]
        assert second["intake_id"] == first["intake_id"]
        assert api.register_calls == calls_after_first
        assert intake.resume(
            first["project_run_id"],
            data_analysis_api=api,
            data_analysis_project_root=data_root,
        )["project_run_id"] == first["project_run_id"]
        receipt_path = tmp_path / "project-runs" / first["project_run_id"] / "source_intake_receipt.json"
        tampered_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        tampered_receipt["manifest_path"] = "../../outside/manifest.json"
        receipt_path.write_text(json.dumps(tampered_receipt), encoding="utf-8")
        with pytest.raises(ProjectInputIntakeError, match="manifest_path must be"):
            intake.resume(
                first["project_run_id"],
                data_analysis_api=api,
                data_analysis_project_root=data_root,
            )


def test_two_existing_decks_remain_independent_cases_with_independent_closures(tmp_path):
    source, structure, decks = _source(tmp_path)
    api, data_root = _data_analysis(tmp_path)
    with _service(tmp_path) as intake:
        receipt = intake.intake_structure_with_inputs(
            source,
            structure_file=structure,
            input_files=decks,
            project_id="two-deck-project",
            imported_by="synthetic-interactive-caller",
            data_analysis_api=api,
            data_analysis_project_root=data_root,
        )
        assert receipt["mode"] == "STRUCTURE_AND_CALCULATION_INPUTS"
        assert receipt["builder_invocations"] == 0
        assert receipt["execution_authorized"] is False
        assert receipt["workflow_created"] is False
        cases = receipt["user_supplied_package"]["cases"]
        assert len(cases) == 2
        assert len({case["case_id"] for case in cases}) == 2
        calculation_inputs = receipt["calculation_inputs"]
        assert len(calculation_inputs) == 2
        assert len({item["calculation_input"]["input_id"] for item in calculation_inputs}) == 2
        assert all(item["calculation_input"]["source"]["kind"] == "USER_SUPPLIED" for item in calculation_inputs)
        assert all(item["calculation_input"]["validation_status"] in {"PASS", "FAIL", "BLOCKED"} for item in calculation_inputs)
        manifest = json.loads(
            (tmp_path / "project-runs" / receipt["project_run_id"] / "manifest.json").read_text(encoding="utf-8")
        )
        dependencies = manifest["user_supplied_package"]["deck_dependency_manifests"]
        assert set(dependencies) == {"decks/case-alpha.inp", "decks/case-beta.inp"}
        alpha = set(dependencies["decks/case-alpha.inp"]["resolved_dependency_paths"])
        beta = set(dependencies["decks/case-beta.inp"]["resolved_dependency_paths"])
        assert alpha and beta and alpha.isdisjoint(beta)
        assert all(item["dependency_refs"] for item in calculation_inputs)
        receipt_path = tmp_path / "project-runs" / receipt["project_run_id"] / "source_intake_receipt.json"
        tampered_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        tampered_receipt["user_supplied_package"]["package_relative_path"] = "../../outside-package"
        receipt_path.write_text(json.dumps(tampered_receipt), encoding="utf-8")
        with pytest.raises(ProjectInputIntakeError, match="package identity differs"):
            intake.resume(
                receipt["project_run_id"],
                data_analysis_api=api,
                data_analysis_project_root=data_root,
            )


def test_changed_source_bytes_create_a_distinct_run_and_tampered_artifact_blocks_resume(tmp_path):
    source = tmp_path / "single.extxyz"
    source.write_text("1\nfixture\nX 0 0 0\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)
    with _service(tmp_path) as intake:
        first = intake.intake_structure(
            source, project_id="changed-source-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        source.write_text("1\nfixture changed\nX 0 0 0\n", encoding="utf-8")
        second = intake.intake_structure(
            source, project_id="changed-source-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        assert second["project_run_id"] != first["project_run_id"]
        record = api.read_artifact_record(data_root, first["structure"]["artifact_ref"]["object_id"])
        stored = data_root.joinpath(*Path(record["stored_relative_path"]).parts)
        stored.write_bytes(b"tampered")
        with pytest.raises(ProjectInputIntakeError, match="Artifact bytes do not match"):
            intake.resume(
                first["project_run_id"],
                data_analysis_api=api,
                data_analysis_project_root=data_root,
            )


def test_structure_and_deck_paths_must_stay_inside_source_root_and_be_regular_files(tmp_path):
    source, structure, decks = _source(tmp_path)
    outside = tmp_path / "outside.inp"
    outside.write_text("&GLOBAL\nRUN_TYPE ENERGY\n&END GLOBAL\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)
    with _service(tmp_path) as intake:
        with pytest.raises(ProjectInputIntakeError, match="beneath source_root"):
            intake.intake_structure_with_inputs(
                source, structure_file=structure, input_files=[outside],
                project_id="path-guard-project", imported_by="tester",
                data_analysis_api=api, data_analysis_project_root=data_root,
            )


def test_pinned_data_analysis_project_intake_uses_existing_public_registry(tmp_path):
    import os
    source_root = os.environ.get("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT")
    if not source_root:
        pytest.skip("requires the exact pinned Data_analysis checkout")
    from pipeline_contracts.integrations.data_analysis import build_data_analysis_integration

    structure = tmp_path / "real-data-analysis-source.extxyz"
    structure.write_text(
        '1\nLattice="10 0 0 0 10 0 0 0 10" Properties=species:S:1:pos:R:3 pbc="F F F"\n'
        "X 5.0 5.0 5.0\n",
        encoding="utf-8",
    )
    data_root = tmp_path / "existing-data-analysis-project"
    data_root.mkdir()
    integration = build_data_analysis_integration(
        tmp_path, tmp_path,
        source_root=source_root,
        data_analysis_project_root=data_root,
    )
    api = integration["data_analysis_api"]
    with ProjectInputIntake(tmp_path / "real-workflow.sqlite", tmp_path / "real-project-runs") as intake:
        receipt = intake.intake_structure(
            structure,
            project_id="real-data-analysis-integration-project",
            data_analysis_api=api,
            data_analysis_project_root=data_root,
        )
        ref = receipt["structure"]["artifact_ref"]
        record = api.read_artifact_record(data_root, ref["object_id"])
        resolved = api.resolve_artifact_path(data_root, ref["object_id"])
        assert record["sha256"] == ref["sha256"]
        assert hashlib.sha256(resolved.read_bytes()).hexdigest() == ref["sha256"]
        assert integration["data_analysis_integration"]["api_commit"] == "1edf2d28ee7d16df02ebceeeaae53d3c43c8cc11"


def _canonical_profile_sha(profile: dict) -> str:
    payload = json.dumps(
        profile, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _profile_resolver(**kwargs):
    profile = {"project_profile_fixture": "read-only synthetic profile"}
    return {
        "status": "FOUND",
        "project_id": kwargs["project_id"],
        "project_run_id": kwargs["project_run_id"],
        "profile": profile,
        "profile_ref": {
            "project_id": kwargs["project_id"],
            "project_run_id": kwargs["project_run_id"],
            "source_kind": "SYNTHETIC_FIXTURE",
            "canonical_sha256": _canonical_profile_sha(profile),
        },
        "missing_required_fields": [],
        "diagnostics": [],
        "blockers": [],
    }


class FakeInformationGapLoop:
    def __init__(self, *, replan_payload=None):
        self.replan_payload = replan_payload or {"status": "NO_NEW_ANSWERS"}
        self.evaluate_calls = []
        self.replan_calls = []

    def evaluate(self, **kwargs):
        self.evaluate_calls.append(kwargs)
        return {
            "session_id": "IGSYNTHETIC0001",
            "pending_questions": [{"field_path": "model_recipe.example.required_field"}],
            "answered_questions": [],
            "blocking_software_gaps": [],
            "replan_status": "QUESTIONS_PENDING",
        }

    def build_replan_request(self, **kwargs):
        self.replan_calls.append(kwargs)
        return dict(self.replan_payload)


def _install_fake_next_step_policy(monkeypatch):
    """Typed test double for PR #293's exact public classes/functions."""
    class Status(str, Enum):
        READY_TO_EXECUTE_NEXT_STEP = "READY_TO_EXECUTE_NEXT_STEP"
        WAITING_FOR_NEXT_STEP_INPUT = "WAITING_FOR_NEXT_STEP_INPUT"
        FULL_WORKFLOW_INPUTS_REQUIRED = "FULL_WORKFLOW_INPUTS_REQUIRED"
        BLOCKED_TECHNICAL = "BLOCKED_TECHNICAL"
        BLOCKED_CAPABILITY = "BLOCKED_CAPABILITY"

    class RequestMode(str, Enum):
        NEXT_STEP = "NEXT_STEP"
        FULL_WORKFLOW = "FULL_WORKFLOW"

    class WorkflowPlan:
        pass

    class RunStageState:
        def __init__(self, project_id, project_run_id, target_id, planner_ready=False):
            self.project_id = project_id
            self.project_run_id = project_run_id
            self.target_id = target_id
            self.planner_ready = planner_ready

    class Decision:
        schema = "pipeline.next_step_decision"
        schema_version = "1.0.0"
        next_step_id = "model-recipe-definition"
        required_field_paths = ("model_recipe.example.required_field",)
        missing_external_field_paths = ("model_recipe.example.required_field",)
        generated_by_pipeline_field_paths = ()
        deferred_field_paths = ()
        blockers = ()
        deferred_blockers = ()
        decision_sha256 = "d" * 64

        def __init__(self, status):
            self.status = status

        def to_dict(self):
            return {
                "schema": self.schema, "schema_version": self.schema_version,
                "status": self.status.value, "next_step_id": self.next_step_id,
                "required_field_paths": list(self.required_field_paths),
                "missing_external_field_paths": list(self.missing_external_field_paths),
                "generated_by_pipeline_field_paths": list(self.generated_by_pipeline_field_paths),
                "deferred_field_paths": list(self.deferred_field_paths),
                "decision_sha256": self.decision_sha256,
            }

    class Policy:
        def evaluate(self, workflow, run_state, request_mode):
            assert isinstance(workflow, WorkflowPlan)
            assert isinstance(run_state, RunStageState)
            status = (
                Status.READY_TO_EXECUTE_NEXT_STEP
                if run_state.planner_ready
                else Status.WAITING_FOR_NEXT_STEP_INPUT
            )
            return Decision(status)

    class Scoped:
        should_evaluate = True
        reason = "SCOPED_TO_POLICY_ACTIONABLE_FIELDS"
        def __init__(self, planner_result, planning_input, profile):
            self.planner_result = planner_result
            self.planning_input = planning_input
            self.profile = profile

    def scope_planner_result(planner_result, decision, *, planning_input=None, profile=None):
        if decision.status == Status.READY_TO_EXECUTE_NEXT_STEP:
            return Scoped(False, planning_input, profile or {})
        scoped = dict(planner_result)
        scoped["evidence_gaps"] = [{
            "code": "MODEL_CONSTRUCTION_INPUT_MISSING",
            "field_path": "model_recipe.example.required_field",
        }]
        scoped["implementation_gaps"] = []
        scoped["owner_decision_requirements"] = []
        scoped["decision_proposals"] = []
        return Scoped(scoped, planning_input, profile or {})

    module = SimpleNamespace(
        DecisionStatus=Status,
        RequestMode=RequestMode,
        WorkflowPlan=WorkflowPlan,
        RunStageState=RunStageState,
        NextStepExecutionPolicy=Policy,
        scope_planner_result_for_information_gap_loop=scope_planner_result,
    )
    monkeypatch.setitem(sys.modules, "pipeline_contracts.scientific_planning.next_step_policy", module)


def _workflow_plan_adapter(**kwargs):
    module = sys.modules["pipeline_contracts.scientific_planning.next_step_policy"]
    planner_result = kwargs.get("planner_result") or {}
    planner_ready = (
        str(planner_result.get("status") or "").upper() in {"READY", "PLANNABLE_ONLY"}
        and not planner_result.get("evidence_gaps")
        and not planner_result.get("implementation_gaps")
        and not planner_result.get("owner_decision_requirements")
        and not planner_result.get("decision_proposals")
        and not planner_result.get("rejected_capabilities")
    )
    return {
        "workflow_plan": module.WorkflowPlan(),
        "run_stage_state": module.RunStageState(
            kwargs["project_id"], kwargs["project_run_id"], kwargs.get("target_id"),
            planner_ready=planner_ready,
        ),
    }

def test_stage_policy_scopes_gaps_before_information_gap_loop_and_resume_reuses_session(tmp_path, monkeypatch):
    _install_fake_next_step_policy(monkeypatch)
    source = tmp_path / "profile-bound.extxyz"
    source.write_text("1\nfixture\nX 0 0 0\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)
    loop = FakeInformationGapLoop()

    def planner(planning_input, *, target_id=None):
        return {
            "status": "BLOCKED",
            "evidence_gaps": [{
                "code": "MODEL_CONSTRUCTION_INPUT_MISSING",
                "field_path": "model_recipe.example.required_field",
            }],
            "implementation_gaps": [],
            "owner_decision_requirements": [],
            "decision_proposals": [],
            "rejected_capabilities": [],
        }

    intake = ProjectInputIntake(
        tmp_path / "workflow.sqlite",
        tmp_path / "project-runs",
        project_root=tmp_path,
        project_profile_resolver=_profile_resolver,
        workflow_plan_adapter=_workflow_plan_adapter,
        information_gap_loop=loop,
        planner=planner,
    )
    with intake:
        first = intake.intake_structure(
            source, project_id="stage-policy-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        assert first["planning"]["next_step_status"] == "WAITING_FOR_NEXT_STEP_INPUT"
        assert first["planning"]["profile_resolution_status"] == "FOUND"
        assert first["planning"]["information_gap"]["session_id"] == "IGSYNTHETIC0001"
        assert len(loop.evaluate_calls) == 1
        evaluated = loop.evaluate_calls[0]
        assert evaluated["project_run_id"] == first["project_run_id"]
        assert evaluated["planner_result"]["evidence_gaps"][0]["field_path"] == "model_recipe.example.required_field"
        assert evaluated["target_id"] == first["target_id"]
        assert evaluated["allow_run_scoped_sources"] is False

        resumed = intake.resume(
            first["project_run_id"],
            data_analysis_api=api,
            data_analysis_project_root=data_root,
        )
        assert resumed["project_run_id"] == first["project_run_id"]
        assert resumed["planning"]["information_gap"]["session_id"] == "IGSYNTHETIC0001"
        assert len(loop.evaluate_calls) == 2
        assert loop.evaluate_calls[1]["project_run_id"] == first["project_run_id"]
        assert len(loop.replan_calls) == 1
        assert loop.replan_calls[0]["session_id"] == "IGSYNTHETIC0001"
        persisted_policy = json.loads((tmp_path / "project-runs" / first["project_run_id"] / "next_step_policy_result.json").read_text(encoding="utf-8"))
        assert loop.replan_calls[0]["planner_result"] == persisted_policy["scoped_planner_result"]


def test_resume_consumes_verified_user_answer_context_without_writing_answers_into_manifest(tmp_path, monkeypatch):
    _install_fake_next_step_policy(monkeypatch)
    source = tmp_path / "answer-resume.extxyz"
    source.write_text("1\nfixture\nX 0 0 0\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)
    record = {
        "record_id": "ctx-answer-001",
        "record_sha256": "a" * 64,
        "source_kind": "USER_ANSWER",
        "field_path": "model_recipe.example.required_field",
    }
    loop = FakeInformationGapLoop(replan_payload={
        "schema_version": "information-gap-replan/v1",
        "status": "READY",
        "planning_input_sha256": "b" * 64,
        "user_answer_context": [record],
        "preserve_manifest_and_evidence_bytes": True,
        "user_answers_are_not_evidence": True,
        "user_answers_are_not_owner_approval": True,
    })
    builder_calls = []
    validator_calls = []
    planner_calls = []

    def answer_builder(**kwargs):
        builder_calls.append(kwargs)
        return {
            "status": "READY",
            "schema": "pipeline.user_answer_context",
            "schema_version": 1,
            "project_id": kwargs["project_id"],
            "run_id": kwargs["project_run_id"],
            "target_id": kwargs["target_id"],
            "parent_planning_input_digest": kwargs["planning_input_sha256"],
            "dependency_fingerprints": {},
            "records": [record],
            "diagnostics": [],
            "blockers": [],
        }

    def answer_validator(*, user_answer_context, planning_input, target_id=None):
        validator_calls.append((planning_input["project"]["project_run_id"], target_id))
        return {
            "status": user_answer_context["status"],
            "records": list(user_answer_context["records"]),
        }

    def planner(planning_input, *, target_id=None, user_answer_context=None):
        planner_calls.append(user_answer_context)
        if user_answer_context is None:
            return {
                "status": "BLOCKED",
                "evidence_gaps": [{
                    "code": "MODEL_CONSTRUCTION_INPUT_MISSING",
                    "field_path": "model_recipe.example.required_field",
                }],
                "implementation_gaps": [],
                "decision_proposals": [],
                "owner_decision_requirements": [],
                "rejected_capabilities": [],
            }
        return {
            "status": "READY",
            "evidence_gaps": [],
            "implementation_gaps": [],
            "decision_proposals": [],
            "owner_decision_requirements": [],
            "rejected_capabilities": [],
        }

    intake = ProjectInputIntake(
        tmp_path / "workflow.sqlite",
        tmp_path / "project-runs",
        project_root=tmp_path,
        project_profile_resolver=_profile_resolver,
        workflow_plan_adapter=_workflow_plan_adapter,
        information_gap_loop=loop,
        context_store=object(),
        user_answer_context_builder=answer_builder,
        user_answer_context_validator=answer_validator,
        planner=planner,
    )
    with intake:
        first = intake.intake_structure(
            source, project_id="answer-resume-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        assert first["planning"]["next_step_status"] == "WAITING_FOR_NEXT_STEP_INPUT"
        manifest_before = (tmp_path / "project-runs" / first["project_run_id"] / "manifest.json").read_bytes()
        planning_input_path = tmp_path / "project-runs" / first["project_run_id"] / "planning_input.json"
        planning_input = json.loads(planning_input_path.read_text(encoding="utf-8"))
        planning_input_sha = hashlib.sha256(json.dumps(
            planning_input, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()

        # Bind the synthetic replan request to this exact canonical planning input.
        loop.replan_payload["planning_input_sha256"] = planning_input_sha
        persisted_policy = json.loads((tmp_path / "project-runs" / first["project_run_id"] / "next_step_policy_result.json").read_text(encoding="utf-8"))
        resumed = intake.resume(
            first["project_run_id"],
            data_analysis_api=api,
            data_analysis_project_root=data_root,
        )
        assert resumed["planning"]["next_step_status"] == "READY_TO_EXECUTE_NEXT_STEP"
        assert resumed["planning"]["user_answer_context_status"] == "READY"
        assert resumed["planning"]["user_answer_record_ids"] == ["ctx-answer-001"]
        assert len(builder_calls) == 1
        assert len(loop.replan_calls) == 1
        assert loop.replan_calls[0]["planner_result"] == persisted_policy["scoped_planner_result"]
        assert validator_calls == [(first["project_run_id"], first["target_id"])]
        assert len(planner_calls) == 2
        assert planner_calls[1]["records"][0]["record_id"] == "ctx-answer-001"
        assert (tmp_path / "project-runs" / first["project_run_id"] / "manifest.json").read_bytes() == manifest_before
        receipt_bytes = (tmp_path / "project-runs" / first["project_run_id"] / "source_intake_receipt.json").read_text(encoding="utf-8")
        assert "original_answer" not in receipt_bytes
        assert "normalized_value" not in receipt_bytes


def test_resume_rejects_receipt_from_a_different_project_run(tmp_path):
    source = tmp_path / "cross-run.extxyz"
    source.write_text("1\nfixture\nX 0 0 0\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)
    with _service(tmp_path) as intake:
        receipt = intake.intake_structure(
            source, project_id="cross-run-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        receipt_path = tmp_path / "project-runs" / receipt["project_run_id"] / "source_intake_receipt.json"
        tampered = json.loads(receipt_path.read_text(encoding="utf-8"))
        tampered["project_run_id"] = "project-from-another-run"
        receipt_path.write_text(json.dumps(tampered), encoding="utf-8")
        with pytest.raises(ProjectInputIntakeError, match="receipt Project/Run identity"):
            intake.resume(
                receipt["project_run_id"],
                data_analysis_api=api,
                data_analysis_project_root=data_root,
            )


def test_full_workflow_does_not_claim_ready_without_a_complete_typed_plan_adapter(tmp_path, monkeypatch):
    _install_fake_next_step_policy(monkeypatch)
    source = tmp_path / "full-workflow.extxyz"
    source.write_text("1\nfixture\nX 0 0 0\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)

    def gap_free_planner(planning_input, *, target_id=None):
        return {
            "status": "READY",
            "evidence_gaps": [],
            "implementation_gaps": [],
            "owner_decision_requirements": [],
            "decision_proposals": [],
            "rejected_capabilities": [],
        }

    with ProjectInputIntake(
        tmp_path / "workflow.sqlite",
        tmp_path / "project-runs",
        project_root=tmp_path,
        project_profile_resolver=_profile_resolver,
        request_mode="FULL_WORKFLOW",
        planner=gap_free_planner,
        # No complete WorkflowPlan / RunStageState adapter is supplied.
    ) as intake:
        receipt = intake.intake_structure(
            source, project_id="full-workflow-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        assert receipt["planning"]["planner_status"] == "READY"
        assert receipt["planning"]["next_step_policy_status"] == "UNAVAILABLE"
        assert receipt["planning"]["next_step_status"] == "BLOCKED_POLICY_UNAVAILABLE"
        assert receipt["planning"]["blockers"][0]["code"] == "FULL_WORKFLOW_PLAN_ADAPTER_REQUIRED"
        assert receipt["builder_invocations"] == 0
        assert receipt["workflow_created"] is False
        assert receipt["execution_authorized"] is False


def test_stale_information_gap_replan_blocks_frontier_even_when_prior_plan_was_actionable(tmp_path, monkeypatch):
    _install_fake_next_step_policy(monkeypatch)
    source = tmp_path / "stale-answer.extxyz"
    source.write_text("1\nfixture\nX 0 0 0\n", encoding="utf-8")
    api, data_root = _data_analysis(tmp_path)
    loop = FakeInformationGapLoop(replan_payload={
        "status": "STALE_INPUT",
        "replan_status": "REPLAN_REQUIRES_REEVALUATION",
        "reason": "Planning Input digest changed after the question was created.",
    })

    def planner(planning_input, *, target_id=None):
        return {
            "status": "BLOCKED",
            "evidence_gaps": [{
                "code": "MODEL_CONSTRUCTION_INPUT_MISSING",
                "field_path": "model_recipe.example.required_field",
            }],
            "implementation_gaps": [],
            "owner_decision_requirements": [],
            "decision_proposals": [],
            "rejected_capabilities": [],
        }

    with ProjectInputIntake(
        tmp_path / "workflow.sqlite",
        tmp_path / "project-runs",
        project_root=tmp_path,
        project_profile_resolver=_profile_resolver,
        workflow_plan_adapter=_workflow_plan_adapter,
        information_gap_loop=loop,
        planner=planner,
    ) as intake:
        first = intake.intake_structure(
            source, project_id="stale-answer-project",
            data_analysis_api=api, data_analysis_project_root=data_root,
        )
        assert first["planning"]["next_step_status"] == "WAITING_FOR_NEXT_STEP_INPUT"

        resumed = intake.resume(
            first["project_run_id"],
            data_analysis_api=api,
            data_analysis_project_root=data_root,
        )
        assert resumed["project_run_id"] == first["project_run_id"]
        assert resumed["planning"]["user_answer_context_status"] == "STALE_INPUT"
        assert resumed["planning"]["next_step_status"] == "BLOCKED_TECHNICAL"
        assert any(
            item["code"] == "USER_ANSWER_REPLAN_STALE"
            for item in resumed["planning"]["blockers"]
        )
