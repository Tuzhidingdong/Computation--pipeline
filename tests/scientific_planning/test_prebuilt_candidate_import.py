"""Synthetic regressions for safe cross-Run prebuilt structure import."""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest

from pipeline_contracts.project_pipeline import ProjectPipeline
from pipeline_contracts.scientific_planning.finite_cluster_candidates import (
    DEFAULT_LIMITS,
    _build_candidate_record,
    _candidate_set_result,
)
from pipeline_contracts.scientific_planning.plugin_registry import MODEL_PLUGIN_REGISTRY
from pipeline_contracts.scientific_planning.structure_inventory import (
    canonical_sha256,
    create_selection_record,
)


PROJECT_ID = "SYNTHETIC_TEST_PREBUILT_IMPORT_PROJECT"
TARGET_ID = "SYNTHETIC_TEST_cu13_target"


def _independent_canonical_sha256(value: object) -> str:
    """Recompute the Validator's canonical digest using only stdlib JSON/SHA."""
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _assert_persisted_validator_report(path: Path) -> dict:
    """Verify both identities from the exact bytes written to the receipt file."""
    payload = path.read_bytes()
    persisted = json.loads(payload.decode("utf-8"))
    assert isinstance(persisted, dict)
    assert payload == json.dumps(
        persisted, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    expected_digest = _independent_canonical_sha256({
        key: value for key, value in persisted.items()
        if key != "output_report_sha256"
    })
    assert persisted.get("output_report_sha256") == expected_digest
    expected_report_id = "validation-report-" + _independent_canonical_sha256({
        key: value for key, value in persisted.items()
        if key not in {"report_id", "output_report_sha256"}
    })[:24]
    assert persisted.get("report_id") == expected_report_id
    return persisted


def _ref(evidence_id: str, sha: str, locator: str) -> dict:
    return {
        "evidence_id": evidence_id,
        "source_type": "SYNTHETIC_TEST",
        "source_uri": f"synthetic://issue223/{evidence_id}",
        "source_sha256": sha,
        "locator": {"kind": "fixture", "value": locator},
    }


def _candidate_set() -> tuple[dict, dict, dict]:
    formula_ref = _ref("SYNTHETIC_TEST-formula", "a" * 64, "formula")
    shape_ref = _ref("SYNTHETIC_TEST-shape", "b" * 64, "shape")
    composition_record = {
        "status": "PARSED",
        "scope": "cluster",
        "raw_formula": "Cu13",
        "normalized_formula": "Cu13",
        "normalized_composition": {"Cu": 13},
        "total_atom_count": 13,
        "element": "Cu",
        "ordered_elements": ["Cu"],
        "is_alloy": False,
        "source_evidence_ref": formula_ref,
        "source_sha256": formula_ref["source_sha256"],
        "source_location": formula_ref["locator"],
        "parser": {
            "name": "pymatgen.core.Composition",
            "element_validator": "pymatgen.core.Element",
            "version": "SYNTHETIC_TEST",
            "strict": True,
        },
    }
    candidate = _build_candidate_record(
        constructor="ase.cluster.Icosahedron",
        ase_version="3.30.0",
        constructor_shape="icosahedron",
        parameters={"number_of_shells": 2},
        geometry_family="icosahedron",
        formula="Cu13",
        composition={"Cu": 13},
        target_atom_count=13,
        actual_atom_count=13,
        source_sha256=formula_ref["source_sha256"],
        evidence_id=formula_ref["evidence_id"],
        count_probe={
            "lattice_constant_angstrom": 1.0,
            "meaning": "NON_PHYSICAL_UNIT_SCALE_FOR_ATOM_COUNT_ONLY",
            "coordinates_exported": False,
            "lattice_reference_evidence_id": None,
            "lattice_reference_source_sha256": None,
        },
    )
    candidate_set = _candidate_set_result(
        status="CANDIDATES_READY_SHAPE_CONSTRAINED",
        composition_record=composition_record,
        ase_version="3.30.0",
        shape="icosahedron",
        shape_evidence=shape_ref,
        limits=DEFAULT_LIMITS,
        candidates=[candidate],
        rejected=[],
        constructor_calls=1,
        truncated=False,
        unresolved=[],
    )
    return candidate_set, formula_ref, shape_ref


def _run(pipeline: ProjectPipeline, label: str) -> tuple[str, Path, str]:
    manifest = {
        "schema_version": "1.0.0",
        "project": {"project_id": PROJECT_ID, "synthetic_test_fixture": "SYNTHETIC_TEST"},
        "source_document": {
            "file_name": f"{label}.toml",
            "sha256": hashlib.sha256(label.encode()).hexdigest(),
            "size_bytes": len(label),
        },
        "claims": [],
        "evidence": [],
        "diagnostics": [],
        "compilation_status": "COMPLETED",
        "unresolved_definitions": [],
        "profile_overlay": {"values": {}},
    }
    run_id = pipeline.lifecycle.create(PROJECT_ID, manifest)
    root = pipeline._run_root(run_id)
    source = root / "source" / f"{label}.toml"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(label.encode())
    manifest_path = root / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    pipeline.lifecycle.transition(run_id, "DOCX_INGEST", "COMPLETED", outputs={
        "source_intake": str(source),
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "source_size_bytes": source.stat().st_size,
    })
    pipeline.lifecycle.transition(run_id, "PLAN_COMPILE", "COMPLETED", outputs={
        "manifest_path": str(manifest_path), "manifest_sha256": manifest_sha,
    })
    pipeline.lifecycle.transition(run_id, "EVIDENCE_REVIEW", "COMPLETED", outputs={
        "manifest_path": str(manifest_path), "manifest_sha256": manifest_sha,
        "evidence_review_source_type": "owner_intake",
    })
    return run_id, root, manifest_sha


def _scope(
    run_id: str,
    root: Path,
    manifest_sha: str,
    candidate_set: dict,
    refs: list[dict],
    *,
    target_id: str = TARGET_ID,
) -> dict:
    from pipeline_contracts.scientific_planning.structure_inventory import (
        canonical_sha256 as inventory_canonical_sha256,
    )

    candidate_set_id = candidate_set["candidate_set_id"]
    candidate_id = candidate_set["geometry_candidates"][0]["candidate_id"]
    inventory = {
        "schema_version": "structure-inventory/v1",
        "inventory_id": f"SYNTHETIC_TEST-inventory-{run_id}",
        "project_id": PROJECT_ID,
        "project_run_id": run_id,
        "provenance": {
            "manifest_sha256": manifest_sha,
            "project_profile_sha256": "2" * 64,
            "task1_planning_input_sha256": "3" * 64,
            "source_type": "owner_intake",
            "source_document_sha256": "4" * 64,
            "frozen_docx_sha256": None,
        },
        "selection_policy": {},
        "target_count": 1,
        "targets": [{
            "target_id": target_id,
            "name": "SYNTHETIC_TEST Cu13 finite cluster",
            "role": "finite_cluster",
            "model_family": "FINITE_CLUSTER",
            "composition": {"Cu": 13},
            "atom_count": 13,
            "source_evidence_ids": [item["evidence_id"] for item in refs],
            "source_evidence_refs": deepcopy(refs),
            "parameters": {"pbc": False},
            "conflicts": [],
        }],
    }
    inventory["inventory_sha256"] = inventory_canonical_sha256({
        key: value for key, value in inventory.items() if key != "inventory_sha256"
    })
    selection = create_selection_record(
        inventory,
        mode="ALL",
        selected_by="SYNTHETIC_TEST local QA principal",
        rationale="SYNTHETIC_TEST bind an existing Cu13 candidate for import-contract tests.",
        selection_revision=1,
        candidate_set=candidate_set,
        selected_target_id=target_id,
        selected_candidate_id=candidate_id,
        expected_candidate_set_sha256=candidate_set["candidate_set_sha256"],
        candidate_set_path=f"structure_candidate_sets/{candidate_set_id}.json",
    )
    selection["selection_id"] = f"SYNTHETIC_TEST-selection-{run_id}"
    selection["selection_sha256"] = canonical_sha256({
        key: value for key, value in selection.items() if key != "selection_sha256"
    })
    candidate_set_dir = root / "structure_candidate_sets"
    candidate_set_dir.mkdir(parents=True, exist_ok=True)
    (candidate_set_dir / f"{candidate_set_id}.json").write_text(
        json.dumps(candidate_set, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )
    selection_root = root / "structure_selections"
    selection_root.mkdir(parents=True, exist_ok=True)
    selection_payload = json.dumps(selection, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    (selection_root / "selection_revision_0001.json").write_text(selection_payload, encoding="utf-8")
    (root / "structure_selection.json").write_text(selection_payload, encoding="utf-8")
    return {"inventory": inventory, "selection": selection, "candidate_set": candidate_set}


def _source_structure(
    pipeline: ProjectPipeline,
    source_run_id: str,
    source_root: Path,
    source_manifest_sha: str,
    source_scope: dict,
    candidate_set: dict,
    formula_ref: dict,
    shape_ref: dict,
) -> tuple[Path, Path, dict, dict]:
    candidate = candidate_set["geometry_candidates"][0]
    run_binding = {
        "project_run_id": source_run_id,
        "manifest": {
            "manifest_id": f"SYNTHETIC_TEST-manifest-{source_run_id}",
            "sha256": source_manifest_sha,
            "project_run_id": source_run_id,
        },
        "inventory": {
            "inventory_id": source_scope["inventory"]["inventory_id"],
            "sha256": source_scope["inventory"]["inventory_sha256"],
            "project_run_id": source_run_id,
            "selected_target_id": TARGET_ID,
        },
        "selection": {
            "selection_id": source_scope["selection"]["selection_id"],
            "sha256": source_scope["selection"]["selection_sha256"],
            "project_run_id": source_run_id,
            "selected_target_id": TARGET_ID,
            "selected_candidate_id": candidate["candidate_id"],
        },
    }
    center_ref = _ref("SYNTHETIC_TEST-center-distance", "c" * 64, "center-shell distance")
    edge_ref = _ref("SYNTHETIC_TEST-shell-distance", "d" * 64, "shell edge distance")
    recipe = {
        "model_family": "FINITE_CLUSTER",
        "geometry_candidate_set": candidate_set,
        "selected_candidate_id": candidate["candidate_id"],
        "project_run_binding": run_binding,
        "construction_parameters": {
            "schema_version": "finite_cluster_cartesian_seed/1.0.0",
            "geometry": "icosahedron",
            "element": "Cu",
            "coordinate_unit": "angstrom",
            "number_of_shells": 2,
            "center_shell_distance_angstrom": 2.322,
            "shell_nearest_neighbor_distance_angstrom": 2.441,
            "distance_tolerance_angstrom": 0.001,
            "vacuum_padding_per_side_angstrom": 10.0,
            "seed_status": "IDEALIZED_UNRELAXED_NOT_APPROVED",
            "distance_evidence_refs": {
                "center_shell_distance": center_ref,
                "shell_nearest_neighbor_distance": edge_ref,
            },
        },
        "source_evidence_refs": [formula_ref, shape_ref, center_ref, edge_ref],
    }
    builder_dir = source_root / "builder"
    built = MODEL_PLUGIN_REGISTRY.invoke(
        "build_finite_metal_cluster", recipe, output_dir=builder_dir,
    )
    assert built["status"] == "STRUCTURE_BUILT_FOR_REVIEW", built
    validator_dir = source_root / "validation"
    report = MODEL_PLUGIN_REGISTRY.invoke(
        "validate_finite_cluster_build_readback",
        {**recipe, "output_record": built["output_record"]},
        output_dir=validator_dir,
    )
    assert report["status"] == "PASS", report
    _assert_persisted_validator_report(Path(report["report_path"]))
    return Path(built["output_record"]["path"]), Path(report["report_path"]), {
        "candidate_id": candidate["candidate_id"],
        "candidate_sha256": candidate["candidate_sha256"],
        "candidate_set_id": candidate_set["candidate_set_id"],
        "candidate_set_sha256": candidate_set["candidate_set_sha256"],
        "structure_sha256": built["output_record"]["sha256"],
        "structure_size_bytes": built["output_record"]["size_bytes"],
        "validator_file_sha256": report["report_file_sha256"],
        "source_manifest_sha256": source_manifest_sha,
        "source_inventory_sha256": source_scope["inventory"]["inventory_sha256"],
        "source_selection_sha256": source_scope["selection"]["selection_sha256"],
    }, recipe


def _fixture(tmp_path: Path, monkeypatch):
    pipeline = ProjectPipeline(tmp_path / "workflow.sqlite", tmp_path / "runs")
    source_run_id, source_root, source_manifest_sha = _run(pipeline, "producer")
    target_run_id, target_root, target_manifest_sha = _run(pipeline, "consumer")
    candidate_set, formula_ref, shape_ref = _candidate_set()
    refs = [formula_ref, shape_ref]
    source_scope = _scope(source_run_id, source_root, source_manifest_sha, candidate_set, refs)
    target_scope = _scope(target_run_id, target_root, target_manifest_sha, candidate_set, refs)
    source_structure, source_receipt, expected, recipe = _source_structure(
        pipeline, source_run_id, source_root, source_manifest_sha,
        source_scope, candidate_set, formula_ref, shape_ref,
    )
    scopes = {source_run_id: source_scope, target_run_id: target_scope}
    monkeypatch.setattr(pipeline, "validate_structure_selection", lambda run_id: scopes[run_id])
    kwargs = {
        "source_run_id": source_run_id,
        "source_structure_path": source_structure.relative_to(source_root).as_posix(),
        "source_validator_receipt_path": source_receipt.relative_to(source_root).as_posix(),
        "expected_source_manifest_sha256": expected["source_manifest_sha256"],
        "expected_source_inventory_sha256": expected["source_inventory_sha256"],
        "expected_source_selection_sha256": expected["source_selection_sha256"],
        "expected_candidate_set_id": expected["candidate_set_id"],
        "expected_candidate_set_sha256": expected["candidate_set_sha256"],
        "candidate_id": expected["candidate_id"],
        "expected_candidate_sha256": expected["candidate_sha256"],
        "expected_structure_sha256": expected["structure_sha256"],
        "expected_structure_size_bytes": expected["structure_size_bytes"],
        "expected_validator_receipt_file_sha256": expected["validator_file_sha256"],
        "target_id": TARGET_ID,
    }
    return pipeline, source_run_id, target_run_id, source_root, target_root, source_structure, source_receipt, kwargs, recipe


def test_validator_persist_seals_json_normalized_report_identity(tmp_path: Path):
    from pipeline_contracts.scientific_planning.structure_validators import _persist

    report = {
        "operation_id": "SYNTHETIC_TEST_validator_persist",
        "status": "PASS",
        "normalization_probe": {
            "tuple_value": ("Cu", 13),
            # JSON object keys are strings; integer-only keys are valid inputs
            # and are coerced by the JSON representation before sealing.
            "integer_key_map": {2: "second", 1: "first"},
        },
    }
    result = _persist(report, tmp_path)
    persisted = _assert_persisted_validator_report(Path(result["report_path"]))
    assert persisted["normalization_probe"] == {
        "tuple_value": ["Cu", 13],
        "integer_key_map": {"1": "first", "2": "second"},
    }


def test_prebuilt_candidate_import_is_byte_identical_and_never_completes_builder_stages(
    tmp_path: Path, monkeypatch,
):
    (
        pipeline, source_run_id, target_run_id, source_root, target_root,
        source_structure, source_receipt, kwargs, _recipe,
    ) = _fixture(tmp_path, monkeypatch)
    try:
        original_structure = source_structure.read_bytes()
        original_receipt = source_receipt.read_bytes()
        result = pipeline.import_existing_structure_candidate(target_run_id, **kwargs)

        assert result["status"] == "IMPORTED_PENDING_UNAPPROVED"
        assert result["producer_project_run_id"] == source_run_id
        assert result["consumer_project_run_id"] == target_run_id
        assert result["producer_validator_status"] == "PASS_SOURCE_RUN_ONLY"
        assert result["consumer_run_validation_status"] == "NOT_PERFORMED"
        imported = target_root / result["structure_relative_path"]
        assert imported.read_bytes() == original_structure
        assert hashlib.sha256(imported.read_bytes()).hexdigest() == result["structure_sha256"]
        assert source_structure.read_bytes() == original_structure
        assert source_receipt.read_bytes() == original_receipt

        stages = {item["stage"]: item["status"] for item in pipeline.status(target_run_id)["stages"]}
        assert stages["MODEL_GENERATE"] == "PENDING"
        assert stages["MODEL_VALIDATE"] == "PENDING"
        assert stages["MODEL_REVIEW"] == "PENDING"
        assert stages["MODEL_APPROVAL"] == "PENDING"
        assert stages["MODEL_ARTIFACT_FREEZE"] == "PENDING"
        assert stages["CALCULATION_PLAN"] == "PENDING"
        assert result["builder_invoked"] is False
        assert result["artifact_registered"] is False
        assert result["scientific_approval"] is False
        assert result["artifact_approval"] is False
        assert result["freeze"] is False
        assert result["calculation_plan_created"] is False
        assert result["workflow_created"] is False

        assert pipeline.status(target_run_id)["prebuilt_candidate_import_status"] == "IMPORTED_PENDING_UNAPPROVED"
        assert pipeline.review(target_run_id)["prebuilt_candidate_reviews"][0]["review_status"] == "AWAITING_USER_REVIEW"
        imports = pipeline.lifecycle.prebuilt_candidate_imports(target_run_id)
        reviews = pipeline.lifecycle.prebuilt_candidate_reviews(target_run_id)
        assert len(imports) == 1 and imports[0]["import_id"] == result["import_id"]
        assert len(reviews) == 1 and reviews[0]["review_status"] == "AWAITING_USER_REVIEW"
        assert reviews[0]["producer_validator_status"] == "PASS_SOURCE_RUN_ONLY"
        assert reviews[0]["consumer_run_validation_status"] == "NOT_PERFORMED"
        with pytest.raises(RuntimeError, match="source-Run reference"):
            pipeline.approve_model(
                target_run_id, candidate_id=result["candidate_id"],
                approver="SYNTHETIC_TEST", approved=True,
            )
        original_invoke = MODEL_PLUGIN_REGISTRY.invoke
        def reject_builder(operation_id, *args, **kwargs):
            if operation_id == "build_finite_metal_cluster":
                raise AssertionError("import must never invoke a Builder")
            return original_invoke(operation_id, *args, **kwargs)
        monkeypatch.setattr(MODEL_PLUGIN_REGISTRY, "invoke", reject_builder)
        with pytest.raises(RuntimeError, match="generate_models would invoke a Builder"):
            pipeline.generate_models(
                target_run_id, data_analysis_api=None, preview_renderer=None,
            )
    finally:
        pipeline.close()


def test_import_rejects_structure_byte_tampering_before_consumer_write(tmp_path: Path, monkeypatch):
    (
        pipeline, _source_run_id, target_run_id, _source_root, target_root,
        source_structure, _source_receipt, kwargs, _recipe,
    ) = _fixture(tmp_path, monkeypatch)
    try:
        source_structure.write_bytes(source_structure.read_bytes() + b"\nSYNTHETIC_TEST_TAMPER")
        with pytest.raises(ValueError, match="producer structure bytes do not match"):
            pipeline.import_existing_structure_candidate(target_run_id, **kwargs)
        assert not (target_root / "prebuilt_candidate_imports").exists()
        assert pipeline.lifecycle.prebuilt_candidate_imports(target_run_id) == []
    finally:
        pipeline.close()


def test_import_rejects_cross_run_validator_binding(tmp_path: Path, monkeypatch):
    (
        pipeline, source_run_id, target_run_id, source_root, target_root,
        source_structure, source_receipt, kwargs, recipe,
    ) = _fixture(tmp_path, monkeypatch)
    try:
        # Produce a structurally valid file and Validator report that both claim
        # a different producer Run. Their internal hashes agree, but the actual
        # source Run's official Inventory/Selection remain bound to source_run_id.
        from ase.io import read, write

        atoms = read(source_structure.as_posix(), format="extxyz")
        embedded = json.loads(atoms.info["pipeline_finite_cluster_provenance_json"])
        foreign_run_id = "SYNTHETIC_TEST_foreign_producer_run"
        foreign_binding = deepcopy(recipe["project_run_binding"])
        foreign_binding["project_run_id"] = foreign_run_id
        for name in ("manifest", "inventory", "selection"):
            foreign_binding[name]["project_run_id"] = foreign_run_id
        embedded["project_run_binding"] = foreign_binding
        atoms.info["pipeline_finite_cluster_provenance_json"] = json.dumps(
            embedded, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        foreign_structure = tmp_path / "foreign-producer-structure.extxyz"
        write(foreign_structure.as_posix(), atoms, format="extxyz")
        foreign_recipe = deepcopy(recipe)
        foreign_recipe["project_run_binding"] = foreign_binding
        foreign_sha = hashlib.sha256(foreign_structure.read_bytes()).hexdigest()
        foreign_output = {
            "path": foreign_structure.as_posix(),
            "sha256": foreign_sha,
            "size_bytes": foreign_structure.stat().st_size,
            "format_id": "extxyz",
        }
        foreign_report = MODEL_PLUGIN_REGISTRY.invoke(
            "validate_finite_cluster_build_readback",
            {**foreign_recipe, "output_record": foreign_output},
            output_dir=tmp_path / "validation-foreign",
        )
        assert foreign_report["status"] == "PASS", foreign_report
        foreign_receipt_path = Path(foreign_report["report_path"])
        # Prove the foreign report is internally sound before asserting that
        # the importer rejects its producer-Run identity.
        _assert_persisted_validator_report(foreign_receipt_path)
        kwargs["source_structure_path"] = foreign_structure.as_posix()
        kwargs["source_validator_receipt_path"] = foreign_receipt_path.as_posix()
        kwargs["expected_structure_sha256"] = foreign_sha
        kwargs["expected_structure_size_bytes"] = foreign_structure.stat().st_size
        kwargs["expected_validator_receipt_file_sha256"] = foreign_report["report_file_sha256"]
        with pytest.raises(ValueError, match="^structure embedded producer Run binding is invalid$"):
            pipeline.import_existing_structure_candidate(target_run_id, **kwargs)
        assert source_structure.is_file() and source_receipt.is_file()
        assert not (target_root / "prebuilt_candidate_imports").exists()
        assert pipeline.lifecycle.prebuilt_candidate_imports(target_run_id) == []
    finally:
        pipeline.close()


def test_import_accepts_explicit_external_readonly_builder_and_receipt_files(
    tmp_path: Path, monkeypatch,
):
    (
        pipeline, source_run_id, target_run_id, source_root, target_root,
        source_structure, source_receipt, kwargs, _recipe,
    ) = _fixture(tmp_path, monkeypatch)
    try:
        external_root = tmp_path / "outside-producer-run"
        external_root.mkdir()
        external_structure = external_root / "source-structure.extxyz"
        external_receipt = external_root / "source-validator-report.json"
        external_structure.write_bytes(source_structure.read_bytes())
        external_receipt.write_bytes(source_receipt.read_bytes())
        kwargs["source_structure_path"] = external_structure.as_posix()
        kwargs["source_validator_receipt_path"] = external_receipt.as_posix()

        result = pipeline.import_existing_structure_candidate(target_run_id, **kwargs)
        record = pipeline.lifecycle.prebuilt_candidate_import(target_run_id, result["candidate_id"])
        assert record is not None
        assert record["producer"]["structure"]["path_scope"] == "EXTERNAL_READ_ONLY"
        assert record["producer"]["structure"]["source_uri"] == external_structure.resolve().as_uri()
        assert record["producer"]["validator_receipt_reference"]["path_scope"] == "EXTERNAL_READ_ONLY"
        assert record["producer"]["validator_receipt_reference"]["source_uri"] == external_receipt.resolve().as_uri()
        assert external_structure.read_bytes() == source_structure.read_bytes()
        assert external_receipt.read_bytes() == source_receipt.read_bytes()
        assert (target_root / result["structure_relative_path"]).read_bytes() == external_structure.read_bytes()
        assert source_run_id != target_run_id
    finally:
        pipeline.close()


def test_import_rejects_pass_only_receipt_even_when_file_sha_is_correct(tmp_path: Path, monkeypatch):
    (
        pipeline, _source_run_id, target_run_id, _source_root, target_root,
        _source_structure, source_receipt, kwargs, _recipe,
    ) = _fixture(tmp_path, monkeypatch)
    try:
        source_receipt.write_text(
            json.dumps({"status": "PASS"}, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )
        kwargs["expected_validator_receipt_file_sha256"] = hashlib.sha256(
            source_receipt.read_bytes()
        ).hexdigest()
        with pytest.raises(ValueError, match="schema/identity is unsupported"):
            pipeline.import_existing_structure_candidate(target_run_id, **kwargs)
        assert not (target_root / "prebuilt_candidate_imports").exists()
        assert pipeline.lifecycle.prebuilt_candidate_imports(target_run_id) == []
    finally:
        pipeline.close()


def test_import_rejects_wrong_target_binding(tmp_path: Path, monkeypatch):
    (
        pipeline, _source_run_id, target_run_id, _source_root, target_root,
        _source_structure, _source_receipt, kwargs, _recipe,
    ) = _fixture(tmp_path, monkeypatch)
    try:
        kwargs["target_id"] = "SYNTHETIC_TEST_wrong_target"
        with pytest.raises(ValueError, match="not the consumer Run's exact official Selection target"):
            pipeline.import_existing_structure_candidate(target_run_id, **kwargs)
        assert not (target_root / "prebuilt_candidate_imports").exists()
        assert pipeline.lifecycle.prebuilt_candidate_imports(target_run_id) == []
    finally:
        pipeline.close()
