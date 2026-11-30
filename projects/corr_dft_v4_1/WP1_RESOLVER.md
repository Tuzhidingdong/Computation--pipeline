# CORR v4.1 WP1 approved planning resolver

This v4.1-only resolver consumes an unresolved Manifest produced by the current v4.1 DOCX compiler. It does not edit or infer source claims, evidence, or provenance.

## Approved owner decisions (2026-11-30)

- **orientation_scope=per_catalyst**: 15 ASE + MACE-MP-0 initial-screening orientations for Cu-20 and 15 for SnCu-20 (30 total); retain 3–4 structurally distinct candidates per catalyst for later CP2K work.
- **fragment_spin_resolution=retain_all_six**: Cu13:M2/M4/M6, Cu20_support:M1/M3, and SnCu20_support:M2. Cu13 is shared by the two catalyst systems and is counted once (three points), giving six isolated-fragment single points total.

## Official resolver

Run the existing CLI against the unresolved Manifest. Do not hand-edit the Manifest or append a DecisionRecord manually.

```powershell
python -m pipeline_contracts.cli resolve-v41-planning .\original_manifest.json --orientation-scope per_catalyst --fragment-spin-resolution retain_all_six --confirmed-by Tuzhidingdong --rationale "2026-11-30 owner-approved: orientation_scope=per_catalyst; Cu-20 15 and SnCu-20 15, 30 total ASE + MACE-MP-0 initial-screening orientations only; retain all six exact isolated-fragment spin points: Cu13 M2/M4/M6 (shared across Cu-20 and SnCu-20, counted once as 3), Cu20_support M1/M3, SnCu20_support M2." --output .\resolved_manifest.json
```

The resolver writes confirmed_resolutions, one auditable project_decision_records entry, and a deterministic wp1_plan projection. Replaying the same command with identical inputs is idempotent; conflicting pre-existing WP1 decisions fail closed. The two WP1 blockers are recalculated, not deleted as a shortcut. Unrelated diagnostics, unresolved definitions, DOCX evidence, claims, and provenance remain intact.

The Profile intentionally leaves orientation_scope null. A Manifest compiled against an older Profile or another project is rejected and must be recompiled; the resolver never fabricates an EvidenceRef for the owner decision.

The JSON contract example at projects/corr_dft_v4_1/examples/wp1_owner_resolution.synthetic.json is explicitly synthetic. It demonstrates the decision and plan shape only; it is not a real DOCX acceptance artifact. This lane does not generate structures, run MACE or CP2K, or make any HPC submission.
