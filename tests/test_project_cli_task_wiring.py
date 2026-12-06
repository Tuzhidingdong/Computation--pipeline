from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pipeline_contracts.cli as cli
import pipeline_contracts.project_pipeline as project_pipeline
import pipeline_contracts.integrations.data_analysis as data_analysis_integration


class FakeProjectPipeline:
    last_instance = None

    def __init__(self, state_db, output_root):
        self.state_db = state_db
        self.output_root = output_root
        self.calls = []
        FakeProjectPipeline.last_instance = self

    def _run_root(self, project_run_id):
        return Path(self.output_root) / project_run_id

    def check_dedup(self, project_run_id, **kwargs):
        self.calls.append(("check_dedup", project_run_id, kwargs))
        return {
            "status": "REUSABLE_HIT",
            "results": [{"task_id": "geo-1", "matched_artifact_ids": ["ART-OUT"]}],
            "submission_authorized": False,
        }

    def deliver_final_report(self, project_run_id, **kwargs):
        self.calls.append(("deliver_final_report", project_run_id, kwargs))
        return {
            "status": "BLOCKED_WAITING_FOR_SUBTASKS",
            "missing_subtasks": [{"task_id": "geo-1", "status": "PENDING"}],
        }

    def review_evidence_mention_only(self, project_run_id, **kwargs):
        self.calls.append(("review_evidence_mention_only", project_run_id, kwargs))
        return {"status": "MENTION_ONLY_OWNER_REVIEW_RECORDED"}

    def close(self):
        self.calls.append(("close",))


def _fake_data_analysis(**kwargs):
    _fake_data_analysis.last_kwargs = kwargs
    return {
        "data_analysis_api": object(),
        "data_analysis_project_root": Path(kwargs["data_analysis_project_root"]),
    }


def test_project_check_dedup_cli_wires_exact_roots_and_task_filter(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(project_pipeline, "ProjectPipeline", FakeProjectPipeline)
    monkeypatch.setattr(data_analysis_integration, "build_data_analysis_integration", _fake_data_analysis)
    source_root = tmp_path / "data-analysis-source"
    project_root = tmp_path / "data-analysis-project"
    source_root.mkdir()
    project_root.mkdir()

    exit_code = cli.main([
        "project", "check-dedup", "project-run-1",
        "--state-db", str(tmp_path / "state.sqlite"),
        "--output-root", str(tmp_path / "runs"),
        "--data-analysis-source-root", str(source_root),
        "--data-analysis-project-root", str(project_root),
        "--task-id", "geo-1",
    ])

    assert exit_code == 0
    call = FakeProjectPipeline.last_instance.calls[0]
    assert call[0:2] == ("check_dedup", "project-run-1")
    assert call[2]["task_id"] == "geo-1"
    assert call[2]["data_analysis_project_root"] == project_root
    assert _fake_data_analysis.last_kwargs["source_root"] == str(source_root)
    assert json.loads(capsys.readouterr().out)["status"] == "REUSABLE_HIT"


def test_project_deliver_final_report_cli_exposes_partial_flag_and_blocked_exit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(project_pipeline, "ProjectPipeline", FakeProjectPipeline)
    monkeypatch.setattr(data_analysis_integration, "build_data_analysis_integration", _fake_data_analysis)
    source_root = tmp_path / "data-analysis-source"
    project_root = tmp_path / "data-analysis-project"
    source_root.mkdir()
    project_root.mkdir()

    exit_code = cli.main([
        "project", "deliver-final-report", "project-run-2",
        "--state-db", str(tmp_path / "state.sqlite"),
        "--output-root", str(tmp_path / "runs"),
        "--data-analysis-source-root", str(source_root),
        "--data-analysis-project-root", str(project_root),
        "--force-partial-report",
    ])

    assert exit_code == 2
    call = FakeProjectPipeline.last_instance.calls[0]
    assert call[0:2] == ("deliver_final_report", "project-run-2")
    assert call[2]["force_partial_report"] is True
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "BLOCKED_WAITING_FOR_SUBTASKS"
    assert cli._project_result_exit_code(payload) == 2


def test_project_evidence_mention_review_cli_requires_explicit_owner_authorizer(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(project_pipeline, "ProjectPipeline", FakeProjectPipeline)
    captured = {}

    def fake_factory(spec, **kwargs):
        captured["spec"] = spec
        captured["factory_options"] = kwargs.get("factory_options")
        captured["required_keys"] = kwargs.get("required_keys")
        return {"owner_authorizer": lambda **_values: {"authorized": True}}

    monkeypatch.setattr(project_pipeline, "load_integration_factory", fake_factory)
    exit_code = cli.main([
        "project", "review-evidence-mention-only", "project-run-3",
        "--state-db", str(tmp_path / "state.sqlite"),
        "--output-root", str(tmp_path / "runs"),
        "--target-id", "SYNTHETIC_TEST-target",
        "--item-id", "SYNTHETIC_TEST-review-item-1",
        "--item-id", "SYNTHETIC_TEST-review-item-2",
        "--disposition", "approve",
        "--owner-identity", "SYNTHETIC_TEST owner",
        "--owner-authority", "PROJECT_OWNER",
        "--authorization-ref", "SYNTHETIC_TEST authorization request",
        "--rationale", "SYNTHETIC_TEST exact selected-target review",
        "--integration-factory", "synthetic.factory:build",
        "--confirm-owner-decision",
    ])
    assert exit_code == 0
    call = FakeProjectPipeline.last_instance.calls[0]
    assert call[0:2] == ("review_evidence_mention_only", "project-run-3")
    assert call[2]["target_id"] == "SYNTHETIC_TEST-target"
    assert call[2]["item_ids"] == [
        "SYNTHETIC_TEST-review-item-1",
        "SYNTHETIC_TEST-review-item-2",
    ]
    assert call[2]["disposition"] == "APPROVE"
    assert call[2]["owner_authorizer"] is not None
    assert captured["spec"] == "synthetic.factory:build"
    assert captured["factory_options"]["confirm_owner_decision"] is True
    assert captured["required_keys"] == ("owner_authorizer",)
    assert json.loads(capsys.readouterr().out)["status"] == "MENTION_ONLY_OWNER_REVIEW_RECORDED"


def test_finite_cluster_full_lifecycle_cli_routes_all_approval_stages_in_order(tmp_path, monkeypatch, capsys):
    """Exercise the public CLI sequence from resolved Run creation through Plan freeze."""
    events = []

    class LifecyclePipeline:
        def __init__(self, state_db, output_root):
            self.output_root = Path(output_root)
            self.events = events

        def _run_root(self, run_id):
            return self.output_root / run_id

        def start_from_resolved_manifest(self, *args, **kwargs):
            events.append("start-resolved")
            return {"status": "RUNNING", "project_run_id": "SYNTHETIC_TEST-finite-cluster-run"}

        def select_structure_targets(self, run_id, **kwargs):
            events.append("select-structures")
            assert run_id == "SYNTHETIC_TEST-finite-cluster-run"
            assert kwargs["mode"] == "all"
            return {"status": "SELECTED", "builder_invoked": False}

        def submit_owner_scientific_decision(self, run_id, **kwargs):
            events.append("submit-owner-decision")
            assert run_id == "SYNTHETIC_TEST-finite-cluster-run"
            assert kwargs["decision_key"] == "model_recipe.model_type"
            assert kwargs["decision_value"] == "FINITE_CLUSTER"
            return {"status": "OWNER_DECISION_RECORDED", "builder_invoked": False}

        def build_manifest_evidence_review(self, run_id):
            events.append("evidence-review")
            return {"status": "EVIDENCE_REVIEW_BLOCKED", "package": {
                "target_scope": {"selected_target_id": "SYNTHETIC_TEST-target"},
            }}

        def review_evidence_mention_only(self, run_id, **kwargs):
            events.append("review-evidence-mention-only")
            assert kwargs["target_id"] == "SYNTHETIC_TEST-target"
            assert kwargs["item_ids"] == ["SYNTHETIC_TEST-mention-item"]
            assert kwargs["disposition"] == "APPROVE"
            return {"status": "MENTION_ONLY_OWNER_REVIEW_RECORDED"}

        def generate_models(self, run_id, model_config, **kwargs):
            events.append("generate-models")
            assert model_config is None
            assert kwargs["data_analysis_api"] is not None
            return {
                "status": "READY_FOR_REVIEW",
                "builder_invoked": True,
                "candidate_results": [{"candidate_id": "SYNTHETIC_TEST-built-candidate"}],
            }

        def approve_model(self, run_id, **kwargs):
            events.append("approve-model")
            assert kwargs["candidate_id"] == "SYNTHETIC_TEST-built-candidate"
            assert kwargs["approver"] == "SYNTHETIC_TEST owner"
            assert kwargs["approved"] is True
            return {"status": "APPROVED", "builder_invoked": False}

        def freeze_calculation_plan(self, run_id, plan):
            events.append("freeze-plan")
            assert plan["schema_version"] == "1.0.0"
            return {"status": "FROZEN", "calculation_plan_sha256": "a" * 64}

        def close(self):
            pass

    monkeypatch.setattr(project_pipeline, "ProjectPipeline", LifecyclePipeline)

    def fake_factory(spec, **kwargs):
        events.append("owner-authorizer-factory" if kwargs.get("required_keys") == ("owner_authorizer",) else "model-integration-factory")
        return {
            "owner_authorizer": lambda **_values: {"authorized": True},
            "data_analysis_api": object(),
            "data_analysis_project_root": tmp_path / "data-analysis",
        }

    monkeypatch.setattr(project_pipeline, "load_integration_factory", fake_factory)
    state_db = tmp_path / "state.sqlite"
    state_db.write_bytes(b"SYNTHETIC_TEST placeholder for the pre-existing project database")
    output_root = tmp_path / "runs"
    output_root.mkdir()
    data_root = tmp_path / "data-analysis"
    data_root.mkdir()

    parent = tmp_path / "parent.json"
    resolved = tmp_path / "resolved.json"
    profile = tmp_path / "profile.json"
    docx = tmp_path / "source.docx"
    plan = tmp_path / "calculation-plan.json"
    for path, payload in (
        (parent, {"schema_version": "1.0.0", "project": {"project_id": "SYNTHETIC_TEST"}}),
        (resolved, {"schema_version": "1.0.0", "project": {"project_id": "SYNTHETIC_TEST"}}),
        (profile, {"project_id": "SYNTHETIC_TEST"}),
        (plan, {"schema_version": "1.0.0", "project_run_id": "SYNTHETIC_TEST-finite-cluster-run"}),
    ):
        path.write_text(json.dumps(payload), encoding="utf-8")
    docx.write_bytes(b"SYNTHETIC_TEST Frozen DOCX")

    common = ["--state-db", str(state_db), "--output-root", str(output_root)]
    commands = [
        [
            "project", "start-resolved", str(resolved),
            "--parent-manifest-file", str(parent), "--docx-file", str(docx),
            "--project-id", "SYNTHETIC_TEST", "--project-profile", str(profile),
            *common,
        ],
        [
            "project", "select-structures", "SYNTHETIC_TEST-finite-cluster-run",
            "--mode", "all", "--selected-by", "SYNTHETIC_TEST owner",
            "--rationale", "SYNTHETIC_TEST exact target selection",
            "--expected-inventory-sha256", "b" * 64, "--confirm-selection", *common,
        ],
        [
            "project", "submit-owner-decision", "SYNTHETIC_TEST-finite-cluster-run",
            "--target-id", "SYNTHETIC_TEST-target",
            "--decision-key", "model_recipe.model_type",
            "--decision-value-json", '"FINITE_CLUSTER"',
            "--owner-identity", "SYNTHETIC_TEST owner",
            "--owner-authority", "PROJECT_OWNER",
            "--authorization-ref", "SYNTHETIC_TEST authorization",
            "--rationale", "SYNTHETIC_TEST exact model-family decision",
            "--integration-factory", "synthetic.factory:build", "--confirm-owner-decision",
            *common,
        ],
        ["project", "evidence-review", "SYNTHETIC_TEST-finite-cluster-run", *common],
        [
            "project", "review-evidence-mention-only", "SYNTHETIC_TEST-finite-cluster-run",
            "--target-id", "SYNTHETIC_TEST-target", "--item-id", "SYNTHETIC_TEST-mention-item",
            "--disposition", "approve", "--owner-identity", "SYNTHETIC_TEST owner",
            "--owner-authority", "PROJECT_OWNER", "--authorization-ref", "SYNTHETIC_TEST review authorization",
            "--rationale", "SYNTHETIC_TEST exact mention_only review",
            "--integration-factory", "synthetic.factory:build", "--confirm-owner-decision",
            *common,
        ],
        [
            "project", "generate-models", "SYNTHETIC_TEST-finite-cluster-run",
            "--integration-factory", "synthetic.factory:build",
            "--data-analysis-source-root", str(data_root),
            "--data-analysis-project-root", str(data_root), *common,
        ],
        [
            "project", "approve", "SYNTHETIC_TEST-finite-cluster-run",
            "--candidate-id", "SYNTHETIC_TEST-built-candidate",
            "--approver", "SYNTHETIC_TEST owner", "--approve",
            "--rationale", "SYNTHETIC_TEST explicit post-generation model approval",
            *common,
        ],
        [
            "project", "freeze-plan", "SYNTHETIC_TEST-finite-cluster-run",
            str(plan), *common,
        ],
    ]
    for command in commands:
        expected_exit = 2 if command[1] == "evidence-review" else 0
        assert cli.main(command) == expected_exit, capsys.readouterr().out
        capsys.readouterr()

    assert [item for item in events if item in {
        "start-resolved", "select-structures", "submit-owner-decision",
        "evidence-review", "review-evidence-mention-only", "generate-models", "approve-model", "freeze-plan",
    }] == [
        "start-resolved", "select-structures", "submit-owner-decision",
        "evidence-review", "review-evidence-mention-only", "generate-models", "approve-model", "freeze-plan",
    ]
    assert events.index("owner-authorizer-factory") < events.index("submit-owner-decision")
    assert events.index("owner-authorizer-factory") < events.index("review-evidence-mention-only")
    assert events.index("review-evidence-mention-only") < events.index("generate-models")
    assert events.index("generate-models") < events.index("approve-model")
    assert events.index("approve-model") < events.index("freeze-plan")


def test_project_final_report_blocking_is_nonzero_without_force_flag():
    assert cli._project_result_exit_code({"status": "BLOCKED_WAITING_FOR_SUBTASKS"}) == 2
