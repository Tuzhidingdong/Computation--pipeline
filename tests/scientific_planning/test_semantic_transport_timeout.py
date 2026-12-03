from __future__ import annotations

import urllib.request

import pytest

from pipeline_contracts.scientific_planning import semantic_component_plan
from pipeline_contracts.scientific_planning.semantic_model_selector import (
    resolve_semantic_model,
)


_ENVIRONMENT = {
    "PIPELINE_SEMANTIC_LLM_ENDPOINT": "https://provider.example/v1/chat/completions",
    "PIPELINE_SEMANTIC_LLM_MODEL": "SYNTHETIC_TEST/model",
    "PIPELINE_SEMANTIC_LLM_API_KEY": "SYNTHETIC_TEST-not-a-real-key",
}
_TIMEOUT_ENV = "PIPELINE_SEMANTIC_LLM_TIMEOUT_SECONDS"


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def read(self, limit):
        return b"{}"


class _Opener:
    def __init__(self):
        self.timeouts = []
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append(request)
        self.timeouts.append(timeout)
        return _Response()


def _configured_transport(monkeypatch):
    for key, value in _ENVIRONMENT.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv(_TIMEOUT_ENV, raising=False)
    opener = _Opener()
    monkeypatch.setattr(
        urllib.request,
        "build_opener",
        lambda *handlers: opener,
    )
    return opener


def _invoke(transport):
    return transport({
        "system_prompt": "SYNTHETIC_TEST system",
        "user_payload": "{}",
        "output_schema": {},
    })


def test_semantic_http_transport_defaults_to_90_seconds(monkeypatch):
    opener = _configured_transport(monkeypatch)
    transport, missing = semantic_component_plan._environment_transport()

    assert missing == []
    assert transport is not None
    assert _invoke(transport) == {}
    assert opener.timeouts == [90.0]


def test_semantic_http_transport_uses_environment_timeout(monkeypatch):
    opener = _configured_transport(monkeypatch)
    monkeypatch.setenv(_TIMEOUT_ENV, "47.25")
    transport, missing = semantic_component_plan._environment_transport()

    assert missing == []
    assert transport is not None
    _invoke(transport)
    assert opener.timeouts == [47.25]


def test_explicit_timeout_seconds_takes_precedence_over_environment(monkeypatch):
    opener = _configured_transport(monkeypatch)
    monkeypatch.setenv(_TIMEOUT_ENV, "52")
    transport, missing = semantic_component_plan._environment_transport(
        timeout_seconds=18.5,
    )

    assert missing == []
    assert transport is not None
    _invoke(transport)
    assert opener.timeouts == [18.5]


def test_model_selector_propagates_explicit_timeout_over_environment(monkeypatch, tmp_path):
    opener = _configured_transport(monkeypatch)
    monkeypatch.setenv(_TIMEOUT_ENV, "52")
    catalog_path = tmp_path / "semantic-model-candidates.json"

    selection = resolve_semantic_model(
        catalog_path=catalog_path,
        timeout_seconds=23,
    )
    assert selection["status"] == "MODEL_SELECTION_REQUIRED"
    candidate_id = selection["choices"][0]["candidate_id"]

    ready = resolve_semantic_model(
        catalog_path=catalog_path,
        selected_candidate_id=candidate_id,
        timeout_seconds=23,
    )
    assert ready["status"] == "READY"
    _invoke(ready["transport"])
    assert opener.timeouts == [23.0]


@pytest.mark.parametrize("invalid_value", ["0", "-1", "not-a-number", "601", "nan", "inf", ""])
def test_invalid_environment_timeout_fails_closed(monkeypatch, invalid_value):
    _configured_transport(monkeypatch)
    monkeypatch.setenv(_TIMEOUT_ENV, invalid_value)

    with pytest.raises(ValueError, match="1 and 600|between 1 and 600"):
        semantic_component_plan._environment_transport()


@pytest.mark.parametrize("invalid_value", [0, -1, "bad", 601, float("nan"), float("inf"), True])
def test_invalid_explicit_timeout_fails_closed(monkeypatch, invalid_value):
    _configured_transport(monkeypatch)
    monkeypatch.setenv(_TIMEOUT_ENV, "45")

    with pytest.raises(ValueError, match="1 and 600|between 1 and 600"):
        semantic_component_plan._environment_transport(timeout_seconds=invalid_value)
