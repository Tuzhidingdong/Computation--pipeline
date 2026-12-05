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
    def fake_git(*args, **kwargs):
        command = args[0]
        output = ("1" * 40 + "\\n") if command[-1] == "HEAD" else ("2" * 40 + "\\n")
        return SimpleNamespace(stdout=output)

    monkeypatch.setattr(integration.subprocess, "run", fake_git)
    with pytest.raises(DataAnalysisIntegrationUnavailable, match="revision/tree mismatch"):
        build_data_analysis_integration(
            tmp_path, tmp_path, source_root=checkout,
            data_analysis_project_root=project,
        )


def test_data_analysis_checkout_accepts_the_exact_pinned_commit(monkeypatch, tmp_path):
    import pipeline_contracts.integrations.data_analysis as integration

    monkeypatch.setattr(integration, "_git_commit", lambda checkout: integration.EXPECTED_DATA_ANALYSIS_COMMIT)
    monkeypatch.setattr(integration, "_git_tree", lambda checkout: integration.EXPECTED_DATA_ANALYSIS_TREE)

    commit, tree, verification = integration._verify_checkout_revision(tmp_path)

    assert commit == integration.EXPECTED_DATA_ANALYSIS_COMMIT
    assert tree == integration.EXPECTED_DATA_ANALYSIS_TREE
    assert verification == "commit"


def test_data_analysis_checkout_accepts_only_an_exact_tree_equivalent(monkeypatch, tmp_path):
    import pipeline_contracts.integrations.data_analysis as integration

    monkeypatch.setattr(integration, "_git_commit", lambda checkout: "1" * 40)
    monkeypatch.setattr(integration, "_git_tree", lambda checkout: integration.EXPECTED_DATA_ANALYSIS_TREE)

    commit, tree, verification = integration._verify_checkout_revision(tmp_path)

    assert commit == "1" * 40
    assert tree == integration.EXPECTED_DATA_ANALYSIS_TREE
    assert verification == "tree"


def test_data_analysis_checkout_fails_closed_for_a_different_tree(monkeypatch, tmp_path):
    import pipeline_contracts.integrations.data_analysis as integration

    monkeypatch.setattr(integration, "_git_commit", lambda checkout: "1" * 40)
    monkeypatch.setattr(integration, "_git_tree", lambda checkout: "2" * 40)

    with pytest.raises(DataAnalysisIntegrationUnavailable, match="revision/tree mismatch"):
        integration._verify_checkout_revision(tmp_path)


def test_project_result_intake_pin_uses_exact_commit_or_exact_tree(monkeypatch, tmp_path):
    import pipeline_contracts.project_result_intake as intake

    monkeypatch.setattr(intake, "_provider_checkout_root", lambda api: tmp_path)
    outputs = iter([
        intake.EXPECTED_DATA_ANALYSIS_COMMIT,
        intake.EXPECTED_DATA_ANALYSIS_TREE,
        "",
    ])
    monkeypatch.setattr(
        intake.subprocess,
        "run",
        lambda *args, **kwargs: type("Result", (), {"stdout": next(outputs)})(),
    )
    intake._verify_provider_pin(type("API", (), {})())


def test_project_result_intake_pin_rejects_a_nonmatching_tree(monkeypatch, tmp_path):
    import pipeline_contracts.project_result_intake as intake

    monkeypatch.setattr(intake, "_provider_checkout_root", lambda api: tmp_path)
    outputs = iter(["1" * 40, "2" * 40, ""])
    monkeypatch.setattr(
        intake.subprocess,
        "run",
        lambda *args, **kwargs: type("Result", (), {"stdout": next(outputs)})(),
    )
    with pytest.raises(Exception, match="revision/tree mismatch|exact tree"):
        intake._verify_provider_pin(type("API", (), {})())
