# Generic natural-language Project intake


## Public entry points

- Python API: `ProjectPipeline.start_text(...)` and `ProjectPipeline.resume_text(project_run_id, ...)`.
- CLI: `project start-text --text ...` (or `--text-file`) and `project resume-text <project_run_id>`. Both accept optional `--project-root`, `--semantic-provider-registry module:function` (a zero-argument factory returning an existing Provider Registry), `--workflow-plan-adapter module:function`, `--request-mode NEXT_STEP|FULL_WORKFLOW`, and `--selected-model-candidate-id`. The selected candidate ID is supplied on same-Run resume after a `MODEL_SELECTION_REQUIRED` result. Without an injected Registry, the selector uses its existing configured HTTPS environment adapter. Default `NEXT_STEP` uses the built-in two-stage ModelRecipe-definition / Builder-parameter plan; the adapter is required for a caller-owned complete graph or explicit `FULL_WORKFLOW`.
- The command stores the exact UTF-8 prompt under the Project Run and pins byte length, SHA-256, user-supplied identity label, timestamp, Project/Run scope and stable source URI in `user_request_provenance`.

## Semantic and planning boundary

The intake reads the retained bytes back and verifies them before calling the existing `compile_semantic_intent()`. Before any provider call, it resolves the existing local SemanticIntent candidate catalogue through `semantic_model_selector.resolve_semantic_model()` with the required `text` and `json_schema` capabilities.

On first use, an absent catalogue does not imply a default model—even when only one provider is discovered. The service returns `MODEL_SELECTION_REQUIRED` and the available, credential-resolvable choices without invoking an LLM or the Planner. The caller selects a `candidate_id` and resumes the same Project Run. The CLI offers an interactive numbered choice when attached to a terminal; non-interactive callers pass `--selected-model-candidate-id` on `resume-text`. No new Run is created. If there is no eligible configured provider, the distinct blocker is `SEMANTIC_PROVIDER_UNAVAILABLE`; no mock or deterministic heuristic is used as a live substitute.

The catalogue is local machine state, not repository/project data: Windows `%LOCALAPPDATA%/ComputationPipeline/model_candidates.json`; macOS/Linux `$XDG_CONFIG_HOME/computation-pipeline/model_candidates.json`, or `~/.config/computation-pipeline/model_candidates.json` when XDG is unset. `PIPELINE_MODEL_CANDIDATES_FILE` or the Python `model_catalog_path` argument can override the path. It stores non-secret provider/model metadata and use history only, never API keys, prompts or scientific Project/Run data. Only after `compile_semantic_intent()` returns a valid, provenance-bound SemanticIntent is that model use recorded as successful. The exact selected stable candidate identity is also retained in an immutable Run-local `text_intake/semantic_model_selection.json`, bound to Project, Run and SemanticIntent ID/SHA-256; it contains no credential values, invocation counters or availability presentation fields. The file and its parent text-intake directory reject symlinks. A later resume validates and reports that selection as `REUSED`, reuses the retained SemanticIntent and does not call the LLM again. If an interrupted write leaves the model-selection sidecar without a validated SemanticIntent, resume returns `SEMANTIC_MODEL_SELECTION_INCOMPLETE` and fails closed instead of invoking a second model.

The full validated `SemanticIntent` is retained in the Run. Only the existing compiler's quote-backed `parameter_projection.source_facts` enter the Planner's source-confirmed record collection. Interpretations remain candidates; conflicts, declared unknowns and unresolved slots are retained as unresolved context. The Planner receives the typed sidecar through its explicit optional `semantic_intent` keyword.

## Parallel dependency seams

- Project Profile resolution uses the #278 confirmed `resolve_project_profile_for_run(..., required_fields=(), project_profile_adapter=None)` contract. The read-only ProjectAdapter bridge remains optional and separate. Only `FOUND` with both a Profile and its verified `profile_ref` is accepted. Its structured `clarification_request` is returned unchanged; no project template fallback occurs.
- The #261 `ScientificContextStore` and #267 `InformationGapLoop` are both bound to the exact `pipeline.lifecycle.store._db` connection. #283 checks SQLite connection identity and the exact injected Context Store instance; it does not open a second database or persist answer values in Run files.
- Before asking a question, #283 calls the #284 `NextStepExecutionPolicy` and `scope_planner_result_for_information_gap_loop()`. Default `NEXT_STEP` has a conservative built-in graph: exact ModelRecipe-definition gaps are the first stage; explicitly declared `model_recipe.construction_steps.parameters.*` gaps are deferred to the Builder-parameter stage. Unknown Planner paths are technical blockers, not guessed into a stage. A Project-owned `--workflow-plan-adapter module:function` may supply a more detailed #284 `WorkflowPlan` and exact-Run `RunStageState`, including dependencies, generated outputs, capability readiness and current Run evidence. Only `WAITING_FOR_NEXT_STEP_INPUT` or `FULL_WORKFLOW_INPUTS_REQUIRED` with the policy-filtered `scoped_planner_result` reaches #267 `InformationGapLoop.evaluate()`. The digest-preserving Planning Input view is passed unchanged to #267 so its candidate-field reads remain scoped; the original Profile SHA-256 is retained while its policy view is filtered. A ModelRecipe Planner `BLOCKED` status with typed, stage-mappable missing-input evidence is not automatically treated as a technical failure: those exact fields still pass through #284 stage scoping. Unclassified `BLOCKED`, `FAILED`, `INVALID`, Owner decisions, current-stage implementation gaps and rejected capabilities remain non-user blockers. Builder implementation/rejected-capability rows are deferred only while the ModelRecipe-definition stage is current; once Builder readiness is the current stage, they block as software capability gaps. `FULL_WORKFLOW` is explicit and requires a complete workflow adapter even when the Planner currently has no gaps; without one, #283 blocks rather than claiming the whole workflow is ready. Only the typed `--workflow-plan-adapter module:function` seam is accepted; it must return the #284 `WorkflowPlan` and exact-Run `RunStageState` objects, and cannot replace the policy evaluator with a caller-supplied decision Mapping.
- Same-Run resume calls #267 `build_replan_request(session_id, planning_input, profile_sha256, planner_result)`. Only an exact, digest-valid `information-gap-replan/v1` result proceeds to #279 `build_user_answer_context_for_run(*, project_id, project_run_id, target_id, planning_input, planning_input_sha256, context_store, information_gap_result)`. That public helper re-reads the complete active #261/#274 USER_ANSWER records and validates the exact Project/Run/target, parent Manifest/Planning Input/Profile digests, record IDs/digests, answer values, dependencies and active Store snapshot. ProjectPipeline and CLI do not accept a caller-supplied USER_ANSWER adapter; #283 always invokes this official helper against the shared Context Store. `READY` and `CONFLICT` are passed as a separate typed `user_answer_context`; stale, invalid or unavailable results remain blockers.
- The complete validated SemanticIntent is passed to the Planner's optional `semantic_intent` keyword. Primary `user_statement` remains a distinct source type; it is never relabelled as DOCX or Owner Intake. USER_ANSWER remains unverified/unconfirmed context, never Literature Evidence, Project Profile policy or Owner approval.
- Missing provider, Profile resolver, USER_ANSWER adapter, Context Store, InformationGapLoop, stage policy, malformed provenance and incompatible Planner source type are independent machine-readable blockers. If #261/#267/#279 are unavailable, the pipeline returns an explicit blocker and does not create another database or answer store.

The API can be called again with the existing Run ID. It verifies the original prompt bytes and reuses a previously validated SemanticIntent, so resume does not create a new Project Run or replace the user's original text.

## Safety and lifecycle

This path creates a Project Run and a planning proposal only. It does not invoke a Builder, generate geometry/coordinates, register Artifacts, create DecisionRecords, Freeze a model, grant approval or launch any calculation/workflow. A redacted synthetic state progression is:

`TEXT_RETAINED → SEMANTIC_INTENT_VALIDATED → PROFILE_RESOLVED_OR_BLOCKED → NEXT_STEP_POLICY → PLANNER_PROPOSAL_OR_SCOPED_CLARIFICATION`.

All persistent inputs/outputs stay under the Project Run; no user text or runtime credentials are committed to Git.

## Redacted synthetic end-to-end transcript

The following is a state-contract example, not a claim that a live scientific Project or a real user answer was run.

\`\`\`text
$ pipeline project start-text --project-id demo-project --text-file request.txt ...
Project Run: demo-run-001
source_type: user_statement
source_sha256: <sha256 of exact UTF-8 bytes>
semantic_intent: VALIDATED
project_profile: FOUND
planner: WAITING_FOR_USER
information_gap:
  session_id: demo-gap-session
  pending_question_refs:
    - question_id: demo-question-001
      field_path: planning.scope
Builder invoked: false
Artifact registered: false
Scientific approval: false

InformationGapLoop.submit_answer(
  question_id="demo-question-001",
  original_answer=<user-supplied-value>,
)
Context Store:
  source_kind: USER_ANSWER
  project_run_id: demo-run-001
  record_id: <immutable context record id>
  record_sha256: <record digest>

$ pipeline project resume-text demo-run-001 ...
Project Run: demo-run-001
original prompt SHA-256: unchanged
previous clarification session: revalidated
USER_ANSWER context: READY
planner: PLANNABLE_ONLY
information_gap: NO_CLARIFICATION_NEEDED
Builder invoked: false
Artifact registered: false
Scientific approval: false
\`\`\`

The answer value and Context Record are held by the #261/#267 stores. The text-intake Run result stores only the verified session/question references, counts and dependency status; it does not duplicate the answer value. If any Manifest, Planning Input, Profile or answer dependency digest changes, the replan gate returns a stale/blocking status and requires clarification re-evaluation.

