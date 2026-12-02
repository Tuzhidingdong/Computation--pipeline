from __future__ import annotations

from copy import deepcopy
import json
import multiprocessing
import os
from pathlib import Path

import pytest

from pipeline_contracts.scientific_planning.semantic_model_selector import (
    ModelCandidateCatalogError,
    record_semantic_model_success,
    resolve_semantic_model,
)


def _candidate(provider: str, model: str, capabilities=("text", "json_schema")):
    return {
        "provider_id": provider,
        "model_id": model,
        "display_name": f"{provider} / {model}",
        "capabilities": list(capabilities),
        "credential_profile_ref": f"env:{provider.upper()}_CREDENTIAL_PROFILE",
    }


class FakeRegistry:
    def __init__(self, candidates):
        self.candidates = [deepcopy(row) for row in candidates]
        self.calls = []

    def list_available_candidates(self):
        return deepcopy(self.candidates)

    def create_transport(self, candidate):
        selected = (candidate["provider_id"], candidate["model_id"])

        def invoke(request):
            self.calls.append((selected, deepcopy(request)))
            return {"synthetic": "provider response"}

        return invoke


def _invoke_ready(resolution, registry):
    resolution["transport"]({
        "system_prompt": "PRIVATE_SYSTEM_PROMPT",
        "user_payload": "PRIVATE_PROJECT_TEXT_AND_SCIENTIFIC_INPUT",
        "output_schema": {"type": "object"},
    })
    record_semantic_model_success(resolution)


def test_missing_catalogue_lists_real_registry_choices_without_calling_any_model(tmp_path):
    path = tmp_path / "model_candidates.json"
    registry = FakeRegistry([
        _candidate("provider-a", "model-a"),
        _candidate("provider-b", "model-b"),
    ])

    result = resolve_semantic_model(provider_registry=registry, catalog_path=path)

    assert result["status"] == "MODEL_SELECTION_REQUIRED"
    assert result["reason_code"] == "MODEL_SELECTION_FIRST_USE"
    assert {row["model_id"] for row in result["choices"]} == {"model-a", "model-b"}
    assert registry.calls == []
    assert not path.exists()


def test_selected_model_is_the_only_invoked_model_and_becomes_default(tmp_path):
    path = tmp_path / "model_candidates.json"
    registry = FakeRegistry([
        _candidate("provider-a", "model-a"),
        _candidate("provider-b", "model-b"),
    ])
    prompt = "PRIVATE_PROJECT_TEXT_AND_SCIENTIFIC_INPUT"

    selection = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    selected = next(row for row in selection["choices"] if row["model_id"] == "model-b")
    ready = resolve_semantic_model(
        provider_registry=registry,
        catalog_path=path,
        selected_candidate_id=selected["candidate_id"],
    )
    assert ready["status"] == "READY"
    assert ready["candidate"]["model_id"] == "model-b"
    ready["transport"]({
        "system_prompt": "PRIVATE_SYSTEM_PROMPT",
        "user_payload": prompt,
        "output_schema": {"type": "object"},
    })
    record_semantic_model_success(ready)

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert len(payload["candidates"]) == 1
    saved = payload["candidates"][0]
    assert saved["model_id"] == "model-b"
    assert saved["is_default"] is True
    assert saved["use_count"] == 1
    assert saved["first_seen_at"]
    assert saved["last_selected_at"]
    assert saved["last_invoked_at"]
    assert saved["last_success_at"]
    assert registry.calls[0][0] == ("provider-b", "model-b")
    stored_text = path.read_text(encoding="utf-8")
    assert "PRIVATE_SYSTEM_PROMPT" not in stored_text
    assert prompt not in stored_text
    assert "endpoint" not in stored_text.casefold()
    assert "PRIVATE_API_KEY_VALUE" not in stored_text

    # A subsequent call reuses the stored default without asking for a selection.
    next_resolution = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    assert next_resolution["status"] == "READY"
    assert next_resolution["candidate"]["model_id"] == "model-b"
    assert next_resolution["candidate"]["is_default"] is True


def test_multiple_candidates_without_default_require_explicit_selection(tmp_path):
    path = tmp_path / "model_candidates.json"
    registry = FakeRegistry([
        _candidate("provider-a", "model-a"),
        _candidate("provider-b", "model-b"),
    ])
    first = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    choice_a = next(row for row in first["choices"] if row["model_id"] == "model-a")
    ready_a = resolve_semantic_model(
        provider_registry=registry, catalog_path=path,
        selected_candidate_id=choice_a["candidate_id"], make_default=False,
    )
    ready_a["transport"]({"system_prompt": "s", "user_payload": "u", "output_schema": {}})
    assert registry.calls[-1][0] == ("provider-a", "model-a")

    second = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    assert second["status"] == "MODEL_SELECTION_REQUIRED"
    assert second["reason_code"] == "MODEL_SELECTION_AMBIGUOUS_OR_STALE"
    assert {row["model_id"] for row in second["choices"]} == {"model-a", "model-b"}


def test_explicit_override_uses_exact_model_without_changing_default(tmp_path):
    path = tmp_path / "model_candidates.json"
    registry = FakeRegistry([
        _candidate("provider-a", "model-a"),
        _candidate("provider-b", "model-b"),
    ])
    first = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    choice_a = next(row for row in first["choices"] if row["model_id"] == "model-a")
    ready_a = resolve_semantic_model(
        provider_registry=registry, catalog_path=path,
        selected_candidate_id=choice_a["candidate_id"],
    )
    _invoke_ready(ready_a, registry)

    choice_b = next(row for row in first["choices"] if row["model_id"] == "model-b")
    override = resolve_semantic_model(
        provider_registry=registry, catalog_path=path,
        selected_candidate_id=choice_b["candidate_id"], make_default=False,
    )
    assert override["status"] == "READY"
    _invoke_ready(override, registry)
    assert [item[0] for item in registry.calls] == [
        ("provider-a", "model-a"), ("provider-b", "model-b")
    ]

    again = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    assert again["status"] == "READY"
    assert again["candidate"]["model_id"] == "model-a"


def test_unavailable_default_is_shown_and_never_silently_replaced(tmp_path):
    path = tmp_path / "model_candidates.json"
    initial_registry = FakeRegistry([_candidate("provider-a", "model-a")])
    first = resolve_semantic_model(provider_registry=initial_registry, catalog_path=path)
    selected = first["choices"][0]["candidate_id"]
    ready = resolve_semantic_model(
        provider_registry=initial_registry, catalog_path=path,
        selected_candidate_id=selected,
    )
    _invoke_ready(ready, initial_registry)

    replacement_registry = FakeRegistry([_candidate("provider-b", "model-b")])
    result = resolve_semantic_model(provider_registry=replacement_registry, catalog_path=path)
    assert result["status"] == "MODEL_SELECTION_REQUIRED"
    assert result["reason_code"] == "MODEL_DEFAULT_UNAVAILABLE"
    assert result["unavailable_candidates"][0]["model_id"] == "model-a"
    assert result["unavailable_candidates"][0]["availability_status"] == "UNAVAILABLE"
    assert [row["model_id"] for row in result["choices"]] == ["model-b"]
    assert replacement_registry.calls == []


def test_text_only_provider_does_not_satisfy_structured_output_requirement(tmp_path):
    registry = FakeRegistry([
        _candidate("provider-chat-only", "model-chat", capabilities=("text",)),
    ])
    result = resolve_semantic_model(provider_registry=registry, catalog_path=tmp_path / "catalog.json")
    assert result["status"] == "BLOCKED"
    assert result["blocker"]["code"] == "MODEL_NO_ELIGIBLE_PROVIDER"
    assert result["unavailable_candidates"][0]["availability_reason"] == "INSUFFICIENT_CAPABILITIES"
    assert registry.calls == []


def test_no_configured_providers_has_distinct_actionable_blocker(tmp_path):
    registry = FakeRegistry([])
    result = resolve_semantic_model(provider_registry=registry, catalog_path=tmp_path / "catalog.json")
    assert result["status"] == "BLOCKED"
    assert result["blocker"]["code"] == "MODEL_NO_ELIGIBLE_PROVIDER"
    assert "No currently configured" in result["blocker"]["message"]


def test_corrupt_catalogue_is_preserved_and_never_overwritten(tmp_path):
    path = tmp_path / "model_candidates.json"
    original = b'{"schema_version":"broken"'
    path.write_bytes(original)
    result = resolve_semantic_model(
        provider_registry=FakeRegistry([_candidate("provider-a", "model-a")]),
        catalog_path=path,
    )
    assert result["status"] == "BLOCKED"
    assert result["blocker"]["code"] == "MODEL_CANDIDATE_CATALOG_INVALID"
    assert path.read_bytes() == original


def test_invalid_candidate_metadata_is_rejected_before_provider_creation(tmp_path):
    bad = _candidate("provider-a", "model-a")
    bad["credential_profile_ref"] = "https://host.invalid/?token=secret"
    registry = FakeRegistry([bad])
    result = resolve_semantic_model(provider_registry=registry, catalog_path=tmp_path / "catalog.json")
    assert result["status"] == "BLOCKED"
    assert result["blocker"]["code"] == "SEMANTIC_PROVIDER_REGISTRY_UNAVAILABLE"
    assert registry.calls == []


def test_provider_attempt_is_recorded_when_transport_raises_but_not_as_success(tmp_path):
    path = tmp_path / "catalog.json"

    class RaisingRegistry(FakeRegistry):
        def create_transport(self, candidate):
            def invoke(request):
                raise TimeoutError("synthetic timeout")
            return invoke

    registry = RaisingRegistry([_candidate("provider-a", "model-a")])
    selection = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    candidate_id = selection["choices"][0]["candidate_id"]
    ready = resolve_semantic_model(
        provider_registry=registry, catalog_path=path,
        selected_candidate_id=candidate_id,
    )
    with pytest.raises(TimeoutError):
        ready["transport"]({"system_prompt": "sensitive", "user_payload": "sensitive", "output_schema": {}})

    row = json.loads(path.read_text(encoding="utf-8"))["candidates"][0]
    assert row["use_count"] == 1
    assert row["last_invoked_at"]
    assert row["last_success_at"] is None
    with pytest.raises(Exception):
        record_semantic_model_success(ready)


def test_interrupted_atomic_replace_keeps_catalogue_unmodified(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    registry = FakeRegistry([_candidate("provider-a", "model-a")])
    selection = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    ready = resolve_semantic_model(
        provider_registry=registry, catalog_path=path,
        selected_candidate_id=selection["choices"][0]["candidate_id"],
    )

    def fail_replace(source, destination):
        raise OSError("synthetic interrupted replace")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(ModelCandidateCatalogError):
        ready["transport"]({"system_prompt": "sensitive", "user_payload": "private", "output_schema": {}})
    assert not path.exists()
    assert not list(tmp_path.glob(".catalog.json.*.tmp"))


def _concurrent_invoke_worker(path_text: str, queue) -> None:
    path = Path(path_text)
    registry = FakeRegistry([_candidate("provider-a", "model-a")])
    first = resolve_semantic_model(provider_registry=registry, catalog_path=path)
    candidate_id = first["choices"][0]["candidate_id"]
    ready = resolve_semantic_model(
        provider_registry=registry, catalog_path=path,
        selected_candidate_id=candidate_id,
    )
    ready["transport"]({"system_prompt": "not persisted", "user_payload": "not persisted", "output_schema": {}})
    queue.put(ready["status"])


def test_cross_process_updates_do_not_lose_invocation_counts(tmp_path):
    path = tmp_path / "catalog.json"
    context = multiprocessing.get_context("spawn")
    queue = context.Queue()
    workers = [
        context.Process(target=_concurrent_invoke_worker, args=(str(path), queue))
        for _ in range(3)
    ]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
        assert worker.exitcode == 0
    assert [queue.get(timeout=5) for _ in workers] == ["READY"] * 3
    catalog = json.loads(path.read_text(encoding="utf-8"))
    assert len(catalog["candidates"]) == 1
    assert catalog["candidates"][0]["use_count"] == 3



def test_default_environment_adapter_uses_only_the_existing_secure_transport(monkeypatch, tmp_path):
    from pipeline_contracts.scientific_planning import semantic_component_plan

    endpoint = "https://configured-provider.invalid/v1/chat/completions"
    secret = "PRIVATE_API_KEY_VALUE"
    monkeypatch.setenv("PIPELINE_SEMANTIC_LLM_ENDPOINT", endpoint)
    monkeypatch.setenv("PIPELINE_SEMANTIC_LLM_MODEL", "configured-model")
    monkeypatch.setenv("PIPELINE_SEMANTIC_LLM_API_KEY", secret)
    calls = []

    def configured_transport():
        def invoke(request):
            calls.append(deepcopy(request))
            return {"synthetic": "configured provider response"}
        return invoke, []

    monkeypatch.setattr(semantic_component_plan, "_environment_transport", configured_transport)
    path = tmp_path / "model_candidates.json"
    selection = resolve_semantic_model(catalog_path=path)
    assert selection["status"] == "MODEL_SELECTION_REQUIRED"
    assert [row["model_id"] for row in selection["choices"]] == ["configured-model"]
    assert calls == []
    selected_id = selection["choices"][0]["candidate_id"]

    ready = resolve_semantic_model(catalog_path=path, selected_candidate_id=selected_id)
    ready["transport"]({"system_prompt": "private", "user_payload": "private", "output_schema": {}})
    saved = path.read_text(encoding="utf-8")
    assert len(calls) == 1
    assert secret not in saved
    assert endpoint not in saved
    assert "private" not in saved


def test_default_environment_adapter_reports_missing_configuration_without_fallback(monkeypatch, tmp_path):
    for name in (
        "PIPELINE_SEMANTIC_LLM_ENDPOINT",
        "PIPELINE_SEMANTIC_LLM_MODEL",
        "PIPELINE_SEMANTIC_LLM_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    result = resolve_semantic_model(catalog_path=tmp_path / "model_candidates.json")
    assert result["status"] == "BLOCKED"
    assert result["blocker"]["code"] == "MODEL_NO_ELIGIBLE_PROVIDER"
    assert result["details"]["provider_diagnostics"]["missing_configuration"]
