"""Real Data_analysis MD API integration tests (synthetic input only).

These tests intentionally do not inject a fake Data_analysis API or monkeypatch
MDAnalysis. They exercise register_inputs(), the Pipeline orchestration entry
point, and the real Data_analysis public dispatcher against a temporary project.
"""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import inspect
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

import pytest

from pipeline_contracts.md_postprocessing import run_existing_md_analysis
from pipeline_contracts.workflow import WorkflowStore


CST_EXPECTED_SHA = "9fdc9d8010b854fd0a79daf912738150d4044f05"
ENV_VARS = (
    "PIPELINE_DATA_ANALYSIS_SOURCE_ROOT",
    "PIPELINE_DATA_ANALYSIS_EXPECTED_SHA",
    "PIPELINE_CHEM_SCI_TOOLKIT_SOURCE_ROOT",
    "PIPELINE_CHEM_SCI_TOOLKIT_EXPECTED_SHA",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _git_head(root: Path) -> str:
    completed = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip().lower()


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve(strict=True).relative_to(root.resolve(strict=True))
        return True
    except ValueError:
        return False


def _relative_module_path(module: Any, root: Path) -> str:
    origin = Path(module.__file__).resolve(strict=True)
    assert _inside(origin, root), (
        f"{module.__name__} was imported from outside its pinned checkout"
    )
    return origin.relative_to(root.resolve(strict=True)).as_posix()


@pytest.fixture(scope="module")
def real_api():
    """Fail closed for a configured local run; clearly skip unconfigured Hosted CI."""
    supplied = {name: os.environ.get(name, "").strip() for name in ENV_VARS}
    configured = [bool(value) for value in supplied.values()]
    required = os.environ.get("PIPELINE_REAL_MD_INTEGRATION_REQUIRED", "").strip() == "1"

    if not any(configured):
        if required:
            pytest.fail(
                "PIPELINE_REAL_MD_INTEGRATION_REQUIRED=1 but none of the four "
                "exact-checkout environment variables is configured"
            )
        pytest.skip(
            "REAL_API_INTEGRATION_NOT_CONFIGURED: Hosted CI has no pinned local "
            "Data_analysis/CST checkouts; set all four PIPELINE_*_SOURCE_ROOT/"
            "EXPECTED_SHA variables for the Windows integration run"
        )
    if not all(configured):
        missing = [name for name, value in supplied.items() if not value]
        pytest.fail("partial real-integration configuration; missing: " + ", ".join(missing))

    if platform.system() != "Windows":
        pytest.fail(
            "real API integration is a Windows-local acceptance gate; "
            f"configured execution is running on {platform.system()}"
        )

    da_root = Path(supplied["PIPELINE_DATA_ANALYSIS_SOURCE_ROOT"]).expanduser().resolve(strict=True)
    cst_root = Path(supplied["PIPELINE_CHEM_SCI_TOOLKIT_SOURCE_ROOT"]).expanduser().resolve(strict=True)
    expected_da = supplied["PIPELINE_DATA_ANALYSIS_EXPECTED_SHA"].lower()
    expected_cst = supplied["PIPELINE_CHEM_SCI_TOOLKIT_EXPECTED_SHA"].lower()

    for label, value in (("Data_analysis", expected_da), ("chem-scitoolkit", expected_cst)):
        if len(value) != 40 or any(char not in "0123456789abcdef" for char in value):
            pytest.fail(f"{label} expected SHA must be a full 40-character hexadecimal commit SHA")

    if expected_cst != CST_EXPECTED_SHA:
        pytest.fail(
            "chem-scitoolkit expected SHA must be the B1-pinned PR #5 commit "
            f"{CST_EXPECTED_SHA}; received {expected_cst}"
        )

    actual_da = _git_head(da_root)
    actual_cst = _git_head(cst_root)
    if actual_da != expected_da:
        pytest.fail(
            "Data_analysis exact-SHA gate failed: "
            f"expected {expected_da}, actual {actual_da}"
        )
    if actual_cst != expected_cst:
        pytest.fail(
            "chem-scitoolkit exact-SHA gate failed: "
            f"expected {expected_cst}, actual {actual_cst}"
        )

    da_src = da_root / "src"
    if not (da_src / "data_analysis" / "__init__.py").is_file():
        pytest.fail("Data_analysis checkout does not contain src/data_analysis/__init__.py")
    if not (cst_root / "my_sci_toolkit" / "__init__.py").is_file():
        pytest.fail("chem-scitoolkit checkout does not contain my_sci_toolkit/__init__.py")

    sys.path.insert(0, str(cst_root))
    sys.path.insert(0, str(da_src))
    importlib.invalidate_caches()

    for name, root in (("data_analysis", da_src), ("my_sci_toolkit", cst_root)):
        loaded = sys.modules.get(name)
        if loaded is not None and not _inside(Path(loaded.__file__), root):
            pytest.fail(
                f"{name} was already loaded from another environment: "
                f"{getattr(loaded, '__file__', None)}"
            )

    try:
        data_analysis = importlib.import_module("data_analysis")
        operations = importlib.import_module("data_analysis.md_operations")
        readers = importlib.import_module("data_analysis.md_readers")
        artifact_store = importlib.import_module("data_analysis.artifact_store")
        register = importlib.import_module("data_analysis.register")
        cst_package = importlib.import_module("my_sci_toolkit")
        cst_md = importlib.import_module("my_sci_toolkit.md.analysis")
        mda = importlib.import_module("MDAnalysis")
        ase = importlib.import_module("ase")
        ase_io = importlib.import_module("ase.io")
    except Exception as exc:
        pytest.fail(
            "exact-checkout import/dependency gate failed; do not fall back to a "
            f"global installation: {type(exc).__name__}: {exc}"
        )

    module_paths = {
        "data_analysis": _relative_module_path(data_analysis, da_root),
        "data_analysis.md_operations": _relative_module_path(operations, da_root),
        "data_analysis.md_readers": _relative_module_path(readers, da_root),
        "data_analysis.artifact_store": _relative_module_path(artifact_store, da_root),
        "data_analysis.register": _relative_module_path(register, da_root),
        "my_sci_toolkit": _relative_module_path(cst_package, cst_root),
        "my_sci_toolkit.md.analysis": _relative_module_path(cst_md, cst_root),
        "MDAnalysis": str(Path(mda.__file__).resolve(strict=True)),
        "ASE": str(Path(ase.__file__).resolve(strict=True)),
        "ASE.io": str(Path(ase_io.__file__).resolve(strict=True)),
    }

    required_callables = {
        "register_inputs": getattr(register, "register_inputs", None),
        "resolve_artifact_path": getattr(artifact_store, "resolve_artifact_path", None),
        "list_md_operations": getattr(operations, "list_md_operations", None),
        "md_capabilities": getattr(operations, "md_capabilities", None),
        "run_md_operation": getattr(operations, "run_md_operation", None),
    }
    missing_callables = [name for name, value in required_callables.items() if not callable(value)]
    if missing_callables:
        pytest.fail("missing Data_analysis public APIs: " + ", ".join(missing_callables))

    if "format_id" not in inspect.signature(operations.md_capabilities).parameters:
        pytest.fail("B2 contract is not present: md_capabilities(format_id=...) is missing")
    if not (
        "operation_id" in inspect.signature(operations.run_md_operation).parameters
        and any(
            item.kind == inspect.Parameter.VAR_KEYWORD
            for item in inspect.signature(operations.run_md_operation).parameters.values()
        )
    ):
        pytest.fail(
            "B2 contract is not present: run_md_operation(operation_id, **pipeline_contract) "
            "is missing"
        )

    published_pins = {
        getattr(module, "CHEM_SCI_TOOLKIT_SOURCE_SHA", None)
        for module in (readers, operations)
    }
    if expected_cst not in published_pins:
        pytest.fail(
            "B1 source provenance is not aligned: imported Data_analysis reader/dispatcher "
            f"does not publish CHEM_SCI_TOOLKIT_SOURCE_SHA={expected_cst}"
        )

    reader_capabilities_fn = getattr(readers, "md_reader_capabilities", None)
    if not callable(reader_capabilities_fn):
        pytest.fail("B1 runtime source provenance API md_reader_capabilities() is missing")
    runtime_reader_capabilities = reader_capabilities_fn()
    if not isinstance(runtime_reader_capabilities, Mapping):
        pytest.fail("md_reader_capabilities() did not return a mapping")
    if runtime_reader_capabilities.get("chem_scitoolkit_expected_source_sha") != expected_cst:
        pytest.fail(
            "B1 runtime source provenance reports an unexpected expected CST SHA: "
            f"{runtime_reader_capabilities.get('chem_scitoolkit_expected_source_sha')!r}"
        )
    if runtime_reader_capabilities.get("chem_scitoolkit_source_verified") is not True:
        pytest.fail(
            "B1 runtime source provenance did not verify the installed chem-scitoolkit source"
        )
    runtime_cst_sha = runtime_reader_capabilities.get("chem_scitoolkit_source_sha")
    if runtime_cst_sha != expected_cst:
        pytest.fail(
            "B1 runtime source provenance SHA mismatch: "
            f"expected {expected_cst}, actual {runtime_cst_sha!r}"
        )

    versions = {
        "python": platform.python_version(),
        "windows": platform.platform(),
        "MDAnalysis": str(getattr(mda, "__version__", "unknown")),
        "ASE": str(getattr(ase, "__version__", "unknown")),
        "chem-scitoolkit": importlib.metadata.version("chem-scitoolkit"),
        "Data_analysis_git_sha": actual_da,
        "chem-scitoolkit_git_sha": actual_cst,
        "chem_scitoolkit_runtime_source_sha": runtime_cst_sha,
        "chem_scitoolkit_source_verified": True,
    }

    return SimpleNamespace(
        da_root=da_root,
        cst_root=cst_root,
        actual_da=actual_da,
        actual_cst=actual_cst,
        data_analysis=data_analysis,
        operations=operations,
        readers=readers,
        artifact_store=artifact_store,
        register=register,
        cst_md=cst_md,
        mda=mda,
        ase=ase,
        ase_io=ase_io,
        versions=versions,
        module_paths=module_paths,
    )


def _make_synthetic_extxyz(path: Path, ase: Any) -> None:
    """Write a small explicitly synthetic periodic multi-frame extxyz trajectory."""
    from ase import Atoms

    frames = []
    base = (
        (1.0, 1.0, 1.0),
        (2.2, 1.0, 1.0),
        (1.0, 3.5, 1.0),
        (2.2, 3.5, 1.0),
    )
    for frame_index in range(16):
        positions = []
        for atom_index, (x, y, z) in enumerate(base):
            drift = 0.015 * frame_index * (atom_index + 1)
            oscillation = 0.01 * ((frame_index + atom_index) % 3)
            positions.append(
                (
                    x + drift,
                    y + 0.5 * drift + oscillation,
                    z + 0.25 * drift,
                )
            )
        atoms = Atoms(
            symbols=["Ar", "Ar", "Ar", "Ar"],
            positions=positions,
            cell=[12.0, 12.0, 12.0],
            pbc=[True, True, True],
        )
        atoms.info["fixture_label"] = "SYNTHETIC_NOT_UCAS"
        frames.append(atoms)

    ase.io.write(path, frames, format="extxyz")


def _find_mapping(value: Any, key: str) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        candidate = value.get(key)
        if isinstance(candidate, Mapping):
            return candidate
        for child in value.values():
            found = _find_mapping(child, key)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for child in value:
            found = _find_mapping(child, key)
            if found is not None:
                return found
    return None


def _find_list(value: Any, key: str) -> list[Any] | None:
    if isinstance(value, Mapping):
        candidate = value.get(key)
        if isinstance(candidate, list):
            return candidate
        for child in value.values():
            found = _find_list(child, key)
            if found is not None:
                return found
    elif isinstance(value, (list, tuple)):
        for child in value:
            found = _find_list(child, key)
            if found is not None:
                return found
    return None


def _contains_nested(value: Any, key: str, expected: Any) -> bool:
    if isinstance(value, Mapping):
        if key in value and value[key] == expected:
            return True
        return any(_contains_nested(child, key, expected) for child in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_nested(child, key, expected) for child in value)
    return False


def _task_payload(report: Mapping[str, Any]) -> Mapping[str, Any]:
    tasks = report.get("tasks")
    assert isinstance(tasks, list) and len(tasks) == 1, "expected one Pipeline MD task"
    raw = tasks[0].get("result_json")
    assert isinstance(raw, str) and raw, "Pipeline task did not persist its result JSON"
    payload = json.loads(raw)
    assert isinstance(payload, Mapping)
    assert isinstance(payload.get("pipeline_result"), Mapping)
    return payload


def _record_counts(project_root: Path) -> tuple[int, int]:
    artifacts = list((project_root / "registry" / "artifacts").glob("*.json"))
    analysis_runs = list((project_root / "registry" / "analysis_runs").glob("*.json"))
    return len(artifacts), len(analysis_runs)


def _run_operation(
    store: WorkflowStore,
    project_root: Path,
    artifact_id: str,
    format_id: str,
    operation_id: str,
    parameters: Mapping[str, Any],
    metadata: Mapping[str, Any],
) -> dict[str, Any]:
    return run_existing_md_analysis(
        store,
        project_root,
        operation_id=operation_id,
        input_artifacts=[{"artifact_id": artifact_id, "format_id": format_id}],
        parameters=parameters,
        metadata=metadata,
        artifact_roles={artifact_id: "trajectory"},
    )


def _assert_success_lineage(
    report: Mapping[str, Any],
    project_root: Path,
    artifact_id: str,
    source_sha: str,
    metadata: Mapping[str, Any],
) -> dict[str, Any]:
    assert report.get("status") == "COMPLETED", (
        "Pipeline real API workflow did not complete: "
        + json.dumps(report, ensure_ascii=False, default=str)
    )
    payload = _task_payload(report)
    pipeline_result = payload["pipeline_result"]

    analysis = _find_mapping(pipeline_result, "analysis_run_record")
    assert analysis is not None, "Pipeline did not return the persisted Analysis Run record"
    analysis_id = analysis.get("analysis_run_id")
    assert isinstance(analysis_id, str) and analysis_id
    assert analysis.get("qc_status") == "not_assessed"

    input_ids = analysis.get("input_artifact_ids")
    input_hashes = analysis.get("input_hashes")
    assert input_ids == [artifact_id]
    assert isinstance(input_hashes, Mapping) and input_hashes.get(artifact_id) == source_sha

    output_ids = analysis.get("output_artifact_ids")
    output_hashes = analysis.get("output_hashes")
    assert isinstance(output_ids, list) and output_ids
    assert isinstance(output_hashes, Mapping)
    assert set(output_ids).issubset(output_hashes.keys())

    operation_id = analysis.get("operation_id")
    operation_version = analysis.get("operation_version")
    assert operation_id in {"md.rdf", "md.msd"}
    assert isinstance(operation_version, str) and operation_version

    software = analysis.get("software")
    assert isinstance(software, Mapping) and software
    software_text = json.dumps(software, ensure_ascii=False).lower()
    for name in ("mdanalysis", "ase", "chem-scitoolkit"):
        assert name in software_text, f"Analysis Run software provenance omits {name}"

    md_provenance = analysis.get("md_provenance")
    assert isinstance(md_provenance, Mapping)
    for key, expected in metadata.items():
        assert _contains_nested(md_provenance, key, expected) or _contains_nested(
            analysis, key, expected
        ), f"Analysis Run provenance did not retain explicit metadata field {key!r}"

    analysis_limitations = md_provenance.get("limitations")
    assert isinstance(analysis_limitations, (list, tuple)) and analysis_limitations, (
        "Analysis Run md_provenance.limitations must be a non-empty sequence"
    )
    assert "warnings" in analysis, "Analysis Run must retain its warnings field"
    assert isinstance(analysis.get("warnings"), list), (
        "Analysis Run warnings must be persisted as a list"
    )

    output_items = _find_list(pipeline_result, "output_artifacts")
    assert isinstance(output_items, list) and output_items
    seen_output_ids = set()
    for item in output_items:
        assert isinstance(item, Mapping)
        output_id = item.get("artifact_id")
        output_sha = item.get("sha256")
        assert output_id in output_ids
        assert output_sha == output_hashes.get(output_id)
        output_path = Path(real_resolver(project_root, output_id)).resolve(strict=True)
        assert _sha256(output_path) == output_sha

        output_record_path = project_root / "registry" / "artifacts" / f"{output_id}.json"
        output_record = json.loads(output_record_path.read_text(encoding="utf-8"))
        parents = output_record.get("parent_artifact_ids") or output_record.get(
            "derived_from_artifact_ids"
        )
        assert artifact_id in parents
        seen_output_ids.add(output_id)
    assert seen_output_ids == set(output_ids)

    evidence_id = analysis.get("evidence_package_id")
    assert isinstance(evidence_id, str) and evidence_id
    evidence_package = _find_mapping(pipeline_result, "evidence_package")
    assert evidence_package is not None
    assert evidence_package.get("evidence_package_id") == evidence_id

    md_evidence_runs = evidence_package.get("md_analysis_runs")
    assert isinstance(md_evidence_runs, list) and md_evidence_runs, (
        "Evidence Package must include its compact md_analysis_runs summary"
    )
    md_evidence_run = next(
        (
            item for item in md_evidence_runs
            if isinstance(item, Mapping) and item.get("analysis_run_id") == analysis_id
        ),
        None,
    )
    assert md_evidence_run is not None, (
        "Evidence Package MD summary must correspond to the persisted Analysis Run"
    )
    assert md_evidence_run.get("qc_status") == "not_assessed"
    assert isinstance(md_evidence_run.get("limitations"), list)
    assert md_evidence_run["limitations"] == list(analysis_limitations)
    assert isinstance(md_evidence_run.get("warnings"), list)
    evidence_md_provenance = md_evidence_run.get("md_provenance")
    assert isinstance(evidence_md_provenance, Mapping)
    assert evidence_md_provenance.get("limitations") == list(analysis_limitations)

    evidence_text = json.dumps(evidence_package, ensure_ascii=False)
    assert artifact_id in evidence_text
    assert source_sha in evidence_text
    assert analysis_id in evidence_text
    for output_id in output_ids:
        assert output_id in evidence_text
    for output_sha in output_hashes.values():
        assert output_sha in evidence_text

    return {
        "workflow_run_id": report.get("workflow_run_id"),
        "analysis_run_id": analysis_id,
        "evidence_package_id": evidence_id,
        "output_artifacts": [
            {"artifact_id": item["artifact_id"], "sha256": item["sha256"]}
            for item in output_items
        ],
        "operation_id": operation_id,
        "operation_version": operation_version,
    }


def real_resolver(project_root: Path, artifact_id: str) -> Path:
    module = importlib.import_module("data_analysis.artifact_store")
    return Path(module.resolve_artifact_path(project_root, artifact_id))


def test_real_data_analysis_rdf_msd_pipeline_contract(
    real_api, tmp_path: Path, record_property
):
    """Run real ASE + MDAnalysis RDF/MSD through the public Data_analysis dispatcher."""
    da_project = tmp_path / "synthetic-data-analysis-project"
    da_project.mkdir()
    source_file = tmp_path / "B3_SYNTHETIC_NOT_UCAS.extxyz"
    _make_synthetic_extxyz(source_file, real_api.ase)

    intake = real_api.register.register_inputs(
        da_project,
        source_file,
        source_class="computational_output",
        received_from="B3 synthetic integration fixture; not UCAS-C1",
    )
    assert intake.get("failures") == []
    artifact_ids = intake.get("artifact_ids")
    assert isinstance(artifact_ids, list) and len(artifact_ids) == 1
    artifact_id = artifact_ids[0]

    source_path = real_api.artifact_store.resolve_artifact_path(da_project, artifact_id)
    source_record_path = da_project / "registry" / "artifacts" / f"{artifact_id}.json"
    source_record = json.loads(source_record_path.read_text(encoding="utf-8"))
    format_id = source_record.get("format_id")
    source_sha = source_record.get("sha256")
    assert isinstance(format_id, str) and format_id
    assert isinstance(source_sha, str) and source_sha == _sha256(source_path)

    capabilities = real_api.operations.md_capabilities(format_id=format_id)
    assert isinstance(capabilities, Mapping)
    assert capabilities.get("format_id") == format_id
    assert capabilities.get("supported") is True
    assert capabilities.get("available") is True

    descriptors = real_api.operations.list_md_operations()
    by_id = {
        item.get("operation_id"): item
        for item in descriptors
        if isinstance(item, Mapping)
    }
    for operation_id in ("md.rdf", "md.msd"):
        assert operation_id in by_id
        assert by_id[operation_id].get("status") == "implemented"
        assert by_id[operation_id].get("operation_version")

    source_metadata = {
        "fixture_class": "SYNTHETIC_NOT_UCAS",
        "trajectory_role": "positions",
        "topology_mode": "xyz_atom_labels",
        "topology": {"mode": "xyz_atom_labels", "atom_order": "explicit fixture order"},
        "position_unit": "angstrom",
        "units": {"position": "angstrom", "time": "ps"},
        "cell_mode": "constant",
        "cell_dimensions_angstrom": [12.0, 12.0, 12.0, 90.0, 90.0, 90.0],
        "cell": {
            "mode": "constant",
            "dimensions_angstrom": [12.0, 12.0, 12.0, 90.0, 90.0, 90.0],
            "pbc": [True, True, True],
        },
        "pbc": [True, True, True],
        "time_step_ps": 0.5,
        "coordinates_unwrapped": True,
        "selection": "index 0:4",
        "selection_a": "index 0:2",
        "selection_b": "index 2:4",
        "selection_basis": "explicit ASE fixture atom indices",
    }
    rdf_parameters = {
        "selection_a": "index 0:2",
        "selection_b": "index 2:4",
        "range_angstrom": [0.1, 4.0],
        "nbins": 32,
        "generate_plot": False,
    }
    msd_parameters = {
        "selection": "index 0:4",
        "msd_type": "xyz",
        "max_frames": 32,
        "max_coordinate_memory_mb": 64,
        "generate_plot": False,
    }

    store = WorkflowStore(da_project / ".pipeline" / "workflow.sqlite")
    try:
        evidence = {}
        for operation_id, parameters in (
            ("md.rdf", rdf_parameters),
            ("md.msd", msd_parameters),
        ):
            report = _run_operation(
                store, da_project, artifact_id, format_id,
                operation_id, parameters, source_metadata,
            )
            evidence[operation_id] = _assert_success_lineage(
                report, da_project, artifact_id, source_sha, source_metadata
            )

            after_first = _record_counts(da_project)
            repeated = _run_operation(
                store, da_project, artifact_id, format_id,
                operation_id, parameters, source_metadata,
            )
            assert repeated.get("reused_existing_run") is True
            assert repeated.get("workflow_run_id") == report.get("workflow_run_id")
            repeated_evidence = _assert_success_lineage(
                repeated, da_project, artifact_id, source_sha, source_metadata
            )
            assert repeated_evidence == evidence[operation_id]
            assert _record_counts(da_project) == after_first, (
                "idempotent replay created duplicate Data_analysis Artifact/Analysis Run records"
            )

        before_blocked = _record_counts(da_project)
        incomplete_metadata = dict(source_metadata)
        incomplete_metadata.pop("pbc")
        incomplete_cell = dict(incomplete_metadata["cell"])
        incomplete_cell.pop("pbc")
        incomplete_metadata["cell"] = incomplete_cell
        blocked = _run_operation(
            store, da_project, artifact_id, format_id,
            "md.rdf", rdf_parameters, incomplete_metadata,
        )
        assert blocked.get("status") == "BLOCKED", json.dumps(
            blocked, ensure_ascii=False, default=str
        )
        blocked_payload = _task_payload(blocked)
        assert "MD_METADATA_BLOCKED" in json.dumps(blocked_payload, ensure_ascii=False)
        assert _record_counts(da_project) == before_blocked, (
            "metadata-blocked request created derived Artifacts or an Analysis Run"
        )

        original_bytes = source_path.read_bytes()
        try:
            source_path.write_bytes(original_bytes + b"\n# tampered synthetic input\n")
            with pytest.raises((ValueError, RuntimeError)):
                real_api.artifact_store.resolve_artifact_path(da_project, artifact_id)
        finally:
            source_path.write_bytes(original_bytes)
        assert _sha256(source_path) == source_sha

        original_record_bytes = source_record_path.read_bytes()
        try:
            tampered_record = dict(source_record)
            tampered_record["stored_relative_path"] = "../../outside-synthetic-project.extxyz"
            source_record_path.write_text(
                json.dumps(tampered_record, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with pytest.raises((ValueError, FileNotFoundError)):
                real_api.artifact_store.resolve_artifact_path(da_project, artifact_id)
        finally:
            source_record_path.write_bytes(original_record_bytes)

        assert real_api.artifact_store.resolve_artifact_path(
            da_project, artifact_id
        ).resolve(strict=True) == source_path.resolve(strict=True)
    finally:
        store.close()

    summary = {
        "assurance": "REAL_DATA_ANALYSIS_API_SYNTHETIC_INPUT_INTEGRATION",
        "scientific_qc": "not_assessed",
        "data_analysis_git_sha": real_api.actual_da,
        "chem_scitoolkit_git_sha": real_api.actual_cst,
        "versions": real_api.versions,
        "module_paths_relative_to_checkouts": real_api.module_paths,
        "source_artifact": {
            "artifact_id": artifact_id,
            "sha256": source_sha,
            "format_id": format_id,
        },
        "operations": evidence,
        "negative_gates": {
            "missing_required_metadata": "BLOCKED_WITHOUT_OUTPUT_SIDE_EFFECTS",
            "source_sha_tampering": "RESOLVER_REJECTED",
            "registry_path_escape": "RESOLVER_REJECTED",
            "same_request_replay": "SAME_WORKFLOW_ANALYSIS_OUTPUT_AND_EVIDENCE_IDS; NO_DUPLICATE_REGISTRATION",
        },
        "limitations": [
            "All frames are generated by this test and explicitly marked SYNTHETIC_NOT_UCAS.",
            "This does not validate UCAS-C1 / Job 172158 input files or scientific conclusions.",
            "RDF/MSD successful execution does not constitute scientific QC.",
        ],
    }
    record_property("real_md_integration_summary", json.dumps(summary, ensure_ascii=False))
    output_dir = os.environ.get("PIPELINE_REAL_MD_EVIDENCE_DIR", "").strip()
    if output_dir:
        destination = Path(output_dir).expanduser().resolve() / "b3-real-da-md-integration-summary.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            raise FileExistsError(
                f"refusing to overwrite existing integration evidence: {destination.name}"
            )
        destination.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
