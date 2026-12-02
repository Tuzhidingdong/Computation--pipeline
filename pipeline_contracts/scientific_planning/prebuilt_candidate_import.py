"""Auditable, no-Builder handoff for an existing finite-cluster structure.

The source Run remains the artifact producer. The target Run receives only a
byte-identical, pending reference and an immutable reference to the producer's
original Validator report; the report is never relabelled as target-Run evidence.
"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Mapping

from .bundle import canonical_sha256

IMPORT_SCHEMA_VERSION = "ProjectPrebuiltCandidateImport/1.0.0"
REVIEW_SCHEMA_VERSION = "ProjectPrebuiltCandidateReview/1.0.0"
_VALIDATOR_ID = "validate_finite_cluster_build_readback"
_REQUIRED_VALIDATOR_CHECKS = {
    "builder_structure_sha256",
    "builder_structure_size",
    "exact_cu13_composition",
    "isolated_nonperiodic_cluster",
    "stable_atom_identity_and_order",
    "embedded_run_candidate_evidence_lineage",
}


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _digest(value: Any, label: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError(f"{label} must be a SHA-256 digest")
    try:
        int(value, 16)
    except ValueError as exc:
        raise ValueError(f"{label} must be a SHA-256 digest") from exc
    return value.lower()


def _safe_run_file(run_root: Path, value: str | Path, label: str) -> tuple[Path, str, bytes]:
    raw = Path(value).expanduser()
    candidate = raw if raw.is_absolute() else run_root / raw
    if candidate.is_symlink():
        raise ValueError(f"{label} must not be a symlink")
    resolved = candidate.resolve(strict=True)
    try:
        relative = resolved.relative_to(run_root.resolve(strict=True)).as_posix()
    except ValueError as exc:
        raise ValueError(f"{label} must remain inside its producer Project Run") from exc
    if not resolved.is_file():
        raise ValueError(f"{label} must be a regular file")
    return resolved, relative, resolved.read_bytes()



def _readonly_source_file(run_root: Path, value: str | Path, label: str) -> tuple[Path, str, str | None, bytes]:
    """Resolve an explicit read-only producer file, including external Builder outputs."""
    raw = Path(value).expanduser()
    if raw.is_absolute():
        candidate = raw
    else:
        run_relative = run_root / raw
        candidate = run_relative if run_relative.exists() or run_relative.is_symlink() else raw
    if candidate.is_symlink():
        raise ValueError(f"{label} must not be a symlink")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"{label} must be a regular file")
    try:
        relative = resolved.relative_to(run_root.resolve(strict=True)).as_posix()
    except ValueError:
        relative = None
    # file:// identifies the exact external read-only source path. The structure
    # bytes and original Validator report independently bind that path to producer
    # Run identity; a path outside the Run is never silently relabelled as run-owned.
    return resolved, resolved.as_uri(), relative, resolved.read_bytes()


def _verify_inventory(inventory: Mapping[str, Any], *, run_id: str, project_id: str,
                      manifest_sha256: str, label: str) -> str:
    if inventory.get("project_run_id") != run_id or inventory.get("project_id") != project_id:
        raise ValueError(f"{label} Project/Run identity mismatch")
    actual = _digest(inventory.get("inventory_sha256"), f"{label}.inventory_sha256")
    body = {key: value for key, value in inventory.items() if key != "inventory_sha256"}
    if canonical_sha256(body) != actual:
        raise ValueError(f"{label} content does not match its inventory_sha256")
    provenance = inventory.get("provenance")
    if not isinstance(provenance, Mapping):
        raise ValueError(f"{label} provenance is missing")
    if _digest(provenance.get("manifest_sha256"), f"{label}.manifest_sha256") != manifest_sha256:
        raise ValueError(f"{label} is stale against its retained Manifest")
    return actual


def _verify_selection(selection: Mapping[str, Any], *, run_id: str, project_id: str,
                      manifest_sha256: str, inventory_sha256: str, target_id: str,
                      candidate_set_id: str, candidate_set_sha256: str,
                      candidate_id: str, candidate_sha256: str, label: str) -> str:
    if selection.get("project_run_id") != run_id or selection.get("project_id") != project_id:
        raise ValueError(f"{label} Project/Run identity mismatch")
    selection_sha = _digest(selection.get("selection_sha256"), f"{label}.selection_sha256")
    body = {key: value for key, value in selection.items() if key != "selection_sha256"}
    if canonical_sha256(body) != selection_sha:
        raise ValueError(f"{label} content does not match its selection_sha256")
    if selection.get("manifest_sha256") != manifest_sha256:
        raise ValueError(f"{label} is stale against its retained Manifest")
    if selection.get("inventory_sha256") != inventory_sha256:
        raise ValueError(f"{label} is stale against its Structure Inventory")
    if selection.get("candidate_selection_status") != "SELECTED":
        raise ValueError(f"{label} must be an official candidate-bound Selection")
    expected = {
        "selected_target_id": target_id,
        "candidate_set_id": candidate_set_id,
        "candidate_set_sha256": candidate_set_sha256,
        "selected_candidate_id": candidate_id,
        "selected_candidate_sha256": candidate_sha256,
    }
    mismatches = [name for name, value in expected.items() if selection.get(name) != value]
    if mismatches:
        raise ValueError(f"{label} has mismatched target/candidate binding: {', '.join(mismatches)}")
    return selection_sha


def _load_candidate_set(path: Path, *, expected: Mapping[str, Any], label: str) -> tuple[dict, str]:
    if path.is_symlink():
        raise ValueError(f"{label} CandidateSet must not be a symlink")
    resolved = path.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"{label} CandidateSet must be a regular file")
    payload = resolved.read_bytes()
    try:
        value = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{label} CandidateSet is not valid UTF-8 JSON") from exc
    if not isinstance(value, Mapping) or dict(value) != dict(expected):
        raise ValueError(f"{label} CandidateSet bytes do not match the verified Selection object")
    from .finite_cluster_candidates import validate_finite_cluster_candidate_set
    validate_finite_cluster_candidate_set(value)
    return dict(value), _sha256(payload)


def _verify_legacy_selection(
    selection: Mapping[str, Any], *, inventory: Mapping[str, Any],
    run_id: str, project_id: str, manifest_sha256: str,
    inventory_sha256: str, target_id: str,
) -> str:
    """Verify an official target-only Selection without promoting a local candidate claim."""
    from .structure_inventory import validate_selection_record
    validate_selection_record(selection, inventory, current_manifest_sha256=manifest_sha256)
    forbidden = {
        "candidate_set_id", "candidate_set_sha256", "candidate_set_path",
        "selected_candidate_id", "selected_candidate_sha256",
    }
    if any(key in selection for key in forbidden):
        raise ValueError("legacy producer official Selection must remain target-only")
    if selection.get("candidate_selection_status") not in (None, "NOT_SELECTED"):
        raise ValueError("legacy producer Selection is not explicitly target-only")
    if (
        selection.get("schema_version") != "structure-selection/v1"
        or selection.get("project_id") != project_id
        or selection.get("project_run_id") != run_id
        or selection.get("status") != "CONFIRMED"
        or selection.get("selected_target_ids") != [target_id]
        or selection.get("manifest_sha256") != manifest_sha256
        or selection.get("inventory_sha256") != inventory_sha256
    ):
        raise ValueError("legacy producer Selection does not bind the exact same-Run target-only scope")
    selection_sha = _digest(selection.get("selection_sha256"), "legacy target-only Selection SHA-256")
    calculated = canonical_sha256({key: value for key, value in selection.items() if key != "selection_sha256"})
    if calculated != selection_sha:
        raise ValueError("legacy target-only Selection content SHA-256 mismatch")
    return selection_sha

def _verify_validator_report(
    receipt_bytes: bytes, *, expected_file_sha256: str,
    source_run_id: str, candidate_id: str, structure_sha256: str,
    candidate_set_sha256: str, source_manifest_sha256: str,
    source_inventory_sha256: str, source_selection_sha256: str,
    candidate_set: Mapping[str, Any], embedded_provenance: Mapping[str, Any],
    legacy_binding: Mapping[str, Any] | None = None,
) -> dict:
    if _sha256(receipt_bytes) != _digest(expected_file_sha256, "expected_validator_receipt_file_sha256"):
        raise ValueError("original Validator receipt file SHA-256 mismatch")
    try:
        report = json.loads(receipt_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("original Validator receipt is not valid UTF-8 JSON") from exc
    if not isinstance(report, Mapping):
        raise ValueError("original Validator receipt must contain a JSON object")
    report = dict(report)
    if legacy_binding is not None:
        from .legacy_producer_attestation import verify_validator_report_bytes
        legacy = dict(legacy_binding)
        legacy_sha = _digest(legacy.get("binding_sha256"), "LegacyProducerBinding SHA-256")
        summary = verify_validator_report_bytes(
            receipt_bytes,
            expected_file_sha256=expected_file_sha256,
            expected_structure_sha256=structure_sha256,
            expected_candidate_id=candidate_id,
            expected_manifest_sha256=source_manifest_sha256,
            expected_inventory_sha256=source_inventory_sha256,
            expected_selection_sha256=source_selection_sha256,
            expected_candidate_set_sha256=candidate_set_sha256,
            legacy_binding_sha256=legacy_sha,
        )
        provenance = report.get("provenance") or {}
        input_ids = report.get("input_ids") or {}
        official_binding = provenance.get("project_run_binding") or {}
        embedded_binding = embedded_provenance.get("project_run_binding") or {}
        if (
            input_ids.get("project_run_id") != source_run_id
            or input_ids.get("candidate_id") != candidate_id
            or provenance.get("source_evidence_refs") != embedded_provenance.get("source_evidence_refs")
            or provenance.get("construction_parameters") != embedded_provenance.get("construction_parameters")
            or provenance.get("embedded_producer_project_run_binding") != embedded_binding
            or provenance.get("legacy_producer_binding_sha256") != legacy_sha
            or provenance.get("producer_binding_mode") != "LEGACY_ATTESTED"
            or provenance.get("official_historical_selection_mode") != "TARGET_ONLY"
        ):
            raise ValueError("new independent Validator report does not preserve separate legacy and official Selection identities")
        forbidden = {
            "candidate_selection_status", "candidate_set_id", "candidate_set_sha256",
            "candidate_set_path", "selected_candidate_id", "selected_candidate_sha256",
        }
        selection_binding = official_binding.get("selection") or {}
        if any(key in selection_binding for key in forbidden):
            raise ValueError("new Validator report promoted the historical target-only Selection")
        for name, digest in (
            ("manifest", source_manifest_sha256),
            ("inventory", source_inventory_sha256),
            ("selection", source_selection_sha256),
        ):
            reference = official_binding.get(name) or {}
            if (
                reference.get("project_run_id") != source_run_id
                or _digest(reference.get("sha256"), f"new Validator official {name} SHA") != digest
            ):
                raise ValueError(f"new Validator report official {name} binding is stale")
            if input_ids.get(f"{name}_id") != reference.get(f"{name}_id"):
                raise ValueError(f"new Validator report {name} ID differs from its official binding")
        checks = report.get("checks")
        if not isinstance(checks, list):
            raise ValueError("new independent Validator checks must be an array")
        check_map = {
            str(item.get("check_id")): item for item in checks if isinstance(item, Mapping)
        }
        required = _REQUIRED_VALIDATOR_CHECKS | {"legacy_producer_binding"}
        missing = sorted(required - set(check_map))
        failed = sorted(
            key for key in required
            if key in check_map and check_map[key].get("status") != "PASS"
        )
        if missing or failed:
            raise ValueError(
                "new independent Validator lacks passing legacy read-back checks: "
                + ", ".join(missing + failed)
            )
        observed_composition = check_map["exact_cu13_composition"].get("observed")
        if (
            not isinstance(observed_composition, Mapping)
            or observed_composition.get("composition") != dict(candidate_set.get("composition") or {})
        ):
            raise ValueError("new Validator composition check does not match the exact CandidateSet")
        if check_map["isolated_nonperiodic_cluster"].get("observed") != [False, False, False]:
            raise ValueError("new Validator does not prove the isolated non-periodic contract")
        summary["receipt_file_sha256"] = summary["report_file_sha256"]
        summary["producer_project_run_id"] = source_run_id
        summary["candidate_id"] = candidate_id
        summary["builder_structure_sha256"] = structure_sha256
        return summary
    if (report.get("schema_version") != "StructureValidationReport/1.0.0"
            or report.get("validator_id") != _VALIDATOR_ID
            or report.get("operation_id") != _VALIDATOR_ID):
        raise ValueError("original Validator receipt schema/identity is unsupported")
    if report.get("status") != "PASS" or report.get("candidate_id") != candidate_id:
        raise ValueError("original Validator receipt is not PASS for the exact candidate")
    if report.get("violations") or report.get("blockers"):
        raise ValueError("original Validator receipt contains violations or blockers despite its status")
    report_sha = _digest(report.get("output_report_sha256"), "Validator output_report_sha256")
    from .structure_validators import canonical_sha256 as validator_canonical_sha256
    report_body = {key: value for key, value in report.items() if key != "output_report_sha256"}
    calculated_report_sha = validator_canonical_sha256(report_body)
    if calculated_report_sha != report_sha:
        raise ValueError(
            "Validator output_report_sha256 does not match the actual report contents "
            f"(recorded={report_sha}, calculated={calculated_report_sha})"
        )
    report_id = report.get("report_id")
    if not isinstance(report_id, str) or not report_id:
        raise ValueError("original Validator report_id is missing")
    identity_body = {
        key: value for key, value in report.items()
        if key not in {"report_id", "output_report_sha256"}
    }
    expected_report_id = "validation-report-" + validator_canonical_sha256(identity_body)[:24]
    if report_id != expected_report_id:
        raise ValueError("Validator report_id does not match its canonical report identity")

    outputs = report.get("output_sha256s")
    if not isinstance(outputs, Mapping) or _digest(outputs.get("builder_structure"), "Validator builder_structure SHA") != structure_sha256:
        raise ValueError("original Validator did not validate the exact imported structure bytes")
    inputs = report.get("input_sha256s")
    if not isinstance(inputs, Mapping):
        raise ValueError("original Validator receipt input_sha256s are missing")
    expected_hashes = {
        "candidate_set": candidate_set_sha256,
        "manifest": source_manifest_sha256,
        "inventory": source_inventory_sha256,
        "selection": source_selection_sha256,
    }
    for name, digest in expected_hashes.items():
        if _digest(inputs.get(name), f"Validator input_sha256s.{name}") != digest:
            raise ValueError(f"original Validator receipt has stale {name} provenance")

    input_ids = report.get("input_ids")
    provenance = report.get("provenance")
    if not isinstance(input_ids, Mapping) or not isinstance(provenance, Mapping):
        raise ValueError("original Validator receipt lacks input/provenance identity")
    binding = embedded_provenance.get("project_run_binding")
    if not isinstance(binding, Mapping) or binding.get("project_run_id") != source_run_id:
        raise ValueError("structure embedded producer Run binding is invalid")
    if provenance.get("project_run_binding") != binding:
        raise ValueError("original Validator receipt Run binding differs from the structure's embedded producer identity")
    if provenance.get("source_evidence_refs") != embedded_provenance.get("source_evidence_refs"):
        raise ValueError("original Validator receipt EvidenceRef provenance differs from the structure bytes")
    if provenance.get("construction_parameters") != embedded_provenance.get("construction_parameters"):
        raise ValueError("original Validator receipt construction parameters differ from the structure bytes")
    if (provenance.get("candidate_id") != candidate_id
            or provenance.get("seed_status") != "IDEALIZED_UNRELAXED_NOT_APPROVED"
            or provenance.get("scientific_approval") is not False):
        raise ValueError("original Validator receipt candidate/approval provenance is invalid")
    if input_ids.get("project_run_id") != source_run_id or input_ids.get("candidate_id") != candidate_id:
        raise ValueError("original Validator receipt input IDs do not name the producer Run and exact candidate")
    for name, digest in (
        ("manifest", source_manifest_sha256),
        ("inventory", source_inventory_sha256),
        ("selection", source_selection_sha256),
    ):
        reference = binding.get(name)
        if not isinstance(reference, Mapping) or reference.get("project_run_id") != source_run_id:
            raise ValueError(f"structure producer binding lacks a same-Run {name} reference")
        if _digest(reference.get("sha256"), f"producer binding {name}.sha256") != digest:
            raise ValueError(f"structure producer binding has a stale {name} SHA")
        if input_ids.get(f"{name}_id") != reference.get(f"{name}_id"):
            raise ValueError(f"original Validator receipt {name} ID differs from the producer binding")

    checks = report.get("checks")
    if not isinstance(checks, list):
        raise ValueError("original Validator receipt checks must be an array")
    check_map = {
        str(item.get("check_id")): item for item in checks if isinstance(item, Mapping)
    }
    missing = sorted(_REQUIRED_VALIDATOR_CHECKS - set(check_map))
    if missing:
        raise ValueError("original Validator receipt lacks required checks: " + ", ".join(missing))
    non_pass = sorted(
        str(item.get("check_id") or "<unknown>")
        for item in checks if isinstance(item, Mapping) and item.get("status") != "PASS"
    )
    if non_pass:
        raise ValueError("original Validator receipt contains non-PASS checks: " + ", ".join(non_pass))
    failed = sorted(
        name for name in _REQUIRED_VALIDATOR_CHECKS
        if check_map[name].get("status") != "PASS"
    )
    if failed:
        raise ValueError("original Validator receipt failed required checks: " + ", ".join(failed))
    observed_composition = check_map["exact_cu13_composition"].get("observed")
    if not isinstance(observed_composition, Mapping) or observed_composition.get("composition") != dict(candidate_set.get("composition") or {}):
        raise ValueError("original Validator receipt composition check does not match the CandidateSet")
    if check_map["isolated_nonperiodic_cluster"].get("observed") != [False, False, False]:
        raise ValueError("original Validator receipt does not prove the isolated non-periodic contract")
    return {
        "schema_version": report["schema_version"],
        "validator_id": report["validator_id"],
        "status": "PASS",
        "report_id": report_id,
        "output_report_sha256": report_sha,
        "receipt_file_sha256": _sha256(receipt_bytes),
        "producer_project_run_id": source_run_id,
        "candidate_id": candidate_id,
        "builder_structure_sha256": structure_sha256,
    }


def prepare_prebuilt_candidate_import(
    *,
    project_id: str,
    source_run_id: str,
    target_run_id: str,
    source_run_root: str | Path,
    target_run_root: str | Path,
    source_manifest_path: str | Path,
    target_manifest_path: str | Path,
    source_inventory: Mapping[str, Any],
    source_selection: Mapping[str, Any],
    source_candidate_set: Mapping[str, Any],
    target_inventory: Mapping[str, Any],
    target_selection: Mapping[str, Any],
    target_candidate_set: Mapping[str, Any],
    source_candidate_set_path: str | Path,
    target_candidate_set_path: str | Path,
    source_structure_path: str | Path,
    source_validator_receipt_path: str | Path,
    target_id: str,
    expected_source_manifest_sha256: str,
    expected_source_inventory_sha256: str,
    expected_source_selection_sha256: str,
    expected_candidate_set_id: str,
    expected_candidate_set_sha256: str,
    expected_candidate_id: str,
    expected_candidate_sha256: str,
    expected_structure_sha256: str,
    expected_structure_size_bytes: int,
    expected_validator_receipt_file_sha256: str,
    legacy_producer_binding: Mapping[str, Any] | None = None,
    legacy_attestation_ref: Mapping[str, Any] | None = None,
) -> tuple[dict, bytes]:
    """Verify both Run sides and return an immutable import record plus exact source bytes."""
    if not source_run_id or not target_run_id or source_run_id == target_run_id:
        raise ValueError("prebuilt structure import requires distinct producer and consumer Project Runs")
    source_root = Path(source_run_root).expanduser().resolve(strict=True)
    target_root = Path(target_run_root).expanduser().resolve(strict=True)
    if source_root == target_root:
        raise ValueError("producer and consumer Project Run roots must be distinct")

    source_manifest_path_resolved, source_manifest_rel, source_manifest_bytes = _safe_run_file(
        source_root, source_manifest_path, "producer Manifest",
    )
    target_manifest_path_resolved, target_manifest_rel, target_manifest_bytes = _safe_run_file(
        target_root, target_manifest_path, "consumer Manifest",
    )
    try:
        source_info = json.loads(source_manifest_bytes.decode("utf-8"))
        target_info = json.loads(target_manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("source and target Manifest files must be valid UTF-8 JSON") from exc
    if not isinstance(source_info, Mapping) or not isinstance(target_info, Mapping):
        raise ValueError("source and target Manifest files must contain JSON objects")
    source_manifest_sha = _sha256(source_manifest_bytes)
    target_manifest_sha = _sha256(target_manifest_bytes)
    if source_manifest_sha != _digest(expected_source_manifest_sha256, "expected_source_manifest_sha256"):
        raise ValueError("producer Run Manifest SHA-256 mismatch")
    if (source_info.get("project") or {}).get("project_id") not in (None, project_id):
        raise ValueError("producer Manifest project_id differs from the Project Run")
    if (target_info.get("project") or {}).get("project_id") not in (None, project_id):
        raise ValueError("consumer Manifest project_id differs from the Project Run")

    # The bundle canonicalizer is the same JSON digest contract used by the
    # current Inventory/Selection records.
    source_inventory_sha = _verify_inventory(
        source_inventory, run_id=source_run_id, project_id=project_id,
        manifest_sha256=source_manifest_sha, label="producer Inventory",
    )
    target_inventory_sha = _verify_inventory(
        target_inventory, run_id=target_run_id, project_id=project_id,
        manifest_sha256=target_manifest_sha, label="consumer Inventory",
    )
    if source_inventory_sha != _digest(expected_source_inventory_sha256, "expected_source_inventory_sha256"):
        raise ValueError("producer Run Inventory SHA-256 mismatch")

    from .finite_cluster_candidates import validate_finite_cluster_candidate_set
    validate_finite_cluster_candidate_set(source_candidate_set)
    validate_finite_cluster_candidate_set(target_candidate_set)
    if dict(source_candidate_set) != dict(target_candidate_set):
        raise ValueError("consumer Selection does not preserve the exact producer CandidateSet content")
    candidate_set_id = str(source_candidate_set.get("candidate_set_id") or "")
    candidate_set_sha = _digest(source_candidate_set.get("candidate_set_sha256"), "CandidateSet SHA-256")
    if candidate_set_id != expected_candidate_set_id or candidate_set_sha != _digest(
        expected_candidate_set_sha256, "expected_candidate_set_sha256"
    ):
        raise ValueError("producer CandidateSet ID/SHA does not match the requested immutable source identity")
    source_set_path, source_set_rel, source_set_bytes = _safe_run_file(
        source_root, source_candidate_set_path, "producer CandidateSet",
    )
    target_set_path, target_set_rel, target_set_bytes = _safe_run_file(
        target_root, target_candidate_set_path, "consumer CandidateSet",
    )
    for label, raw_bytes, expected in (
        ("producer", source_set_bytes, source_candidate_set),
        ("consumer", target_set_bytes, target_candidate_set),
    ):
        try:
            persisted = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"{label} CandidateSet file is not valid UTF-8 JSON") from exc
        if not isinstance(persisted, Mapping) or dict(persisted) != dict(expected):
            raise ValueError(f"{label} CandidateSet file differs from the verified CandidateSet object")

    candidate_id = expected_candidate_id
    rows = [
        item for item in source_candidate_set.get("geometry_candidates", [])
        if isinstance(item, Mapping) and item.get("candidate_id") == candidate_id
    ]
    if len(rows) != 1:
        raise ValueError("requested candidate does not occur exactly once in the producer CandidateSet")
    candidate = dict(rows[0])
    candidate_sha = _digest(candidate.get("candidate_sha256"), "candidate_sha256")
    if candidate_sha != _digest(expected_candidate_sha256, "expected_candidate_sha256"):
        raise ValueError("producer candidate fingerprint differs from the requested candidate SHA")

    if legacy_producer_binding is not None:
        source_selection_sha = _verify_legacy_selection(
            source_selection, inventory=source_inventory,
            run_id=source_run_id, project_id=project_id,
            manifest_sha256=source_manifest_sha,
            inventory_sha256=source_inventory_sha, target_id=target_id,
        )
    else:
        source_selection_sha = _verify_selection(
            source_selection, run_id=source_run_id, project_id=project_id,
            manifest_sha256=source_manifest_sha, inventory_sha256=source_inventory_sha,
            target_id=target_id, candidate_set_id=candidate_set_id,
            candidate_set_sha256=candidate_set_sha, candidate_id=candidate_id,
            candidate_sha256=candidate_sha, label="producer Selection",
        )
    target_selection_sha = _verify_selection(
        target_selection, run_id=target_run_id, project_id=project_id,
        manifest_sha256=target_manifest_sha, inventory_sha256=target_inventory_sha,
        target_id=target_id, candidate_set_id=candidate_set_id,
        candidate_set_sha256=candidate_set_sha, candidate_id=candidate_id,
        candidate_sha256=candidate_sha, label="consumer Selection",
    )
    if source_selection_sha != _digest(expected_source_selection_sha256, "expected_source_selection_sha256"):
        raise ValueError("producer Run Selection SHA-256 mismatch")

    def selected_target(inventory: Mapping[str, Any], label: str) -> Mapping[str, Any]:
        matches = [
            item for item in inventory.get("targets", [])
            if isinstance(item, Mapping) and item.get("target_id") == target_id
        ]
        if len(matches) != 1:
            raise ValueError(f"{label} Inventory must contain the exact selected target once")
        target = matches[0]
        if (target.get("composition") != source_candidate_set.get("composition")
                or target.get("atom_count") != source_candidate_set.get("requested_atom_count")):
            raise ValueError(f"{label} target composition/atom count is incompatible with the CandidateSet")
        family = str(target.get("model_family") or "").upper().replace("-", "_").replace(" ", "_")
        if family != "FINITE_CLUSTER":
            raise ValueError(f"{label} target model_family must explicitly be FINITE_CLUSTER")
        parameters = target.get("parameters")
        pbc_value = target.get("pbc", target.get("periodic_boundary_conditions"))
        if pbc_value is None and isinstance(parameters, Mapping):
            pbc_value = parameters.get("pbc", parameters.get("periodic_boundary_conditions"))
        if pbc_value is not None:
            pbc_ok = (
                pbc_value is False
                or (isinstance(pbc_value, (list, tuple)) and len(pbc_value) == 3
                    and all(value is False for value in pbc_value))
            )
            if not pbc_ok:
                raise ValueError(f"{label} target PBC contract is not isolated/non-periodic")
        if legacy_producer_binding is not None:
            target_refs = {
                item.get("evidence_id"): item
                for item in target.get("source_evidence_refs", [])
                if isinstance(item, Mapping) and isinstance(item.get("evidence_id"), str)
            }
            for raw_ref in source_candidate_set.get("source_evidence_refs", []):
                if not isinstance(raw_ref, Mapping) or target_refs.get(raw_ref.get("evidence_id")) != dict(raw_ref):
                    raise ValueError(
                        f"{label} target EvidenceRefs do not retain the CandidateSet source locator unchanged"
                    )
        return target

    source_target = selected_target(source_inventory, "producer")
    target_target = selected_target(target_inventory, "consumer")
    if source_target.get("composition") != target_target.get("composition"):
        raise ValueError("producer and consumer target composition contracts differ")
    if source_target.get("atom_count") != target_target.get("atom_count"):
        raise ValueError("producer and consumer target atom-count contracts differ")

    structure_path, structure_uri, structure_rel, structure_bytes = _readonly_source_file(
        source_root, source_structure_path, "producer structure",
    )
    structure_sha = _sha256(structure_bytes)
    if structure_sha != _digest(expected_structure_sha256, "expected_structure_sha256"):
        raise ValueError("producer structure bytes do not match the expected SHA-256")
    if isinstance(expected_structure_size_bytes, bool) or not isinstance(expected_structure_size_bytes, int):
        raise ValueError("expected_structure_size_bytes must be an integer")
    if len(structure_bytes) != expected_structure_size_bytes:
        raise ValueError("producer structure byte size differs from the expected size")

    try:
        from ase.io import read as ase_read
        import io
        frames = ase_read(io.StringIO(structure_bytes.decode("utf-8")), index=":", format="extxyz")
    except Exception as exc:
        raise ValueError(f"ASE could not independently parse the imported extxyz bytes: {type(exc).__name__}: {exc}") from exc
    if not isinstance(frames, list) or len(frames) != 1:
        raise ValueError("imported extxyz must contain exactly one structure frame")
    atoms = frames[0]
    symbols = atoms.get_chemical_symbols()
    observed_composition = dict(sorted(Counter(symbols).items()))
    expected_composition = dict(source_candidate_set.get("composition") or {})
    expected_atom_count = int(source_candidate_set.get("requested_atom_count") or 0)
    if len(atoms) != expected_atom_count or observed_composition != expected_composition:
        raise ValueError("imported structure composition/atom count differs from the exact CandidateSet and target")
    if atoms.pbc.tolist() != [False, False, False]:
        raise ValueError("finite-cluster import requires the explicit isolated non-periodic PBC contract")
    positions = atoms.get_positions()
    if len(positions) != expected_atom_count or any(
        not math.isfinite(float(value)) for row in positions for value in row
    ):
        raise ValueError("imported structure coordinates must be finite Cartesian triples")
    atom_ids = atoms.arrays.get("atom_id")
    if atom_ids is None or len(atom_ids) != expected_atom_count:
        raise ValueError("imported structure lacks the stable atom_id array required by the Validator contract")
    embedded_text = atoms.info.get("pipeline_finite_cluster_provenance_json")
    if not isinstance(embedded_text, str) or not embedded_text.strip():
        raise ValueError("imported extxyz lacks embedded finite-cluster producer provenance")
    try:
        embedded_provenance = json.loads(embedded_text)
    except json.JSONDecodeError as exc:
        raise ValueError("imported extxyz embedded producer provenance is not valid JSON") from exc
    if not isinstance(embedded_provenance, Mapping):
        raise ValueError("imported extxyz embedded producer provenance must be an object")
    if atoms.info.get("pipeline_finite_cluster_state") != "IDEALIZED_UNRELAXED_NOT_APPROVED":
        raise ValueError("imported structure is not explicitly IDEALIZED_UNRELAXED_NOT_APPROVED")
    embedded_refs = embedded_provenance.get("source_evidence_refs")
    candidate_set_refs = source_candidate_set.get("source_evidence_refs")
    if not isinstance(embedded_refs, list) or not isinstance(candidate_set_refs, list):
        raise ValueError("imported extxyz / CandidateSet source EvidenceRefs must be explicit arrays")
    embedded_refs_by_id: dict[str, dict[str, Any]] = {}
    for item in embedded_refs:
        if not isinstance(item, Mapping) or not isinstance(item.get("evidence_id"), str):
            raise ValueError("imported extxyz provenance contains an invalid EvidenceRef")
        evidence_id = str(item["evidence_id"])
        if evidence_id in embedded_refs_by_id:
            raise ValueError("imported extxyz provenance contains duplicate EvidenceRef IDs")
        embedded_refs_by_id[evidence_id] = dict(item)
    candidate_refs_valid = all(
        isinstance(item, Mapping)
        and isinstance(item.get("evidence_id"), str)
        and embedded_refs_by_id.get(str(item["evidence_id"])) == dict(item)
        for item in candidate_set_refs
    )
    if (embedded_provenance.get("candidate_set_id") != candidate_set_id
            or embedded_provenance.get("candidate_set_sha256") != candidate_set_sha
            or embedded_provenance.get("selected_candidate_id") != candidate_id
            or embedded_provenance.get("composition") != expected_composition
            or embedded_provenance.get("scientific_approval") is not False
            or embedded_provenance.get("seed_status") != "IDEALIZED_UNRELAXED_NOT_APPROVED"
            or not candidate_refs_valid):
        raise ValueError("imported extxyz embedded candidate/CandidateSet/EvidenceRef identity is inconsistent")

    receipt_path, receipt_uri, receipt_rel, receipt_bytes = _readonly_source_file(
        source_root, source_validator_receipt_path, "original Validator receipt",
    )
    report_summary = _verify_validator_report(
        receipt_bytes,
        expected_file_sha256=expected_validator_receipt_file_sha256,
        source_run_id=source_run_id,
        candidate_id=candidate_id,
        structure_sha256=structure_sha,
        candidate_set_sha256=candidate_set_sha,
        source_manifest_sha256=source_manifest_sha,
        source_inventory_sha256=source_inventory_sha,
        source_selection_sha256=source_selection_sha,
        candidate_set=source_candidate_set,
        embedded_provenance=embedded_provenance,
        legacy_binding=legacy_producer_binding,
    )

    # The import is a consumer-side reference only. The extxyz bytes are copied
    # unchanged and still carry the producer's original embedded Run binding.
    target_structure_rel = f"prebuilt_candidate_imports/{candidate_id}/structure.extxyz"
    record: dict[str, Any] = {
        "schema_version": IMPORT_SCHEMA_VERSION,
        "status": "IMPORTED_PENDING_UNAPPROVED",
        "project_id": project_id,
        "producer": {
            "project_run_id": source_run_id,
            "manifest": {
                "relative_path": source_manifest_rel,
                "sha256": source_manifest_sha,
                "validator_manifest_id": embedded_provenance["project_run_binding"]["manifest"]["manifest_id"],
            },
            "inventory": {
                "inventory_sha256": source_inventory_sha,
                "validator_inventory_id": embedded_provenance["project_run_binding"]["inventory"]["inventory_id"],
            },
            "selection": {
                "selection_sha256": source_selection_sha,
                "validator_selection_id": embedded_provenance["project_run_binding"]["selection"]["selection_id"],
                "selected_target_id": target_id,
                **({"selected_candidate_id": candidate_id} if legacy_producer_binding is None else {}),
            },
            "candidate_set": {
                "candidate_set_id": candidate_set_id,
                "candidate_set_sha256": candidate_set_sha,
                "relative_path": source_set_rel,
                "file_sha256": _sha256(source_set_bytes),
            },
            "candidate": {
                "candidate_id": candidate_id,
                "candidate_sha256": candidate_sha,
                "composition": expected_composition,
                "atom_count": expected_atom_count,
                "geometry_family": candidate.get("geometry_family"),
            },
            "structure": {
                "source_uri": structure_uri,
                "path_scope": "PRODUCER_RUN" if structure_rel is not None else "EXTERNAL_READ_ONLY",
                "relative_path": structure_rel,
                "sha256": structure_sha,
                "size_bytes": len(structure_bytes),
                "format_id": "extxyz",
                "composition": observed_composition,
                "atom_count": len(atoms),
                "pbc": [False, False, False],
            },
            "validator_receipt_reference": {
                "source_uri": receipt_uri,
                "path_scope": "PRODUCER_RUN" if receipt_rel is not None else "EXTERNAL_READ_ONLY",
                "relative_path": receipt_rel,
                "receipt_file_sha256": report_summary["receipt_file_sha256"],
                "report_id": report_summary["report_id"],
                "output_report_sha256": report_summary["output_report_sha256"],
                "status": "PASS",
                "reuse_semantics": (
                    "NEW_INDEPENDENT_SOURCE_RUN_READBACK_ONLY"
                    if legacy_producer_binding is not None
                    else "IMMUTABLE_PRODUCER_RUN_REFERENCE_ONLY"
                ),
            },
        },
        "consumer": {
            "project_run_id": target_run_id,
            "manifest_sha256": target_manifest_sha,
            "inventory_sha256": target_inventory_sha,
            "selection_sha256": target_selection_sha,
            "target_id": target_id,
            "candidate_set_id": candidate_set_id,
            "candidate_set_sha256": candidate_set_sha,
            "candidate_id": candidate_id,
            "candidate_sha256": candidate_sha,
            "target_model_family": "FINITE_CLUSTER",
            "pbc_contract": [False, False, False],
            "imported_structure_relative_path": target_structure_rel,
        },
        "state": {
            "candidate": "PENDING_UNAPPROVED",
            "artifact_approval": False,
            "scientific_approval": False,
            "freeze": False,
            "builder_invoked_for_consumer_run": False,
            "model_generate_completed": False,
            "consumer_run_validation": "NOT_PERFORMED",
            "source_validator_receipt_is_consumer_validation": False,
        },
    }
    if legacy_producer_binding is not None:
        if not isinstance(legacy_attestation_ref, Mapping):
            raise ValueError("LEGACY_ATTESTED import requires a verified LegacyProducerAttestation reference")
        record["producer_binding_mode"] = "LEGACY_ATTESTED"
        record["producer"]["legacy_producer_attestation"] = dict(legacy_attestation_ref)
        record["producer"]["historical_validator_receipt_reference"] = dict(
            legacy_attestation_ref.get("original_validator_receipt") or {}
        )
        record["producer"]["validator_receipt_reference"]["reuse_semantics"] = (
            "NEW_INDEPENDENT_SOURCE_RUN_READBACK_ONLY"
        )
    record["import_id"] = "prebuilt-import-" + canonical_sha256(record)[:24]
    record["record_sha256"] = canonical_sha256(record)
    return record, structure_bytes


def build_prebuilt_candidate_review(import_record: Mapping[str, Any]) -> dict:
    """Build a review handoff which labels the producer receipt as source-only."""
    record = dict(import_record)
    if record.get("schema_version") != IMPORT_SCHEMA_VERSION:
        raise ValueError("unsupported prebuilt candidate import record")
    record_sha = _digest(record.get("record_sha256"), "prebuilt import record SHA-256")
    body = {key: value for key, value in record.items() if key != "record_sha256"}
    if canonical_sha256(body) != record_sha:
        raise ValueError("prebuilt candidate import record content has changed")
    producer = record.get("producer") or {}
    consumer = record.get("consumer") or {}
    if (record.get("status") != "IMPORTED_PENDING_UNAPPROVED"
            or producer.get("project_run_id") == consumer.get("project_run_id")
            or record.get("state", {}).get("scientific_approval") is not False):
        raise ValueError("prebuilt candidate import is not an eligible pending Review input")
    review: dict[str, Any] = {
        "schema_version": REVIEW_SCHEMA_VERSION,
        "review_status": "AWAITING_USER_REVIEW",
        "candidate_status": "PENDING_UNAPPROVED",
        "import_id": record["import_id"],
        "import_record_sha256": record_sha,
        "producer_project_run_id": producer["project_run_id"],
        "consumer_project_run_id": consumer["project_run_id"],
        "target_id": consumer["target_id"],
        "candidate_id": consumer["candidate_id"],
        "structure_sha256": producer["structure"]["sha256"],
        "producer_validator_status": "PASS_SOURCE_RUN_ONLY",
        "consumer_run_validation_status": "NOT_PERFORMED",
        "review_contract": (
            "LEGACY_ATTESTED_PREBUILT_IMPORT/1.0.0"
            if record.get("producer_binding_mode") == "LEGACY_ATTESTED"
            else "PREBUILT_CANDIDATE_IMPORT/1.0.0"
        ),
        "review_scope": [
            "producer identity and immutable source path",
            "exact structure bytes and candidate fingerprint",
            "producer Validator receipt content and exact output SHA binding",
            "consumer Manifest/Inventory/Selection/target compatibility",
            *(
                ["separate post-hoc LegacyProducerAttestation; historical Selection remains target-only"]
                if record.get("producer_binding_mode") == "LEGACY_ATTESTED" else []
            ),
        ],
        "scientific_approval": False,
        "artifact_approval": False,
        "freeze": False,
    }
    if record.get("producer_binding_mode") == "LEGACY_ATTESTED":
        review["producer_binding_mode"] = "LEGACY_ATTESTED"
        review["legacy_attestation_id"] = (
            record.get("producer", {}).get("legacy_producer_attestation", {}).get("attestation_id")
        )
    review["review_id"] = "prebuilt-review-" + canonical_sha256(review)[:24]
    review["review_record_sha256"] = canonical_sha256(review)
    return review
