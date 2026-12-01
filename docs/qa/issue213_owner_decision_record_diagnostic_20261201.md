# Issue #213 — Issue #208 read-only Owner Decision diagnostic

**Run:** `project-df70061a019647ea`  
**Source:** [Issue #208 sanitized execution report](https://github.com/Tuzhidingdong/Computation--pipeline/blob/0e99e9d746ae19ad357c325ac1cb6be7550e83af/REPORT.md)  
**Scope:** read-only diagnosis only. No DecisionRecord was created, changed, or revoked; no Manifest or Project Run was modified.

## Exact Owner decisions still required

| Decision key | Planner blocker | Required Owner input |
|---|---|---|
| `model_recipe.model_type` | `MODEL_FAMILY_UNRESOLVED` | One explicit registered ModelRecipe family for the selected target. No family is preselected. |
| `model_recipe.target_definition.scientific_role` | `MODEL_SCIENTIFIC_ROLE_MISSING` | A non-empty statement of the scientific role/objective this exact target model must represent. No text is synthesized as the answer. |

Both decisions must be submitted independently for target `target-cluster-321ffd8734` and the exact Project Run. A submission needs Owner identity and authority, an externally verified authorization reference, rationale, at least one same-Run source EvidenceRef, and current Manifest / Inventory / Selection context refs. The Lifecycle API generates decision IDs and the immutable SHA.

The #208 report states that neither value was persisted as a formal DecisionRecord for this Run; values previously held only in an in-memory overlay are not accepted. This diagnostic does not infer or fill either value.

## Fail-closed behavior

Until both formal decisions have been submitted and read back successfully, the Planner remains blocked. An absent authorization verifier, mismatched principal/project/run/target, missing source refs, conflicting active record, cross-Run record, wrong-target record, tampered SHA, or revoked record is not eligible for Planner consumption. Decision submission itself invokes no Builder, Artifact registration, calculation plan, workflow, or scientific approval.
