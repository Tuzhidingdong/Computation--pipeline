"""Windows regression coverage for Run-scoped secondary Evidence anchors."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from pipeline_contracts.project_pipeline import (
    ProjectPipeline,
    _canonical_run_relative_path,
)
from pipeline_contracts.scientific_planning.manifest_adapter import (
    adapt_manifest_for_scientific_planning,
)
from pipeline_contracts.scientific_planning.structure_inventory import (
    build_structure_inventory,
    validate_structure_inventory,
)

PROJECT_ID = "SYNTHETIC_TEST_issue243_project"
ARTIFACT_ID = "ART-0123456789ABCDEF"
PROFILE_SHA = "c" * 64
BUILDER_ROUTES = {
    "finite metal cluster": {
        "status": "SUPPORTED",
        "provider": "SYNTHETIC_TEST",
        "entrypoint": "build_finite_metal_cluster",
    }
}
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _write_docx(path: Path) -> None:
    document = (
        f'<w:document xmlns:w="{_W}"><w:body>'
        '<w:p><w:r><w:t xml:space="preserve">The Cu13 cluster adopts an icosahedral geometry.</w:t></w:r></w:p>'
        '<w:sectPr/></w:body></w:document>'
    )
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", document)
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
        )


class _ArtifactAPI:
    def __init__(self, root: Path, path: Path, record: dict):
        self.root = root
        self.path = path
        self.record = record

    def read_artifact_record(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        assert artifact_id == ARTIFACT_ID
        return dict(self.record)

    def resolve_artifact_path(self, project_root: str, artifact_id: str):
        assert Path(project_root).resolve() == self.root.resolve()
        assert artifact_id == ARTIFACT_ID
        return str(self.path)


def _bound_owner_intake_run(tmp_path: Path) -> dict:
    data_root = tmp_path / "data-analysis"
    data_root.mkdir()
    artifact_path = data_root / "original_received" / "Cu13-plan.docx"
    artifact_path.parent.mkdir(parents=True)
    _write_docx(artifact_path)
    artifact_bytes = artifact_path.read_bytes()
    artifact_sha = hashlib.sha256(artifact_bytes).hexdigest()
    artifact_record = {
        "schema_version": "1.0.0",
        "artifact_id": ARTIFACT_ID,
        "custody_class": "original_as_received",
        "source_class": "literature_document",
        "original_name": artifact_path.name,
        "stored_relative_path": "original_received/Cu13-plan.docx",
        "size_bytes": len(artifact_bytes),
        "sha256": artifact_sha,
        "parse_status": "parsed",
        "quality_status": "not_assessed",
        "analysis_eligibility": "not_assessed",
        "use_status": "undecided",
    }
    api = _ArtifactAPI(data_root, artifact_path, artifact_record)

    owner_bytes = (
        b'[project]\nid = "SYNTHETIC_TEST_issue243_project"\n'
        b'\n[systems."Cu-20".cluster]\nformula = "Cu13"\natom_count = 13\n'
    )
    owner_sha = hashlib.sha256(owner_bytes).hexdigest()
    manifest = {
        "project": {"project_id": PROJECT_ID},
        "intake_source": {
            "source_type": "owner_intake",
            "file_name": "owner_intake.toml",
            "sha256": owner_sha,
        },
        "source_document": {
            "file_name": "owner_intake.toml",
            "sha256": owner_sha,
        },
        "evidence": [],
        "systems": {
            "Cu-20": {
                "cluster": {
                    "name": "Cu13 isolated cluster",
                    "model_type": "FINITE_CLUSTER",
                    "formula": "Cu13",
                    "atom_count": 13,
                    "parameters": {"shape": "icosahedron"},
                }
            }
        },
    }

    pipeline = ProjectPipeline(
        tmp_path / "workflow.sqlite",
        tmp_path / "runs",
    )
    run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
    run_root = pipeline._run_root(run_id)
    run_root.mkdir(parents=True, exist_ok=True)
    owner_path = run_root / "source" / "owner_intake.toml"
    owner_path.parent.mkdir(parents=True)
    owner_path.write_bytes(owner_bytes)
    manifest_path = run_root / "manifest.json"
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, indent=2,
    ).encode("utf-8") + b"\n"
    manifest_path.write_bytes(manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

    pipeline.lifecycle.transition(
        run_id,
        "DOCX_INGEST",
        "COMPLETED",
        outputs={
            "source_intake": str(owner_path),
            "source_sha256": owner_sha,
            "source_size_bytes": len(owner_bytes),
        },
    )
    pipeline.lifecycle.transition(
        run_id,
        "PLAN_COMPILE",
        "COMPLETED",
        outputs={
            "manifest_path": str(manifest_path),
            "manifest_sha256": manifest_sha,
        },
    )
    pipeline.lifecycle.transition(
        run_id,
        "EVIDENCE_REVIEW",
        "RUNNING",
        outputs={},
    )

    planning_input = {
        "schema_version": "manifest-planning-input/v1",
        "project": {"project_id": PROJECT_ID, "project_run_id": run_id},
        "provenance": {
            "manifest_sha256": manifest_sha,
            "source_document_sha256": owner_sha,
            "source_type": "owner_intake",
            "frozen_docx_sha256": None,
            "evidence_sources": [{
                "source_id": "manifest-primary",
                "source_type": "owner_intake",
                "source_sha256": owner_sha,
                "source_uri": "owner_intake.toml",
                "file_name": "owner_intake.toml",
                "custody": "project_run_primary_source",
            }],
        },
        "evidence_refs": [],
        "systems": [],
        "model_requirements": [],
    }
    profile = {"project_id": PROJECT_ID, "systems": {}}
    inventory = build_structure_inventory(
        manifest,
        profile,
        planning_input,
        project_id=PROJECT_ID,
        project_run_id=run_id,
        manifest_sha256=manifest_sha,
        source_document_sha256=owner_sha,
        source_type="owner_intake",
        profile_sha256=PROFILE_SHA,
        builder_routes=BUILDER_ROUTES,
    )
    validate_structure_inventory(inventory)
    inventory_path = run_root / "structure_inventory.json"
    inventory_path.write_text(
        json.dumps(inventory, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    target = next(
        item for item in inventory["targets"]
        if item.get("model_family") == "FINITE_CLUSTER"
    )

    return {
        "pipeline": pipeline,
        "run_id": run_id,
        "run_root": run_root,
        "manifest": manifest,
        "manifest_path": manifest_path,
        "manifest_bytes": manifest_bytes,
        "manifest_sha": manifest_sha,
        "owner_path": owner_path,
        "owner_bytes": owner_bytes,
        "target_id": target["target_id"],
        "profile": profile,
        "planning_input": planning_input,
        "api": api,
        "data_root": data_root,
    }


def _bind(context: dict) -> dict:
    return context["pipeline"].bind_secondary_evidence_sources(
        context["run_id"],
        [{
            "source_id": "secondary-plan",
            "source_type": "document",
            "artifact_id": ARTIFACT_ID,
            "evidence_ids": [],
            "claim_bindings": [{
                "target_id": context["target_id"],
                "field_path": "systems.Cu-20.cluster.shape",
            }],
        }],
        expected_manifest_sha256=context["manifest_sha"],
        data_analysis_api=context["api"],
        data_analysis_project_root=context["data_root"],
    )


def test_run_relative_anchor_is_canonical_cross_platform_and_contained(tmp_path):
    root = tmp_path / "run"
    root.mkdir()
    assert _canonical_run_relative_path(
        "secondary_evidence_bindings\\binding_revision_0001.json",
        run_root=root,
    ) == "secondary_evidence_bindings/binding_revision_0001.json"
    assert _canonical_run_relative_path(
        Path("secondary_evidence_bindings") / "binding_revision_0001.json",
        run_root=root,
    ) == "secondary_evidence_bindings/binding_revision_0001.json"

    for unsafe in (
        "../outside.json",
        "secondary/../../outside.json",
        "/outside/binding.json",
        "C:\\outside\\binding.json",
        "\\\\server\\share\\binding.json",
        "secondary_evidence_bindings//binding.json",
        "secondary_evidence_bindings/./binding.json",
    ):
        with pytest.raises((ValueError, OSError)):
            _canonical_run_relative_path(unsafe, run_root=root)

    outside = tmp_path / "outside"
    outside.mkdir()
    link = root / "linked"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable in this runner")
    with pytest.raises(ValueError, match="symlink"):
        _canonical_run_relative_path("linked/escape.json", run_root=root)


def test_windows_owner_intake_binding_rebuilds_review_and_inventory_without_mutating_sources(tmp_path):
    context = _bound_owner_intake_run(tmp_path)
    pipeline = context["pipeline"]
    try:
        binding = _bind(context)
        assert binding["status"] == "SECONDARY_EVIDENCE_BOUND"
        assert binding["binding_path"] == (
            "secondary_evidence_bindings/binding_revision_0001.json"
        )
        assert binding["supported_claim_count"] == 1
        assert binding["missing_claim_count"] == 0
        assert binding["no_builder_invoked"] is True
        assert binding["no_artifact_registered"] is True

        lifecycle_outputs = pipeline.lifecycle.stage(
            context["run_id"], "EVIDENCE_REVIEW",
        )["outputs"]
        assert lifecycle_outputs["secondary_evidence_binding_path"] == binding["binding_path"]
        assert "\\" not in lifecycle_outputs["secondary_evidence_binding_path"]

        # Reproduce the legacy Windows Lifecycle serialization from existing
        # Runs. The reader must normalize it, while all custody/hash checks remain.
        legacy_outputs = dict(lifecycle_outputs)
        legacy_outputs["secondary_evidence_binding_path"] = binding["binding_path"].replace("/", "\\")
        pipeline.lifecycle.transition(
            context["run_id"],
            "EVIDENCE_REVIEW",
            "BLOCKED",
            outputs=legacy_outputs,
            error="SYNTHETIC_TEST legacy Windows separator representation",
        )

        overlay, verified_binding = pipeline._manifest_with_secondary_evidence_bindings(
            context["run_id"],
            PROJECT_ID,
            context["manifest"],
            context["manifest_sha"],
        )
        assert verified_binding["binding_sha256"] == binding["binding_sha256"]
        assert context["manifest_path"].read_bytes() == context["manifest_bytes"]
        assert hashlib.sha256(context["manifest_path"].read_bytes()).hexdigest() == context["manifest_sha"]
        assert context["owner_path"].read_bytes() == context["owner_bytes"]

        planning_input = adapt_manifest_for_scientific_planning(
            overlay,
            project_id=PROJECT_ID,
            project_run_id=context["run_id"],
            manifest_sha256=context["manifest_sha"],
        )
        pipeline._validate_secondary_evidence_binding_refs(
            verified_binding, planning_input,
        )
        rebuilt_inventory = build_structure_inventory(
            overlay,
            context["profile"],
            planning_input,
            project_id=PROJECT_ID,
            project_run_id=context["run_id"],
            manifest_sha256=context["manifest_sha"],
            source_document_sha256=hashlib.sha256(context["owner_bytes"]).hexdigest(),
            source_type="owner_intake",
            secondary_evidence_binding_sha256=binding["binding_sha256"],
            profile_sha256=PROFILE_SHA,
            builder_routes=BUILDER_ROUTES,
        )
        validate_structure_inventory(rebuilt_inventory)
        rebuilt_target = next(
            item for item in rebuilt_inventory["targets"]
            if item.get("target_id") == context["target_id"]
        )
        assert binding["bound_sources"][0]["evidence_ids"][0] in rebuilt_target["source_evidence_ids"]
        assert rebuilt_inventory["provenance"]["secondary_evidence_binding_sha256"] == binding["binding_sha256"]

        review = pipeline.build_manifest_evidence_review(context["run_id"])
        assert review["status"] in {"EVIDENCE_REVIEW_READY", "EVIDENCE_REVIEW_BLOCKED"}
        assert review["no_builder_invoked"] is True
        assert review["no_artifact_registered"] is True
        assert Path(review["package_path"]).is_file()
        assert review["secondary_evidence_binding_sha256"] == binding["binding_sha256"]
        assert context["manifest_path"].read_bytes() == context["manifest_bytes"]
        assert context["owner_path"].read_bytes() == context["owner_bytes"]
    finally:
        pipeline.close()


def test_binding_anchor_rejects_path_revision_digest_file_and_manifest_tampering(tmp_path):
    context = _bound_owner_intake_run(tmp_path)
    pipeline = context["pipeline"]
    try:
        binding = _bind(context)
        original_outputs = dict(
            pipeline.lifecycle.stage(context["run_id"], "EVIDENCE_REVIEW")["outputs"]
        )
        binding_file = context["run_root"] / binding["binding_path"]
        original_binding_bytes = binding_file.read_bytes()

        mutations = (
            ("path traversal", {"secondary_evidence_binding_path": "../outside.json"}),
            ("absolute path", {"secondary_evidence_binding_path": str(tmp_path / "outside.json")}),
            ("revision mismatch", {"secondary_evidence_binding_revision": 2}),
            ("binding digest mismatch", {"secondary_evidence_binding_sha256": "0" * 64}),
        )
        for label, changes in mutations:
            changed = dict(original_outputs)
            changed.update(changes)
            pipeline.lifecycle.transition(
                context["run_id"], "EVIDENCE_REVIEW", "BLOCKED",
                outputs=changed, error=f"SYNTHETIC_TEST {label}",
            )
            with pytest.raises((ValueError, OSError)):
                pipeline._manifest_with_secondary_evidence_bindings(
                    context["run_id"], PROJECT_ID,
                    context["manifest"], context["manifest_sha"],
                )

        tampered_record = json.loads(original_binding_bytes.decode("utf-8"))
        tampered_record["tamper_marker"] = "SYNTHETIC_TEST content mutation"
        binding_file.write_text(
            json.dumps(tampered_record, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
            encoding="utf-8",
        )
        pipeline.lifecycle.transition(
            context["run_id"], "EVIDENCE_REVIEW", "BLOCKED",
            outputs=original_outputs, error="SYNTHETIC_TEST restore lifecycle anchor",
        )
        with pytest.raises(ValueError, match="SHA-256 verification failed"):
            pipeline._manifest_with_secondary_evidence_bindings(
                context["run_id"], PROJECT_ID,
                context["manifest"], context["manifest_sha"],
            )
        binding_file.write_bytes(original_binding_bytes)

        with pytest.raises(ValueError, match="stale for this Manifest SHA"):
            pipeline._manifest_with_secondary_evidence_bindings(
                context["run_id"], PROJECT_ID,
                context["manifest"], "f" * 64,
            )
    finally:
        pipeline.close()
