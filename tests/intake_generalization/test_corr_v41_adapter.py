"""Acceptance tests for the CORR v4.1 adapter over the generic Intake compiler."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import textwrap

from pipeline_contracts.intake import SchemaPack
import projects.corr_dft_v4_1.intake_adapter as intake_adapter
from projects.corr_dft_v4_1.intake_compiler import compile_v41_intake


ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "projects" / "corr_dft_v4_1"
CATALOG = PROJECT / "intake_field_catalog.json"
PACK = PROJECT / "task_schema_pack.schema-pack.json"
MAPPING = PROJECT / "intake_adapter_map.json"
PROFILE = PROJECT / "project_profile.json"


def _write(tmp_path: Path, body: str, name: str = "owner_intake.toml") -> Path:
    path = tmp_path / name
    path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return path


def _base(body: str = "") -> str:
    return (
        'project_id = "corr_dft_v4_1"\n'
        'intake_schema_version = "1.0.0"\n'
        + textwrap.dedent(body).lstrip()
    )


def _legacy_evidence_id(field_path: str) -> str:
    digest = hashlib.sha256(
        f"corr_dft_v4_1:{field_path}".encode("utf-8")
    ).hexdigest()[:20]
    return f"intake-field-{digest}"


def test_schema_pack_maps_all_190_paths_in_order_and_keeps_all_41_objects_pending():
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    mapping = json.loads(MAPPING.read_text(encoding="utf-8"))
    pack = intake_adapter.load_v41_schema_pack()

    assert isinstance(pack, SchemaPack)
    catalog_paths = [item["path"] for item in catalog["fields"]]
    pack_paths = [item.field_path for item in pack.fields]
    mapped_paths = [item["schema_pack_field_path"] for item in mapping["fields"]]
    assert len(catalog_paths) == len(pack_paths) == len(mapped_paths) == 190
    assert catalog_paths == pack_paths == mapped_paths
    assert mapping["exact_path_mapping"] is True
    assert mapping["canonical_path_count"] == 190

    objects = [item for item in pack.fields if item.type == "object"]
    assert len(objects) == 41
    assert all(item.object_schema["status"] == "unspecified" for item in objects)
    sidecar = {item["canonical_path"]: item for item in mapping["fields"]}
    for item in catalog["fields"]:
        mapped = sidecar[item["path"]]
        assert mapped["canonical_path"] == item["path"]
        assert mapped["applicability_tags"] == item.get("applicability", [])
        assert mapped["profile_path"] == item.get("profile_path")
        if item["type"] == "object":
            assert mapped["schema_status"] == "unspecified_pending"

    # The generic parser reserves these root keys. The sidecar retains the legacy
    # policy, while the CORR adapter validates and projects the required metadata.
    by_path = {item.field_path: item for item in pack.fields}
    assert by_path["project_id"].missing_behavior == "pending"
    assert by_path["intake_schema_version"].missing_behavior == "pending"
    assert sidecar["project_id"]["missing_behavior"] == "input_error"
    assert sidecar["intake_schema_version"]["missing_behavior"] == "input_error"


def test_public_v41_entrypoint_uses_generic_compiler_and_registered_corr_adapter(tmp_path, monkeypatch):
    source = _write(tmp_path, _base())
    real_compile = intake_adapter.compile_intake
    calls = []

    def tracked_compile(*args, **kwargs):
        calls.append(kwargs)
        return real_compile(*args, **kwargs)

    monkeypatch.setattr(intake_adapter, "compile_intake", tracked_compile)
    result = compile_v41_intake(source)

    assert len(calls) == 1
    assert isinstance(calls[0]["schema_pack"], SchemaPack)
    assert calls[0]["schema_pack"].schema_pack_id == "org.tuzhidingdong.corr-dft-v4-1"
    assert calls[0]["adapter"].adapter_id == "corr_dft_v4_1.wp1.v1"
    handoff = result.manifest["adapter_handoff"]
    assert handoff["adapter_id"] == "corr_dft_v4_1.wp1.v1"
    assert handoff["result"]["resolver_registered"] is True
    assert handoff["result"]["canonical_field_count"] == 190
    assert handoff["result"]["unspecified_pending_object_count"] == 41


def test_owner_claims_keep_legacy_ids_exact_source_sha_and_original_line_locators(tmp_path):
    source = _write(tmp_path, _base("""
        [project]
        scientific_role = "SYNTHETIC_TEST: scope locator"

        [systems."Cu-20"]
        system_id = "Cu-20"
    """))
    source_sha = hashlib.sha256(source.read_bytes()).hexdigest()
    manifest = compile_v41_intake(source).manifest
    claims = {item["field_path"]: item for item in manifest["claims"]}
    evidence = {item["field_path"]: item for item in manifest["evidence"]}

    expected_lines = {
        "project_id": 1,
        "intake_schema_version": 2,
        "project.scientific_role": 4,
        "systems.Cu-20.system_id": 7,
    }
    for path, line in expected_lines.items():
        assert claims[path]["claim_id"] == _legacy_evidence_id(path)
        assert claims[path]["evidence_ids"] == [_legacy_evidence_id(path)]
        assert claims[path]["source_sha256"] == source_sha
        assert evidence[path]["evidence_id"] == _legacy_evidence_id(path)
        assert evidence[path]["source_sha256"] == source_sha
        assert evidence[path]["source"]["file"] == source.name
        assert evidence[path]["source"]["line"] == line
        assert evidence[path]["source"]["record"] == f"line={line};field={path}"

    assert claims["systems.Cu-20.system_id"]["context"] == {"system_id": "Cu-20"}
    assert manifest["source_document"]["sha256"] == source_sha
    assert manifest["source_document"]["size_bytes"] == len(source.read_bytes())
    assert manifest["intake_source"]["sha256"] == source_sha
    assert not any(item.get("blocks_execution") for item in manifest["diagnostics"])


def test_profile_path_aliases_remain_profile_only_and_never_become_owner_claims(tmp_path):
    source = _write(tmp_path, _base())
    profile_bytes = PROFILE.read_bytes()
    profile = json.loads(profile_bytes)
    manifest = compile_v41_intake(source).manifest

    owner_paths = {item["field_path"] for item in manifest["claims"]}
    row = next(
        item for item in manifest["profile_reconciliation"]
        if item["field"] == "method.scf.geometry_optimization"
    )
    expected = profile["method"]["scf_eps_scf_ha"]["geometry_optimization"]
    assert row["profile_value"] == expected
    assert row["status"] == "profile_only"
    assert "method.scf.geometry_optimization" not in owner_paths
    assert manifest["profile_overlay"]["values"] == profile
    assert manifest["profile_overlay"]["profile_source"] == "projects/corr_dft_v4_1/project_profile.json"
    assert manifest["profile_overlay"]["profile_sha256"] == hashlib.sha256(profile_bytes).hexdigest()
    provenance = manifest["profile_field_provenance"]["method.scf.geometry_optimization"]
    assert provenance["source_kind"] == "profile"
    assert provenance["evidence_ids"] == []


def test_unspecified_object_values_keep_raw_payload_sha_and_pending_status_without_claim(tmp_path):
    source = _write(tmp_path, _base("""
        [model_recipe]
        parameters = { arbitrary_owner_key = "SYNTHETIC_TEST: opaque payload" }
    """))
    manifest = compile_v41_intake(source).manifest
    path = "model_recipe.parameters"
    pending = next(
        item for item in manifest["unresolved_structured_fields"]
        if item.get("field_path") == path
    )
    evidence = next(
        item for item in manifest["evidence"]
        if item.get("field_path") == path
    )
    claims = {item["field_path"] for item in manifest["claims"]}

    assert pending["status"] == "pending"
    assert pending["schema_status"] == "unspecified_pending"
    assert pending["raw_value"] == {
        "arbitrary_owner_key": "SYNTHETIC_TEST: opaque payload"
    }
    assert len(pending["object_sha256"]) == 64
    assert pending["object_sha256"] == evidence["object_sha256"]
    assert evidence["block_kind"] == "toml_object_pending_schema"
    assert evidence["schema_status"] == "unspecified_pending"
    assert evidence["evidence_id"] == _legacy_evidence_id(path)
    assert path not in claims


def test_legacy_pending_sentinels_are_not_promoted_to_owner_values(tmp_path):
    source = _write(tmp_path, _base("""
        [project]
        scientific_role = "unknown"
    """))
    manifest = compile_v41_intake(source).manifest
    path = "project.scientific_role"

    assert path not in {item["field_path"] for item in manifest["claims"]}
    pending = next(
        item for item in manifest["unresolved_structured_fields"]
        if item["field_path"] == path
    )
    assert pending["status"] == "pending"
    assert pending["reason"] == "Field is explicitly empty or marked pending; no scientific value was asserted."
