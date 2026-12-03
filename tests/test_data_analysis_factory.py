from __future__ import annotations

from pathlib import Path

import pytest

from pipeline_contracts.integrations.data_analysis import (
    DataAnalysisIntegrationUnavailable,
    build_data_analysis_integration,
)


def test_data_analysis_factory_fails_closed_without_explicit_checkout(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT", raising=False)
    monkeypatch.delenv("PIPELINE_DATA_ANALYSIS_PROJECT_ROOT", raising=False)
    with pytest.raises(DataAnalysisIntegrationUnavailable) as error:
        build_data_analysis_integration(tmp_path, tmp_path)
    assert error.value.code == "DATA_ANALYSIS_API_UNAVAILABLE"
    assert "data-analysis-source-root" in str(error.value)


def test_data_analysis_factory_rejects_another_checkout_revision(monkeypatch, tmp_path):
    from types import SimpleNamespace
    import pipeline_contracts.integrations.data_analysis as integration

    checkout = tmp_path / "wrong-data-analysis"
    package = checkout / "src" / "data_analysis"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    project = tmp_path / "existing-data-analysis-project"
    project.mkdir()
    monkeypatch.setattr(
        integration.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="deadbeef" + "\\n"),
    )
    with pytest.raises(DataAnalysisIntegrationUnavailable, match="revision mismatch"):
        build_data_analysis_integration(
            tmp_path, tmp_path, source_root=checkout,
            data_analysis_project_root=project,
        )
