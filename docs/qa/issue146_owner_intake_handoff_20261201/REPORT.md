# Issue #146 — Owner Intake handoff local acceptance (sanitized)

Tester-only acceptance against the owner's original private TOML and the existing failed private Project Run. No source/test/config edit, no Builder/Calculator/xTB/MACE/CP2K/DFT/HPC, no Artifact registration, Approval or Freeze. No private TOML content, Manifest body, source digest, local paths or local logs are published here.

## Tested code

- PR #148 head re-read from GitHub before execution: `cec2b1317d56418fc7fc22c6ce7dd4b295169c67`; base PR #127 `4737c364dbea5dfcd3344a900a8cf28ad895de2e`; isolated worktree, unchanged. PR #148 remains Draft/unmerged.

## Result: PASS for the source-identity handoff

Using the production entry point `ProjectPipeline.build_structure_inventory(run_id)` on the **existing** private Run (no substitute input, no hand-constructed planning input), the previous failure `ValueError: Task 1 planning input does not preserve exact Project/Run/Manifest/DOCX identity` did **not** recur.

| Step | Result |
|---|---|
| Existing Run source stage | Historical legacy `source_docx` key retained; byte/hash check accepted for Owner Intake (no DOCX relabeling) |
| Task 1 planning input | `manifest-planning-input/v1`; exact project ID, Project Run ID and Manifest SHA; `source_type=owner_intake`; source digest equals the original TOML bytes; `frozen_docx_sha256=null` |
| Structure Inventory | `INVENTORY_READY`, no error |
| Selection | `SELECTION_RECORDED`; `builder_invoked=false`, `artifact_registered=false` |
| ModelRecipe Planner | reached and returned `BLOCKED` with genuine scientific gaps `MODEL_FAMILY_UNRESOLVED`, `MODEL_SCIENTIFIC_ROLE_MISSING`; `workflow_created=false` |

Source EvidenceRefs: 70 of 70 are owner-intake bound, each with a canonical record locator and the exact source digest; no Profile-derived field was relabeled as an owner Claim. Profile provenance remains separately in the Manifest. All identity comparisons were recomputed from the retained Run bytes, not assumed from names.

## Regression checks

- Focused production-path tests (intake compiler, ProjectPipeline, resolved run, Manifest adapter, Structure Inventory): **51 passed**, exit 0.
- `compileall -q pipeline_contracts projects tests`: exit 0.
- Preserved DOCX path: the same PR #148 CI that retains document/DOCX ProjectPipeline regressions is green — contract run https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46554067040 (full pytest 461 passed, 3 skipped; unittest 216 OK) and DFT profile run https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46554066968 (22 passed; integration E2E 6 + 3 passed).
- Local Windows full pytest on this host: 30 failed / 431 passed / 3 skipped (11 warnings, 146 subtests). The 30 failures are the pre-existing Windows-environment classes seen before this fix (missing Packmol, CRLF vendored-skill hashes, Windows SQLite file locks, and external local-source prerequisites), not Owner Intake identity failures. Hosted Linux CI is the authoritative full-suite result; no test was edited.

## Boundary

No scientific input was approved or filled in. The Planner's BLOCKED status is accepted as the real outcome of missing owner scientific inputs; the source-identity handoff itself succeeded. This local acceptance does not merge PR #148 and does not claim the online fix is production-released beyond this tester result.
