# Local SemanticIntent model candidate catalogue

## Purpose and ownership

The catalogue is a per-machine selection/history index for the existing SemanticIntent provider transport. It is not a repository configuration, Project record, scientific context record, or credential store. The selector reuses the existing HTTPS transport and structured-output request contract in `semantic_component_plan.py`; it does not add an HTTP client, provider SDK, endpoint discovery, or a second credential source.

## Location

- Windows: `%LOCALAPPDATA%/ComputationPipeline/model_candidates.json`
- macOS/Linux: `$XDG_CONFIG_HOME/computation-pipeline/model_candidates.json`, or `~/.config/computation-pipeline/model_candidates.json` when XDG_CONFIG_HOME is unset
- Managed deployments and tests may use the absolute path in `PIPELINE_MODEL_CANDIDATES_FILE`, or pass `catalog_path` to the selector.

The catalogue is created only after a provider invocation is attempted. Selection and discovery do not create a model-history entry.

## Public API

```python
from pipeline_contracts.scientific_planning.semantic_model_selector import (
    resolve_semantic_model,
    record_semantic_model_success,
)

resolution = resolve_semantic_model(
    provider_registry=None,
    required_capabilities=("text", "json_schema"),
    catalog_path=None,
    selected_candidate_id=None,
)
```

The selector returns:

- `READY`: a serializable `candidate` descriptor and an in-process `transport` callable. Pass that exact callable to `compile_semantic_intent(..., transport=resolution["transport"])`.
- `MODEL_SELECTION_REQUIRED`: serializable `choices` and `unavailable_candidates`. There is no transport and no LLM has been called. Return the choices to the user, then call the selector again with the selected `candidate_id` to resume the same operation.
- `BLOCKED`: a typed `blocker.code` and actionable message. In particular, an invalid catalogue is preserved and returns `MODEL_CANDIDATE_CATALOG_INVALID`; no eligible provider returns `MODEL_NO_ELIGIBLE_PROVIDER`.

After `compile_semantic_intent` returns a validated result with a non-null `intent`, call `record_semantic_model_success(resolution)`. The transport wrapper records attempted invocation metadata even when the provider call raises; `last_success_at` is written only after the caller confirms successful SemanticIntent validation. A transport response that fails SemanticIntent validation must not be marked successful.

## Provider registry seam

An injected registry implements:

```python
list_available_candidates() -> Sequence[Mapping]
create_transport(candidate: Mapping) -> callable
```

Each descriptor contains `provider_id`, `model_id`, `display_name`, `capabilities`, and a non-secret `credential_profile_ref`. The selector intersects current availability with the requested capability set. SemanticIntent requires both `text` and `json_schema`; generic text chat alone is insufficient.

The default `EnvironmentSemanticProviderRegistry` adapts only the existing `PIPELINE_SEMANTIC_LLM_ENDPOINT`, `PIPELINE_SEMANTIC_LLM_MODEL`, and `PIPELINE_SEMANTIC_LLM_API_KEY` configuration via the existing secure transport factory. This legacy adapter exposes at most that one configured model. A broader application Provider Registry can be injected without changing the catalogue or selection API. No endpoint is probed and no model/provider is guessed.

## Selection rules

1. A missing/empty catalogue returns the actual eligible registry choices and requires an explicit first selection, even when there is only one choice.
2. A valid stored default is reused only while it remains available and supports every requested capability.
3. A per-call `selected_candidate_id` explicitly overrides the stored default for that call. `make_default=True` changes the default on the next actual invocation; `False` preserves the prior default; `None` makes the first actually invoked candidate the default.
4. Multiple eligible candidates with no default require selection. A sole eligible candidate can be selected automatically only when no stored candidate has become stale.
5. Stale or under-capable stored candidates are returned in `unavailable_candidates`. The selector never silently switches away from an unavailable default.
6. No eligible candidate, invalid catalogue, registry discovery failure, and secure transport creation failure are distinct blockers.

## Local file and concurrency contract

The JSON file is strictly versioned and rejects unknown fields. Candidate metadata includes provider/model identity, supported and required capabilities, a non-secret credential-profile reference, availability, timestamps, default status, and invocation count. It never stores API keys, bearer tokens, endpoint URLs, prompts, scientific text, Project IDs, Run IDs, or other scientific/project data.

Reads and read-modify-write updates use a cross-process lock (`flock` on POSIX and `msvcrt.locking` on Windows). Writes use a same-directory temporary file, flush and fsync the file, then atomically replace the catalogue. The invalid source file is not overwritten; interrupted writes leave it intact. File permissions are restricted where supported.

The catalogue's machine-local file is outside the repository and project data by default. Tests use an explicit temporary path.
