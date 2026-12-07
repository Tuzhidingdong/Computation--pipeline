"""Resolved-manifest (document) Run secondary Evidence binding coverage.

All fixtures use generic synthetic chemical systems. No project- or
chemistry-specific names are embedded in production code or here.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning.bundle import canonical_sha256
from pipeline_contracts.scientific_planning.manifest_adapter import (
    adapt_manifest_for_scientific_planning,
)
from pipeline_contracts.scientific_planning.planning_orchestrator import (
    _merge_source_resolutions_into_planning_input,
)
from pipeline_contracts.scientific_planning.model_recipe_planner import (
    plan_model_recipe_from_context,
)
from pipeline_contracts.scientific_planning.structure_generation_adapter import (
    execute_model_recipe,
)
from pipeline_contracts.scientific_planning.structure_inventory import (
    validate_structure_inventory,
)

try:
    import stk  # noqa: F401
    from rdkit import Chem  # noqa: F401
except ImportError:
    stk = None
    Chem = None

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PROJECT_ID = "synthetic-resolved-binding-project"
ARTIFACT_ID = "ART-0123456789ABCDEF"
OTHER_ARTIFACT_ID = "ART-FEDCBA9876543210"
SOURCE_ID = "secondary-plan-docx"
FIELD_PATH = "systems.synthetic-binary.cluster.shape"
CLAIM_VALUE = "octahedral"
FORMULA = "Fe2O2"
_SOURCE_TEXT = f"The synthetic {FORMULA} model adopts an {CLAIM_VALUE} arrangement."
_MISSING_TEXT = "This paragraph discusses unrelated synthetic bookkeeping only."

_COORD = runpy.run_path(str(
    Path(__file__).with_name("test_coordination_complex_e2e_execution.py")
))


def _write_docx(path: Path, text: str) -> None:
    document = (
        f'<w:document xmlns:w="{_W}"><w:body>'
        f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'
        '<w:sectPr/></w:body></w:document>'
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
        )


def _artifact_record(path: Path, artifact_id: str) -> dict:
    return {
        "schema_version": "1.0.0",
        "artifact_id": artifact_id,
        "custody_class": "original_as_received",
        "source_class": "literature_document",
        "original_name": path.name,
        "stored_relative_path": path.relative_to(path.parents[1]).as_posix(),
        "size_bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "parse_status": "parsed",
        "quality_status": "not_assessed",
        "analysis_eligibility": "not_assessed",
        "use_status": "undecided",
    }


class _SyntheticProjectAdapter:
    adapter_id = "synthetic_test"
    version = "1.0.0"
    api_version = "1.0.0"
    capabilities = {"review_package_builder": "1.0.0"}

    def build_review_package(self, candidates, output_dir, *, preview_renderer=None):
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        target = output / "synthetic_review_package.json"
        target.write_text(
            json.dumps({
                "review_status": "AWAITING_USER_REVIEW",
                "candidate_ids": [item["candidate_id"] for item in candidates],
                "adapter_id": self.adapter_id,
            }, sort_keys=True),
            encoding="utf-8",
        )
        return target


class _ArtifactAPI:
    def __init__(self, root: Path):
        self.root = root
        self.records: dict[str, dict] = {}
        self.paths: dict[str, Path] = {}

    def add(self, artifact_id: str, path: Path, record: dict) -> None:
        self.records[artifact_id] = record
        self.paths[artifact_id] = path

    def read_artifact_record(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        return deepcopy(self.records[artifact_id])

    def resolve_artifact_path(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        return str(self.paths[artifact_id])

    def register_inputs(self, project_root, input_path, *, source_class, received_from):
        assert Path(project_root).resolve() == self.root.resolve()
        source = Path(input_path).resolve(strict=True)
        artifact_id = "ART-" + hashlib.sha256(str(source).encode("utf-8")).hexdigest()[:16].upper()
        stored = self.root / "data" / "original_received" / artifact_id / source.name
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(source.read_bytes())
        self.add(artifact_id, stored, {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "source_class": source_class,
            "original_name": source.name,
            "stored_relative_path": stored.relative_to(self.root).as_posix(),
            "size_bytes": stored.stat().st_size,
            "sha256": hashlib.sha256(stored.read_bytes()).hexdigest(),
            "parse_status": "not_attempted",
            "quality_status": "not_assessed",
            "analysis_eligibility": "not_assessed",
            "use_status": "undecided",
            "received_from": received_from,
        })
        return {"batch_id": "SYNTHETIC-BATCH", "registered_count": 1,
                "failures": [], "artifact_ids": [artifact_id]}


def _document_run(
    tmp_path: Path, *, text: str = _SOURCE_TEXT, declare_artifact: bool = False,
    two_targets: bool = False,
) -> dict:
    data_root = tmp_path / "data-analysis"
    artifact_path = data_root / "original_received" / "synthetic-plan.docx"
    _write_docx(artifact_path, text)
    artifact_record = _artifact_record(artifact_path, ARTIFACT_ID)
    api = _ArtifactAPI(data_root)
    api.add(ARTIFACT_ID, artifact_path, artifact_record)

    run_root = tmp_path / "runs" / "run-resolved"
    source_path = run_root / "source" / "frozen-source.docx"
    _write_docx(source_path, "Synthetic resolved-manifest primary document.")
    source_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()

    def _target(name: str, formula: str) -> dict:
        return {
            "name": name,
            "model_type": "COORDINATION_COMPLEX",
            "formula": formula,
            "composition": {"Fe": 2, "O": 2},
            "atom_count": 4,
            "parameters": {"shape": CLAIM_VALUE},
        }

    systems = {"synthetic-binary": _target("Synthetic binary cluster", FORMULA)}
    if two_targets:
        systems["synthetic-other"] = _target("Synthetic other cluster", FORMULA)
    manifest = {
        "schema_version": "1.0.0",
        "project": {
            "project_id": PROJECT_ID, "source_format": "docx",
            "project_adapter_id": "synthetic_test",
            "project_adapter_version": "1.0.0",
            "project_adapter": {
                "id": "synthetic_test", "version": "1.0.0", "api_version": "1.0.0",
            },
        },
        "source_document": {
            "source_type": "document",
            "file_name": source_path.name,
            "size_bytes": source_path.stat().st_size,
            "sha256": source_sha,
        },
        "evidence": [],
        "evidence_sources": [],
        "systems": systems,
        "diagnostics": [],
        "unresolved_definitions": [],
    }
    if declare_artifact:
        manifest["evidence_sources"] = [{
            "source_id": SOURCE_ID,
            "source_type": "document",
            "sha256": artifact_record["sha256"],
            "source_uri": f"data-analysis://artifact/{ARTIFACT_ID}",
            "artifact": deepcopy(artifact_record),
        }]

    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
    run_root = pipeline._run_root(run_id)
    source_path = run_root / "source" / source_path.name
    _write_docx(source_path, "Synthetic resolved-manifest primary document.")
    source_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
    manifest["source_document"]["sha256"] = source_sha
    manifest["source_document"]["size_bytes"] = source_path.stat().st_size
    # The Run was created before the final source bytes were retained; pin the
    # updated identity in the lifecycle snapshot as well as on disk. ZIP entries
    # carry timestamps, so a second write need not reproduce the same SHA.
    pipeline.lifecycle.update_manifest(run_id, manifest)
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, indent=2,
    ).encode("utf-8") + b"\n"
    (run_root / "manifest.json").write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

    profile_path = run_root / "source" / "project_profile.json"
    profile_path.write_text(
        json.dumps({"project_id": PROJECT_ID, "systems": {}}, sort_keys=True),
        encoding="utf-8",
    )
    pipeline.lifecycle.transition(
        run_id, "DOCX_INGEST", "COMPLETED",
        outputs={
            "source_docx": str(source_path),
            "source_sha256": source_sha,
            "source_size_bytes": source_path.stat().st_size,
            "manifest_path": str(run_root / "manifest.json"),
            "project_profile_path": str(profile_path),
            "project_profile_sha256": hashlib.sha256(profile_path.read_bytes()).hexdigest(),
            "project_adapter_id": "synthetic_test",
            "project_adapter_version": "1.0.0",
            "project_adapter_api_version": "1.0.0",
        },
    )
    pipeline.lifecycle.transition(
        run_id, "PLAN_COMPILE", "COMPLETED",
        outputs={"manifest_path": str(run_root / "manifest.json"), "manifest_sha256": manifest_sha},
    )
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "RUNNING", outputs={})

    initial = pipeline.build_structure_inventory(run_id)
    validate_structure_inventory(initial["inventory"])
    targets = initial["inventory"]["targets"]
    first_target = next(
        item for item in targets if item.get("model_family") == "COORDINATION_COMPLEX"
    )
    assert first_target["source_evidence_ids"] == []
    return {
        "pipeline": pipeline, "run_id": run_id, "run_root": run_root,
        "manifest": manifest, "manifest_path": run_root / "manifest.json",
        "manifest_bytes": manifest_bytes, "manifest_sha": manifest_sha,
        "source_path": source_path, "source_sha": source_sha,
        "data_root": data_root, "api": api, "artifact_path": artifact_path,
        "artifact_record": artifact_record, "target_id": first_target["target_id"],
        "initial_inventory": initial["inventory"],
    }


def _bind(context: dict, *, target_id: str | None = None, artifact_id: str = ARTIFACT_ID,
          field_path: str = FIELD_PATH, source_id: str = SOURCE_ID) -> dict:
    return context["pipeline"].bind_secondary_evidence_sources(
        context["run_id"],
        [{
            "source_id": source_id,
            "source_type": "document",
            "artifact_id": artifact_id,
            "evidence_ids": [],
            "claim_bindings": [{
                "target_id": target_id or context["target_id"],
                "field_path": field_path,
            }],
        }],
        expected_manifest_sha256=context["manifest_sha"],
        data_analysis_api=context["api"],
        data_analysis_project_root=context["data_root"],
    )


def _bound_ref(context: dict, evidence_id: str) -> dict:
    overlay, binding = context["pipeline"]._manifest_with_secondary_evidence_bindings(
        context["run_id"], PROJECT_ID, context["manifest"], context["manifest_sha"],
    )
    assert binding is not None
    planning = adapt_manifest_for_scientific_planning(
        overlay, project_id=PROJECT_ID, project_run_id=context["run_id"],
        manifest_sha256=context["manifest_sha"],
    )
    context["pipeline"]._validate_secondary_evidence_binding_refs(binding, planning)
    ref = next(item for item in planning["evidence_refs"] if item["evidence_id"] == evidence_id)
    return dict(ref)


def test_resolved_manifest_document_binding_projects_into_inventory_and_review(tmp_path):
    context = _document_run(tmp_path)
    pipeline = context["pipeline"]
    try:
        bound = _bind(context)
        assert bound["status"] == "SECONDARY_EVIDENCE_BOUND"
        assert bound["supported_claim_count"] == 1
        assert bound["missing_claim_count"] == 0
        assert len(bound["bound_sources"][0]["evidence_ids"]) == 1
        assert bound["no_builder_invoked"] is True
        evidence_id = bound["bound_sources"][0]["evidence_ids"][0]

        outputs = pipeline.lifecycle.stage(context["run_id"], "EVIDENCE_REVIEW")["outputs"]
        assert outputs["secondary_evidence_binding_revision"] == 1
        assert outputs["secondary_evidence_binding_sha256"] == bound["binding_sha256"]

        rebuilt = pipeline.build_structure_inventory(context["run_id"])
        target = next(
            item for item in rebuilt["inventory"]["targets"]
            if item["target_id"] == context["target_id"]
        )
        assert evidence_id in target["source_evidence_ids"]
        assert [ref["evidence_id"] for ref in target["source_evidence_refs"]] == [evidence_id]
        assert target["evidence_status"] == "VERIFIED"
        assert rebuilt["summary"]["secondary_evidence_binding_revision"] == 1

        review = pipeline.build_manifest_evidence_review(context["run_id"])
        assert review["no_builder_invoked"] is True
        assert review["secondary_evidence_binding_sha256"] == bound["binding_sha256"]
        assert context["manifest_path"].read_bytes() == context["manifest_bytes"]
    finally:
        pipeline.close()


def test_reused_manifest_declared_artifact_binding_avoids_duplicate_source(tmp_path):
    context = _document_run(tmp_path, declare_artifact=True)
    pipeline = context["pipeline"]
    try:
        bound = _bind(context)
        assert bound["supported_claim_count"] == 1
        overlay, binding = pipeline._manifest_with_secondary_evidence_bindings(
            context["run_id"], PROJECT_ID, context["manifest"], context["manifest_sha"],
        )
        assert len([s for s in overlay["evidence_sources"] if s["source_id"] == SOURCE_ID]) == 1
        assert len(binding["sources"]) == 1
        assert binding["sources"][0]["source_id"] == SOURCE_ID
        rebuilt = pipeline.build_structure_inventory(context["run_id"])
        target = next(
            item for item in rebuilt["inventory"]["targets"]
            if item["target_id"] == context["target_id"]
        )
        assert bound["bound_sources"][0]["evidence_ids"][0] in target["source_evidence_ids"]
        assert context["manifest_path"].read_bytes() == context["manifest_bytes"]
    finally:
        pipeline.close()


def test_source_document_digest_mismatch_is_rejected(tmp_path):
    context = _document_run(tmp_path)
    pipeline = context["pipeline"]
    try:
        manifest = deepcopy(context["manifest"])
        manifest["source_document"]["sha256"] = "f" * 64
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, indent=2,
        ).encode("utf-8") + b"\n"
        context["manifest_path"].write_bytes(manifest_bytes)
        pipeline.lifecycle.update_manifest(context["run_id"], manifest)
        with pytest.raises(ValueError, match="does not match"):
            _bind(context)
        context["manifest_path"].write_bytes(context["manifest_bytes"])
    finally:
        pipeline.close()


@pytest.mark.parametrize("mutation", [
    "bytes-sha", "symlink", "outside-root", "custody-class",
])
def test_artifact_custody_tampering_is_fail_closed(tmp_path, mutation):
    context = _document_run(tmp_path)
    pipeline = context["pipeline"]
    try:
        record = context["api"].records[ARTIFACT_ID]
        original = deepcopy(record)
        original_path = context["api"].paths[ARTIFACT_ID]
        if mutation == "bytes-sha":
            record["sha256"] = "b" * 64
            pattern = "bytes, basename or size do not match"
        elif mutation == "symlink":
            link = context["data_root"] / "linked-plan.docx"
            try:
                link.symlink_to(original_path)
            except (OSError, NotImplementedError):
                pytest.skip("symlink creation is unavailable in this runner")
            context["api"].paths[ARTIFACT_ID] = link
            pattern = "resolver returned a symlink"
        elif mutation == "outside-root":
            outside = tmp_path / "outside-plan.docx"
            outside.write_bytes(original_path.read_bytes())
            context["api"].paths[ARTIFACT_ID] = outside
            pattern = "resolves outside its project root"
        else:
            record["custody_class"] = "derived"
            pattern = "lacks supported original-as-received custody metadata"
        with pytest.raises(ValueError, match=pattern):
            _bind(context)
        context["api"].records[ARTIFACT_ID] = original
        context["api"].paths[ARTIFACT_ID] = original_path
    finally:
        pipeline.close()


def test_unknown_target_and_missing_excerpt_are_fail_closed(tmp_path):
    context = _document_run(tmp_path)
    pipeline = context["pipeline"]
    try:
        with pytest.raises(ValueError, match="not present in this Run's Inventory"):
            _bind(context, target_id="target-not-in-this-run")
        assert not (context["run_root"] / "secondary_evidence_bindings").exists()

        other = _document_run(tmp_path / "missing", text=_MISSING_TEXT)
        try:
            bound = _bind(other)
            assert bound["missing_claim_count"] == 1
            assert bound["supported_claim_count"] == 0
            assert bound["bound_sources"][0]["evidence_ids"] == []
            record = json.loads(
                (other["run_root"] / bound["binding_path"]).read_text(encoding="utf-8")
            )
            assert record["evidence_rows"] == []
            assert record["target_evidence_bindings"][0]["status"] == "SOURCE_EVIDENCE_MISSING"
            rebuilt = other["pipeline"].build_structure_inventory(other["run_id"])
            target = next(
                item for item in rebuilt["inventory"]["targets"]
                if item["target_id"] == other["target_id"]
            )
            assert target["source_evidence_ids"] == []
        finally:
            other["pipeline"].close()
    finally:
        pipeline.close()


def test_cross_target_evidence_ref_remains_out_of_scope(tmp_path):
    context = _document_run(tmp_path, two_targets=True)
    pipeline = context["pipeline"]
    try:
        first = _bind(context)
        other_target = next(
            item for item in context["initial_inventory"]["targets"]
            if item["target_id"] != context["target_id"]
        )
        assert other_target["source_evidence_ids"] == []
        first_id = first["bound_sources"][0]["evidence_ids"][0]

        other_path = context["data_root"] / "original_received" / "synthetic-other.docx"
        _write_docx(other_path, _SOURCE_TEXT)
        other_record = _artifact_record(other_path, OTHER_ARTIFACT_ID)
        context["api"].add(OTHER_ARTIFACT_ID, other_path, other_record)
        second = _bind(
            context, target_id=other_target["target_id"],
            artifact_id=OTHER_ARTIFACT_ID, source_id="secondary-other-docx",
            field_path="systems.synthetic-other.cluster.shape",
        )
        assert second["supported_claim_count"] == 1
        other_id = second["bound_sources"][-1]["evidence_ids"][0]
        assert other_id != first_id

        first_ref = _bound_ref(context, first_id)
        other_ref = _bound_ref(context, other_id)
        base = _COORD["_planning_input"]([first_ref, other_ref])
        base["project"]["project_run_id"] = context["run_id"]
        base["target_scope"] = {
            "target_id": context["target_id"],
            "source_evidence_ids": [first_id],
            "evidence_owners": {other_id: [other_target["target_id"]]},
        }
        resolution = _COORD["_resolution"]("model_recipe.composition", {"Fe": 2, "O": 2}, "unused", target=True)
        resolution["source_evidence_refs"] = [other_ref]
        resolution["target_id"] = context["target_id"]
        with pytest.raises(ValueError, match="belongs to another target"):
            _merge_source_resolutions_into_planning_input(
                base, [resolution], selected_target_id=context["target_id"],
            )
    finally:
        pipeline.close()


@pytest.mark.skipif(
    stk is None or Chem is None,
    reason="real STK/RDKit coordination execution dependencies are unavailable",
)
def test_end_to_end_generate_models_with_bound_evidence_resolution(tmp_path):
    # The nested Builder receipt path exceeds Windows MAX_PATH under pytest's
    # default temp root, so use a deliberately short root for this one test.
    if sys.platform == "win32":
        short_root = Path("C:/Temp")
        short_root.mkdir(exist_ok=True)
        work_root = Path(tempfile.mkdtemp(prefix="t8e2e", dir=str(short_root)))
    else:
        work_root = tmp_path
    from pipeline_contracts.project_adapters import register_project_adapter
    register_project_adapter(_SyntheticProjectAdapter(), replace=True)
    context = _document_run(work_root)
    pipeline = context["pipeline"]
    route_patches = ()
    try:
        bound = _bind(context)
        evidence_id = bound["bound_sources"][0]["evidence_ids"][0]
        bound_ref = _bound_ref(context, evidence_id)

        coordination_route = {
            "coordination complex / fragment workflow": {
                "status": "SUPPORTED", "provider": "SYNTHETIC_TEST",
                "entrypoint": "synthetic_test_coordination_builder",
            }
        }
        route_patches = (
            patch("pipeline_contracts.model_plugins.structure.plugin_routes",
                  return_value=coordination_route),
            patch("pipeline_contracts.model_plugins.structure.adapters.plugin_routes",
                  return_value=coordination_route),
        )
        for route_patch in route_patches:
            route_patch.start()
        rebuilt = pipeline.build_structure_inventory(context["run_id"])
        target_id = context["target_id"]
        pipeline.select_structure_targets(
            context["run_id"], mode="ALL",
            selected_by="SYNTHETIC_TEST reviewer",
            rationale="SYNTHETIC_TEST selects the evidence-bound coordination target.",
            expected_inventory_sha256=rebuilt["inventory_sha256"],
        )
        pipeline.validate_structure_selection(context["run_id"])
        # The synthetic route is needed only for Inventory readiness; ModelRecipe
        # planning must still resolve the real registered coordination capability.
        for route_patch in route_patches:
            route_patch.stop()
        route_patches = ()

        outputs = dict(pipeline.lifecycle.stage(context["run_id"], "EVIDENCE_REVIEW")["outputs"])
        outputs.update({
            "reviewed": True,
            "evidence_review_source_type": "document",
            "evidence_review_source_sha256": context["source_sha"],
        })
        pipeline.lifecycle.transition(
            context["run_id"], "EVIDENCE_REVIEW", "COMPLETED", outputs=outputs,
        )

        _, _, external, _ = _COORD["_fixture"](work_root / "coord")
        fixture_merged = _COORD["_fixture"](work_root / "coord-values")[0]
        values = {
            row["field_path"]: row["value"]
            for group in ("model_requirements", "task_intents", "method_requirements", "scientific_goals")
            for row in fixture_merged[group]
        }
        base = _COORD["_planning_input"]([bound_ref])
        base["project"]["project_id"] = PROJECT_ID
        base["project"]["project_run_id"] = context["run_id"]
        base["project"]["target_id"] = target_id
        base["provenance"] = {
            "manifest_sha256": context["manifest_sha"],
            "source_document_sha256": context["source_sha"],
            "frozen_docx_sha256": context["source_sha"],
            "source_type": "document",
            "secondary_evidence_target_bindings": [{
                "target_id": target_id, "field_path": FIELD_PATH,
                "status": "SUPPORTED", "evidence_ids": [evidence_id],
            }],
        }
        base["target_scope"] = {
            "target_id": target_id,
            "source_evidence_ids": [evidence_id],
            "evidence_owners": {},
        }

        def _resolution(field_path: str, value) -> dict:
            row = _COORD["_resolution"](field_path, value, "unused", target=True)
            row["source_evidence_refs"] = [bound_ref]
            row["target_id"] = target_id
            return row

        def _value(path: str):
            value = _COORD["_rewrite_bindings"](deepcopy(values[path]), evidence_id)
            if path == "model_recipe.fragment_records":
                for fragment in value:
                    fragment["evidence_ref"] = dict(bound_ref)
            return value

        resolutions = [
            _resolution(path, _value(path))
            for path in (
                "model_recipe.composition", "model_recipe.topology",
                "model_recipe.coordination_complex_recipe", "model_recipe.fragment_records",
                "model_recipe.geometry_type", "method_plan.engine",
                "method_plan.task_type",
            )
        ]
        merged, _ = _merge_source_resolutions_into_planning_input(
            base, resolutions, selected_target_id=target_id,
        )
        for group in ("scientific_goals", "task_intents", "systems"):
            rows = deepcopy(fixture_merged[group])
            for row in rows:
                row["evidence_ids"] = [evidence_id]
                row["source_evidence_refs"] = [bound_ref]
                row["claim_id"] = row.get("claim_id") or f"claim-{group}"
                row["claim_status"] = "CONFIRMED"
            merged[group] = rows
        def _scoped_recipe(value: dict) -> dict:
            result = deepcopy(value)
            result["project_id"] = PROJECT_ID
            result["project_run_id"] = context["run_id"]
            result["target_id"] = target_id
            return result

        planned = plan_model_recipe_from_context(merged, target_id=target_id)
        assert planned.get("model_recipe") is not None
        recipe = _scoped_recipe(planned["model_recipe"])
        assert recipe["status"] == "READY_FOR_REVIEW"

        for artifact_id, row in external.items():
            source = Path(row["path"])
            stored = context["api"].root / "data" / "original_received" / artifact_id / source.name
            stored.parent.mkdir(parents=True, exist_ok=True)
            stored.write_bytes(source.read_bytes())
            record = {
                "schema_version": "1.0.0", "artifact_id": artifact_id,
                "size_bytes": stored.stat().st_size, "sha256": row["sha256"],
                "source_class": "other", "stored_relative_path": stored.relative_to(context["api"].root).as_posix(),
                "custody_class": "original_as_received", "original_name": source.name,
                "parse_status": "parsed", "quality_status": "not_assessed",
                "analysis_eligibility": "not_assessed", "use_status": "undecided",
            }
            context["api"].add(artifact_id, stored, record)
            row["path"] = str(stored)

        def _prepare(pipeline, run_id, *, target_id=None, source_resolutions=None, **kwargs):
            observed, _ = _merge_source_resolutions_into_planning_input(
                base, source_resolutions or [], selected_target_id=target_id,
            )
            for group in ("scientific_goals", "task_intents", "systems"):
                observed[group] = deepcopy(merged[group])
            planned = plan_model_recipe_from_context(observed, target_id=target_id)
            return {
                "status": "READY",
                "planning_input": observed,
                "planning_input_sha256": canonical_sha256(observed),
                "model_recipe": _scoped_recipe(planned["model_recipe"]),
                "model_recipe_sha256": planned["model_recipe"]["planning_metadata"]["object_sha256"],
            }

        with patch(
            "pipeline_contracts.scientific_planning.planning_orchestrator.prepare_manifest_model_planning",
            side_effect=_prepare,
        ), patch(
            "pipeline_contracts.scientific_planning.planning_orchestrator._load_required_model_flow_function",
            return_value=execute_model_recipe,
        ):
            result = pipeline.generate_models(
                context["run_id"], {"model_type": "COORDINATION_COMPLEX"},
                data_analysis_api=context["api"], preview_renderer=None,
                data_analysis_project_root=context["data_root"],
                source_resolutions=resolutions,
            )
        assert result["status"] == "AWAITING_APPROVAL", result
        assert pipeline.lifecycle.stage(context["run_id"], "MODEL_VALIDATE")["status"] == "COMPLETED"
    finally:
        for route_patch in route_patches:
            route_patch.stop()
        pipeline.close()
        if sys.platform == "win32":
            shutil.rmtree(work_root, ignore_errors=True)


def test_owner_intake_binding_remains_supported(tmp_path):
    module = runpy.run_path(str(
        Path(__file__).with_name("test_issue243_windows_lifecycle_binding.py")
    ))
    owner_root = tmp_path / "owner"
    owner_root.mkdir()
    context = module["_bound_owner_intake_run"](owner_root)
    try:
        bound = module["_bind"](context)
        assert bound["status"] == "SECONDARY_EVIDENCE_BOUND"
        assert bound["supported_claim_count"] == 1
    finally:
        context["pipeline"].close()
