# Issue #239 — parser-backed secondary Evidence and typed Cu13 Builder integration

## Exact integration pins

- Base PR #226: `8e550136d5a425f3648fcd2381d9101bb3a103a3`
- Parser producer PR #235: `a0704dcb0dafc6ae6ff154150966faf0225d5184`
- Owner Decisions / typed Builder DAG PR #233: `543be8b9ffde42965e46923606c36541a96b8b51`
- Merge #235: `122cbaf311b3948db931bc7688e7007ffe882dd4`
- Merge #233: `1b4c5eacf0eeb138e4baa6ac27a57f70288a3f4f`

## Secondary Evidence input contract

The canonical producer for new claim-bearing Evidence is `claim_bindings`. Each binding names only a same-Run Inventory `target_id` and `field_path`; the implementation derives the expected claim, parser locator, bounded excerpt and digest from the custody-verified Artifact bytes. A claim without an actual supporting paragraph/table/page remains `SOURCE_EVIDENCE_MISSING`.

The existing `evidence_ids` compatibility path remains available only for IDs already present in the retained Manifest and continues to require exact Run, custody and source identity checks.

The #226/#236 caller-supplied `evidence_rows` input is deliberately **not** retained as a public request field. A caller-provided ID plus locator is not proof that source content supports a claim. Such requests now fail with the unsupported-field validation error. Migration:
- Existing Manifest Evidence: continue using `evidence_ids`.
- New claim-bearing DOCX/PDF Evidence: use `claim_bindings: [{target_id, field_path}]`.
- Do not pass caller-generated IDs, excerpts or locators.

Internally generated `evidence_rows` remain part of the append-only Run binding revision. Their presence in persisted records does not make the field an accepted caller input.

## Integrated path and limits

The integrated path reuses one Project Run, Manifest revision, Inventory target, CandidateSet and candidate-bound Selection. Parser-backed Evidence is target/field scoped; the CandidateSet-to-Inventory EvidenceRef equality gate remains strict. The downstream path is the official trusted Owner DecisionRecord API, ModelRecipe Planner, deterministic parameter candidates / Resolver, typed construction-step DAG, ASE Builder and independent exact-byte extxyz Validator.

The supported construction scope remains Cu13 / 13 atoms / icosahedron / ASE `number_of_shells=2`, with geometry distances only when supported by this Run's Evidence. Successful hosted synthetic/contract tests do not constitute a real Owner authorization or local live Data_analysis acceptance.

## Safety boundary

The output is limited to `VALIDATED_UNAPPROVED_STRUCTURE_CANDIDATE` / `IDEALIZED_UNRELAXED_NOT_APPROVED`. This integration does not create real Owner DecisionRecords, approve or freeze an Artifact/model, run a calculation, invoke CP2K/DFT/xTB/MACE/HPC, relax a structure, or perform scientific approval.
