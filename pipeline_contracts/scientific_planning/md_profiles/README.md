# LAMMPS MD profiles

This directory defines the LAMMPS molecular-dynamics input contract. It is
intentionally separate from `dft_profiles/`: LAMMPS classical/reactive/ML
force fields and MD ensembles are not DFT method profiles.

## Contract

Validate profile objects against [schema.json](schema.json). A profile must
explicitly provide:

- `units`: `metal` or `real`;
- `atom_style`: `atomic`, `charge` or `full`;
- three `boundary` tokens and an explicit `atom_masses` map;
- an explicit `force_field` with family, pair style, pair coefficients,
  `required_packages`, and a `files` list (which may be empty for a
  non-file-backed molecular pair model);
- an explicit `ensemble` object whose `kind` matches
  `lammps.minimize`, `lammps.nvt` or `lammps.npt`.

No force field, pair coefficient, atom mass, cell bound, ensemble parameter,
thermostat/barostat constant or random seed is guessed. File-backed potentials
must carry a 64-character SHA-256 in `force_field.files[].sha256`; the backend
re-hashes the source bytes and verifies the copied sidecar before accepting the
deck. A missing digest is a hard error (`MISSING_FORCE_FIELD_SHA256`).

## Runtime package gates

The target runtime must explicitly declare its compiled package set in
`runtime_packages` (or `target_runtime.packages`). The backend intersects
that declaration with the force-field family requirement:

| Force-field family | Required LAMMPS package |
| --- | --- |
| EAM / MEAM / Tersoff | `MANYBODY` |
| ReaxFF | `REAXFF` |
| Molecular long-range electrostatics | `MOLECULE` and `KSPACE` |
| ML-MACE | `ML-MACE` |

An ML-MACE request without a runtime declaration containing `ML-MACE` fails
closed with `MISSING_LAMMPS_PACKAGE`; the presence of a Python model or a
potential file is not treated as proof that the LAMMPS executable was compiled
with that package.

## Audited runtime targets

The initial version boundary is limited to the audited target builds:

- local Windows serial executable: LAMMPS `4 Jul 2026` (`lmp.exe`);
- UCAS-HPC: LAMMPS `22 Jul 2025`.

Runtime probing reports the executable version and blocks versions outside
this set. These version labels do not imply package availability: packages
must still be explicitly declared for the selected runtime.

## Structure and dry run

The first vertical slice exports orthogonal box bounds plus explicit atoms,
masses and atom types into `structure.data`, and generates `in.lammps`.
Charge/full atom styles require per-atom charges; full additionally requires
molecule IDs. Triclinic boxes and bonded topology sections are not inferred.

Set `dry_run: true` (or pass the equivalent generation context flag) to emit
a syntax-check input ending in `run 0`. This verifies the generated input
path without carrying out the requested production minimization or MD steps.
It does not replace an actual `lmp.exe -in in.lammps` acceptance run.
