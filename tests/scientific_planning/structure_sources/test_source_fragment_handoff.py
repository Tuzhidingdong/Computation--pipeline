from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import json
import shutil

import pytest

from pipeline_contracts.scientific_planning.structure_sources import (
    FragmentExtractionRequest,
    ProjectRunContext,
    SourceFragmentHandoffError,
    artifact_custody as custody,
    handoff_discovered_source_to_fragments,
)


SYNTHETIC_CIF = b"""data_handoff_fixture
_cell_length_a 10.0
_cell_length_b 11.0
_cell_length_c 12.0
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_name_H-M_alt 'P 1'
_space_group_IT_number 1
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
C1 C 0.100 0.000 0.000 1.0
O1 O 0.200 0.000 0.000 1.0
"""


def _canonical_sha(value):
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return sha256(payload).hexdigest()


class SyntheticDataAnalysisAPI:
    """SYNTHETIC_TEST-only file-backed shim for the four public custody APIs."""

    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.records = {}
        self.paths = {}
        self.register_calls = 0
        self.open_calls = 0
        self.counter = 0

    def register_inputs(self, project_root, input_path, *, source_class="unknown", received_from=None):
        assert Path(project_root).resolve() == self.project_root.resolve()
        source_path = Path(input_path)
        payload = source_path.read_bytes()
        self.register_calls += 1
        self.counter += 1
        artifact_id = f"ART-SYNTHETIC-{self.counter:04d}"
        stored_path = (
            self.project_root / "data" / "original_received"
            / f"BATCH-SYNTHETIC-{self.counter:04d}" / source_path.name
        )
        stored_path.parent.mkdir(parents=True, exist_ok=False)
        shutil.copyfile(source_path, stored_path)
        digest = sha256(payload).hexdigest()
        format_id = source_path.suffix.lower().lstrip(".")
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "storage_mode": "local_copy",
            "source_class": source_class,
            "original_name": source_path.name,
            "stored_relative_path": stored_path.relative_to(self.project_root).as_posix(),
            "size_bytes": len(payload),
            "sha256": digest,
            "format": {
                "format_id": format_id,
                "confidence": "extension_candidate",
                "method": "extension_or_container",
                "notes": [],
            },
            "format_id": format_id,
            "received_from": received_from,
        }
        self.records[artifact_id] = record
        self.paths[artifact_id] = stored_path
        return {
            "batch_id": f"BATCH-SYNTHETIC-{self.counter:04d}",
            "registered_count": 1,
            "artifact_ids": [artifact_id],
            "failures": [],
        }

    def load_artifact_record(self, project_root, artifact_id):
        assert Path(project_root).resolve() == self.project_root.resolve()
        return dict(self.records[artifact_id])

    def resolve_artifact_path(self, project_root, artifact_id):
        self.load_artifact_record(project_root, artifact_id)
        return self.paths[artifact_id]

    @contextmanager
    def open_artifact(self, project_root, artifact_id):
        self.open_calls += 1
        path = self.resolve_artifact_path(project_root, artifact_id)
        with path.open("rb") as stream:
            yield stream

    def bind(self):
        return custody.DataAnalysisAPI(
            register_inputs=self.register_inputs,
            open_artifact=self.open_artifact,
            resolve_artifact_path=self.resolve_artifact_path,
            load_artifact_record=self.load_artifact_record,
            metadata={
                "repository": "SYNTHETIC_TEST",
                "commit_sha": "SYNTHETIC_TEST",
                "api_contract_version": "SYNTHETIC_TEST",
                "verification": "SYNTHETIC_INJECTED_API",
            },
        )


def _context(tmp_path):
    project_root = tmp_path / "data-analysis-project"
    run_root = tmp_path / "pipeline-output" / "run-synthetic-001"
    project_root.mkdir()
    run_root.mkdir(parents=True)
    (run_root / "manifest.json").write_text(
        json.dumps({"project": {"project_id": "SYNTHETIC_TEST-project"}}) + "\n",
        encoding="utf-8",
    )
    context = custody.ProjectRunContext(
        project_id="SYNTHETIC_TEST-project",
        project_run_id="run-synthetic-001",
        data_analysis_project_root=project_root,
        run_root=run_root,
    )
    fake = SyntheticDataAnalysisAPI(project_root)
    return context, fake, fake.bind()


def _discovery_entry(tmp_path, payload=SYNTHETIC_CIF):
    digest = sha256(payload).hexdigest()
    cod_id = "12345"
    external_id = f"COD-CIF:{cod_id}"
    uri = f"https://www.crystallography.net/cod/{cod_id}.cif"
    evidence_id = f"COD-CIF-{cod_id}-{digest[:16]}"
    raw_path = tmp_path / "discovery-output" / f"{cod_id}.cif"
    raw_path.parent.mkdir(parents=True)
    raw_path.write_bytes(payload)
    receipt = {
        "requested_at_utc": "2026-12-01T10:00:00Z",
        "completed_at_utc": "2026-12-01T10:00:02Z",
        "http_status": 200,
        "response_url": uri,
        "response_bytes": len(payload),
        "sha256": digest,
        "byte_count": len(payload),
    }
    return {
        "cod_id": cod_id,
        "query_contexts": [{
            "query_id": "cu_c_o_no_h_excluding_sn",
            "query_kind": "required_elements",
            "query_parameters": {
                "query_id": "cu_c_o_no_h_excluding_sn",
                "required_elements": ["Cu", "C", "O"],
                "excluded_elements": ["Sn"],
            },
            "query_url": "https://www.crystallography.net/cod/result?el1=Cu&el2=C&el3=O",
        }],
        "cif_retrieval_status": "FETCHED_AND_PARSED",
        "match_class": "composition_only_candidate",
        "decision_required_before_substitution": True,
        "target_assessments": [{"system_id": "Cu-20", "match_class": "composition_only_candidate"}],
        "source_record": {
            "schema_version": "1.0.0",
            "record_type": "COD_EXPERIMENTAL_STRUCTURE_SOURCE",
            "source": {
                "database": "Crystallography Open Database",
                "cod_id": cod_id,
                "query_used": "https://www.crystallography.net/cod/result?el1=Cu&el2=C&el3=O",
                "canonical_uri": uri,
                "retrieved_at_utc": receipt["completed_at_utc"],
                "license": "CC0 1.0",
                "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                "source_metadata": {"_cod_query_url": "https://www.crystallography.net/cod/result?el1=Cu&el2=C&el3=O"},
                "bibliography": {},
                "cif_retrieval_receipt": receipt,
            },
            "raw_cif_artifact": {
                "artifact_id": external_id,
                "format_id": "cif",
                "media_type": "chemical/x-cif",
                "uri": uri,
                "sha256": digest,
                "byte_count": len(payload),
                "local_path": str(raw_path),
                "registration_status": "EXTERNAL_SOURCE_NOT_REGISTERED",
                "retrieval_receipt": receipt,
            },
            "evidence_ref_candidate": {
                "evidence_id": evidence_id,
                "source_artifact_ids": [external_id],
                "source_hashes": {external_id: digest},
                "source_locator": uri,
                "contract_id": "pipeline_contracts.models.EvidenceRef",
                "contract_version": "1.0.0",
                "status": "CANDIDATE_EXTERNAL_SOURCE_NOT_YET_REGISTERED",
            },
        },
    }


def _base_component_plan():
    plan = {
        "schema_version": "component_plan/1.0.0",
        "plan_id": "SYNTHETIC_TEST-component-plan",
        "plan_sha256": "",
        "status": "PLANNED_UNAPPROVED",
        "target": {"target_id": "SYNTHETIC_TEST-target"},
        "source_evidence_refs": [],
        "source_artifact_refs": [],
        "decision_record_refs": [],
        "source_facts": [],
    }
    plan["plan_sha256"] = _canonical_sha({
        key: value for key, value in plan.items() if key != "plan_sha256"
    })
    return plan


def test_synthetic_public_handoff_registers_reopens_extracts_and_projects(tmp_path):
    pytest.importorskip("ase")
    context, fake, api = _context(tmp_path)
    entry = _discovery_entry(tmp_path)
    evidence_id = entry["source_record"]["evidence_ref_candidate"]["evidence_id"]
    external_id = entry["source_record"]["raw_cif_artifact"]["artifact_id"]
    request = FragmentExtractionRequest(
        artifact_id=external_id,
        fragment_id="ligand-source-order",
        role="ligand",
        evidence_ref_id=evidence_id,
        source_atom_ids=("O1", "C1"),
    )

    result = handoff_discovered_source_to_fragments(
        entry,
        [request],
        component_plan=_base_component_plan(),
        project_context=context,
        api=api,
    )

    assert result.status == "PARTIAL"
    assert fake.register_calls == 1
    assert fake.open_calls >= 2
    assert result.verified_source.data == SYNTHETIC_CIF
    assert result.verified_source.sha256 == sha256(SYNTHETIC_CIF).hexdigest()
    assert result.verified_source.byte_size == len(SYNTHETIC_CIF)
    assert result.verified_source.read_back_verification["verified"] is True

    record = result.extraction_result.fragment_records[0]
    assert record["source"]["artifact_id"] == result.verified_source.artifact_id
    assert record["source"]["sha256"] == result.verified_source.sha256
    assert record["source"]["uri"] == entry["source_record"]["raw_cif_artifact"]["uri"]
    assert record["evidence_ref"]["evidence_id"] == evidence_id
    assert record["atom_ids"] == ["C1", "O1"]
    assert record["parser"]["name"]
    assert record["parser"]["version"]
    assert record["connectivity_status"] == "UNRESOLVED"
    assert record["bonds"] == []
    assert record["extraction"]["unresolved_fields"]
    assert record["donor_atom_ids"] == []
    assert record["metal_anchor_atom_id"] is None

    projection = result.model_recipe_projection
    assert projection["source_artifact_refs"] == [result.verified_source.as_model_recipe_object_ref()]
    assert projection["evidence_refs"] == [result.verified_source.as_fragment_evidence_ref()]
    assert projection["fragment_records"] == [dict(record)]
    assert result.component_plan["source_artifact_refs"] == [
        result.verified_source.as_structure_candidate_artifact_ref()
    ]
    assert result.component_plan["source_evidence_refs"] == [
        result.verified_source.as_fragment_evidence_ref()
    ]
    assert result.component_plan["plan_sha256"] == _canonical_sha({
        key: value for key, value in result.component_plan.items() if key != "plan_sha256"
    })
    receipt = result.to_dict()
    assert receipt["read_back_verification"]["verified"] is True
    assert receipt["source_discovery_provenance"]["input_component_plan_sha256"] == _base_component_plan()["plan_sha256"]
    assert receipt["source_discovery_provenance"]["projected_component_plan_sha256"] == result.component_plan["plan_sha256"]
    assert "data" not in receipt
    assert "resolved_artifact_path" not in receipt
    assert "atoms" not in json.dumps(receipt)
    assert "local_path" not in json.dumps(receipt)


def test_synthetic_handoff_rejects_invalid_component_plan_before_registration(tmp_path):
    context, fake, api = _context(tmp_path)
    entry = _discovery_entry(tmp_path)
    evidence_id = entry["source_record"]["evidence_ref_candidate"]["evidence_id"]
    external_id = entry["source_record"]["raw_cif_artifact"]["artifact_id"]
    request = FragmentExtractionRequest(
        artifact_id=external_id,
        fragment_id="must-not-register-invalid-plan",
        role="ligand",
        evidence_ref_id=evidence_id,
        source_atom_ids=("O1",),
    )
    plan = _base_component_plan()
    plan["plan_sha256"] = "0" * 64

    with pytest.raises(SourceFragmentHandoffError) as error:
        handoff_discovered_source_to_fragments(
            entry,
            [request],
            component_plan=plan,
            project_context=context,
            api=api,
        )

    assert error.value.code == "COMPONENT_PLAN_HASH_MISMATCH"
    assert fake.register_calls == 0


def test_synthetic_handoff_rejects_discovery_byte_sha_before_registration(tmp_path):
    context, fake, api = _context(tmp_path)
    entry = _discovery_entry(tmp_path)
    evidence_id = entry["source_record"]["evidence_ref_candidate"]["evidence_id"]
    external_id = entry["source_record"]["raw_cif_artifact"]["artifact_id"]
    entry["source_record"]["raw_cif_artifact"]["sha256"] = "0" * 64
    request = FragmentExtractionRequest(
        artifact_id=external_id,
        fragment_id="must-not-register",
        role="ligand",
        evidence_ref_id=evidence_id,
        source_atom_ids=("O1",),
    )

    with pytest.raises(SourceFragmentHandoffError) as error:
        handoff_discovered_source_to_fragments(
            entry,
            [request],
            component_plan=_base_component_plan(),
            project_context=context,
            api=api,
        )

    assert error.value.code == "DISCOVERY_SOURCE_SHA_MISMATCH"
    assert fake.register_calls == 0
