# Issue #200 — fragment-first integration

## Branch and pinned merge graph

- Integration branch: `integration/fragment-first-issue200-20261201`
- Required base from Issue #200 / joint audit PR #93: `6fd9e09c31b86a5a529b63938a32b90f59d362ce`
- The branch is based on that exact SHA; it does not modify any upstream feature branch.
- The branch includes the following exact upstream implementation commits through isolated merge commits:

| Upstream work | Pinned source commit | Integration merge commit |
|---|---|---|
| #79 / PR #83 COD source discovery | `137aec3df32a89b969efaf91f4b8b6c49226ff53` | `0f63b6d0e8af3dfcda40e0eda8200147bd591bfd` |
| #80 / PR #84 explicit coordination Builder | `e39e746d2c4d6eabc89408fdb88e97a19c521bff` | `b10239e5cc5fd0443096ffce168fbf838c3eca75` |
| #81 / PR #86 STK assembly + ASE constrained search | `8785b0ff0a8c18052b25c0075ea26a6f2caf5572` | `75d53109906678ee5024925521666046c8c34691` |
| #85 / PR #87 ModelRecipe DAG Planner | `b374928a69961936a0bca7fa2a8eb460bbb00c4f` | `377f6b1e609132115fca24a4ccb87eaae563e201` |
| #82 / PR #88 construction-step executor | `6a68962d5a3745c874011f3a9b1214a3f37793a7` | `8d8ed8e81088979b77d9ac16696f1170bb74f8c3` |

The #193 ComponentPlan compiler/schema and #195 Candidate Resolver/schema are included as contract dependencies. The runtime uses their published validators and candidate-ID resolver; it does not create a second semantic planner, candidate resolver, source registry, builder, optimizer, or DAG engine.

## Integration implemented on this branch

1. **Registry dispatch.** The existing `ModelPluginRegistry` dispatches the fragment-first operation IDs and validators into `fragment_first_runtime.py`. COD transport and calculator providers are injectable at the existing Registry boundary.
2. **ComponentPlan → ModelRecipe.** The existing ModelRecipe planner accepts a validated, hash-checked ComponentPlan. The plan is carried in the coordination workflow context and bound to both source discovery and fragment extraction. Component roles drive bounded free-text COD requests; normalized elements are supplementary filters, not a replacement whole-target formula lookup.
3. **COD source discovery/resolution.** The pinned COD client/discovery client search separately for each evidence-backed component role, deduplicate COD IDs, fetch source CIFs, preserve query context and immutable source/derived SHA receipts, and pass multiple matches through the pinned #195 Candidate Resolver. Extraction refuses to choose the first hit: multiple matches require an approved candidate DecisionRecord.
4. **Audited CIF conversion.** The new conversion path is deliberately narrow: ordered, fully occupied P1 CIFs with unique source atom-site labels and explicit `_geom_bond` connectivity/bond orders. It preserves original CIF SHA separately from the SHA of each derived V3000 MOL file. Symmetry-expanded, disordered, incomplete-label, distance-inferred-bond, or unsupported bond-order cases stop with explicit reason codes.
5. **Scientific mapping decisions.** Fragment roles, source atom labels, metal anchors, donor atoms and coordination edges require an approved DecisionRecord bound to the selected source CIF and ComponentPlan. Without it, the provider returns source atom-site options and a decision proposal; it does not synthesize a coordination graph.
6. **Pinned STK/ASE providers.** The runtime invokes the pinned STK source-backed assembly and rigid-body placement providers, then the pinned ASE MinimaHopping provider. The local-optimization DAG step reads back QuasiNewton minima already created by MinimaHopping; it does not run a second optimizer.
7. **Calculator fail-closed gate.** Search requires a verified calculator assessment covering model family, elements, integer charge/multiplicity, force support, method fingerprint, platform/reference evidence and a registered calculator factory. No fallback to EMT, geometric scores or cross-candidate energy ranking exists.
8. **Independent validation and handoff.** Geometry/topology validators read candidate files against the exact assembled topology sidecar. Candidate clustering enumerates topology-preserving graph automorphisms and applies Kabsch-aligned RMSD with a finite symmetry-search cap. The final package contains candidate paths, SHA values, source evidence and validator receipts, and is explicitly `UNAPPROVED / NOT_REGISTERED`.

## Scientific and integration boundaries

- **The full production scientific path is not claimed complete.** No CORR DFT calculation, private structure, CP2K/HPC/Slurm job, or physical-energy ranking is run by this integration.
- **A production calculator is not registered by this PR.** Unless a matching verified calculator assessment and provider are supplied for the exact chemistry/method/platform, global search returns `CALCULATOR_UNAVAILABLE` or `CALCULATOR_OUT_OF_DOMAIN`.
- **CIF support is not general CIF support.** It is limited to the strict P1/ordered/explicit-bond subset documented above. Other CIF symmetry/disorder cases must use a separately audited converter.
- **COD candidates are not automatically scientifically interchangeable.** Source selection, atom-to-fragment assignment, donor/anchor mapping, coordination mode and edge distances remain explicit approved decisions.
- **Data_analysis custody and Review/Approval are not invoked.** This branch emits a SHA-verified handoff package only; Artifact registration remains `NOT_PERFORMED`, and candidate state remains `UNAPPROVED`.
- **Local acceptance remains necessary.** Hosted synthetic tests do not establish the applicability of any calculator to a real catalyst or authorize scientific approval.

## Hosted acceptance

The dedicated `.github/workflows/issue200-fragment-first-integration.yml` compiles the integrated packages and runs the pinned COD, STK, ASE, ModelRecipe DAG, Planner and construction-executor contract tests. The existing #86 suite uses a synthetic fixture and test-only EMT solely for orchestration acceptance; its energy values are not production chemistry.

The PR should remain Draft/open/unmerged until hosted checks and local acceptance evidence have been reviewed.


## End-to-end provider-chain acceptance (2026-12-01)

Hosted run (latest PR HEAD): https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46633112455  
Test artifact: https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46633112455/artifacts/15480746105  
Test file: \`tests/scientific_planning/test_fragment_first_runtime_e2e.py\`

The public-safe synthetic fixture invokes the actual registered provider functions in this order:

1. COD discovery (two role-specific queries plus one CIF fetch; deterministic test transport returning the exact fixture bytes).
2. Existing #195 candidate resolution and the COD/ASE source resolver.
3. Strict P1/ordered CIF → per-role V3000 MOL conversion, preserving original CIF SHA separately from each derived MOL SHA and source atom labels.
4. Existing pinned STK fragment assembly and read-back.
5. Four deterministic STK rigid-body placement seeds.
6. Existing invariant audit.
7. Existing ASE MinimaHopping provider with a **test-only synthetic harmonic ASE Calculator**; it is not a production chemistry method and no physical energy ranking is claimed.
8. MinimaHopping-local QuasiNewton minima read-back (no second local optimizer).
9. Independent geometry and topology validators.
10. Topology-symmetry graph matching and aligned-RMSD clustering.
11. Unapproved candidate-package handoff plus independent package validator.

The hosted \`acceptance.json\` records:

- 1 synthetic COD ID; 12 CIF atom sites; 4 source-backed fragments; all 12 source atoms assigned.
- 4 accepted rigid-body placements and 4 MinimaHopping minima.
- 4 candidates passed independent geometry and topology validation.
- 4 distinct topology clusters retained (the E2E test now explicitly asserts at least 2 distinct clusters).
- All handoff candidates remain \`UNAPPROVED\`; Artifact registration is \`NOT_PERFORMED\`; scientific approval is \`false\`.

Artifact report identity: source CIF SHA-256 \`4fa2a185e568039c2d55ccc51fcc098c1bda59ca16dd43a2e0b5fc421010b80e\`. This is synthetic fixture data, not a real COD scientific structure, CORR input, or evidence for a catalyst.

The dedicated Issue #200 integration workflow passed on head \`6c26508fdeb8d65980ac9b58b66a08dbab3b29df\`. It compiled the integrated providers, passed COD tests, real pinned STK/ASE provider tests, the complete COD-to-unapproved-package E2E, and the ModelRecipe DAG/Planner/Executor contract suite.

### Remaining production gates

- The E2E uses an injected synthetic calculator exclusively to prove the real ASE MinimaHopping orchestration. Production execution still requires a real force-capable calculator whose exact element/model-family/charge-spin/method/platform domain, dependency/license, reference-comparison evidence and bounded limits are verified and registered. The runtime remains fail-closed without it; test-only harmonic energies are not scientific energies.
- Search provider descriptors are connected but remain \`PLANNABLE_ONLY\` until production scope evidence is registered for the requested chemistry/platform. This is intentional; integration is not equated with production executability.
- Data_analysis Artifact registration and the existing Review/Approval lifecycle are not invoked by the synthetic hosted test. The result is a SHA-verified handoff package only.
- Current Draft PR base is PR #93's exact head branch \`audit/modelrecipe-joint-interface-20261130\` at \`6fd9e09c31b86a5a529b63938a32b90f59d362ce\`; no pinned upstream source branch or \`main\` was changed.
