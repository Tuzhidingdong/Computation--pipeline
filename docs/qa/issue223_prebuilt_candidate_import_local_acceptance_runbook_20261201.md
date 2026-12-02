# Issue #223 — existing structure cross-Run import acceptance runbook

## Purpose and boundaries

This runbook validates the official `ProjectPipeline.import_existing_structure_candidate(...)` API. It is a read-only producer / disposable consumer handoff. The historical #206 source Run, its Manifest, Inventory, Selection, structure file, and original Validator report must not be modified.

No Builder re-run, structure regeneration, relaxation, energy calculation, CP2K/DFT/xTB/MACE, HPC/Slurm, Owner DecisionRecord, Artifact Approval, scientific approval, Freeze, CalculationPlan, or Workflow is authorized.

Repository: `Tuzhidingdong/Computation--pipeline`

Implementation branch: `fix/issue223-prebuilt-candidate-import-20261201`

Base: `integration/cu13-owner-intake-selection-decisionrecords-20261201` (Issue #218 integration candidate). Do not push to or modify the base branch, #214/#215/#216 source PRs, the #219 QA branch, `main`, or the historical source Run.

## Known #206 → #219 inputs (from the sanitized Issue #219 evidence)

| Input | Exact value |
|---|---|
| Producer Run | `project-df70061a019647ea` |
| Consumer/disposable Run from #219 | `project-6ffc30faa1e141e2` |
| Consumer target | `target-cluster-321ffd8734` |
| Producer Manifest SHA-256 | `5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17` |
| Producer Inventory record SHA-256 (reported) | `db903fb265cd4a9c07e38fe5e8054321e9f91cd23f99e6610feb4cd5c7bd4198` |
| Producer Selection record SHA-256 (reported) | `1b41cc69572f0011719bf2b08ed672e823ee4f8652de88b946a805493ce5274a` |
| CandidateSet | `finite-cluster-set-4861501e1718c42d3adc` |
| CandidateSet SHA-256 | `4861501e1718c42d3adc94991ceeea54a6276fb15a49e5cf8b5f917869301be6` |
| Candidate | `finite-cluster-acbde1b1ec16076e3221` |
| Candidate SHA-256 | `acbde1b1ec16076e32215599afe86ae201649f32ef3b810385db4c58206c8e23` |
| Existing structure | `outputs/cp_issue206_20261201/builder/ase_finite_metal_cluster.extxyz` |
| Existing structure SHA-256 / size | `e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c` / `6610` bytes |
| Existing Validator file | `outputs/cp_issue206_20261201/builder/validation/validate_finite_cluster_build_readback.json` |
| Existing Validator file SHA-256 | `bf076353a5d43851df5e16d2d46e14bf6d408c6830421a00d000da9360c1cffa` |

The structure and Validator files are outside the producer Run directory. The API intentionally accepts explicit read-only external file paths, records their `file://` identities, and requires the structure embedded producer Run binding plus the original Validator report to bind the same producer Run and exact structure SHA. It never moves or rewrites the source files.

## Expected current blockers — do not bypass

The Issue #219 evidence currently reports two missing preconditions:

1. **The consumer Run is not candidate-bound.** Its current Selection is target-only (`candidate_selection_status=NOT_SELECTED`, Selection SHA `7a91aca38d6aadbbde8d22c93d7f5d979c7982cc11723a167117d35e8e4c37fe`). The required CandidateSet contains secondary DOCX EvidenceRef `docx-art-e438dc49cff44c83-paragraph-17`, which is absent from the consumer Inventory target. The official `validate_structure_selection` must therefore fail closed or report no CandidateSet. Do not invent an EvidenceRef, rewrite the Inventory, or forge a candidate-bound Selection to get past this check. The official secondary-source-to-Manifest/Inventory binding gap must be resolved first.
2. **The reported original Validator receipt is not yet proven to be a usable cross-Run receipt.** The Issue #219 evidence records `status=PASS` and the receipt-file SHA above, but its extracted `validator_receipt_output_sha256`, `validator_receipt_run_id`, and `validator_receipt_binds_structure` fields are `null`. The importer requires the actual JSON report to contain a valid `StructureValidationReport/1.0.0`, a matching `output_report_sha256` and `report_id`, producer Run/Manifest/Inventory/Selection IDs and input hashes, all-PASS checks, and `output_sha256s.builder_structure` equal to the exact structure bytes. A `PASS` string or file hash alone is not sufficient.

For the current #219 target and reported receipt, **a fail-closed import rejection is the expected safe result** until both preconditions are independently satisfied. This is not a reason to run `generate_models`, re-run a Builder, alter the old Run, or relabel the old receipt.

## Synthetic automated tests

Run from the repository root in the pinned project environment:

```powershell
python -m compileall -q pipeline_contracts tests/scientific_planning/test_prebuilt_candidate_import.py
python -m pytest -q tests/scientific_planning/test_prebuilt_candidate_import.py tests/model_plugins/structure/test_finite_cluster_cartesian_seed.py tests/scientific_planning/test_structure_inventory.py
```

The new test module uses only synthetic Project Runs and temporary directories. It verifies:
- a successful byte-identical reference import with original producer Run identity retained;
- external read-only structure and Validator file paths;
- no Builder call during import and a guard against later `generate_models` re-running a Builder for imported pending candidates;
- `MODEL_GENERATE`, `MODEL_VALIDATE`, `MODEL_REVIEW`, `MODEL_APPROVAL`, `MODEL_ARTIFACT_FREEZE` and `CALCULATION_PLAN` remain PENDING;
- source Validator receipt is labeled `PASS_SOURCE_RUN_ONLY`, never consumer-run validation;
- no Artifact registration, approval, freeze, calculation plan, or workflow;
- altered structure bytes fail before consumer-side write;
- a structurally valid file/report carrying another producer Run identity is rejected;
- `approve_model` rejects the imported candidate while it remains pending/unapproved.

Record interpreter version, commands, exit codes, counts, warnings, exact branch and HEAD. Do not claim synthetic tests prove the actual private #206 files are importable.

## Read-only live preflight and import command

Only run this section after both blockers above are genuinely cleared on a newly-created disposable consumer Run in the same Project/state database. Never test by mutating the historical #206 or already-used #219 Run. The target Run ID and target ID in the sample are deliberately placeholders; replace them only with the freshly-created Run and its own official candidate-bound Selection values.

The expected Inventory/Selection digest arguments below are read from the actual, official `validate_structure_selection` response; they are not inferred from a filename or substituted with a file-byte hash.

```python
from pathlib import Path
from pipeline_contracts.project_pipeline import ProjectPipeline

source_run_id = "project-df70061a019647ea"
# Create a NEW disposable consumer Run in the same Project/state database.
# Never re-use or mutate the already-used #219 Run shown in the evidence table.
target_run_id = "<new-disposable-consumer-project-run-id>"
target_id = "<target-id-from-that-new-run-candidate-bound-selection>"

pipeline = ProjectPipeline(state_db, output_root)
try:
    source_scope = pipeline.validate_structure_selection(source_run_id)
    target_scope = pipeline.validate_structure_selection(target_run_id)

    # Both must be official, candidate-bound Selection/CandidateSet read-backs.
    assert source_scope["selection"]["candidate_selection_status"] == "SELECTED"
    assert target_scope["selection"]["candidate_selection_status"] == "SELECTED"
    assert target_scope["selection"]["selected_target_id"] == target_id

    result = pipeline.import_existing_structure_candidate(
        target_run_id,
        source_run_id=source_run_id,
        source_structure_path=(
            "outputs/cp_issue206_20261201/builder/ase_finite_metal_cluster.extxyz"
        ),
        source_validator_receipt_path=(
            "outputs/cp_issue206_20261201/builder/validation/"
            "validate_finite_cluster_build_readback.json"
        ),
        expected_source_manifest_sha256=(
            "5260448de0f09955e5621bfa15e46c2674ed10f4418db9111f2fd9ebe6598b17"
        ),
        expected_source_inventory_sha256=(
            source_scope["inventory"]["inventory_sha256"]
        ),
        expected_source_selection_sha256=(
            source_scope["selection"]["selection_sha256"]
        ),
        expected_candidate_set_id=(
            "finite-cluster-set-4861501e1718c42d3adc"
        ),
        expected_candidate_set_sha256=(
            "4861501e1718c42d3adc94991ceeea54a6276fb15a49e5cf8b5f917869301be6"
        ),
        candidate_id="finite-cluster-acbde1b1ec16076e3221",
        expected_candidate_sha256=(
            "acbde1b1ec16076e32215599afe86ae201649f32ef3b810385db4c58206c8e23"
        ),
        expected_structure_sha256=(
            "e51b5231dd4a2853d78c457c4c036f2bf4b16e86b883a61763daf5d74e4a857c"
        ),
        expected_structure_size_bytes=6610,
        expected_validator_receipt_file_sha256=(
            "bf076353a5d43851df5e16d2d46e14bf6d408c6830421a00d000da9360c1cffa"
        ),
        target_id=target_id,
    )
    print(result)
finally:
    pipeline.close()
```

A successful result must say `IMPORTED_PENDING_UNAPPROVED`, `producer_validator_status=PASS_SOURCE_RUN_ONLY`, and `consumer_run_validation_status=NOT_PERFORMED`. Verify the new Run `prebuilt_candidate_imports` and `prebuilt_candidate_reviews` records. Do not call `generate_models`, `approve_model`, freeze, or CalculationPlan/Workflow methods afterward.

## Required final evidence

Report exact tested HEAD and parent/base, changed paths, compile/test commands and exit codes, test counts, warnings, final-SHA GitHub Actions run URLs, and whether live preflight was PASS or BLOCKED. The source Run and both source files must have identical before/after SHA values. The consumer import must be byte-identical and remain pending/unapproved. Do not upload structure bytes, coordinates, private source documents, or raw logs to GitHub.