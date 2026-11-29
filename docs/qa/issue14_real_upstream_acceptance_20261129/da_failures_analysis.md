# Issue #14 — Data_analysis local acceptance: failure diagnosis (READ-ONLY)

**Scope of this document:** evidence only. No production file, test file, dependency, network resource or
checkout state was modified. All diagnostics ran against the exact detached HEAD
`489ac0da2999e002add50d8181d8cb92274c7d05` of `repos/data_analysis` (`git status --short` was empty).
The full log is `reports/da_full_stdout.txt` (UTF-16LE; decoded to `<SHORT_TEMP>\da_full_stdout_utf8.txt` for reading).
Result: **10 failed, 101 passed in 1.74s**.

**Environment (from `reports/environment.json` and runtime):** Windows 10, Python 3.12.4
(`<PYTHON>\python.exe`), pytest 9.2.0, pandas 2.2.2, numpy 1.26.4, pymupdf 1.24.14,
jsonschema 4.26.0, scipy 1.13.1. `pymatgen` and `cp2k-input-tools` are NOT_INSTALLED but are not
involved in any of the 10 failures. Basetemp used by the original run was the short path
`<SHORT_TEMP>\da-full`, so path length is not a factor.

---

## 1. Summary table

| # | Test | Observed | Expected | Root cause | Classification | Owner fix location |
|---|------|----------|----------|------------|----------------|--------------------|
| 1 | `test_battery.py::test_extra_table_fields_fail_instead_of_being_dropped` | `could not determine CSV delimiter; pass an explicit delimiter` | `unassigned extra fields` | `csv.Sniffer` cannot sniff a 2-row CSV with inconsistent widths; helper raises before `DictReader` can see the extra field | **Python 3.12 csv.Sniffer behavior** (production fallback missing) | `src/data_analysis/battery.py:49-52` (`_delimiter`); extra-field check is already at `battery.py:139-140` |
| 2 | `test_dft.py::test_force_table_requires_all_explicit_mapping_and_vector_columns` | `delimited_text` (confidence `extension_candidate`) | `unknown` | `.txt` generic CSV falls through to the documented extension-candidate rule; force-table signature correctly did **not** match | **Test expectation mismatch** | `tests/test_dft.py:41` (or `src/data_analysis/inventory.py:137-138` only if spec wants `unknown`) |
| 3 | `test_dft_provenance_storage.py::test_project_provenance_verifies_registered_artifact_hash_and_persists_run` | `TypeError: run_dft_operation() got multiple values for argument 'operation_id'` | normal run record | Test passes `operation_id` both positionally and as a keyword to `run_dft_operation(operation_id, **parameters)` | **Test expectation mismatch** (test-side API misuse) | `tests/test_dft_provenance_storage.py:31,59,90` (remove redundant kwarg) |
| 4 | `test_dft_provenance_storage.py::test_project_provenance_rejects_modified_registered_source` | same `TypeError` | `ValueError: ... SHA-256 mismatch` | Same duplicate `operation_id` kwarg; production hash check never executes | **Test expectation mismatch** (test-side API misuse) | `tests/test_dft_provenance_storage.py:90` |
| 5 | `test_eis.py::test_headerless_input_requires_explicit_mapping_and_sign` | `headerless EIS data requires an explicit frequency_unit` | `explicit imaginary_convention` | Production validates `frequency_unit` first (`eis.py:155-157`) then `imaginary_convention` (`eis.py:185-187`); test omits both explicit units | **Test expectation mismatch** | `tests/test_eis.py:37-42` (add `frequency_unit="Hz"`, `impedance_unit="ohm"`) |
| 6 | `test_eis.py::test_impedance_units_are_explicitly_converted_to_ohm` | `cannot identify exactly one frequency column; supply an explicit column mapping` | successful `mohm` conversion | `Re(Z)/mOhm`, `Im(Z)/mOhm` normalise to `rezmohm`/`imzmohm`, absent from `_ALIASES`; header not recognised → generic `column_1..3` labels | **Production code defect** | `src/data_analysis/eis.py:22-23` (`_normalise_label`) and `eis.py:8-12` (`_ALIASES`) |
| 7 | `test_eis.py::test_frequency_unit_is_detected_or_explicitly_declared_and_converted` | same `cannot identify exactly one frequency column` | detected `kHz` | `Freq/kHz` normalises to `freqkhz`, absent from `_ALIASES`; same header-recognition failure | **Production code defect** | `src/data_analysis/eis.py:22-23` and `eis.py:8-12` |
| 8 | `test_statistics.py::test_missing_and_invalid_values_are_counted` | `ValueError: cannot determine table delimiter; provide an explicit delimited file` | counts of missing/invalid values | Single-column CSV contains no delimiter; `Sniffer` raises; helper raises instead of defaulting to comma | **Python 3.12 csv.Sniffer behavior** (production fallback missing) | `src/data_analysis/statistics.py:68-71` (`_delimiter`) |
| 9 | `test_statistics.py::test_refuses_extra_fields_and_raw_output_path` | `cannot determine table delimiter` | `extra fields` | 1-field header vs 2-field data row → delimiter frequency inconsistent → `Sniffer` raises before `DictReader` extra-field check | **Python 3.12 csv.Sniffer behavior** (production fallback missing) | `src/data_analysis/statistics.py:68-71`; extra-field check already at `statistics.py:139-140` |
| 10 | `test_xrd.py::test_openreadout_vendor_scan_route_is_complete_and_provenanced` | `ValueError: at least three valid XY points are required` | `format_id == "openreadout_xrd"` | `parse_xrd_file` has no OpenReadout branch at HEAD; the `.raw` bytes are fed to `parse_xy` as text | **Production code defect** (missing/regressed routing) | `src/data_analysis/xrd.py:310-321` (`parse_xrd_file` dispatch, add signature-gated vendor branch before the `else` at line 319) |

No failure is due to a missing optional dependency, Windows path length, or any other environment
limitation. In particular, the XRD test monkeypatches `data_analysis.openreadout.run_openreadout`,
so the real OpenReadout executable is never needed and `OpenReadoutUnavailable` is never raised.

---

## 2. Root-cause groups

### Group A — `csv.Sniffer` cannot determine a delimiter on the supplied CSV shapes (failures 1, 8, 9)

**Evidence.** Direct `csv.Sniffer().sniff(sample, delimiters=",;\t")` under the acceptance Python:

| sample | SHA-256 | Sniffer result | raw separator counts |
|---|---|---|---|
| `cycle,mode,capacity\n1,Charge,20,unexpected\n` (test 1) | `1d24db5a5314ec084835edfd0725a908761ea4c4d056560d1dc8701f529de394` | `csv.Error: Could not determine delimiter` | `,`=5, `;`=0, TAB=0 |
| `cycle,mode,capacity\n1,Charge,20\n` (control) | `c65c58838caad0cd4de3e2f9ec721650eddb04534c44f7a2eeb7d129e149d346` | `,` (works) | `,`=4 |
| `value\r\n1\r\n""\r\nnot-a-number\r\n3\r\n` (test 8) | `4173d0e353b2d928efc7a82e9da195f3a899ed615057e7416c5c3a54bec47dbe` | `csv.Error: Could not determine delimiter` | all 0 |
| `value\n1,unexpected\n` (test 9) | `e1a512c2cef2237989109c2f2509b5aa6d1eef65c0af3d93fb71b05da19f1bcf` | `csv.Error: Could not determine delimiter` | `,`=1 |

In `<PYTHON>\Lib\csv.py:287-369`, `_guess_delimiter` requires a delimiter frequency to be
consistent in ≥90% of rows (`threshold = 0.9` at line 349). With 2 rows having 2 and 3 commas
(test 1/9) consistency is 0.5; with a single-column file every candidate count is 0 (test 8).
Both cases return `('', 0)`, so `sniff()` raises `Error("Could not determine delimiter")` at
`csv.py:193-194`. This is the algorithm's documented behaviour (the 0.9 threshold is long-standing,
not a 3.12-only regression), but it is the behaviour actually observed under the acceptance
environment and is why the category **Python 3.12 csv.Sniffer behavior** is used here.

**Production gap.** Both helpers convert the `csv.Error` into a fatal `ValueError`:
- `src/data_analysis/battery.py:42-52` — `_delimiter`, `sniff` at line 50, raise at line 52. The
  intended extra-field error already exists at `battery.py:139-140` (`if None in row: raise
  ValueError("row ... contains unassigned extra fields ...")`) but is unreachable.
- `src/data_analysis/statistics.py:61-71` — `_delimiter`, `sniff` at line 69, raise at line 71.
  The intended extra-field error already exists at `statistics.py:139-140`
  (`"row {n} has unassigned extra fields; resolve table width first"`).

**Upstream evidence (read-only, other local branch).** `origin/fix/windows-parser-regressions`
contains the intended remedies:
- `724da3d Fix robust CSV delimiter fallback for battery tables` — replaces the fatal branch with
  separator counting, `.csv`→`,` / `.tsv`→TAB defaults, and an ambiguity error.
- `5672ecf Fix one-column and irregular CSV detection in statistics` — the same fallback for
  `statistics.py`, explicitly retaining `DictReader`'s responsibility to report unassigned extras.

**Minimal reproduction (validated).**
```powershell
cd "<WORKSPACE>\outputs\audit_real_upstream_20261129\repos\data_analysis"
$env:TEMP="<SHORT_TEMP>"; $env:TMP="<SHORT_TEMP>"
python -m pytest -q --basetemp <SHORT_TEMP>\da-diag-A `
  "tests\test_battery.py::test_extra_table_fields_fail_instead_of_being_dropped" `
  "tests\test_statistics.py::test_missing_and_invalid_values_are_counted" `
  "tests\test_statistics.py::test_refuses_extra_fields_and_raw_output_path"
# 3 failed in 0.09s (same messages as the full run)
```

### Group B — EIS header recognition drops unit suffixes (failures 6, 7)

**Evidence.** `_normalise_label` at `src/data_analysis/eis.py:22-23` strips every non-alphanumeric:

| label | normalised | role found in `_ALIASES` (`eis.py:8-12`)? |
|---|---|---|
| `Freq/Hz` | `freqhz` | yes (frequency) |
| `Re(Z)/Ohm` | `rezohm` | yes (z_real) |
| `Im(Z)/Ohm` | `imzohm` | yes (z_imag) |
| `Freq/kHz` | `freqkhz` | **no** |
| `Re(Z)/mOhm` | `rezmohm` | **no** |
| `Im(Z)/mOhm` | `imzmohm` | **no** |

`_header_index` (`eis.py:38-41`) requires all three roles, so it returns `None` for the `kHz` and
`mOhm` headers. `parse_eis` then takes the headerless path (`eis.py:134-146`), assigns
`labels = ["column_1", "column_2", "column_3"]`, and `_resolve_column` (`eis.py:43-49`) raises at
line 48: `cannot identify exactly one frequency column; supply an explicit column mapping`.
This is a production defect: explicit unit suffixes in otherwise standard headers are valid inputs
and the impedance unit detection at `eis.py:170-183` is clearly designed for them.

**Upstream evidence.** `origin/fix/windows-parser-regressions`:
- `34f56fe Recognize EIS headers with explicit unit suffixes` — adds `_UNIT_SUFFIX` and strips a
  recognised trailing unit inside `_normalise_label` before role matching.
- `9087430 Correct regex escaping in EIS unit suffix matcher` — fixes the raw-string regex in that
  patch (`r"\\s*..."` → `r"\s*..."`).

**Minimal reproduction (validated).**
```powershell
cd "<WORKSPACE>\outputs\audit_real_upstream_20261129\repos\data_analysis"
$env:TEMP="<SHORT_TEMP>"; $env:TMP="<SHORT_TEMP>"
python -m pytest -q --basetemp <SHORT_TEMP>\da-diag-B `
  "tests\test_eis.py::test_impedance_units_are_explicitly_converted_to_ohm" `
  "tests\test_eis.py::test_frequency_unit_is_detected_or_explicitly_declared_and_converted"
# 2 failed; both at src/data_analysis/eis.py:48 via eis.py:148
```

### Group C — Test expectation mismatches (failures 2, 3, 4, 5)

**2. Force-table detection (`.txt`).** `detect_format` (`src/data_analysis/inventory.py:92-177`)
first tries content signatures; `_looks_like_force_table` (`inventory.py:84-89`) correctly rejects
`atom,fx,fy,fz` because it requires all of `displacement_id, atom_index, force_x, force_y, force_z`.
The file then reaches the extension branch `inventory.py:137-138`, which returns the documented
candidate `delimited_text` with `confidence="extension_candidate"` (verified at runtime).
`tests/test_dft.py:41` asserts the exact string `unknown`, which contradicts the extension-candidate
rule that has existed since the initial commit (`04adc87`). The test's real intent — "generic
columns must not be detected as a force table" — is already satisfied. Fix the assertion to check
`!= "finite_displacement_force_table"` (or accept the `delimited_text` candidate); only change
`inventory.py:137-138` if the specification truly wants `unknown` for generic delimited files.

**3/4. Duplicate `operation_id`.** `run_dft_operation` signature is
`(operation_id: str, **parameters)` at `src/data_analysis/dft_operations.py:29` (has always been so,
since `06f8f8c`). The test calls it with `"dft.provenance.package"` positionally **and**
`operation_id="dft.provenance.package"` as a keyword at `tests/test_dft_provenance_storage.py:31,59,90`.
Python raises `TypeError` while binding arguments — production code (including the SHA-256 check at
`src/data_analysis/dft_provenance.py:219-220`) is never entered. Other callers use the positional form
correctly (`tests/test_dft_readers.py:294,298`; `src/data_analysis/dft_cli.py:61`), so the test is the
defect. Remove the three redundant `operation_id=...` lines; do not change the production signature.

**5. Headerless EIS error ordering.** `parse_eis` validates `frequency_unit == "auto"` for headerless
input at `src/data_analysis/eis.py:154-157` before it validates `imaginary_convention` at
`eis.py:185-187`, and `impedance_unit` in between at `eis.py:169-183`. The test at
`tests/test_eis.py:37-42` supplies only explicit column indices, so the first missing declaration
is correctly `frequency_unit`. Upstream `origin/fix/windows-parser-regressions` commit `9ef6f63
Align headerless EIS test with explicit unit requirements` adds `frequency_unit="Hz"` and
`impedance_unit="ohm"` to both calls in this test, leaving `imaginary_convention` as the only
unresolved declaration. This is a test expectation mismatch, not a production defect.

**Minimal reproductions (validated).**
```powershell
cd "<WORKSPACE>\outputs\audit_real_upstream_20261129\repos\data_analysis"
$env:TEMP="<SHORT_TEMP>"; $env:TMP="<SHORT_TEMP>"
python -m pytest -q --basetemp <SHORT_TEMP>\da-diag-C `
  "tests\test_dft.py::test_force_table_requires_all_explicit_mapping_and_vector_columns" `
  "tests\test_dft_provenance_storage.py::test_project_provenance_verifies_registered_artifact_hash_and_persists_run" `
  "tests\test_dft_provenance_storage.py::test_project_provenance_rejects_modified_registered_source" `
  "tests\test_eis.py::test_headerless_input_requires_explicit_mapping_and_sign"
# Not run separately; these same four failures were reproduced in the validated
# 7-test run with basetemp <SHORT_TEMP>\da-diag-3 (7 failed in 0.18s).
```

### Group D — Missing OpenReadout XRD route (failure 10)

**Evidence.** The test (`tests/test_xrd.py:109-131`) writes a Bruker signature fixture
`b"RAW4.00" + b"reference fixture"` (SHA-256
`65181d531790d632778d06200cc0d92a2f8a5a663bcf9f6270d3ae1c8a07d05a`) and monkeypatches
`data_analysis.openreadout.run_openreadout` with a fake `info`/`trace` result. At HEAD,
`parse_xrd_file` (`src/data_analysis/xrd.py:310-321`) has only two branches: `.xrdml` → `parse_xrdml`
(lines 315-318), everything else → `parse_xy` (lines 319-321). Runtime inspection confirms
`"openreadout"` appears nowhere in `parse_xrd_file` or at module level in `xrd.py`. The binary bytes
are therefore read as text by `parse_xy` (`xrd.py:232-282`) and rejected at `xrd.py:281-282` with
`at least three valid XY points are required`. `src/data_analysis/openreadout.py` itself is present
and healthy; the failure is routing, not dependency availability.

**Upstream evidence.** `origin/fix/windows-parser-regressions` commit `2ba011a Restore complete
OpenReadout routing for vendor XRD scans` adds `_is_openreadout_xrd_candidate` (signature-gated by
`RAW1.01`/`RAW4.00`, `.ras`, `.brml`/`.rasx` ZIP) and an `elif` branch in `parse_xrd_file` before the
generic `parse_xy` branch, plus `_openreadout_xrd`. Later commits on that branch refine metadata and
Python-API behaviour (`d031bbf`, `2a0010c`, `e892996`, `fe8538c`, etc.); the minimum to unblock this
test is `2ba011a`.

**Minimal reproduction (validated).**
```powershell
cd "<WORKSPACE>\outputs\audit_real_upstream_20261129\repos\data_analysis"
$env:TEMP="<SHORT_TEMP>"; $env:TMP="<SHORT_TEMP>"
python -m pytest -q --basetemp <SHORT_TEMP>\da-diag-D `
  "tests\test_xrd.py::test_openreadout_vendor_scan_route_is_complete_and_provenanced"
# 1 failed: src/data_analysis/xrd.py:282
```

---

## 3. Upstream fix provenance (read-only observation)

All 10 failures are already understood upstream on the local branch
`origin/fix/windows-parser-regressions` (fork point `5684c6a`, the current `main`); that branch is
**not** merged into the acceptance HEAD branch
`origin/cp2k-dft-artifact-and-evidence-support` (which is `main` + DFT commits ending at `489ac0d`):

```
724da3d Fix robust CSV delimiter fallback for battery tables        -> failure 1
5672ecf Fix one-column and irregular CSV detection in statistics    -> failures 8, 9
34f56fe Recognize EIS headers with explicit unit suffixes           -> failures 6, 7
9087430 Correct regex escaping in EIS unit suffix matcher           -> follow-up for 34f56fe
9ef6f63 Align headerless EIS test with explicit unit requirements   -> failure 5 (test-side)
2ba011a Restore complete OpenReadout routing for vendor XRD scans   -> failure 10
```

Failures 2, 3 and 4 have no corresponding upstream commit; they originate in DFT-branch commits
`c89cbda`/`11c3b1c` (force-table test) and `9ae03aa` (provenance-storage test) and need
test-side corrections as described in Group C.

---

## 4. SHA-256 of local fixtures used in diagnostics

No checked-in fixture file was consumed; all inputs were the exact byte strings created by the tests
at runtime and recreated under `<SHORT_TEMP>\da-diag-1\` for inspection.

| fixture (exact bytes) | SHA-256 |
|---|---|
| `battery_extra.csv` = `cycle,mode,capacity\n1,Charge,20,unexpected\n` | `1d24db5a5314ec084835edfd0725a908761ea4c4d056560d1dc8701f529de394` |
| `battery_normal.csv` = `cycle,mode,capacity\n1,Charge,20\n` (control) | `c65c58838caad0cd4de3e2f9ec721650eddb04534c44f7a2eeb7d129e149d346` |
| `statistics_missing.csv` = `value\r\n1\r\n""\r\nnot-a-number\r\n3\r\n` | `4173d0e353b2d928efc7a82e9da195f3a899ed615057e7416c5c3a54bec47dbe` |
| `statistics_extra.csv` = `value\n1,unexpected\n` | `e1a512c2cef2237989109c2f2509b5aa6d1eef65c0af3d93fb71b05da19f1bcf` |
| `forces.txt` = `atom,fx,fy,fz\n` | `39f0be1b66e3f37426745d769f03e6b96ef6d155ad868142d5a40f4564e193cc` |
| `forces.csv` = `displacement_id,atom_index,force_x,force_y,force_z,unit\n` (control) | `0f89db0fe4004015d6485edab5c7f70af719d28e3773973b51e5c51ca2cfc1c6` |
| XRD fixture = `b"RAW4.00" + b"reference fixture"` | `65181d531790d632778d06200cc0d92a2f8a5a663bcf9f6270d3ae1c8a07d05a` |
| EIS header `Freq/Hz,Re(Z)/mOhm,Im(Z)/mOhm\r\n` | `569fbaa76930aa692d5eb32ecb81e05be576fd9dc42fb0fb91b4d79ea730e920` |
| EIS header `Freq/kHz,Re(Z)/Ohm,Im(Z)/Ohm\r\n` | `a0b61019a8d559e5c5ed417d413bbfa5bdf776be688307492dfff30fd766643c` |
| EIS headerless body `1000 10 1\n100 12 4\n10 15 2\n` | `bd7cd64ec977c46087285976f2a464f2c32fdde458a4f9ad222789a53798ba2f` |

---

## 5. Notes for the fixing agents

1. Prefer porting the existing upstream patches (Group A/B/D) over inventing new behaviour; they
   preserve the repository's "no silent dropping of bad data" rule by letting `DictReader` report
   irregular rows after a safe delimiter fallback.
2. For Group C, change tests, not production API: the production signatures and error ordering are
   internally consistent and used correctly by other passing tests.
3. Re-run the full suite with a short basetemp (e.g. `<SHORT_TEMP>\da-fix`) and `TEMP`/`TMP=<SHORT_TEMP>`; do not infer
   success from targeted runs alone.
4. This document is the only file written by this diagnostic session; `git status` in the checkout
   was clean before and after all inspections.

