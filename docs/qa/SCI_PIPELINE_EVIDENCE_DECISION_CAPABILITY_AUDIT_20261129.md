# Pipeline-native evidence-to-decision capability audit

- Date: 2026-11-29
- Scope: read-only architecture/code audit; no production code, schemas, profiles, project data, artifacts or workflow state changed.
- Parallelism: performed independently of PR #30 as requested. No local Windows Agent or local execution was needed for this source audit.
- Fixed references:
  - Task 4 / Manifest-first orchestration: PR #24 HEAD `571b8f051d047babdae1b49aa1ad2dc598db2522`
  - Task 2 / ModelRecipe planner: PR #25 HEAD `3dddebb3480927ff5d16d2b9a0a48b50cc7bfdc4`
  - Existing CORR evidence audit: commit `32d7add8b6db7700eee42a1382fc07bc571e2753`, report blob `25ffd54c5f4c7bd21694f0b597848491d09fa427`

## 1. Executive result

**The repository contains most of the architectural building blocks, but not yet a complete, integrated, evidence-backed scientific decision loop.** The largest gap is the handoff from the Task 2 ModelRecipe planner's candidate decisions into the literature Decision Dossier and then back to the same approval contract. The current Dossier engine can independently discover and classify some scientific gaps, search literature and persist a pending report; Task 2 can independently produce source-backed alternatives. The inspected code does not yet join those two result sets into one reviewable decision.

A second integration blocker is visible on the pinned PR #24 checkout: `prepare_manifest_model_planning()` dynamically requires the Task 1 API `manifest_adapter.adapt_manifest_for_scientific_planning`, but `pipeline_contracts/scientific_planning/manifest_adapter.py` is absent from that tree; Task 2's `model_recipe_planner.py` is also absent from PR #24's tree and exists on the separate PR #25 head. On PR #24 HEAD, the default path therefore returns `IMPLEMENTATION_GAP` at the missing adapter rather than proving a joint Task 1 → Task 2 → Task 4 execution. This is a checkout/integration fact, not a claim that the sibling PRs have been merged.

**Execution conclusion:** this audit could trace code and existing synthetic tests, but could not execute a real CORR evidence-to-decision run. The pinned code inputs are not a complete runnable joint checkout, and the original Frozen DOCX binary, complete extraction package, experimental paper/SI and registered structure/evidence Artifacts are not present in the inspected repository evidence. The existing tests demonstrate synthetic vertical slices only; they are not a real CORR run.

## 2. Current call graph and handoff

```text
ProjectPipeline.start_docx / start_from_resolved_manifest
  └─ Frozen DOCX + Manifest + Project Run + Evidence Review
       ├─ plan_scientific()
       │    └─ plan_project_run()
       │         ├─ compile_intent()
       │         ├─ build_research_plan()
       │         └─ seven-object PlanningBundle + immutable SHA metadata
       │
       ├─ normal Manifest-first model generation (Task 4)
       │    └─ prepare_manifest_model_planning()
       │         ├─ Task 1 manifest_adapter (missing on pinned PR #24 HEAD)
       │         ├─ Task 2 plan_model_recipe_from_context (PR #25)
       │         └─ plan_project_run(model_recipe_planner_result=...)
       │              └─ ModelRecipe + planning_metadata.missing_items /
       │                 selection_records
       │
       └─ explicit project research command (separate lifecycle action)
            └─ research_scientific()
                 └─ ScientificResearchEngine.run()
                      ├─ detect_scientific_issues()
                      ├─ build_scientific_context() / bounded literature search
                      ├─ optional full-text acquisition / optional host Skill assessment
                      └─ immutable Decision Dossier JSON + Markdown
                           └─ WorkflowStore dossier ledger
                                ├─ project decisions (read + SHA verify)
                                └─ project approve-decision
                                     ├─ validate selected pending option + EvidenceRefs
                                     ├─ append DecisionRecord to existing lifecycle DB
                                     └─ create child Project Run revision
                                          └─ Task 4 / Task 2 consumes approved
                                             model_recipe.* decisions
```

Important separation: `plan_scientific()`, Manifest-first `generate_models()`, and `research_scientific()` are distinct entry points. Literature research is not automatically invoked merely because Task 2 reports `DECISION_REQUIRED`. The architecture README documents an explicit sequence: project start → project plan → project research → project decisions → explicit project approve-decision → existing Model Approval / CalculationPlan / preflight / Workflow gates.

## 3. Capability matrix

| Capability | Status | Evidence from inspected code | Actual limit |
|---|---|---|---|
| Detect and phrase scientific ambiguity | **PARTIAL / EXISTS** | `detect_scientific_issues()` classifies source-resolved, Pipeline-interpretation and genuine scientific issues; it reads unresolved definitions/structured fields, blocking diagnostics, Profile reconciliation and PlanningBundle missing items. `compile_intent()` creates minimum questions for missing research question, goal, observables and task family. | Detection is bounded by fields already represented in Manifest/Profile/PlanningBundle. It does not itself read raw DOCX or infer unrecorded chemistry/topology. |
| Task 2 source-backed model alternatives | **PARTIAL / EXISTS on PR #25** | `plan_model_recipe_from_context()` consumes normalized high-level claims and existing EvidenceRefs; multiple distinct confirmed values create a pending DecisionRecord/proposal. It explicitly does not generate coordinates or choose among alternatives. | This is separate from the Literature Dossier path. On pinned PR #24 the module is not present. It only sees Task 1 adapter output and existing claims, not an end-to-end experimental evidence interpretation by itself. |
| Literature discovery | **EXISTS (bounded metadata); PARTIAL (primary/full text)** | Existing engine routes queries to OpenAlex/Crossref, arXiv for selected physical/computational areas and Europe PMC for biomedical context; logs provider failures, pagination/reconciliation and counts. Crossref identity reconciliation and Europe PMC JATS full text are attempted within explicit limits. | Search scope is capped and query construction is simple (max four variants). Metadata/abstract retrieval is not equivalent to primary full-text review. Publisher/SI acquisition is separately configured and may be unavailable. |
| Source quality and claim-level EvidenceRefs | **PARTIAL** | DOI/PMID/arXiv metadata, source URLs, identity/retraction status, access status, excerpts, locators and content hashes are retained. Full-text packages can retain raw Artifact IDs/SHA, page/section locators and parser metadata. | `publication_reliability`, `study_design`, `method_applicability`, `direct_applicability`, `independence` and polarity default to unassessed. Without the optional configured host Skill executor, the engine abstains from a recommendation. Abstract/metadata rows do not prove raw full-text custody. |
| Alternatives with support, counterevidence, uncertainty, risks and downstream impact | **PARTIAL** | Dossier proposal builder can retain declared Profile options and optional host-generated options, with pros/cons/risks/applicability/missing information/downstream impacts and support/challenge Evidence IDs. It only recommends when a configured assessment supplies evidence-backed support and reason and required SI is satisfied. | No alternatives are fabricated. Without a host assessor, the system generally records no recommendation. Crucially, Task 2's own `decision_proposals` / `selection_records` are not explicitly consumed by `ScientificResearchEngine.detect_scientific_issues()` or copied into the Dossier options. |
| Versioned, hash-bound Dossier and approval lifecycle | **EXISTS / PARTIAL** | Dossier JSON/Markdown is immutable; canonical Dossier SHA is persisted in the existing WorkflowStore; read path verifies file SHA against both document and ledger; approval requires a pending named option, source EvidenceRefs, completed Evidence Review and unchanged Frozen DOCX SHA; it creates a child Project Run and a DecisionRecord. | The JSON Schema is under `docs/architecture/schemas/`; no runtime invocation of that Dossier schema validator was found in the inspected engine path. Several source locator/identity details are optional in the schema. Optional Data_analysis Artifact registration may remain `LOCAL_UNREGISTERED`. |
| Integrated Task 1 → Task 2 → Dossier → approval loop on pinned refs | **MISSING on PR #24 HEAD / PARTIAL across sibling PRs** | Task 4 looks up Task 1 and Task 2 by fixed public import path. The Task 1 adapter file is absent on PR #24 HEAD; Task 2 module is only present on the separate PR #25 head. | The separate pieces must be integrated and tested together before claiming the default flow is executable. |

## 4. Key code-level findings

### 4.1 Existing reusable mechanisms

- **EvidenceRefs / source identity:** `intent_compiler.evidence_refs()` builds references from the retained source-document SHA and confirmed Manifest Evidence IDs, with paragraph/table/page locators. If no extracted claim is confirmed, it can retain a document-level pointer without asserting scientific content.
- **Seven planning objects:** `bundle.seal_object()` already supplies canonical hashing, deterministic IDs, upstream SHA links, source EvidenceRefs, selection records, missing items and status metadata. `build_research_plan()` turns gaps into minimum questions and decision records; it does not perform literature research or invent an alternatives ranking.
- **ModelRecipe decisions:** Task 2 accepts only the `manifest-planning-input/v1` contract, verifies project/run and source SHA identity, filters for confirmed claims with valid EvidenceRefs, and creates pending choices when multiple distinct confirmed values remain. The planner does not create structures or choose an unsupported option.
- **Research / Dossier:** `ScientificResearchEngine` reuses the existing Manifest/Profile/PlanningBundle and historical DecisionRecords, makes bounded provider calls, stores retrieval diagnostics and emits a pending immutable Dossier. The existing architecture deliberately keeps that Dossier a proposal rather than an approval.
- **Approval:** `ProjectPipeline.approve_scientific_decision()` validates the Dossier and exact pending option, checks linked source EvidenceRefs, checks the parent Frozen DOCX bytes against Manifest SHA, records who approved and why, then creates a child Project Run. It does not approve a model, freeze a CalculationPlan or start compute.

### 4.2 Critical handoff gap: Task 2 choices do not reach Dossier alternatives

Task 4 seals the Task 2 ModelRecipe with `selection_records` derived from `model_recipe.decision_records` and `missing_items` derived from `model_recipe.evidence_gaps`. The Literature engine's issue detector, however, reads `planning_bundle.planning_metadata.missing_items`; it does not enumerate the ModelRecipe's `selection_records` / `decision_records` as Dossier alternatives. Separately, the Dossier option builder reads `ProjectProfile.scientific_decisions` / `decisions` and optional host Skill-generated options.

Result: a Task 2 conflict can survive as a planning gap and be phrased as a question, but its already-identified source-backed candidate values are not guaranteed to appear in the Dossier with their evidence links. This is the smallest architectural bridge to implement. Reuse existing DecisionRecord/EvidenceRef and Dossier contracts; do not create a parallel decision store or a second ModelRecipe schema.

**Minimal design:** add one explicit adapter at the existing engine boundary that maps the existing Task 2 DecisionRecord/proposal into the existing Dossier `issues[]` + `decisions[]` view. Preserve original candidate IDs/values and exact EvidenceRefs; mark source origin and assessment as unassessed unless a trusted assessor returns a claim-level assessment. Keep status `PROPOSED/PENDING`; the user approval command remains the only approval authority. Bind the source ModelRecipe SHA and PlanningBundle SHA into the Dossier provenance already used for content hashing. No new store is needed.

### 4.3 Source-resolution confirmation guard needs a negative test

There is a guard discrepancy worth fixing before relying on automatic source resolution:
- `intent_compiler.evidence_refs()` only exposes Manifest Evidence IDs appearing in Manifest `confirmations`.
- `literature_engine._unique_authoritative_claim()` currently checks matching field/value, that cited Evidence IDs exist in the Manifest evidence index, and that the source document SHA has 64 characters. The inspected helper does not explicitly check that the claim/Evidence IDs are confirmed by the user.

Because `research_scientific()` may automatically compile a child revision for `SOURCE_RESOLVED` issues after Evidence Review is complete, this discrepancy deserves a fail-closed regression test: an unconfirmed extracted claim must not be silently promoted to an authoritative resolution. Require confirmed IDs or an existing explicit user-approved DecisionRecord; preserve conflicting values as unresolved.

### 4.4 Provenance/schema hardening without a new schema family

The Dossier already records DOI, paper metadata, provider URLs, retrieval calls, access and retraction status, locators and different content hashes. The Literature Evidence Package additionally retains source Artifact IDs, raw-file SHA, derived-source hashes, parser identity/version and exact page/paragraph/section locators where full-text acquisition exists.

The current Dossier JSON Schema requires the Evidence ID, paper record ID, databases, publication/retraction/access states, identity-verification object, polarity and assessment dimensions. It does not make DOI, exact source URL, publication date/year, exact locator, retrieved timestamp or raw-source SHA mandatory for every evidence row. Do not fill those fields with inferred values: mark them unavailable/not verified when the provider did not supply them. Reuse the existing schema and add runtime validation plus conditional evidence requirements for any evidence cited as supporting a scientific recommendation. An abstract-only record may support discovery, but must not be presented as a page-cited full-text claim.

## 5. CORR implications from the existing source audit

This section reuses the already-published CORR evidence audit; it does **not** claim a new literature search or independently verify the original files. Evidence audit status remains **NOT VERIFIED overall** because the raw Frozen DOCX binary/hash, complete 160-block extraction package and source experiment/SI files were not available for independent re-ingestion.

| System / topic | What the retained plan evidence says | What remains unverified / must become a decision or evidence request |
|---|---|---|
| Cu13 | The Frozen DOCX excerpt explicitly specifies a 13-Cu icosahedral cluster (paragraph block `docx-block-000062`; table block `docx-block-000155`). This is a documented *model assumption*. | No mother crystal/lattice, independently supported morphology, coordinates or atom-level source were found. The plan's icosahedral choice must not be restated as an experimentally proven physical shape. Preserve it as the source-declared baseline and ask whether to retain it only if external evidence cannot resolve the physical-model choice. |
| Cu-20 support | Plan text describes a local four-gallate / dinuclear-Cu coordination motif and gives 70 support atoms, 83 total atoms, 417 valence electrons and neutral charge. | No atom-indexed donor-O mapping, exact bridging/connectivity, complete protonation map or 3-D geometry. Compare only source-supported coordination candidates; do not derive a unique graph from `[Cu2(C7H5O5)4]^0`. |
| SnCu-20 support | Plan text places Sn(IV) in an oxygen-coordinated polyphenol support environment with coordination water and excludes Cu-Sn alloying / discrete bulk SnOx from the *calculation model definition*. It gives 71 support atoms, 84 total atoms, 426 valence electrons and neutral charge. | No specific Sn position, donor-O IDs, coordination number, bridging topology, or water orientation. Do not place Sn in the Cu13 cluster or assert the sample's actual phase distribution from this model description. |
| Cu13–support interface | Plan text calls for anchoring/orientation screening; Profile has WP1 orientation count 15 but `orientation_scope=null` and `needs_review`. | The 15 may mean per system or across both; do not decide that silently. Anchor Cu and donor atoms are not identified. |
| Adsorption / EXAFS | The plan names representative top and cluster-edge HCCO sites. It gives Cu–O targets around 1.92/1.93 Å and Cu13 Cu–Cu around 2.59 Å as comparison targets. | No atom-specific active site or raw EXAFS fit is attached. These are plan-stated target metrics, not independently rechecked primary data or a unique way to reverse-engineer the structure. |

**CORR questions the Pipeline should surface (not answer by guess):**
1. Cu13: what traceable structural/experimental evidence supports the declared icosahedral baseline, and should it remain the modelling assumption if alternatives cannot be distinguished?
2. Cu-20: which source-backed gallate donor-O / bridge / protonation topology is supported, and what evidence distinguishes the alternatives?
3. SnCu-20: which Sn(IV) donor-O / coordination / ligand-bridge / water-coordination arrangement is supported within the stated non-alloy, non-bulk-oxide model boundary?
4. Cu13–support docking: which atom-level anchor candidates are defensible, and is 15 orientations per system or 15 total?
5. HCCO adsorption: which explicit Cu atom(s) represent the top and edge sites, and are both classes required?
6. Which original DOI/version, article, SI, EXAFS/XAS fitting table/report and raw file should be registered so that the plan's target distances can be distinguished from actual measured/fitted values?

No paper was independently verified during this architecture audit, so no literature title, DOI or claim is being asserted here as support for Cu13 shape or Cu/Sn topology. The next research run must retrieve and cite those sources directly.

## 6. Smallest next implementation and acceptance order

1. **Complete the joint Task 1 + Task 2 + Task 4 checkout first.** Ensure the exact public Task 1 adapter exists, the PR #25 Task 2 planner is available on the same integration ref, and a single Project Run reaches the Manifest-first Task 4 call without a dynamic-import `IMPLEMENTATION_GAP`. Do not duplicate adapters or hardcode CORR values.
2. **Bridge Task 2 decisions into the existing Dossier.** A synthetic end-to-end fixture should demonstrate that each Task 2 candidate value, option ID, source EvidenceRef and source/PlanningBundle SHA appears in the pending Dossier and that the exact selected option is consumed by the existing child-revision approval path.
3. **Close the source-confirmation guard.** Test confirmed unique source claim → source resolution; unconfirmed claim → not source-resolved; conflicting claims → remain unresolved; prior explicit approval → only the matching revision/field is applied.
4. **Validate provenance and abstention.** Test DOI/URL/title/authors/year/retrieved-at and exact page/section/paragraph locator when returned; raw source SHA only when raw source bytes exist; identity mismatch/retraction/SI gap preserved; abstract-only marked abstract-only; no assessment host → polarity/quality unassessed and no recommendation.
5. **Validate approval immutability and security.** Dossier tampering, source SHA mismatch, stale option, stale approval or missing EvidenceRefs must fail closed; parent Run/Bundle remains unchanged; child revision carries only the exact approved field. External Skill and PaperQA processing remain opt-in; local evidence must not leave the host without separate consent.

The existing `tests/test_scientific_planning_e2e.py` vertical-slice test and `tests/test_literature_acquisition.py` synthetic Dossier test are useful starting fixtures, but neither is a real CORR run. Add the combined Task 1/2/4/Dossier test rather than counting isolated module tests as end-to-end acceptance.

## 7. Files inspected / source anchors

All line numbers below refer to the fixed commit refs in the header.

- [Intent EvidenceRefs and required scientific intent fields — `intent_compiler.py` L17-L173](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/intent_compiler.py#L17-L173)
- [Seven-object canonical sealing and immutable write — `bundle.py` L10-L99](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/bundle.py#L10-L99)
- [ResearchPlan gap-to-question/DecisionRecord construction — `research_planner.py` L11-L91](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/research_planner.py#L11-L91)
- [Task 4 Task 1/Task 2 public API loading and fail-closed status — `planning_orchestrator.py` L1841-L2032](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/planning_orchestrator.py#L1841-L2032)
- [Task 4 ModelRecipe decision selections and evidence gaps entering the bundle — `planning_orchestrator.py` L875-L221](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/planning_orchestrator.py#L875-L221)
- [Task 2 confirmed-value extraction, EvidenceRef checks and proposal generation — `model_recipe_planner.py` L157-L463](https://github.com/Tuzhidingdong/Computation--pipeline/blob/3dddebb3480927ff5d16d2b9a0a48b50cc7bfdc4/pipeline_contracts/scientific_planning/model_recipe_planner.py#L157-L463)
- [Scientific issue classification / source resolution — `literature_engine.py` L133-L388](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/literature_engine.py#L133-L388)
- [Literature query routing / retrieval — `literature_engine.py` L426-L817](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/literature_engine.py#L426-L817)
- [Decision proposal support/counterevidence and abstention — `literature_engine.py` L834-L951](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/literature_engine.py#L834-L951)
- [Dossier generation, hashing and lifecycle persistence — `literature_engine.py` L1660-L1813](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/scientific_planning/literature_engine.py#L1660-L1813)
- [Dossier read/hash check and explicit child-revision approval — `project_pipeline.py` L1982-L2142](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/project_pipeline.py#L1982-L2142)
- [Dossier ledger and DecisionRecord tables — `project_lifecycle.py` L224-L320](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/pipeline_contracts/project_lifecycle.py#L224-L320)
- [Synthetic lifecycle vertical slice — `test_scientific_planning_e2e.py` L835-L1345](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/tests/test_scientific_planning_e2e.py#L835-L1345)
- [Synthetic literature acquisition → Dossier test — `test_literature_acquisition.py` L1018-L1144](https://github.com/Tuzhidingdong/Computation--pipeline/blob/571b8f051d047babdae1b49aa1ad2dc598db2522/tests/test_literature_acquisition.py#L1018-L1144)
- [Existing CORR source audit — `CORR_CLUSTER_SCIENTIFIC_INPUT_EVIDENCE_AUDIT_20261129.md` L14-L53, L74-L103](https://github.com/Tuzhidingdong/Computation--pipeline/blob/diagnostics/corr-cluster-science-evidence-audit-20261129/docs/qa/CORR_CLUSTER_SCIENTIFIC_INPUT_EVIDENCE_AUDIT_20261129.md#L14-L53)

## 8. Final disposition

- **Blueprint complete; implementation not started.**
- No production code or schema was changed.
- No local Agent, real input, external literature query, PaperQA2 host or Data_analysis production Artifact was invoked.
- No test suite was executed in this audit; only existing test source was inspected.
- No structure, ModelSpec, coordinate file, approval, CalculationPlan, CP2K input, HPC job or merge was created.
- The immediate engineering task is the joint Task 1/2/4 integration plus the single Task 2 → Dossier decision/evidence bridge, with the source-confirmation negative test as a mandatory safety gate.
