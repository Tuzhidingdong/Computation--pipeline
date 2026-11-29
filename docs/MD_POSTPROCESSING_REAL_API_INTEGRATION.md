# B3 — Real Data_analysis MD API integration acceptance

## Purpose and assurance boundary

This is a Windows-local, cross-repository integration test using disposable synthetic input. It exercises the real Data_analysis checkout, ASE, MDAnalysis RDF/MSD implementations, chem-scitoolkit source pin and Pipeline's normal run_existing_md_analysis() orchestration entry point.

It is not a real UCAS-C1 data acceptance and does not establish scientific validity. The fixture is generated during the test, has four Ar atoms in a constant 12 Å cubic cell and 16 frames, and is explicitly marked SYNTHETIC_NOT_UCAS. No UCAS source file is opened, copied, uploaded or altered. No HPC/SSH/Slurm/CP2K command is run.

The test does not inject a Fake Data_analysis API and does not monkeypatch InterRDF, EinsteinMSD, ASE or the Pipeline adapter.

## Source ownership and pinned inputs

- Pipeline parent: Tuzhidingdong/Computation--pipeline, branch feat/pipeline-existing-md-postprocess-20261129, starting HEAD 1ee3527b4dc41cfb12d9fb3fa5aa2bd001cc80cb.
- B3 branch: test/real-da-md-contract-20261129, created directly from that exact parent HEAD.
- Data_analysis: use the final combined commit that contains both B1's reader/source-pin child PR and B2's dispatcher/Evidence contract child PR, including their tests. Record its full 40-character SHA. Do not use the old parent PR #12 base/head 11e9d2a4c151b14a81364c8b697a9eef0411e554 as a substitute for the completed B1+B2 combination.
- chem-scitoolkit: exact B1 dependency source 9fdc9d8010b854fd0a79daf912738150d4044f05 (CST PR #5 HEAD). The test rejects any other expected SHA.

The integration module enforces git rev-parse HEAD equality before importing either source package. It then verifies data_analysis, my_sci_toolkit, their MD modules, data_analysis.artifact_store and data_analysis.register actually import from the supplied checkouts. An import from a global/stale install is a hard failure.

## Windows setup

Use the same Python interpreter/environment for Pipeline and both checkouts. Ensure the final Data_analysis combined B1+B2 commit is checked out locally before setting the expected SHA.

From the Pipeline repository root, configure these PowerShell variables:

~~~powershell
$env:PIPELINE_REAL_MD_INTEGRATION_REQUIRED = "1"
$env:PIPELINE_DATA_ANALYSIS_SOURCE_ROOT = "E:\Agent\Data_analysis"
$env:PIPELINE_DATA_ANALYSIS_EXPECTED_SHA = "<FULL_SHA_OF_FINAL_COMBINED_B1_B2_COMMIT>"
$env:PIPELINE_CHEM_SCI_TOOLKIT_SOURCE_ROOT = "E:\Agent\chem-scitoolkit"
$env:PIPELINE_CHEM_SCI_TOOLKIT_EXPECTED_SHA = "9fdc9d8010b854fd0a79daf912738150d4044f05"
$env:PIPELINE_REAL_MD_EVIDENCE_DIR = "E:\Agent\acceptance-evidence\B3"
~~~

Replace only the checkout paths and the Data_analysis combined SHA with the actual local values. Do not set the Data_analysis expected SHA to the old PR #12 HEAD. The test requires Windows, a full exact Data_analysis SHA, the exact CST SHA above, and the MDAnalysis/ASE/chem-scitoolkit dependencies. Missing or partially supplied environment variables fail closed when PIPELINE_REAL_MD_INTEGRATION_REQUIRED=1.

Install the optional MD dependencies from the exact Data_analysis checkout using the same interpreter:

~~~powershell
python -m pip install -e "$($env:PIPELINE_DATA_ANALYSIS_SOURCE_ROOT)[md,dev]"
~~~

The test inserts only the exact checkout's src / package roots for import resolution and verifies module origins. It does not silently fall back to a globally installed Data_analysis or chem-scitoolkit.

## Required commands and evidence

Run from Tuzhidingdong/Computation--pipeline:

~~~powershell
python -m pytest -q tests/integration/test_real_data_analysis_md_adapter.py
python -m pytest -q tests/test_md_postprocessing.py
python -m pytest -q
python -m compileall -q pipeline_contracts tests
~~~

The first command must show the integration test executed (not skipped) when exact environment variables are set. It exercises:

1. data_analysis.register.register_inputs() to register a temporary synthetic extxyz source; no registry JSON is authored directly.
2. data_analysis.artifact_store.resolve_artifact_path() to resolve the registered Artifact and verify its SHA.
3. list_md_operations() and md_capabilities(format_id=...) from the exact Data_analysis checkout.
4. run_existing_md_analysis() → RealMDDataAnalysisAdapter → the real run_md_operation() public API.
5. Actual ASE extxyz frame writing/reading and real MDAnalysis InterRDF and EinsteinMSD; RDF and MSD must both complete.
6. Data_analysis output Artifact registration and parent lineage; persisted Analysis Run IDs, input/output hash maps, versions, MD provenance, warnings/limitations; Evidence Package ID and source/output lineage; qc_status=not_assessed.
7. An identical replay of each request. Pipeline must reuse the same Workflow Run, and Data_analysis must return the same Analysis Run, output Artifact and Evidence Package identities without adding Artifact or Analysis Run records.
8. Negative gates: missing required metadata blocks without output side effects; a source-byte SHA change and a registry path escape are rejected by the public Artifact resolver.

The test writes b3-real-da-md-integration-summary.json under PIPELINE_REAL_MD_EVIDENCE_DIR if that variable is configured. It contains only synthetic Artifact IDs/hashes, exact source SHAs, package versions, checkout-relative module paths and operation/evidence identifiers. It refuses to overwrite an existing report.

The current contract-tests.yml workflow runs unittest discovery and compileall; it does not install pytest or provision the private Data_analysis/CST checkouts, and this nested pytest integration module is therefore not executed by that workflow. The compileall step can establish syntax only. When the module is explicitly invoked with pytest on a Hosted environment without the four checkout variables, it reports REAL_API_INTEGRATION_NOT_CONFIGURED as a skip; that is not a pass. Run the Windows command above with PIPELINE_REAL_MD_INTEGRATION_REQUIRED=1 for an actual integration result. Do not count Hosted synthetic tests or compileall as real API integration.

## Expected status while B1/B2 are unfinished

The B3 harness is BLOCKED until the final combined Data_analysis B1+B2 SHA is published and locally checked out. The old PR #12 head 11e9d2a4c151b14a81364c8b697a9eef0411e554 lacks the required md_capabilities(format_id=...), Pipeline run_md_operation(operation_id, **contract) and Evidence Package return contract, and it still carries the prior chem-scitoolkit pin. Running against that old SHA would be an invalid compatibility test and must not be reported as a pass.

This branch adds only:

- tests/integration/test_real_data_analysis_md_adapter.py
- docs/MD_POSTPROCESSING_REAL_API_INTEGRATION.md

It does not change Pipeline production code, existing synthetic tests, Data_analysis, chem-scitoolkit, parent PR #27, PR #1 or main. Keep the B3 PR Draft/open/unmerged. Real UCAS-C1 / Job 172158 acceptance remains a separate Local Agent task after the dependencies stabilize.
