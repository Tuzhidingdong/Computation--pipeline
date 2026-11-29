import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from pipeline_contracts.md_postprocessing import run_existing_md_analysis
from pipeline_contracts.models import ArtifactRef, TaskStatus
from pipeline_contracts.runner import PipelineRunner, PipelineTaskManifest
from pipeline_contracts.md_postprocessing import RealMDDataAnalysisAdapter
from pipeline_contracts.workflow import WorkflowStore


def _sha(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


class FakeMDDataAnalysisAPI:
    """Synthetic dispatcher/Artifact API; no MD algorithm or scientific result is implemented."""

    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.paths = {}
        self.calls = []
        self.operation_status = "implemented"
        self.required_metadata = ("pbc", "cell", "units", "topology")
        self.output_id = "ART-MD-SUMMARY-001"
        self.operation_version = "1.0.0"
        self.source_id = "ART-CP2K-TRAJECTORY-001"

    def resolve_artifact_path(self, project_root, artifact_id):
        self.calls.append(("resolve_artifact_path", artifact_id))
        if artifact_id not in self.paths:
            raise FileNotFoundError(f"registered Artifact record not found: {artifact_id}")
        path = self.paths[artifact_id].resolve(strict=True)
        path.relative_to(Path(project_root).resolve())
        return path

    def list_md_operations(self):
        self.calls.append(("list_md_operations",))
        return [{
            "operation_id": "md.rdf",
            "status": self.operation_status,
            "operation_version": self.operation_version,
            "required_metadata": list(self.required_metadata),
        }]

    def md_capabilities(self, format_id=None):
        self.calls.append(("md_capabilities", format_id))
        return {
            "format_id": format_id,
            "supported": True,
            "available": True,
            "required_metadata": [],
            "implementation": "synthetic test double only",
        }

    def run_md_operation(self, operation_id, **parameters):
        self.calls.append(("run_md_operation", operation_id, parameters))
        source_items = parameters["input_artifacts"]
        source_ids = [item["artifact_id"] for item in source_items]
        source_hashes = {item["artifact_id"]: item["sha256"] for item in source_items}
        metadata = parameters["metadata"]
        supplied_parameters = parameters["parameters"]

        derived = self.project_root / "data" / "derived"
        derived.mkdir(parents=True, exist_ok=True)
        output_path = derived / "synthetic-md-output.json"
        output_path.write_text(
            json.dumps({"fixture": "synthetic", "operation_id": operation_id}),
            encoding="utf-8",
        )
        output_hash = _sha(output_path)
        self.paths[self.output_id] = output_path
        output_artifacts = [{
            "artifact_id": self.output_id,
            "sha256": output_hash,
            "format_id": "synthetic_md_summary",
            "role": "analysis_output",
        }]
        run = {
            "analysis_run_id": "RUN-MD-SYNTHETIC-001",
            "operation_id": operation_id,
            "operation_version": self.operation_version,
            "input_artifact_ids": source_ids,
            "input_hashes": source_hashes,
            "output_artifact_ids": [self.output_id],
            "output_hashes": {self.output_id: output_hash},
            "parameters": supplied_parameters,
            "software": {"Synthetic-test-double": "0"},
            "units": metadata.get("units"),
            "md_provenance": {"source_metadata": metadata},
            "qc_status": "not_assessed",
        }
        return {
            "status": "completed",
            "operation_id": operation_id,
            "operation_version": self.operation_version,
            "result": {"synthetic_fixture": True},
            "output_artifacts": output_artifacts,
            "analysis_run_id": run["analysis_run_id"],
            "analysis_run_record": run,
            "evidence_package": {
                "evidence_package_id": "EV-MD-SYNTHETIC-001",
                "analysis_run_id": run["analysis_run_id"],
                "source_artifact_ids": source_ids,
            },
            "warnings": [],
            "library_versions": {"Synthetic-test-double": "0"},
        }


class MDPostProcessingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        source = self.root / "data" / "original_received" / "trajectory.xyz"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("2\nsynthetic frame\nH 0 0 0\nH 0 0 0.7\n", encoding="utf-8")
        self.source = source
        self.api = FakeMDDataAnalysisAPI(self.root)
        self.api.paths[self.api.source_id] = source
        self.store = WorkflowStore(self.root / ".pipeline" / "workflow.sqlite")
        self.addCleanup(self.store.close)
        self.input_artifacts = [{
            "artifact_id": self.api.source_id,
            "format_id": "synthetic_cp2k_md_xyz",
        }]
        self.metadata = {
            "pbc": [True, True, True],
            "cell": [[10.0, 0.0, 0.0], [0.0, 10.0, 0.0], [0.0, 0.0, 10.0]],
            "units": {"length": "angstrom", "time": "ps"},
            "topology": {"atom_count": 2, "atom_order": "source trajectory order"},
        }

    def _run(self, *, metadata=None):
        return run_existing_md_analysis(
            self.store,
            self.root,
            operation_id="md.rdf",
            input_artifacts=self.input_artifacts,
            parameters={"selection": "all", "bins": 100},
            metadata=self.metadata if metadata is None else metadata,
            api=self.api,
        )

    def _pipeline_result(self, report):
        task = report["tasks"][0]
        return json.loads(task["result_json"])["pipeline_result"]

    def test_success_preserves_artifact_hashes_analysis_run_and_evidence(self):
        report = self._run()
        self.assertEqual(report["status"], "COMPLETED")
        result = self._pipeline_result(report)
        self.assertEqual(result["analysis_run_id"], "RUN-MD-SYNTHETIC-001")
        self.assertEqual(
            [item["artifact_id"] for item in result["output_artifacts"]],
            [self.api.output_id],
        )
        outcome = result["analysis_outcome"]
        self.assertEqual(outcome["analysis_run_record"]["input_hashes"][self.api.source_id], _sha(self.source))
        self.assertEqual(outcome["evidence_package"]["evidence_package_id"], "EV-MD-SYNTHETIC-001")
        evidence_ref = outcome["evidence_refs"][0]
        self.assertEqual(
            evidence_ref["source_artifact_ids"],
            [self.api.source_id, self.api.output_id],
        )
        self.assertEqual(
            evidence_ref["source_hashes"][self.api.source_id],
            _sha(self.source),
        )
        self.assertEqual(
            evidence_ref["source_hashes"][self.api.output_id],
            _sha(self.api.paths[self.api.output_id]),
        )
        dispatcher_call = next(item for item in self.api.calls if item[0] == "run_md_operation")
        self.assertEqual(dispatcher_call[1], "md.rdf")
        self.assertEqual(dispatcher_call[2]["input_artifacts"][0]["artifact_id"], self.api.source_id)
        self.assertEqual(dispatcher_call[2]["input_artifacts"][0]["sha256"], _sha(self.source))
        self.assertEqual(dispatcher_call[2]["metadata"], self.metadata)
        self.assertIsNone(dispatcher_call[2]["upstream_job_reference"])
        self.assertEqual(result["execution_mode"], "real")

    def test_missing_or_unregistered_artifact_blocks_before_dispatch(self):
        self.api.paths.pop(self.api.source_id)
        report = self._run()
        self.assertEqual(report["status"], "FAILED")
        self.assertFalse(any(call[0] == "run_md_operation" for call in self.api.calls))
        self.assertIn("registered Artifact record not found", str(report["tasks"][0]["result_json"]))

    def test_sha_mismatch_blocks_before_dispatch(self):
        manifest = PipelineTaskManifest(
            task_id="md-sha-mismatch",
            project_root=self.root,
            input_artifact_ids=(self.api.source_id,),
            operation="md.rdf",
            input_artifact_hashes={self.api.source_id: "0" * 64},
            input_artifact_formats={self.api.source_id: "synthetic_cp2k_md_xyz"},
            structure_metadata=self.metadata,
        )
        result = PipelineRunner(
            data_analysis_adapter=RealMDDataAnalysisAdapter(self.root, api=self.api)
        ).run(manifest)
        self.assertEqual(result.status, TaskStatus.FAILED)
        self.assertFalse(any(call[0] == "run_md_operation" for call in self.api.calls))

    def test_unavailable_operation_is_explicit_and_never_uses_mock(self):
        self.api.operation_status = "candidate"
        report = self._run()
        self.assertEqual(report["status"], "UNAVAILABLE")
        self.assertFalse(any(call[0] == "run_md_operation" for call in self.api.calls))
        self.assertIn("MD_IMPLEMENTATION_GAP", str(report["tasks"][0]["result_json"]))
        self.assertEqual(report["execution_mode"], "real")

    def test_missing_pbc_cell_units_or_topology_is_a_typed_blocker(self):
        incomplete = {"source_note": "intentionally incomplete synthetic metadata"}
        report = self._run(metadata=incomplete)
        self.assertEqual(report["status"], "BLOCKED")
        task_payload = json.loads(report["tasks"][0]["result_json"])
        message = task_payload["pipeline_result"]["error"]
        for required in ("pbc", "cell", "units", "topology"):
            self.assertIn(required, message)
        self.assertFalse(any(call[0] == "run_md_operation" for call in self.api.calls))

    def test_identical_repeat_reuses_workflow_and_does_not_dispatch_twice(self):
        first = self._run()
        dispatch_count = sum(call[0] == "run_md_operation" for call in self.api.calls)
        second = self._run()
        self.assertEqual(first["workflow_run_id"], second["workflow_run_id"])
        self.assertTrue(second["reused_existing_run"])
        self.assertEqual(sum(call[0] == "run_md_operation" for call in self.api.calls), dispatch_count)
        self.assertEqual(dispatch_count, 1)


if __name__ == "__main__":
    unittest.main()
