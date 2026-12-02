from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import uuid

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
        path = Path(project_root).joinpath(*Path(record["stored_relative_path"]).parts)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == record["sha256"]
        return path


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
            "WAITING_FOR_NEXT_STEP_INPUT", "WAITING_FOR_DECISION",
            "BLOCKED_CAPABILITY", "BLOCKED_IMPLEMENTATION", "READY_FOR_NEXT_STEP",
        }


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
