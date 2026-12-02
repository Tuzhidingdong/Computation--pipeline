"""Contract tests for versioned, source-neutral ProjectAdapter dispatch."""
from __future__ import annotations

from pathlib import Path

import pytest

from pipeline_contracts.plan_compiler.compiler import CompilationResult
from pipeline_contracts.project_adapters import (
    ProjectAdapterCompatibilityError,
    ProjectAdapterNotFoundError,
    ProjectAdapterRegistry,
    ProjectAdapter,
    register_project_adapter,
    get_project_adapter,
    DEFAULT_PROJECT_ADAPTER_REGISTRY,
)
from pipeline_contracts.project_pipeline import ProjectPipeline


SYNTHETIC_ID = "synthetic_test_project"


class SyntheticProjectAdapter:
    adapter_id = SYNTHETIC_ID
    version = "0.1.0"
    api_version = "1.0.0"
    capabilities = {
        "document_compiler": "1.0.0",
        "review_package_builder": "1.0.0",
    }

    def __init__(self):
        self.review_calls = []

    def build_review_package(self, candidates, output_dir, *, preview_renderer=None):
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        payload = {
            "review_status": "AWAITING_USER_REVIEW",
            "candidate_ids": [item["candidate_id"] for item in candidates],
            "adapter_id": self.adapter_id,
            "preview_renderer_provided": callable(preview_renderer),
        }
        target = output / "synthetic_review_package.json"
        target.write_text(__import__("json").dumps(payload, sort_keys=True), encoding="utf-8")
        self.review_calls.append(payload)
        return target

    def compile_document(self, source_path, *, plan_version=None):
        source = Path(source_path)
        return CompilationResult(
            manifest={
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST_PROJECT"},
                "diagnostics": [],
                "compilation_status": "NEEDS_REVIEW",
            },
            calculation_plan=None,
            diagnostics=(),
        )


def test_non_corr_project_adapter_uses_the_same_project_pipeline_lifecycle(tmp_path):
    adapter = SyntheticProjectAdapter()
    source = tmp_path / "synthetic-input.bin"
    source.write_bytes(b"SYNTHETIC_TEST source bytes")
    register_project_adapter(adapter)
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        result = pipeline.start_docx(
            source,
            project_id="SYNTHETIC_TEST_PROJECT",
            compiler=SYNTHETIC_ID,
        )
        run_id = result["project_run_id"]
        manifest = pipeline.lifecycle.manifest(run_id)
        ingest = pipeline.lifecycle.stage(run_id, "DOCX_INGEST")
        compile_stage = pipeline.lifecycle.stage(run_id, "PLAN_COMPILE")
        evidence_review = pipeline.lifecycle.stage(run_id, "EVIDENCE_REVIEW")

        assert manifest["project"]["project_adapter"] == {
            "id": SYNTHETIC_ID, "version": "0.1.0", "api_version": "1.0.0",
        }
        assert ingest["outputs"]["project_adapter_id"] == SYNTHETIC_ID
        assert ingest["outputs"]["project_adapter_version"] == "0.1.0"
        assert ingest["status"] == "COMPLETED"
        assert compile_stage["status"] == "COMPLETED"
        assert evidence_review["status"] == "RUNNING"
        assert pipeline.lifecycle.stage(run_id, "MODEL_APPROVAL")["status"] == "PENDING"
        assert pipeline.store._db.execute(
            "SELECT COUNT(*) AS n FROM model_approval_records"
        ).fetchone()["n"] == 0
        assert pipeline.store._db.execute(
            "SELECT COUNT(*) AS n FROM workflow_runs"
        ).fetchone()["n"] == 0
    finally:
        pipeline.close()
        DEFAULT_PROJECT_ADAPTER_REGISTRY.unregister(SYNTHETIC_ID)


def test_non_corr_review_package_capability_is_resolved_from_the_exact_project_run(tmp_path):
    adapter = SyntheticProjectAdapter()
    source = tmp_path / "synthetic-review-input.bin"
    source.write_bytes(b"SYNTHETIC_TEST source bytes")
    register_project_adapter(adapter)
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        result = pipeline.start_docx(
            source,
            project_id="SYNTHETIC_TEST_PROJECT",
            compiler=SYNTHETIC_ID,
        )
        run_id = result["project_run_id"]
        resolved = pipeline._project_adapter_for_run(
            run_id,
            required_capabilities=("review_package_builder",),
        )
        assert resolved is adapter
        review_path = resolved.build_review_package(
            [{"candidate_id": "SYNTHETIC_TEST-candidate"}],
            tmp_path / "review-package",
            preview_renderer=None,
        )
        package = __import__("json").loads(Path(review_path).read_text(encoding="utf-8"))
        assert package["review_status"] == "AWAITING_USER_REVIEW"
        assert package["adapter_id"] == SYNTHETIC_ID
        assert package["candidate_ids"] == ["SYNTHETIC_TEST-candidate"]
        assert len(adapter.review_calls) == 1
    finally:
        pipeline.close()
        DEFAULT_PROJECT_ADAPTER_REGISTRY.unregister(SYNTHETIC_ID)


def test_missing_adapter_and_capability_fail_closed(tmp_path):
    registry = ProjectAdapterRegistry(catalog_path=tmp_path / "missing-catalog.toml")
    with pytest.raises(ProjectAdapterNotFoundError, match="not registered"):
        registry.resolve("not_registered")

    adapter = SyntheticProjectAdapter()
    registry.register(adapter)
    with pytest.raises(ProjectAdapterCompatibilityError, match="lacks compatible capability"):
        registry.resolve(SYNTHETIC_ID, required_capabilities=("model_spec_validation",))
    with pytest.raises(ProjectAdapterCompatibilityError, match="version mismatch"):
        registry.resolve(SYNTHETIC_ID, expected_version="9.9.9")


def test_incompatible_adapter_api_is_rejected_before_registration():
    class IncompatibleAdapter(SyntheticProjectAdapter):
        adapter_id = "synthetic_incompatible"
        api_version = "9.9.9"

    registry = ProjectAdapterRegistry()
    with pytest.raises(ProjectAdapterCompatibilityError, match="incompatible with core API"):
        registry.register(IncompatibleAdapter())


def test_core_project_pipeline_has_no_corr_specific_dependencies():
    source = (
        Path(__file__).resolve().parents[1]
        / "pipeline_contracts"
        / "project_pipeline.py"
    ).read_text(encoding="utf-8")
    assert "projects.corr_dft_v4_1" not in source
    assert "corr_dft_v4_1" not in source
    assert "projects/corr_dft_v4_1" not in source
    assert "WP1" not in source


def test_v41_adapter_is_loaded_from_the_versioned_catalog():
    adapter = get_project_adapter(
        "corr_dft_v4_1",
        required_capabilities=(
            "document_compiler", "owner_intake_compiler",
            "manifest_resolution_confirmation", "approval_record_integrity",
        ),
        expected_version="4.1.0",
    )
    assert isinstance(adapter, ProjectAdapter)
    assert adapter.adapter_id == "corr_dft_v4_1"
    assert adapter.api_version == "1.0.0"


def test_project_run_without_adapter_identity_is_blocked_from_project_stages(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = pipeline.lifecycle.create(
            "SYNTHETIC_TEST_PROJECT",
            {"schema_version": "1.0.0", "project": {"project_id": "SYNTHETIC_TEST_PROJECT"}},
        )
        with pytest.raises(RuntimeError, match="does not declare a ProjectAdapter"):
            pipeline._project_adapter_for_run(run_id, required_capabilities=("model_spec_validation",))
    finally:
        pipeline.close()


def test_run_rejects_missing_adapter_api_version_even_when_implementation_is_pinned(tmp_path):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        run_id = pipeline.lifecycle.create(
            "SYNTHETIC_TEST_PROJECT",
            {
                "schema_version": "1.0.0",
                "project": {
                    "project_id": "SYNTHETIC_TEST_PROJECT",
                    "project_adapter_id": "corr_dft_v4_1",
                    "project_adapter_version": "4.1.0",
                },
            },
        )
        with pytest.raises(RuntimeError, match="does not pin a compatible ProjectAdapter API version"):
            pipeline._project_adapter_for_run(run_id, required_capabilities=("model_spec_validation",))
    finally:
        pipeline.close()


def test_generic_compiler_can_use_an_explicit_project_adapter(tmp_path):
    adapter = SyntheticProjectAdapter()
    source = tmp_path / "generic-compiler-input.docx"
    source.write_bytes(b"SYNTHETIC_TEST source bytes")
    register_project_adapter(adapter)
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        compilation = CompilationResult(
            manifest={
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST_PROJECT"},
                "diagnostics": [],
                "compilation_status": "NEEDS_REVIEW",
            },
            calculation_plan=None,
            diagnostics=(),
        )
        result = pipeline.start_from_compilation(
            source,
            project_id="SYNTHETIC_TEST_PROJECT",
            compilation=compilation,
            compiler="generic",
            project_adapter_id=SYNTHETIC_ID,
        )
        run_id = result["project_run_id"]
        assert pipeline.lifecycle.manifest(run_id)["project"]["project_adapter_id"] == SYNTHETIC_ID
        assert pipeline._project_adapter_reference(run_id) == (SYNTHETIC_ID, "0.1.0")
    finally:
        pipeline.close()
        DEFAULT_PROJECT_ADAPTER_REGISTRY.unregister(SYNTHETIC_ID)


def test_compiler_label_is_not_project_adapter_identity(tmp_path):
    adapter = SyntheticProjectAdapter()
    source = tmp_path / "synthetic-owner-intake.toml"
    source.write_text("SYNTHETIC_TEST only\\n", encoding="utf-8")
    register_project_adapter(adapter)
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    try:
        compilation = CompilationResult(
            manifest={
                "schema_version": "1.0.0",
                "project": {"project_id": "SYNTHETIC_TEST_PROJECT"},
                "profile_overlay": {
                    "source_kind": "profile",
                    "values": {
                        "project_adapter": {
                            "id": SYNTHETIC_ID,
                            "version": "0.1.0",
                            "api_version": "1.0.0",
                        },
                    },
                },
                "diagnostics": [],
                "compilation_status": "NEEDS_REVIEW",
            },
            calculation_plan=None,
            diagnostics=(),
        )
        result = pipeline.start_from_compilation(
            source,
            project_id="SYNTHETIC_TEST_PROJECT",
            compilation=compilation,
            compiler="synthetic_owner_intake_compiler",
        )
        run_id = result["project_run_id"]
        manifest = pipeline.lifecycle.manifest(run_id)
        assert manifest["source_document"]["compiler"] == "synthetic_owner_intake_compiler"
        assert manifest["project"]["project_adapter_id"] == SYNTHETIC_ID
        assert pipeline._project_adapter_reference(run_id) == (SYNTHETIC_ID, "0.1.0")
    finally:
        pipeline.close()
        DEFAULT_PROJECT_ADAPTER_REGISTRY.unregister(SYNTHETIC_ID)
