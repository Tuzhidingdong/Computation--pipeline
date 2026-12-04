from __future__ import annotations

from dataclasses import dataclass

from pipeline_contracts.workflow import (
    ExecutionResult,
    WorkflowController,
    WorkflowStore,
)


@dataclass
class _Plan:
    plan_id: str = "retained-evidence-plan"
    sha256: str = "a" * 64
    metadata: dict | None = None

    def as_dict(self):
        return {"plan_id": self.plan_id, "metadata": self.metadata or {}}


class _EnergyAdapter:
    execution_mode = "real"

    def preflight(self, task):
        return {"ready": True}

    def execute(self, task, existing_job_id=None, **kwargs):
        return ExecutionResult(
            status="COMPLETED",
            job_id="job-1",
            scheduler_state="COMPLETED",
            application_exit_code=0,
            output_artifacts=({
                "artifact_id": "ART-CP2K-OUT",
                "sha256": "b" * 64,
                "kind": "cp2k_output",
            },),
            qc={"cst": {
                "program_normal_termination": True,
                "scf_converged": True,
            }},
            execution_mode="real",
        )

    def analyze(self, task, artifacts):
        assert artifacts[0]["artifact_id"] == "ART-CP2K-OUT"
        return ExecutionResult(
            status="COMPLETED",
            output_artifacts=({
                "artifact_id": "ART-ANALYSIS",
                "sha256": "c" * 64,
                "kind": "analysis_derived",
            },),
            analysis_run_id="analysis-run-1",
            evidence_package_id="evidence-1",
            qc={"qc_status": "PASSED"},
            execution_mode="real",
        )


def test_energy_postprocess_retains_source_and_derived_artifact_refs(tmp_path):
    store = WorkflowStore(tmp_path / "workflow.sqlite")
    try:
        plan = _Plan(metadata={})
        run_id = store.create_run(plan, "real")
        store.add_task(run_id, {
            "task_id": "energy-1",
            "stage_id": "energy-1",
            "operation": "cp2k.energy",
            "dependencies": [],
            "parameters": {},
        })
        controller = WorkflowController(store, _EnergyAdapter())

        status = controller.run(run_id, plan)
        stored = store.task(run_id, "energy-1")
        import json
        result = json.loads(stored["result_json"])

        assert status == "COMPLETED"
        assert stored["status"] == "COMPLETED"
        assert result["analysis_run_id"] == "analysis-run-1"
        assert result["qc"]["qc_status"] == "PASSED"
        assert result["qc"]["cst"]["scf_converged"] is True
        assert result["output_artifacts"][0]["artifact_id"] == "ART-ANALYSIS"
        assert result["analysis_derived_artifacts"][0]["artifact_id"] == "ART-ANALYSIS"
        assert result["execution_output_artifacts"][0]["artifact_id"] == "ART-CP2K-OUT"
    finally:
        store.close()
