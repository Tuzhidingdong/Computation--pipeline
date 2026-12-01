# Cross-domain Intake acceptance and CORR v4.1 compatibility matrix

**QA lane:** Issue #132  
**Characterization commit:** 257d28c55405d08c494027bc9d1a98cf0376368f  
**PR #125:** integration/corr-v41-intake-candidate-20261201  
**PR #125 base:** fix/corr-v41-wp1-approved-baseline-20261130 @ 06b5518e466c9fcdf6903a1fe78919f6bedc7aab  
**QA scope:** tests, synthetic fixtures and this matrix only. No production compiler, schema registry, Skill, template generator, CLI or historical project data is modified.

## 1. What this acceptance lane establishes

The candidate is characterized in two separate dimensions:

1. **Existing CORR v4.1 instance:** preserve its exact canonical field catalog, field scopes/types, evidence lineage, pending/conflict/decision behavior, PR #66 WP1 resolver policy, Python/CLI entry points, legacy DOCX path, and existing Manifest → Planner/Inventory/Selection handoff.
2. **Second non-CORR task pack:** supply a conspicuously synthetic, metadata-only scalar-grid simulation schema and Intake. It has no Cu/Sn system, chemistry, work package, fragment-spin, WP1 or CORR Resolver dependency. The isolated test invokes the same <code>compile_intake(...)</code> API planned in parent #128 once the #129 schema loader and #130 compiler are present.

A passing parser/compile call means only that an Intake can be represented in the existing Manifest contract. It does **not** imply scientific readiness, approval, freeze, executable inputs or permission to launch a computation.

## 2. Exact CORR catalog baseline

The authoritative characterization source is <code>projects/corr_dft_v4_1/intake_field_catalog.json</code> at the pinned commit. Its Git blob SHA is <code>7e20ce444af583731075a9278f93cc649209fe5f</code>. The machine-readable, test-checked snapshot is <code>tests/fixtures/intake_generalization/corr_v41_catalog_baseline.json</code>.

- Canonical field paths: **190 / 190**, compared exactly (not just by count).
- Types: string 40; integer 54; integer_array 11; number 11; boolean 12; object 41; string_array 21.
- Scope dimensions: no scoped dimension 39; model_id 3; work_package 56; system_id + model_id 92.
- The snapshot also preserves each field's unit, allowed values, applicability, stage, missing behavior and owner-confirmation requirement.

| # | Canonical field path | Type | Scope dimensions | Applicability | Stage | Missing behavior | Owner confirmation |
|---:|---|---|---|---|---|---|---|
| 1 | <code>intake_schema_version</code> | <code>string</code> | — | project | intake | input_error | no |
| 2 | <code>method.basis_sensitivity</code> | <code>string</code> | — | project | calculation | pending | yes |
| 3 | <code>method.cell_sizes_angstrom</code> | <code>integer_array</code> | — | project | calculation | pending | yes |
| 4 | <code>method.che.potential_v_vs_rhe</code> | <code>integer</code> | — | project | calculation | pending | yes |
| 5 | <code>method.che.temperature_K</code> | <code>number</code> | — | project | calculation | pending | yes |
| 6 | <code>method.cutoff_ry</code> | <code>integer</code> | — | project | calculation | pending | yes |
| 7 | <code>method.dispersion</code> | <code>string</code> | — | project | calculation | pending | yes |
| 8 | <code>method.engine</code> | <code>string</code> | — | project | calculation | pending | yes |
| 9 | <code>method.force_threshold_ev_per_angstrom</code> | <code>number</code> | — | project | calculation | pending | yes |
| 10 | <code>method.local_hessian.displacement_angstrom</code> | <code>number</code> | — | project | calculation | pending | yes |
| 11 | <code>method.local_hessian.frozen_support_and_Cu13</code> | <code>boolean</code> | — | project | calculation | pending | yes |
| 12 | <code>method.periodicity</code> | <code>string</code> | — | project | calculation | pending | yes |
| 13 | <code>method.poisson_solver</code> | <code>string</code> | — | project | calculation | pending | yes |
| 14 | <code>method.rel_cutoff_ry</code> | <code>integer</code> | — | project | calculation | pending | yes |
| 15 | <code>method.sccs_dielectric</code> | <code>number</code> | — | project | calculation | pending | yes |
| 16 | <code>method.scf.geometry_optimization</code> | <code>number</code> | — | project | calculation | pending | yes |
| 17 | <code>method.scf.local_hessian_force</code> | <code>number</code> | — | project | calculation | pending | yes |
| 18 | <code>method.smearing_temperature_K</code> | <code>integer</code> | — | project | calculation | pending | yes |
| 19 | <code>method.spin_polarized</code> | <code>boolean</code> | — | project | calculation | pending | yes |
| 20 | <code>method.xc</code> | <code>string</code> | — | project | calculation | pending | yes |
| 21 | <code>model_recipe.model_type</code> | <code>string</code> | model_id | model_recipe | selection | stage_blocker | yes |
| 22 | <code>model_recipe.parameters</code> | <code>object</code> | model_id | model_recipe | construction | stage_blocker | yes |
| 23 | <code>model_recipe.scientific_role</code> | <code>string</code> | model_id | model_recipe | selection | stage_blocker | yes |
| 24 | <code>plan_version</code> | <code>string</code> | — | project | intake | pending | no |
| 25 | <code>project.model_family</code> | <code>string</code> | — | project | selection | stage_blocker | yes |
| 26 | <code>project.model_type</code> | <code>string</code> | — | project | selection | stage_blocker | yes |
| 27 | <code>project.research_goal</code> | <code>string</code> | — | project | planning | pending | yes |
| 28 | <code>project.scientific_role</code> | <code>string</code> | — | project | selection | stage_blocker | yes |
| 29 | <code>project_id</code> | <code>string</code> | — | project | intake | input_error | no |
| 30 | <code>resources.WP1.cpus</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 31 | <code>resources.WP1.gpu</code> | <code>string</code> | work_package | work_package:WP1 | planning | pending | yes |
| 32 | <code>resources.WP1.memory_gb</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 33 | <code>resources.WP1.nodes</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 34 | <code>resources.WP1.partition</code> | <code>string</code> | work_package | work_package:WP1 | planning | pending | yes |
| 35 | <code>resources.WP1.threads_per_task</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 36 | <code>resources.WP1.walltime_minutes</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 37 | <code>resources.WP2.cpus</code> | <code>integer</code> | work_package | work_package:WP2 | planning | pending | yes |
| 38 | <code>resources.WP2.gpu</code> | <code>string</code> | work_package | work_package:WP2 | planning | pending | yes |
| 39 | <code>resources.WP2.memory_gb</code> | <code>integer</code> | work_package | work_package:WP2 | planning | pending | yes |
| 40 | <code>resources.WP2.nodes</code> | <code>integer</code> | work_package | work_package:WP2 | planning | pending | yes |
| 41 | <code>resources.WP2.partition</code> | <code>string</code> | work_package | work_package:WP2 | planning | pending | yes |
| 42 | <code>resources.WP2.threads_per_task</code> | <code>integer</code> | work_package | work_package:WP2 | planning | pending | yes |
| 43 | <code>resources.WP2.walltime_minutes</code> | <code>integer</code> | work_package | work_package:WP2 | planning | pending | yes |
| 44 | <code>resources.WP3.cpus</code> | <code>integer</code> | work_package | work_package:WP3 | planning | pending | yes |
| 45 | <code>resources.WP3.gpu</code> | <code>string</code> | work_package | work_package:WP3 | planning | pending | yes |
| 46 | <code>resources.WP3.memory_gb</code> | <code>integer</code> | work_package | work_package:WP3 | planning | pending | yes |
| 47 | <code>resources.WP3.nodes</code> | <code>integer</code> | work_package | work_package:WP3 | planning | pending | yes |
| 48 | <code>resources.WP3.partition</code> | <code>string</code> | work_package | work_package:WP3 | planning | pending | yes |
| 49 | <code>resources.WP3.threads_per_task</code> | <code>integer</code> | work_package | work_package:WP3 | planning | pending | yes |
| 50 | <code>resources.WP3.walltime_minutes</code> | <code>integer</code> | work_package | work_package:WP3 | planning | pending | yes |
| 51 | <code>resources.WP4.cpus</code> | <code>integer</code> | work_package | work_package:WP4 | planning | pending | yes |
| 52 | <code>resources.WP4.gpu</code> | <code>string</code> | work_package | work_package:WP4 | planning | pending | yes |
| 53 | <code>resources.WP4.memory_gb</code> | <code>integer</code> | work_package | work_package:WP4 | planning | pending | yes |
| 54 | <code>resources.WP4.nodes</code> | <code>integer</code> | work_package | work_package:WP4 | planning | pending | yes |
| 55 | <code>resources.WP4.partition</code> | <code>string</code> | work_package | work_package:WP4 | planning | pending | yes |
| 56 | <code>resources.WP4.threads_per_task</code> | <code>integer</code> | work_package | work_package:WP4 | planning | pending | yes |
| 57 | <code>resources.WP4.walltime_minutes</code> | <code>integer</code> | work_package | work_package:WP4 | planning | pending | yes |
| 58 | <code>resources.WP5.cpus</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 59 | <code>resources.WP5.gpu</code> | <code>string</code> | work_package | work_package:WP5 | planning | pending | yes |
| 60 | <code>resources.WP5.memory_gb</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 61 | <code>resources.WP5.nodes</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 62 | <code>resources.WP5.partition</code> | <code>string</code> | work_package | work_package:WP5 | planning | pending | yes |
| 63 | <code>resources.WP5.threads_per_task</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 64 | <code>resources.WP5.walltime_minutes</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 65 | <code>scientific_scope.prohibited</code> | <code>string_array</code> | — | project | planning | pending | yes |
| 66 | <code>scientific_scope.protonation_products</code> | <code>string_array</code> | — | project | planning | pending | yes |
| 67 | <code>scientific_scope.reaction_intermediate</code> | <code>string</code> | — | project | planning | pending | yes |
| 68 | <code>scientific_scope.thermodynamic_only</code> | <code>boolean</code> | — | project | planning | pending | yes |
| 69 | <code>systems.Cu-20.cluster.atom_count</code> | <code>integer</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 70 | <code>systems.Cu-20.cluster.atom_ids</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 71 | <code>systems.Cu-20.cluster.charge</code> | <code>integer</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 72 | <code>systems.Cu-20.cluster.construction_constraints</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 73 | <code>systems.Cu-20.cluster.coordinates_angstrom</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 74 | <code>systems.Cu-20.cluster.coordination_bonds</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 75 | <code>systems.Cu-20.cluster.covalent_bonds</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 76 | <code>systems.Cu-20.cluster.donor_atom_ids</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 77 | <code>systems.Cu-20.cluster.elements</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 78 | <code>systems.Cu-20.cluster.formal_charges</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 79 | <code>systems.Cu-20.cluster.formula</code> | <code>string</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 80 | <code>systems.Cu-20.cluster.multiplicities</code> | <code>integer_array</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 81 | <code>systems.Cu-20.cluster.spin_candidates</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 82 | <code>systems.Cu-20.complete_model.atom_count</code> | <code>integer</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 83 | <code>systems.Cu-20.complete_model.atom_ids</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 84 | <code>systems.Cu-20.complete_model.charge</code> | <code>integer</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 85 | <code>systems.Cu-20.complete_model.construction_constraints</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 86 | <code>systems.Cu-20.complete_model.coordinates_angstrom</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 87 | <code>systems.Cu-20.complete_model.coordination_bonds</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 88 | <code>systems.Cu-20.complete_model.covalent_bonds</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 89 | <code>systems.Cu-20.complete_model.donor_atom_ids</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 90 | <code>systems.Cu-20.complete_model.elements</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 91 | <code>systems.Cu-20.complete_model.explicit_valence_electrons</code> | <code>integer</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 92 | <code>systems.Cu-20.complete_model.formal_charges</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 93 | <code>systems.Cu-20.complete_model.formula</code> | <code>string</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 94 | <code>systems.Cu-20.complete_model.multiplicities</code> | <code>integer_array</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 95 | <code>systems.Cu-20.complete_model.spin_candidates</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 96 | <code>systems.Cu-20.construction.element</code> | <code>string</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 97 | <code>systems.Cu-20.construction.lattice_constant_angstrom</code> | <code>number</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 98 | <code>systems.Cu-20.construction.model_type</code> | <code>string</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 99 | <code>systems.Cu-20.construction.shape</code> | <code>string</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 100 | <code>systems.Cu-20.construction.shape_parameters</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 101 | <code>systems.Cu-20.construction.vacuum_angstrom</code> | <code>number</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 102 | <code>systems.Cu-20.support.atom_count</code> | <code>integer</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 103 | <code>systems.Cu-20.support.atom_ids</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 104 | <code>systems.Cu-20.support.charge</code> | <code>integer</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 105 | <code>systems.Cu-20.support.construction_constraints</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 106 | <code>systems.Cu-20.support.coordinates_angstrom</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 107 | <code>systems.Cu-20.support.coordination_bonds</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 108 | <code>systems.Cu-20.support.covalent_bonds</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 109 | <code>systems.Cu-20.support.donor_atom_ids</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 110 | <code>systems.Cu-20.support.elements</code> | <code>string_array</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 111 | <code>systems.Cu-20.support.formal_charges</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 112 | <code>systems.Cu-20.support.formula</code> | <code>string</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 113 | <code>systems.Cu-20.support.multiplicities</code> | <code>integer_array</code> | system_id, model_id | system:Cu-20 | selection | pending | yes |
| 114 | <code>systems.Cu-20.support.spin_candidates</code> | <code>object</code> | system_id, model_id | system:Cu-20 | construction | stage_blocker | yes |
| 115 | <code>systems.Cu-20.system_id</code> | <code>string</code> | system_id, model_id | system:Cu-20 | selection | pending | no |
| 116 | <code>systems.SnCu-20.cluster.atom_ids</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 117 | <code>systems.SnCu-20.cluster.charge</code> | <code>integer</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 118 | <code>systems.SnCu-20.cluster.construction_constraints</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 119 | <code>systems.SnCu-20.cluster.coordinates_angstrom</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 120 | <code>systems.SnCu-20.cluster.coordination_bonds</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 121 | <code>systems.SnCu-20.cluster.covalent_bonds</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 122 | <code>systems.SnCu-20.cluster.donor_atom_ids</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 123 | <code>systems.SnCu-20.cluster.elements</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 124 | <code>systems.SnCu-20.cluster.formal_charges</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 125 | <code>systems.SnCu-20.cluster.spin_candidates</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 126 | <code>systems.SnCu-20.complete_model.atom_count</code> | <code>integer</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 127 | <code>systems.SnCu-20.complete_model.atom_ids</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 128 | <code>systems.SnCu-20.complete_model.charge</code> | <code>integer</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 129 | <code>systems.SnCu-20.complete_model.conditional_multiplicity</code> | <code>integer</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 130 | <code>systems.SnCu-20.complete_model.construction_constraints</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 131 | <code>systems.SnCu-20.complete_model.coordinates_angstrom</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 132 | <code>systems.SnCu-20.complete_model.coordination_bonds</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 133 | <code>systems.SnCu-20.complete_model.covalent_bonds</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 134 | <code>systems.SnCu-20.complete_model.donor_atom_ids</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 135 | <code>systems.SnCu-20.complete_model.elements</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 136 | <code>systems.SnCu-20.complete_model.explicit_valence_electrons</code> | <code>integer</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 137 | <code>systems.SnCu-20.complete_model.formal_charges</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 138 | <code>systems.SnCu-20.complete_model.formula</code> | <code>string</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 139 | <code>systems.SnCu-20.complete_model.multiplicities</code> | <code>integer_array</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 140 | <code>systems.SnCu-20.complete_model.spin_candidates</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 141 | <code>systems.SnCu-20.construction.element</code> | <code>string</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 142 | <code>systems.SnCu-20.construction.lattice_constant_angstrom</code> | <code>number</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 143 | <code>systems.SnCu-20.construction.model_type</code> | <code>string</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 144 | <code>systems.SnCu-20.construction.shape</code> | <code>string</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 145 | <code>systems.SnCu-20.construction.shape_parameters</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 146 | <code>systems.SnCu-20.construction.vacuum_angstrom</code> | <code>number</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 147 | <code>systems.SnCu-20.support.atom_count</code> | <code>integer</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 148 | <code>systems.SnCu-20.support.atom_ids</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 149 | <code>systems.SnCu-20.support.charge</code> | <code>integer</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 150 | <code>systems.SnCu-20.support.construction_constraints</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 151 | <code>systems.SnCu-20.support.coordinates_angstrom</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 152 | <code>systems.SnCu-20.support.coordination_bonds</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 153 | <code>systems.SnCu-20.support.covalent_bonds</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 154 | <code>systems.SnCu-20.support.donor_atom_ids</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 155 | <code>systems.SnCu-20.support.elements</code> | <code>string_array</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 156 | <code>systems.SnCu-20.support.formal_charges</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 157 | <code>systems.SnCu-20.support.formula</code> | <code>string</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 158 | <code>systems.SnCu-20.support.multiplicities</code> | <code>integer_array</code> | system_id, model_id | system:SnCu-20 | selection | pending | yes |
| 159 | <code>systems.SnCu-20.support.spin_candidates</code> | <code>object</code> | system_id, model_id | system:SnCu-20 | construction | stage_blocker | yes |
| 160 | <code>systems.SnCu-20.system_id</code> | <code>string</code> | system_id, model_id | system:SnCu-20 | selection | pending | no |
| 161 | <code>tasks.WP1.isolated_fragment_spin_candidate_count</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 162 | <code>tasks.WP1.isolated_fragment_spin_candidates.Cu13</code> | <code>integer_array</code> | work_package | work_package:WP1 | planning | pending | yes |
| 163 | <code>tasks.WP1.isolated_fragment_spin_candidates.Cu20_support</code> | <code>integer_array</code> | work_package | work_package:WP1 | planning | pending | yes |
| 164 | <code>tasks.WP1.isolated_fragment_spin_candidates.SnCu20_support</code> | <code>integer_array</code> | work_package | work_package:WP1 | planning | pending | yes |
| 165 | <code>tasks.WP1.mace_fmax_ev_per_angstrom</code> | <code>number</code> | work_package | work_package:WP1 | planning | pending | yes |
| 166 | <code>tasks.WP1.orientation_count</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 167 | <code>tasks.WP1.orientation_scope</code> | <code>string</code> | work_package | work_package:WP1 | planning | pending | yes |
| 168 | <code>tasks.WP1.retained_structurally_distinct_candidates_per_catalyst</code> | <code>object</code> | work_package | work_package:WP1 | planning | pending | yes |
| 169 | <code>tasks.WP1.summary_fragment_single_point_count</code> | <code>integer</code> | work_package | work_package:WP1 | planning | pending | yes |
| 170 | <code>tasks.WP2.cell_sizes_angstrom</code> | <code>integer_array</code> | work_package | work_package:WP2 | planning | pending | yes |
| 171 | <code>tasks.WP2.representative_sncu20_models</code> | <code>integer</code> | work_package | work_package:WP2 | planning | pending | yes |
| 172 | <code>tasks.WP3.gas_references</code> | <code>string_array</code> | work_package | work_package:WP3 | planning | pending | yes |
| 173 | <code>tasks.WP3.hcco_candidates_per_catalyst</code> | <code>integer</code> | work_package | work_package:WP3 | planning | pending | yes |
| 174 | <code>tasks.WP3.protonation_products_per_catalyst</code> | <code>integer</code> | work_package | work_package:WP3 | planning | pending | yes |
| 175 | <code>tasks.WP4.adsorbate_atom_counts_per_catalyst</code> | <code>integer_array</code> | work_package | work_package:WP4 | planning | pending | yes |
| 176 | <code>tasks.WP4.adsorbed_state_hessians</code> | <code>integer</code> | work_package | work_package:WP4 | planning | pending | yes |
| 177 | <code>tasks.WP4.total_force_evaluations</code> | <code>integer</code> | work_package | work_package:WP4 | planning | pending | yes |
| 178 | <code>tasks.WP5.optional_alternative_sn_coordination_models_max</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 179 | <code>tasks.WP5.sccs_single_points</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 180 | <code>tasks.WP5.tzv2p_single_points</code> | <code>integer</code> | work_package | work_package:WP5 | planning | pending | yes |
| 181 | <code>tasks.unscoped.adsorbate_atom_counts_per_catalyst</code> | <code>object</code> | work_package | work_package:unscoped | planning | pending | yes |
| 182 | <code>topology_requirements.explicit_3d_construction_constraints</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 183 | <code>topology_requirements.explicit_atom_ids</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 184 | <code>topology_requirements.explicit_coordination_bonds</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 185 | <code>topology_requirements.explicit_covalent_bonds_and_orders</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 186 | <code>topology_requirements.explicit_donor_atoms</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 187 | <code>topology_requirements.explicit_elements</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 188 | <code>topology_requirements.explicit_formal_charges</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 189 | <code>topology_requirements.explicit_spin_candidates</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |
| 190 | <code>topology_requirements.formula_alone_is_insufficient</code> | <code>boolean</code> | — | model_construction | construction | stage_blocker | yes |

## 3. Object-schema compatibility

All **41** CORR object fields remain <code>type=object</code> with no supported member schema and <code>schema_status=unspecified_pending</code>. The catalog audit is unchanged: audited 41, supported schemas 0, unspecified/pending 41. No object members, atom graphs, coordinates, bond lists, formal charges, spin candidates or other scientific values are inferred. When an opaque object is supplied, the current compiler preserves the raw object, source locator and canonical object SHA-256, records pending status and emits no validated scientific Claim for that object.

The exact object paths are enumerated below; the full machine-readable list is in the catalog snapshot.

1. <code>model_recipe.parameters</code>
2. <code>systems.Cu-20.cluster.construction_constraints</code>
3. <code>systems.Cu-20.cluster.coordinates_angstrom</code>
4. <code>systems.Cu-20.cluster.coordination_bonds</code>
5. <code>systems.Cu-20.cluster.covalent_bonds</code>
6. <code>systems.Cu-20.cluster.formal_charges</code>
7. <code>systems.Cu-20.cluster.spin_candidates</code>
8. <code>systems.Cu-20.complete_model.construction_constraints</code>
9. <code>systems.Cu-20.complete_model.coordinates_angstrom</code>
10. <code>systems.Cu-20.complete_model.coordination_bonds</code>
11. <code>systems.Cu-20.complete_model.covalent_bonds</code>
12. <code>systems.Cu-20.complete_model.formal_charges</code>
13. <code>systems.Cu-20.complete_model.spin_candidates</code>
14. <code>systems.Cu-20.construction.shape_parameters</code>
15. <code>systems.Cu-20.support.construction_constraints</code>
16. <code>systems.Cu-20.support.coordinates_angstrom</code>
17. <code>systems.Cu-20.support.coordination_bonds</code>
18. <code>systems.Cu-20.support.covalent_bonds</code>
19. <code>systems.Cu-20.support.formal_charges</code>
20. <code>systems.Cu-20.support.spin_candidates</code>
21. <code>systems.SnCu-20.cluster.construction_constraints</code>
22. <code>systems.SnCu-20.cluster.coordinates_angstrom</code>
23. <code>systems.SnCu-20.cluster.coordination_bonds</code>
24. <code>systems.SnCu-20.cluster.covalent_bonds</code>
25. <code>systems.SnCu-20.cluster.formal_charges</code>
26. <code>systems.SnCu-20.cluster.spin_candidates</code>
27. <code>systems.SnCu-20.complete_model.construction_constraints</code>
28. <code>systems.SnCu-20.complete_model.coordinates_angstrom</code>
29. <code>systems.SnCu-20.complete_model.coordination_bonds</code>
30. <code>systems.SnCu-20.complete_model.covalent_bonds</code>
31. <code>systems.SnCu-20.complete_model.formal_charges</code>
32. <code>systems.SnCu-20.complete_model.spin_candidates</code>
33. <code>systems.SnCu-20.construction.shape_parameters</code>
34. <code>systems.SnCu-20.support.construction_constraints</code>
35. <code>systems.SnCu-20.support.coordinates_angstrom</code>
36. <code>systems.SnCu-20.support.coordination_bonds</code>
37. <code>systems.SnCu-20.support.covalent_bonds</code>
38. <code>systems.SnCu-20.support.formal_charges</code>
39. <code>systems.SnCu-20.support.spin_candidates</code>
40. <code>tasks.WP1.retained_structurally_distinct_candidates_per_catalyst</code>
41. <code>tasks.unscoped.adsorbate_atom_counts_per_catalyst</code>

## 4. Current template identity and scope

The checked-in <code>projects/corr_dft_v4_1/intake_template.toml</code> parses with Python's stdlib <code>tomllib</code> and retains:
- top-level <code>project_id = "corr_dft_v4_1"</code>;
- top-level <code>intake_schema_version = "1.0.0"</code>;
- project system scope <code>systems.Cu-20</code> and <code>systems.SnCu-20</code>, with explicit <code>system_id</code> values matching each scope;
- <code>tasks.unscoped</code> and work-package scopes <code>WP1</code> through <code>WP5</code>.

These are retained identity/scope labels, not evidence for chemistry or model construction. Profile-only values remain Profile provenance and are not promoted into owner Intake Claims.

## 5. Evidence, pending, conflicts and DecisionRecords

| Contract | Pinned behavior | Acceptance test |
|---|---|---|
| Source integrity | Owner Intake source SHA-256 is retained in <code>source_document</code>, <code>intake_source</code>, claims/evidence and field provenance. | <code>test_owner_intake_evidence_retains_exact_sha_line_locator_and_scope</code> |
| Field locator | Evidence carries <code>source.file</code>, positive 1-based <code>source.line</code>, and <code>source.record=line=N;field=canonical.path</code>; system scope is retained in Claim context. | Same test; checked-in-template E2E |
| Profile provenance | A Profile-only method value remains <code>profile_only</code> with Profile provenance and no owner Claim. | <code>test_profile_only_values_do_not_become_owner_intake_claims</code> |
| Pending | A populated field with no independent confirmed decision remains pending/review; a pending DecisionRecord does not create a resolution. Profile-only facts are asserted under <code>profile_field_provenance</code>; the omitted owner field remains <code>owner_intake_pending</code>. | <code>test_pending_conflict_and_decision_record_axes_remain_independent</code>; existing <code>test_wp1_values_remain_pending_without_independent_owner_decision_records</code> |
| Conflict | Same-scope Intake/Profile disagreement remains an explicit <code>conflict</code>; the owner Intake value is preserved, not silently overwritten. | Same test; existing profile reconciliation regression |
| DecisionRecord | A value alone is not approval. Confirmed decisions require explicit actor, rationale, value and resolvable evidence references; malformed/duplicate/unknown-evidence records fail closed. | Existing <code>test_confirmed_decision_requires_value_and_exact_owner_decision_key</code>, <code>test_decision_records_reject_unknown_evidence_and_duplicate_ids</code> |
| Unspecified object | Raw object + object SHA + source lineage are preserved as pending; no validated object Claim is emitted. | <code>test_unspecified_object_schema_remains_pending_and_not_a_claim</code> |

## 6. PR #66 WP1 Resolver parity

The project adapter remains the sole owner of this project-specific decision. The exact six candidate IDs and order are:

1. <code>Cu13:M2</code>
2. <code>Cu13:M4</code>
3. <code>Cu13:M6</code>
4. <code>Cu20_support:M1</code>
5. <code>Cu20_support:M3</code>
6. <code>SnCu20_support:M2</code>

The only accepted resolution is <code>orientation_scope=per_catalyst</code> together with <code>fragment_spin_resolution=retain_all_six</code> and that exact ordered six-ID list. The Profile keeps <code>orientation_scope</code> unresolved until the owner DecisionRecord is supplied. Missing approval, wrong scope/mode, reordered/forged/duplicate/incomplete IDs, wrong project, stale Profile overlay and unrecorded/conflicting resolution data fail closed: the resolver leaves the resolution absent and does not create a WP1 plan (it does not necessarily raise an input exception). Identical replay is idempotent. No second Resolver is introduced into the generic core.

Evidence source: PR #66, <code>fix/corr-v41-wp1-approved-baseline-20261130</code> @ <code>06b5518e466c9fcdf6903a1fe78919f6bedc7aab</code>. Its own validation recorded 443 passed, 3 skipped, 6 warnings and 146 subtests passed on that baseline; this is historical source-lane evidence, not a run of this QA branch.

Acceptance: <code>test_pr66_wp1_resolver_requires_exact_decisions_and_six_candidate_order</code> plus the existing CORR Intake Resolver regressions. The synthetic acceptance values are explicitly labelled test-only and do not change the Profile or project records.

## 7. Compatibility and handoff matrix

| Surface | Expected compatibility | QA assertion |
|---|---|---|
| Python TOML API | <code>compile_v41_intake(intake_path, *, plan_version=None) -&gt; CompilationResult</code> remains callable. | <code>test_python_compile_v41_intake_api_and_cli_remain_compatible</code> |
| Legacy TOML CLI | <code>compile-v41-intake</code> still writes a Manifest and reports source SHA/status. A valid partial Intake is not a parser failure. | Same test; checked-in template E2E |
| Legacy DOCX API | <code>compile_v41_docx(...)</code> remains independent of TOML Intake and uses the original DOCX → Manifest path. | <code>test_legacy_docx_python_compiler_and_compile_v41_docx_cli_remain_independent</code> |
| Legacy DOCX CLI | <code>compile-v41-docx</code> remains available and emits the DOCX Manifest without routing through TOML. A blocked result remains blocked. | Same test |
| Manifest JSON | JSON read-back preserves canonical Manifest content and retained source SHA. | Checked-in template E2E |
| Planning adapter | <code>adapt_manifest_for_scientific_planning</code> receives the owner-intake source type and exact source SHA/evidence locators. | Checked-in template E2E |
| ModelRecipe Planner | Handoff can be inspected, but absent construction/decision evidence keeps the result blocked or decision-required; compile success never means READY. | Checked-in template E2E |
| Structure Inventory / Selection | Inventory and Selection records validate; scope selection explicitly does not grant scientific approval. | Checked-in template E2E |
| Profile handoff | Profile data retains Profile provenance and is not copied into owner Intake claims. | Profile-only test + checked-in E2E |

## 8. Generic second-pack acceptance — integration dependency

Synthetic pack: <code>tests/fixtures/intake_generalization/synthetic_scalar_grid/</code>.

The pack defines only <code>task.*</code>, <code>grid.*</code>, <code>execution.*</code> and <code>outputs.*</code> metadata. Its TOML includes synthetic labels and arbitrary placeholder values only. Its separate Profile provides one deliberately conflicting Profile label and one Profile-only tag. The test asserts:
- the generic compiler accepts this pack without CORR fields;
- the result is the existing <code>CompilationResult</code> / Project Manifest contract, not a second Manifest;
- owner claims/evidence carry the owner Intake SHA and line locators;
- the same-field disagreement remains a conflict;
- the Profile-only tag does not become an owner Claim;
- an omitted review note remains pending, while a separate planning-stage required field becomes a stage blocker;
- no chemistry/system/WP/Resolver assumptions leak into generic core source.

Planned imports are pinned to the child issue ownership:
- #129: <code>pipeline_contracts.intake.schema.load_schema_pack(path)</code>;
- #130: <code>pipeline_contracts.intake.compiler.compile_intake(intake_path, *, schema_pack=..., profile=None, adapter=None, plan_version=None)</code>.

At the pinned PR #125 candidate these modules are not yet present. The two generic integration tests therefore skip with explicit dependency reasons on that candidate. Once the modules exist, import/export or API-shape mismatches fail the test; they are not converted into silent skips. A coordination note was posted on parent #128 asking #129/#130 to confirm the loader path and Path argument contract. This is not evidence that generic support already works.

## 9. Baseline status and known CI limitation

PR #125 was re-fetched before branching and remains **Draft / open / unmerged**, at the pinned HEAD <code>257d28c55405d08c494027bc9d1a98cf0376368f</code>. Parent #128 remains open. #126 remains open and owns the separate closeout; this QA lane does not edit its test or production files.

Known hosted run on the pinned candidate:
- [Workflow run 1317](https://github.com/Tuzhidingdong/Computation--pipeline/actions/runs/46542708458): **failure** on <code>257d28c55405d08c494027bc9d1a98cf0376368f</code>.
- #126 records 459 passed, 3 skipped, 146 subtests passed and 1 failed.
- The recorded failure is the checked-in-template handoff test's assertion that claims may contain only <code>project_id</code> and <code>intake_schema_version</code>, although the template/catalog also declare the two fixed scoped <code>systems.*.system_id</code> identity fields. #126 is responsible for resolving that exact contract assertion and continuing the handoff through Planner/Inventory/Selection.
- The QA test here asserts the four populated identity fields explicitly and checks their system-scoped contexts/evidence before running the downstream handoff independently. It does not alter the #126 closeout lane or weaken any existing test.
- No green full-suite or local Windows acceptance is claimed by this matrix.



### Scope issue found by this QA lane

The catalog currently labels the root identity field <code>systems.Cu-20.system_id</code> with both <code>system_id</code> and <code>model_id</code> scope dimensions, although the canonical path has no model segment. The current CORR compiler's path parser derives <code>model_id="system_id"</code> from the third path segment, producing an incorrect extra scope value on that Claim. The QA test deliberately requires the correct context <code>{"system_id":"Cu-20"}</code>; this assertion remains an explicit compatibility blocker until the catalog/adapter mapping is corrected by the owning implementation lane. It is not normalized away in this acceptance fixture.

## 10. Safety / non-goals

No generic or CORR production code is modified here. No scientific facts, object schemas, system geometry, atom graphs, charges, spin states or run settings are created. No source SHA or historical record ID is rewritten. No Builder, Calculator, xTB, MACE, CP2K, DFT, HPC or Slurm work is run. No Approval or Freeze is performed. PR #125 and the PR #66 historical resolver remain untouched and unmerged.
