"""Optional LIVE acceptance for the exact pinned Data_analysis checkout.

The normal hosted workflow has no private provider checkout and skips this test.
When configured, this test must call the real register -> registry read-back ->
DFT Reader -> Operation -> AnalysisRun APIs; no invocation mock is accepted.
"""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import subprocess
import sys

import pytest

from pipeline_contracts.project_result_intake import (
    EXPECTED_DATA_ANALYSIS_COMMIT,
    ProjectResultIntakeRequest,
    ProjectResultIntakeService,
)


def test_issue286_live_pinned_data_analysis_result_intake(tmp_path):
    source_root = os.environ.get("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT")
    if not source_root:
        pytest.skip(
            "BLOCKED/NOT_RUN: requires a clean Data_analysis checkout at 805a9cb657d6ad222c1ada6926179aafc5f4987e"
        )

    checkout = Path(source_root).expanduser().resolve(strict=True)
    result = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert result.stdout.strip().lower() == EXPECTED_DATA_ANALYSIS_COMMIT

    package_root = checkout / "src"
    assert (package_root / "data_analysis" / "__init__.py").is_file()
    if str(package_root) not in sys.path:
        sys.path.insert(0, str(package_root))
    importlib.invalidate_caches()
    data_analysis = importlib.import_module("data_analysis")
    origin = Path(data_analysis.__file__).resolve()
    assert origin.is_relative_to(package_root)

    from pipeline_contracts.real_adapters import load_data_analysis_api

    api = load_data_analysis_api()
    register_source = Path(
        importlib.import_module("data_analysis.register").__file__
    ).resolve()
    assert register_source.is_relative_to(package_root)
    assert callable(api.load_artifact_record)
    assert callable(api.resolve_artifact_path)
    assert callable(api.read_dft_file)
    assert callable(api.run_dft_operation)
    assert callable(api.create_dft_analysis_run_from_project)

    # A one-row synthetic computational-output table exercises the real,
    # standard-library CSV Reader without starting a scientific calculation.
    incoming = tmp_path / "incoming" / "synthetic-force-result.csv"
    incoming.parent.mkdir(parents=True, exist_ok=True)
    incoming.write_text(
        "displacement_id,atom_index,force_x,force_y,force_z,force_unit\n"
        "SYNTHETIC_DISPLACEMENT_001,0,0.01,0.02,0.03,hartree/bohr\n",
        encoding="utf-8",
    )
    project_root = tmp_path / "data-analysis-project"
    project_root.mkdir()

    receipt = ProjectResultIntakeService().intake(
        ProjectResultIntakeRequest(
            project_root=project_root,
            input_path=incoming,
            project_id="SYNTHETIC_LIVE_ACCEPTANCE_PROJECT",
            project_run_id="SYNTHETIC_LIVE_ACCEPTANCE_RUN",
            format_id="finite_displacement_force_table",
        )
    )

    assert receipt.status in {"ANALYSIS_COMPLETED", "ANALYSIS_WARNING"}, receipt.to_dict()
    assert receipt.artifact is not None
    assert receipt.original_sha256 is not None
    assert receipt.read_back.get("independent_readback") is True
    assert receipt.analysis_response_id
    assert receipt.analysis_result.get("analysis_run_id")
    assert receipt.analysis_result.get("output_artifact_ids")
    assert api.load_artifact_record(str(project_root), receipt.artifact.artifact_id)["sha256"] == receipt.original_sha256
