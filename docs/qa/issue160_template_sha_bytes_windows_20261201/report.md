# Issue #160 — Windows acceptance for exact generated-template SHA bytes (tester-only)

Repository: `Tuzhidingdong/Computation--pipeline`. PR #158 fix branch `fix/issue155-template-sha-bytes-20261201`, **exact tested HEAD `2c2a3a454cc11c41a5d03d9a1ea23eb6b58a379e`** (confirmed by `git rev-parse HEAD` in clean detached worktree; `git status --porcelain` empty). Exact base `feat/generic-intake-cli-20261201` @ `a4670cc50aabef1ee1fce10742031887201f6a79`. PR #158 diff scope limited to `pipeline_contracts/cli.py` and `tests/intake_generalization/test_intake_cli.py` as stated. No code/algorithm change, no push/amend/rebase/force-push to PR #158/#149/#157/#141 or integration branches, no merge/close.

## Environment

- OS: Microsoft Windows NT 10.0.19044.0 (Windows 10 Enterprise G, build 19044)
- Python: CPython 3.12.4 | packaged by Anaconda, Inc. | MSC v.1929 64 bit (AMD64), ARCH=AMD64
- Same Windows failure mode environment as Issue #150.

## Required checks

| Check | Exit | Result |
|---|---:|---|
| `python -m pytest -q tests/intake_generalization/test_intake_cli.py` | 0 | 10 passed in 0.34s |
| 3 named legacy compatibility nodes | 0 | 3 passed in 0.43s |
| `python -m pytest -q tests/intake_generalization tests/test_v41_intake_compiler.py` | 0 | 87 passed in 1.18s |
| `python -m compileall -q pipeline_contracts tests` | 0 | clean |

Named legacy nodes:
- `tests/intake_generalization/test_cross_domain_acceptance.py::test_python_compile_v41_intake_api_and_cli_remain_compatible`
- `tests/intake_generalization/test_cross_domain_acceptance.py::test_legacy_docx_python_compiler_and_compile_v41_docx_cli_remain_independent`
- `tests/intake_generalization/test_cross_domain_acceptance.py::test_checked_in_template_manifest_roundtrip_and_planner_inventory_selection_handoff`

## Critical subprocess/byte-SHA check (actual CLI entrypoint)

Fixture: `tests/fixtures/intake_generalization/synthetic_scalar_grid/` (checked-in synthetic non-CORR). `schema_pack.json` copied to isolated temp registry as `synthetic.schema-pack.json`. Exact pack identity read from JSON: `schema_pack_id=synthetic.scalar-grid-metadata`, `schema_pack_version=0.1.0`. Profile `project_profile.json`, `--profile-version 0.1.0`. Two distinct outputs generated in isolated temp dir.

Command template (run twice, outputs `generated_1.toml`, `generated_2.toml`):
```
python -m pipeline_contracts.cli generate-intake-template --schema-pack-dir <isolated>/schema-packs --schema-pack-id synthetic.scalar-grid-metadata --schema-pack-version 0.1.0 --project-profile <fixture>/project_profile.json --profile-version 0.1.0 --output <isolated>/generated_{n}.toml
```

| Run | exit | stdout template_sha256 | raw-bytes SHA256 | match | size | CRLF | LF | tomllib |
|---|---:|---|---|:---:|---:|---:|---:|:---:|
| 1 | 0 | `a0600968c695b2e111bed5b9563d93a39ba45f319f909efcfb03d7f98ca7096d` | `a0600968c695b2e111bed5b9563d93a39ba45f319f909efcfb03d7f98ca7096d` | YES | 5173 | 0 | 82 | OK |
| 2 | 0 | `a0600968c695b2e111bed5b9563d93a39ba45f319f909efcfb03d7f98ca7096d` | `a0600968c695b2e111bed5b9563d93a39ba45f319f909efcfb03d7f98ca7096d` | YES | 5173 | 0 | 82 | OK |

Determinism: raw bytes identical = **true**; reported hashes identical = **true**; both SHA match = **true**; both exit 0 = **true**; both tomllib parse OK = **true**.

Critical acceptance condition satisfied: `sha256(output_path.read_bytes()).hexdigest() == stdout_json["template_sha256"]` on Windows for both files.

## Boundaries

No real project TOML read (`F:\cp2k practical\hyy\corr_dft_v4_2_intake_filled.toml` untouched). No Manifest/project scientific processing, Builder, Calculator, DFT/CP2K, xTB, MACE, HPC/Slurm, Approval or Freeze. Only checked-in synthetic non-CORR fixture used.

## Final disposition

**PASS** on Windows 10 build 19044 / CPython 3.12.4 AMD64 at exact HEAD `2c2a3a454cc11c41a5d03d9a1ea23eb6b58a379e`. The #150/#155 CRLF byte-SHA mismatch is fixed for the actual subprocess entrypoint.
