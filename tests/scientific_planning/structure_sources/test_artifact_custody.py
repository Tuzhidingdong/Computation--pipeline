"""SYNTHETIC_TEST coverage for the Pipeline -> Data_analysis custody adapter.

These tests use an injected in-memory/file-backed API shim. They do not claim
that the real Data_analysis integration branch was exercised.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
import json
import shutil

import pytest

from pipeline_contracts.scientific_planning.structure_sources import artifact_custody as custody


SYNTHETIC_CIF = b"""data_synthetic_custody
_chemical_formula_sum 'Cu O'
_cell_length_a 4.0
_cell_length_b 4.0
_cell_length_c 4.0
_cell_angle_alpha 90
_cell_angle_beta 90
_cell_angle_gamma 90
_space_group_name_H-M_alt 'P 1'
_space_group_IT_number 1
loop_
_space_group_symop_operation_xyz
'x,y,z'
loop_
_atom_site_label
_atom_site_type_symbol
_atom_site_fract_x
_atom_site_fract_y
_atom_site_fract_z
_atom_site_occupancy
Cu1 Cu 0 0 0 1
O1 O 0.5 0.5 0.5 1
"""


class SyntheticDataAnalysisAPI:
    """Small file-backed stand-in for the four public Data_analysis APIs."""

    def __init__(self, project_root: Path):
        self.project_root = project_root
        self.records: dict[str, dict] = {}
        self.paths: dict[str, Path] = {}
        self.register_calls = 0
        self._counter = 0

    def register_inputs(self, project_root, input_path, *, source_class="unknown", received_from=None):
        assert Path(project_root).resolve() == self.project_root.resolve()
        source = Path(input_path)
        assert source.is_file()
        self.register_calls += 1
        self._counter += 1
        artifact_id = f"ART-SYNTHETIC-{self._counter:04d}"
        payload = source.read_bytes()
        target = (
            self.project_root / "data" / "original_received"
            / f"BATCH-SYNTHETIC-{self._counter:04d}" / source.name
        )
        target.parent.mkdir(parents=True, exist_ok=False)
        shutil.copyfile(source, target)
        digest = sha256(payload).hexdigest()
        record = {
            "schema_version": "1.0.0",
            "artifact_id": artifact_id,
            "custody_class": "original_as_received",
            "storage_mode": "local_copy",
            "source_class": source_class,
            "original_name": source.name,
            "stored_relative_path": target.relative_to(self.project_root).as_posix(),
            "size_bytes": len(payload),
            "sha256": digest,
            "format": {
                "format_id": "cif",
                "confidence": "extension_candidate",
                "method": "extension_or_container",
                "notes": [],
            },
            "format_id": "cif",
            "received_from": received_from,
        }
        self.records[artifact_id] = record
        self.paths[artifact_id] = target
        return {
            "batch_id": f"BATCH-SYNTHETIC-{self._counter:04d}",
            "registered_count": 1,
            "artifact_ids": [artifact_id],
            "failures": [],
        }

    def load_artifact_record(self, project_root, artifact_id):
        assert Path(project_root).resolve() == self.project_root.resolve()
        try:
            return dict(self.records[artifact_id])
        except KeyError as exc:
            raise FileNotFoundError(artifact_id) from exc

    def resolve_artifact_path(self, project_root, artifact_id):
        self.load_artifact_record(project_root, artifact_id)
        path = self.paths[artifact_id]
        if path.is_symlink() or not path.is_file():
            raise ValueError("unsafe synthetic Artifact path")
        expected = self.records[artifact_id]
        payload = path.read_bytes()
        if len(payload) != expected["size_bytes"] or sha256(payload).hexdigest() != expected["sha256"]:
            raise ValueError("synthetic Artifact SHA-256 or size mismatch")
        return path

    @contextmanager
    def open_artifact(self, project_root, artifact_id):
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


def _context(tmp_path: Path):
    data_root = tmp_path / "data-analysis-project"
    project_id = "SYNTHETIC_TEST-project"
    project_run_id = "SYNTHETIC_TEST-run-001"
    run_root = tmp_path / "pipeline-output" / project_run_id
    data_root.mkdir()
    run_root.mkdir(parents=True)
    (run_root / "manifest.json").write_text(
        json.dumps({"project": {"project_id": project_id}}) + "\n",
        encoding="utf-8",
    )
    context = custody.ProjectRunContext(
        project_id=project_id,
        project_run_id=project_run_id,
        data_analysis_project_root=data_root,
        run_root=run_root,
    )
    fake = SyntheticDataAnalysisAPI(data_root)
    return context, fake, fake.bind()


def _kwargs(context, api, *, payload=SYNTHETIC_CIF, source_record_id="12345"):
    return {
        "source_bytes": payload,
        "source_filename": f"{source_record_id}.cif",
        "source_format": "cif",
        "source_record_id": source_record_id,
        "source_uri": f"https://www.crystallography.net/cod/{source_record_id}.cif",
        "query_context": {
            "query_id": "SYNTHETIC_TEST-query-001",
            "filters": {"required_elements": ["Cu", "O"], "excluded_elements": ["Sn"]},
            "query_url": "https://www.crystallography.net/cod/result?el1=Cu&el2=O",
        },
        "retrieved_at_utc": "2026-11-30T10:00:00Z",
        "license_metadata": {
            "name": "CC0 1.0",
            "url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "spdx_id": "CC0-1.0",
        },
        "project_context": context,
        "api": api,
    }


def test_synthetic_register_readback_is_byte_exact_and_emits_existing_refs(tmp_path):
    context, fake, api = _context(tmp_path)
    kwargs = _kwargs(context, api)
    original = bytes(SYNTHETIC_CIF)
    kwargs["source_bytes"] = original
    result = custody.register_source_bytes(**kwargs)

    assert result.data == original
    assert result.content_bytes == original
    assert result.sha256 == sha256(original).hexdigest()
    assert result.byte_size == len(original)
    assert result.size_bytes == len(original)
    assert result.read_back_verification["verified"] is True
    assert result.read_back_verification["opened_through"] == "data_analysis.artifact_store.open_artifact"
    assert Path(result.resolved_artifact_path).read_bytes() == original
    assert result.path == result.resolved_artifact_path
    assert result.verified_record_metadata["artifact_id"] == result.artifact_id
    assert result.format["format_id"] == "cif"
    assert result.as_model_recipe_object_ref() == {
        "object_type": "DataAnalysisArtifact",
        "object_id": result.artifact_id,
        "schema_version": "1.0.0",
        "sha256": result.sha256,
    }
    fragment_ref = result.as_fragment_source_ref()
    assert fragment_ref["artifact_id"] == result.artifact_id
    assert fragment_ref["path"] == str(fake.paths[result.artifact_id])
    assert Path(fragment_ref["path"]).read_bytes() == original
    assert fragment_ref["size_bytes"] == len(original)
    assert fragment_ref["format_id"] == "cif"
    assert result.source_evidence_ref["evidence_id"].startswith("SOURCE-")
    assert result.as_fragment_evidence_ref()["evidence_id"] == result.source_evidence_ref["evidence_id"]
    assert result.as_structure_candidate_artifact_ref() == {
        "artifact_id": result.artifact_id,
        "sha256": result.sha256,
    }
    assert result.as_candidate_fragment_source_ref() == {
        "artifact_id": result.artifact_id,
        "sha256": result.sha256,
        "uri": "https://www.crystallography.net/cod/12345.cif",
    }
    assert fake.register_calls == 1

    sidecar_path = context.run_root / "source_artifact_refs.json"
    sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))
    body = {key: value for key, value in sidecar.items() if key != "sidecar_sha256"}
    assert sidecar["sidecar_sha256"] == custody._json_sha256(body)
    entry = sidecar["entries"][0]
    assert entry["artifact_id"] == result.artifact_id
    assert entry["source_descriptor"]["source_record_id"] == "12345"
    assert entry["source_descriptor"]["query_context"]["filter_hash"] == custody._json_sha256(
        _kwargs(context, api)["query_context"]["filters"]
    )
    assert entry["source_descriptor"]["license"]["spdx_id"] == "CC0-1.0"
    assert entry["source_evidence_ref"]["source_artifact_ids"] == [result.artifact_id]
    assert entry["source_evidence_ref"]["source_hashes"] == {result.artifact_id: result.sha256}
    assert entry["source_evidence_ref"]["source_locator"] == kwargs["source_uri"]
    assert entry["source_evidence_ref"]["contract_id"] == "pipeline_contracts.models.EvidenceRef"
    assert entry["source_evidence_ref"]["contract_version"] == "1.0.0"
    from pipeline_contracts.models import EvidenceRef
    validated_evidence = EvidenceRef(
        evidence_id=entry["source_evidence_ref"]["evidence_id"],
        source_artifact_ids=tuple(entry["source_evidence_ref"]["source_artifact_ids"]),
        source_hashes=entry["source_evidence_ref"]["source_hashes"],
        source_locator=entry["source_evidence_ref"]["source_locator"],
        contract_id=entry["source_evidence_ref"]["contract_id"],
        contract_version=entry["source_evidence_ref"]["contract_version"],
    )
    assert validated_evidence.source_artifact_ids == (result.artifact_id,)
    assert entry["source_descriptor_sha256"] == custody._json_sha256(entry["source_descriptor"])
    assert not list(context.data_analysis_project_root.rglob("*.tmp"))
    assert not list(context.run_root.glob(".*.tmp"))


def test_synthetic_same_source_reentry_reuses_verified_artifact_id(tmp_path):
    context, fake, api = _context(tmp_path)
    first = custody.register_source_bytes(**_kwargs(context, api))
    second = custody.register_source_bytes(**_kwargs(context, api))

    assert first.artifact_id == second.artifact_id
    assert first.sha256 == second.sha256
    assert fake.register_calls == 1
    assert len(json.loads((context.run_root / "source_artifact_refs.json").read_text())["entries"]) == 1


def test_synthetic_cod_entry_handoff_uses_original_cif_bytes_and_preserves_receipt(tmp_path):
    context, fake, api = _context(tmp_path)
    source_sha = sha256(SYNTHETIC_CIF).hexdigest()
    cod_record = {
        "record_type": "COD_EXPERIMENTAL_STRUCTURE_SOURCE",
        "source": {
            "database": "Crystallography Open Database",
            "cod_id": "12345",
            "canonical_uri": "https://www.crystallography.net/cod/12345.cif",
            "retrieved_at_utc": "2026-11-30T10:00:00Z",
            "license": "CC0 1.0; COD-contributed structure data are dedicated to the public domain.",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
            "official_api_documentation": "https://wiki.crystallography.net/RESTful_API/",
            "source_metadata": {"_chemical_formula_sum": "Cu O"},
            "bibliography": {"doi": "10.0000/SYNTHETIC_TEST"},
            "cif_retrieval_receipt": {
                "requested_at_utc": "2026-11-30T09:59:59Z",
                "completed_at_utc": "2026-11-30T10:00:00Z",
                "http_status": 200,
                "response_url": "https://www.crystallography.net/cod/12345.cif",
                "response_bytes": len(SYNTHETIC_CIF),
                "sha256": source_sha,
                "byte_count": len(SYNTHETIC_CIF),
            },
        },
        "raw_cif_artifact": {
            "artifact_id": "COD-CIF:12345",
            "format_id": "cif",
            "uri": "https://www.crystallography.net/cod/12345.cif",
            "sha256": source_sha,
            "byte_count": len(SYNTHETIC_CIF),
        },
        "evidence_ref_candidate": {
            "evidence_id": f"COD-CIF-12345-{source_sha[:16]}",
        },
    }
    entry = SimpleNamespace(record=cod_record, cif_bytes=SYNTHETIC_CIF)
    result = custody.register_cod_entry(
        entry,
        query_context={
            "query_id": "SYNTHETIC_TEST-cod-query",
            "filters": {"required_elements": ["Cu", "O"]},
        },
        project_context=context,
        api=api,
    )

    assert result.data == SYNTHETIC_CIF
    assert result.sha256 == source_sha
    assert result.source_record_id == "12345"
    descriptor = result.source_descriptor
    assert descriptor["source_record_type"] == "COD_EXPERIMENTAL_STRUCTURE_SOURCE"
    assert descriptor["source_uri"] == cod_record["source"]["canonical_uri"]
    assert descriptor["license"]["spdx_id"] == "CC0-1.0"
    assert descriptor["source_metadata"]["cod_id"] == "12345"
    assert descriptor["source_metadata"]["cif_retrieval_receipt"]["http_status"] == 200
    assert result.source_evidence_ref["evidence_id"] == cod_record["evidence_ref_candidate"]["evidence_id"]


def test_synthetic_unknown_artifact_id_is_rejected(tmp_path):
    context, fake, api = _context(tmp_path)
    with pytest.raises(FileNotFoundError):
        custody.read_verified_source_artifact(context.data_analysis_project_root, "ART-UNKNOWN", api=api)


def test_synthetic_wrong_expected_sha_is_rejected_before_open(tmp_path):
    context, fake, api = _context(tmp_path)
    result = custody.register_source_bytes(**_kwargs(context, api))
    with pytest.raises(custody.ArtifactCustodyError, match="does not match expected"):
        custody.read_verified_source_artifact(
            context.data_analysis_project_root,
            result.artifact_id,
            expected_sha256="0" * 64,
            api=api,
        )


def test_synthetic_tampered_bytes_are_rejected_by_artifact_api_readback(tmp_path):
    context, fake, api = _context(tmp_path)
    result = custody.register_source_bytes(**_kwargs(context, api))
    stored_path = fake.paths[result.artifact_id]
    stored_path.write_bytes(b"tampered after registration")
    with pytest.raises(ValueError, match="SHA-256 or size mismatch"):
        custody.read_verified_source_artifact(
            context.data_analysis_project_root, result.artifact_id, api=api
        )


def test_synthetic_sidecar_tampering_is_rejected_on_reentry(tmp_path):
    context, fake, api = _context(tmp_path)
    custody.register_source_bytes(**_kwargs(context, api))
    sidecar_path = context.run_root / "source_artifact_refs.json"
    sidecar = json.loads(sidecar_path.read_text())
    sidecar["entries"][0]["source_descriptor"]["source_record_id"] = "different"
    sidecar_path.write_text(json.dumps(sidecar), encoding="utf-8")
    with pytest.raises(custody.ArtifactCustodyError, match="sidecar SHA-256 mismatch"):
        custody.register_source_bytes(**_kwargs(context, api))
    assert fake.register_calls == 1


def test_synthetic_symlinked_project_root_is_rejected(tmp_path):
    context, fake, api = _context(tmp_path)
    alias = tmp_path / "project-alias"
    try:
        alias.symlink_to(context.data_analysis_project_root, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable on this test platform")
    with pytest.raises(ValueError, match="must not be a symlink"):
        custody.read_verified_source_artifact(alias, "ART-NOT-REACHED", api=api)


@pytest.mark.parametrize(
    "query_context",
    [
        None,
        {"query_id": "missing-filter"},
        {"query_id": "bad-hash", "filters": {"el1": "Cu"}, "filter_hash": "0" * 64},
    ],
)
def test_synthetic_malformed_query_context_is_rejected(tmp_path, query_context):
    context, fake, api = _context(tmp_path)
    kwargs = _kwargs(context, api)
    kwargs["query_context"] = query_context
    with pytest.raises((TypeError, ValueError)):
        custody.register_source_bytes(**kwargs)
    assert fake.register_calls == 0


def test_synthetic_malformed_evidence_sha_is_rejected(tmp_path):
    context, fake, api = _context(tmp_path)
    kwargs = _kwargs(context, api)
    kwargs["evidence_ref"] = {
        "evidence_id": "SYNTHETIC_TEST-evidence",
        "source_locator": kwargs["source_uri"],
        "source_sha256": "f" * 64,
        "locator": {"kind": "record", "value": kwargs["source_record_id"]},
    }
    with pytest.raises(ValueError, match="source-byte SHA-256"):
        custody.register_source_bytes(**kwargs)
    assert fake.register_calls == 0


def test_synthetic_missing_project_run_context_is_rejected(tmp_path):
    context, fake, api = _context(tmp_path)
    kwargs = {
        key: value for key, value in _kwargs(context, api).items()
        if key != "project_context"
    }
    with pytest.raises(TypeError):
        custody.register_source_bytes(**kwargs)
    assert fake.register_calls == 0


def test_synthetic_interrupted_staging_cleans_temp_directory_and_does_not_register(tmp_path, monkeypatch):
    context, fake, api = _context(tmp_path)
    observed = {}

    def fail_after_partial_write(directory, filename, payload):
        observed["directory"] = directory
        (directory / filename).write_bytes(payload[:10])
        raise OSError("SYNTHETIC_TEST interrupted staging")

    monkeypatch.setattr(custody, "_write_staged_file", fail_after_partial_write)
    with pytest.raises(OSError, match="interrupted staging"):
        custody.register_source_bytes(**_kwargs(context, api))
    assert fake.register_calls == 0
    assert observed["directory"].exists() is False


def test_synthetic_non_json_source_metadata_is_rejected_before_staging(tmp_path):
    context, fake, api = _context(tmp_path)
    kwargs = _kwargs(context, api)
    kwargs["source_metadata"] = {"not_json": float("nan")}
    with pytest.raises(ValueError):
        custody.register_source_bytes(**kwargs)
    assert fake.register_calls == 0


def test_real_pinned_data_analysis_api_when_installed(tmp_path):
    """Optional real API test; skipped unless exact pinned source blobs are installed."""
    try:
        api = custody.production_data_analysis_api()
    except custody.DataAnalysisAPIUnavailableError as exc:
        pytest.skip(f"REAL_API_ENVIRONMENT_BLOCKER: {exc}")

    context, _, _ = _context(tmp_path)
    # Real Data_analysis registration uses its official local project layout.
    result = custody.register_source_bytes(**_kwargs(context, api))
    assert result.data == SYNTHETIC_CIF
    assert result.read_back_verification["verified"] is True
    assert result.data_analysis_api["commit_sha"] == custody.DATA_ANALYSIS_COMMIT_SHA



def test_synthetic_changed_query_reuses_artifact_and_retains_new_observation(tmp_path):
    context, fake, api = _context(tmp_path)
    first = custody.register_source_bytes(**_kwargs(context, api))
    second_kwargs = _kwargs(context, api)
    second_kwargs["query_context"] = {
        "query_id": "SYNTHETIC_TEST-query-002",
        "filters": {"required_elements": ["Cu", "O"], "excluded_elements": ["Zn"]},
        "query_url": "https://www.crystallography.net/cod/result?el1=Cu&el2=O&nel1=Zn",
    }
    second_kwargs["retrieved_at_utc"] = "2026-11-30T10:05:00Z"
    second_kwargs["source_metadata"] = {"retrieval_note": "SYNTHETIC_TEST second query"}
    second = custody.register_source_bytes(**second_kwargs)

    assert first.artifact_id == second.artifact_id
    assert fake.register_calls == 1
    sidecar = json.loads((context.run_root / "source_artifact_refs.json").read_text())
    entry = sidecar["entries"][0]
    assert len(entry["observations"]) == 2
    assert {
        item["query_context"]["query_id"] for item in entry["observations"]
    } == {"SYNTHETIC_TEST-query-001", "SYNTHETIC_TEST-query-002"}
    assert all(
        item["observation_sha256"] == custody._json_sha256({
            key: value for key, value in item.items() if key != "observation_sha256"
        })
        for item in entry["observations"]
    )


def test_synthetic_artifact_symlink_is_rejected(tmp_path):
    context, fake, api = _context(tmp_path)
    result = custody.register_source_bytes(**_kwargs(context, api))
    stored_path = fake.paths[result.artifact_id]
    outside = tmp_path / "outside.cif"
    outside.write_bytes(SYNTHETIC_CIF)
    stored_path.unlink()
    try:
        stored_path.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("file symlinks are unavailable on this test platform")
    with pytest.raises(ValueError, match="unsafe synthetic Artifact path"):
        custody.read_verified_source_artifact(
            context.data_analysis_project_root, result.artifact_id, api=api
        )
