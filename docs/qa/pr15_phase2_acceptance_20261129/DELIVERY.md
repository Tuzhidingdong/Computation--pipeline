# Delivery — PR #15 phase-2 acceptance

- Branch: `audit/pr15-phase2-acceptance-20261129`
- Evidence commit: `f216b358b080e5462303f19cdd633d0173c1efc5`
- Base: `5e6e26fdf94efbac54182f819f4879c1aafb1d4d` (PR #15/#10/#3 and main untouched)
- Evidence path: `docs/qa/pr15_phase2_acceptance_20261129/`
- Branch URL: https://github.com/Tuzhidingdong/Computation--pipeline/tree/audit/pr15-phase2-acceptance-20261129
- Evidence URL: https://github.com/Tuzhidingdong/Computation--pipeline/tree/audit/pr15-phase2-acceptance-20261129/docs/qa/pr15_phase2_acceptance_20261129
- Comparison URL: https://github.com/Tuzhidingdong/Computation--pipeline/compare/5e6e26fdf94efbac54182f819f4879c1aafb1d4d...audit/pr15-phase2-acceptance-20261129

## Result summary
- A (real DOCX / both Manifests): PASS, 8/8 assertions, `project-b2d8a3cc10454413`.
- B (upstream real API): partial — real register/derive/resolver/SHA revalidation PASS at Data_analysis `1edf2d28`; PR #15 integration test still FAIL; DA full suite 11 failed/101 passed.
- C (Agent B continuation): API-level two-chain verification PASS at exact head `103eb792…`; PR #19 published at `2d0029d88a61c7684a49ad42ca6d9e02e448b572` with dedicated tests — 3 fail-closed tests PASS, 4 tests FAIL from expectation/interface mismatches; full suite 26 failed/270 passed/112 subtests.

## Handoff
- PR #15 owner / Agent B: fix the negative-assertion regex in `tests/integration/test_data_analysis_pr11_artifact_chain.py` (line ~260) so the pinned Data_analysis validation order is accepted; add repository tests for `generate_models` / `prepare_cp2k_inputs` gated paths.
- Data_analysis owner: test-side `_sha(b"...")` defect at `tests/test_dft_artifact_api.py:15,164` plus previously classified 10 failures.
- Agent B: Packmol 18.169 `PACKING_FAILED`, FakeAPI adapter contract failures, Windows sqlite `WinError 32`, and the new Science/Reasoning/workflow failures listed in `latest_full_stdout.txt`.

No CP2K, HPC, Slurm, SSH, Cookie or production-code change was performed. Published evidence is sanitized.
