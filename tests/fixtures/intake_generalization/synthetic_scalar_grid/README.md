# SYNTHETIC_TEST fixture pack — non-CORR scalar-grid metadata

Everything in this directory is synthetic test data. It is not a real project,
simulation input, scientific result, source document, or evidence.

- schema_pack.json: a tiny declarative numerical-simulation metadata schema.
- owner_intake.toml: a partial metadata-only owner Intake for that schema. It leaves one ordinary field pending and one planning-stage field as a stage blocker.
- project_profile.json: a separate synthetic Profile used only to test
  provenance separation and a same-field conflict.

The pack deliberately has no chemical elements or systems, Cu/Sn identifiers,
WP1/WP* structure, fragment spins, retain_all_six, CORR Resolver, geometry,
coordinates, atom graph, charges, or scientific measurements. It uses only
task/grid/execution/output metadata and does not select or run a solver.

The values [2, 2, 2], axis labels, arbitrary unit label, and format labels are
conspicuously synthetic placeholders. They must never be interpreted as scientific
evidence or valid numerical-simulation settings.
