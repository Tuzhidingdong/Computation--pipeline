# Issue #150 — generic Intake CLI local QA (tester-only)

Repository: `Tuzhidingdong/Computation--pipeline`; PR #149 branch `feat/generic-intake-cli-20261201`; **exact tested HEAD `a4670cc50aabef1ee1fce10742031887201f6a79`** (corrected pin from comment 7297801471; stale `b8e474c2…` not used); exact base `6599d4375b41fad741a10ea8ddbae15a86c27925`. Worktree clean before/after; no edit, push, amend or merge of PR #149; no source change.

## Environment

Windows 10 Enterprise G build 19044; CPython 3.12.4; stdlib `tomllib`; repository dependencies already present. No Builder, Calculator, DFT, CP2K, xTB, MACE, HPC/Slurm, Approval or Freeze was invoked. Only the conspicuously synthetic non-CORR fixture under `tests/fixtures/intake_generalization/synthetic_scalar_grid` was used.

## Commands and exits

| Command | exit | result |
|---|---:|---|
| `python -m pytest -q tests/intake_generalization/test_intake_cli.py` | 1 | `1 failed, 9 passed in 0.36s` |
| three named legacy CLI compatibility nodes | 0 | `3 passed in 0.42s` |
| `python -m pytest -q tests/intake_generalization tests/test_v41_intake_compiler.py` | 1 | `1 failed, 86 passed in 1.42s` |
| `python -m compileall -q pipeline_contracts tests` | 0 | clean |
| full `python -m pytest -q` | 1 | `21 failed, 509 passed, 3 skipped, 11 warnings, 146 subtests passed in 19.31s` |

The single focused failure is the same as the broader failure:
`tests/intake_generalization/test_intake_cli.py::test_generate_template_is_deterministic_and_parses_as_toml`.

## Actual CLI entrypoint (not `main()`)

- `python -m pipeline_contracts.cli generate-intake-template --schema-pack-dir <isolated> --schema-pack-id synthetic.scalar-grid-metadata --schema-pack-version 0.1.0 --project-profile <fixture profile> --profile-version 0.1.0 --output <isolated>/generated.toml` → exit 0; stdout JSON `valid=true`, correct pack ID/version and `profile_version=0.1.0`.
- `python -m pipeline_contracts.cli compile-intake <fixture owner TOML> [same pack/profile args] --output <isolated>/manifest.json` → exit 0; stdout JSON `valid=true`, `compilation_status=NEEDS_REVIEW`, `source_sha256=57893131ef358a3cfb19506472741503e05a749d4cfb391477c495f0bec23d6c`, 4 pending records, 1 conflict record, 0 decision records, and manifest path. Stdlib `tomllib` parsed the generated TOML; manifest read-back gave `compilation_status=NEEDS_REVIEW`, 4 unresolved structured fields, 1 source conflict and 0 decisions.
- `--help` for `generate-intake-template`, `compile-intake`, `compile-v41-intake`, `compile-v41-docx` → all exit 0 with expected flags.

## Reproducible defect (not patched)

`generate-intake-template` reports `template_sha256 = a0600968c695b2e111bed5b9563d93a39ba45f319f909efcfb03d7f98ca7096d`, but the written TOML file on Windows contains 82 CRLF line endings and its actual SHA-256 is `a339a1b34d8ddea9ca3e676b7cac6916e7560cfc68cdeeb935e76bd7128424b2`. The CLI appears to hash LF-normalized text before writing in Windows text mode. The focused test asserts equality and therefore fails only on this platform. Hosted Ubuntu CI is green; this is a genuine Windows portability defect in the tested head, not a fixture error. A narrow follow-up issue is opened with the exact reproduction; no implementation branch was changed.

The other 20 full-suite failures are in pre-existing areas (Packmol availability, vendored SKILL.md SHA on Windows line endings, Data_analysis real-adapter/workflow and literature/reasoning suites). They are preserved with exact node names in `evidence.json` and `logs/full_pytest.txt`; they were not root-caused or patched under tester-only scope.

## Disposition

**NOT ACCEPTED on Windows at `a4670cc…`** because of the reproducible `template_sha256` mismatch. Legacy compatibility nodes, compileall and the `compile-intake` command path itself passed; no scientific execution occurred. The evidence bundle contains generated synthetic TOML/Manifest, logs, commands and hashes only — no real project inputs.
