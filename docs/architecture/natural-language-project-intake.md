# Generic natural-language Project intake


## Public entry points

- Python API: `ProjectPipeline.start_text(...)` and `ProjectPipeline.resume_text(project_run_id, ...)`.
- CLI: `project start-text --text ...` (or `--text-file`) and `project resume-text <project_run_id>`. Both accept optional `--project-root` so the #278 resolver receives the correct Project-owned directory rather than assuming the shared Run output root is the Project root.
- The command stores the exact UTF-8 prompt under the Project Run and pins byte length, SHA-256, user-supplied identity label, timestamp, Project/Run scope and stable source URI in `user_request_provenance`.

## Semantic and planning boundary

The intake reads the retained bytes back and verifies them before calling the existing `compile_semantic_intent()` with the existing configured HTTPS provider. No second transport, vendor, endpoint, model or credential path is created. A missing provider remains `SEMANTIC_PROVIDER_UNAVAILABLE`; the service does not use a mock or deterministic heuristic as a live substitute.

The full validated `SemanticIntent` is retained in the Run. Only the existing compiler's quote-backed `parameter_projection.source_facts` enter the Planner's source-confirmed record collection. Interpretations remain candidates; conflicts, declared unknowns and unresolved slots are retained as unresolved context. The Planner receives the typed SemanticIntent sidecar through the planning input and, when supported, its explicit keyword contract.

## Parallel dependency seams

- Project Profile resolution uses the #278 confirmed `resolve_project_profile_for_run(..., required_fields=(), project_profile_adapter=None)` contract. The read-only ProjectAdapter bridge remains optional and separate. Only `FOUND` with both a Profile and its verified `profile_ref` is accepted. Its structured `clarification_request` is returned unchanged; no project template fallback occurs.
- The #257 `InformationGapLoop` is loaded when available and constructed with the exact existing `pipeline.lifecycle.store`; the #261 `ScientificContextStore` is bound to that same WorkflowStore. Connection identity is checked before evaluation. #257 owns question persistence and writes answers only as #261 `USER_ANSWER` Context Records.
- Clarification/answer context is injected through the #279 `user_answer_context` adapter. The payload is checked for schema, Project/Run scope and exact parent Planning Input digest before it is passed to a Planner that advertises the parameter.
- Missing provider, Profile resolver, USER_ANSWER adapter, Context Store, InformationGapLoop, malformed provenance and incompatible Planner source type are independent machine-readable blockers. If #261/#267 are absent from the selected base, the pipeline returns an explicit unavailable blocker and does not create another database or answer store. Ordinary answers are never reclassified as Literature Evidence, Owner DecisionRecords or approvals.

The API can be called again with the existing Run ID. It verifies the original prompt bytes and reuses a previously validated SemanticIntent, so resume does not create a new Project Run or replace the user's original text.

## Safety and lifecycle

This path creates a Project Run and a planning proposal only. It does not invoke a Builder, generate geometry/coordinates, register Artifacts, create DecisionRecords, Freeze a model, grant approval or launch any calculation/workflow. A redacted synthetic state progression is:

`TEXT_RETAINED → SEMANTIC_INTENT_VALIDATED → PROFILE_RESOLUTION_PENDING → USER_ANSWER_CONTEXT_PENDING → PLANNER_BLOCKED_OR_PROPOSAL`.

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

