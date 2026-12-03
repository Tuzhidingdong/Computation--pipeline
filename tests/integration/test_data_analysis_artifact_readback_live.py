from __future__ import annotations

import hashlib
import importlib
import os
from pathlib import Path
import subprocess

import pytest

from pipeline_contracts.data_analysis_artifact_readback import read_data_analysis_artifact
from pipeline_contracts.real_adapters import load_data_analysis_api


PINNED_DATA_ANALYSIS_COMMIT = "2a167cd0a432e1925b657e34d9be0e27ad15d0f3"


def _provider_checkout_root() -> Path | None:
    try:
        artifact_store = importlib.import_module("data_analysis.artifact_store")
    except (ImportError, ModuleNotFoundError):
        return None
    source = Path(artifact_store.__file__).resolve()
    for parent in source.parents:
        if (parent / ".git").exists():
            return parent
    return None


@pytest.mark.live_provider
def test_exact_pinned_private_data_analysis_artifact_readback():
    if os.environ.get("PIPELINE_DATA_ANALYSIS_LIVE") != "1":
        pytest.skip("BLOCKED/NOT_RUN: set PIPELINE_DATA_ANALYSIS_LIVE=1 for the real private Provider test")

    project_root = os.environ.get("PIPELINE_DATA_ANALYSIS_PROJECT_ROOT")
    artifact_id = os.environ.get("PIPELINE_DATA_ANALYSIS_ARTIFACT_ID")
    if not project_root or not artifact_id:
        pytest.skip(
            "BLOCKED/NOT_RUN: PIPELINE_DATA_ANALYSIS_PROJECT_ROOT and "
            "PIPELINE_DATA_ANALYSIS_ARTIFACT_ID are required"
        )

    checkout = _provider_checkout_root()
    if checkout is None:
        pytest.skip("BLOCKED/NOT_RUN: the imported Data_analysis package is not a Git checkout")

    completed = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True,
    )
    actual_commit = completed.stdout.strip()
    if actual_commit != PINNED_DATA_ANALYSIS_COMMIT:
        pytest.skip(
            "BLOCKED/NOT_RUN: expected exact Data_analysis commit "
            f"{PINNED_DATA_ANALYSIS_COMMIT}, found {actual_commit}"
        )

    api = load_data_analysis_api()
    result = read_data_analysis_artifact(
        artifact_id, project_root=project_root, api=api
    )
    assert result.verified is True
    assert result.bytes_sha256 == result.sha256
    assert result.bytes_size == result.size_bytes

    # Re-open the same original Artifact through the real Provider's read-only API.
    digest = hashlib.sha256()
    total = 0
    with result.open_bytes() as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)
    assert digest.hexdigest() == result.sha256
    assert total == result.size_bytes
