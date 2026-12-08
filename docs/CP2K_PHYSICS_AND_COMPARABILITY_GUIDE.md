# CP2K Physics Rules and Cross-Task Energy Comparability

## Purpose and scope

This guide defines a planning/validation contract for CP2K calculations whose total energies will be combined into an adsorption energy, a transition-state barrier, a solvation energy, or a ZPE/Gibbs-corrected thermochemical quantity. It separates **group-locked scientific choices** from **target-adaptive execution choices**. The module is intentionally advisory and read-only: it does not rewrite an input deck, choose charge/multiplicity, invent a physical state, or submit an HPC job.

The machine-readable source of truth is `pipeline_contracts/scientific_planning/dft_profiles/cp2k_physics_hpc_rules.json`; the pure Python API is `pipeline_contracts/cp2k_comparability.py`.

## 1. System classification and starting points

`classify_cp2k_system(system_spec)` returns a `system_type`, evidence, and a suggested SCF/electrostatic starting profile. Explicit metadata takes precedence. A metal-bearing finite target is not automatically called a metal cluster unless finite-cluster geometry evidence is present; otherwise, when structure, periodicity, metal character or spin metadata is insufficient, it returns `UNRESOLVED` instead of guessing.

| System type | Default SCF starting point | Electrostatics starting point |
|---|---|---|
| `isolated_molecule_closed_shell` | Direct `&SCF / &OT`; no smearing | 0D boundary, e.g. MT/WAVELET/MULTIPOLE, Gamma-only |
| `isolated_molecule_open_shell` | Spin-polarized treatment; DIAGONALIZATION starting point | 0D boundary; explicitly declare spin/multiplicity |
| `isolated_cluster_metal` | DIAGONALIZATION + explicit Fermi-Dirac SMEAR | 0D boundary; converge cell against density extent |
| `periodic_slab_metal` | DIAGONALIZATION + explicit Fermi-Dirac SMEAR | 2D periodicity, declared surface-normal solver/dipole convention, converged in-plane mesh |
| `periodic_bulk_insulator` | OT starting point if the gap/state is well behaved | 3D periodic Poisson and converged 3D k mesh |
| `periodic_bulk_metal` | DIAGONALIZATION + explicit Fermi-Dirac SMEAR | 3D periodic Poisson and converged 3D k mesh |

These are starting recommendations, not guarantees. The selected spin state, charge, magnetic order, functional, dispersion model, basis and potential remain explicit scientific decisions. In particular, lock the **spin-treatment protocol** across a group; do not incorrectly force every fragment to have the same species-specific multiplicity or magnetic moment.

### OT versus DIAGONALIZATION is a scientific choice

For a small, isolated, well-behaved closed-shell molecule, direct `&SCF / &OT` is a reasonable default. CP2K documents OT as efficient for well-behaved systems but sensitive to preconditioning, and its direct OT route does not provide the usual advanced smearing/density-mixing path for metallic SCF. CP2K also distinguishes direct `&SCF%OT` from `&SCF%DIAGONALIZATION%OT`; those are not interchangeable outer-SCF algorithms.

**Group rule:** once an `adsorption_cycle` or `transition_state_pathway` contains a metal or open-shell member, default the *entire group*, including a closed-shell gas-phase reference such as H2CCO, to one `DIAGONALIZATION + SMEAR` convention. Do not silently calculate the isolated molecule with direct OT and the Cu13/adsorbed complex with DIAGONALIZATION. Use one smearing method and one electronic temperature across group members. If a user deliberately requests a controlled OT acceleration, mark it as such and require a frozen-geometry single-point equivalence check against the conventional diagonalization/smearing reference before accepting the accelerated path.

## 2. Two parameter classes

### Group-locked scientific fields

Every member of a cross-task energy group must explicitly declare the same:

- XC functional and dispersion model/damping convention.
- Element-wise basis and pseudopotential choice. Different elements naturally use different basis/potential labels; the contract compares the selected value for each element wherever that element occurs in multiple group members.
- `CUTOFF`, `REL_CUTOFF`, `NGRIDS`, `EPS_DEFAULT` and `EPS_SCF`.
- SCF route, smearing enabled flag/distribution/electronic temperature, spin-treatment protocol, and the exact reported energy quantity/convention (for example, total-energy versus free-energy reporting).
- Electrostatic periodicity, `PSOLVER`, and dipole correction convention.
- For periodic comparisons, the supercell lattice and k-point mesh/centering.
- Group-specific TS, SCCS or vibrational/thermochemistry parameters below.

Missing a required parameter is not interpreted as “same as CP2K default”; it is an incomplete contract. The actual convergence thresholds must be scientifically adequate for the requested property. Equality of thresholds does not itself prove convergence.

### Target-adaptive execution fields

These may differ between targets without changing the declared electronic-structure model, provided the numerical result is converged and the resulting energy quantity remains consistently defined:

- MPI ranks, nodes, memory per rank and memory ratio.
- Preconditioner, density-mixing parameters, initial guess/restart strategy and iteration budget. An iteration budget is not permission to accept an unconverged result.
- A compact isolated-system box length, when using a finite-system Poisson solver, provided its density-boundary criterion is met.
- SCCS numerical `MIXING` and `MAX_ITER` controls, provided the polarization-density cycle is converged to the locked `EPS_SCCS`/`EPS_SCF` thresholds.

Do not reclassify an energy-sensitive method change as an HPC tuning parameter. Changing functional, dispersion, basis/potential, cutoff/grid, SCF/occupation treatment, spin protocol, boundary condition, dipole convention or periodic k mesh is not “just resource tuning”.

### MT/WAVELET finite-box criterion

For isolated targets using `PSOLVER MT` or `WAVELET`, the compact box can be chosen independently per target, but must satisfy

\[
L \ge \max\left(12.0\ \text{Å},\;2D_{\mathrm{eff}}+\mathrm{margin}\right),
\]

where `D_eff` is the effective **electronic-density extent**, not merely the nuclear-coordinate span. The ruleset uses a default 6 Å margin; a project may declare another defensible margin. The test is applied in every relevant box direction. This is a conservative planning guard, not a substitute for checking density decay, MT image decoupling and total-energy convergence. CP2K warns that MT can give seriously wrong results if the cell does not contain the density sufficiently; WAVELET instead requires the density to decay to zero at the non-periodic cell faces.

## 3. Five comparison-group contracts

### `adsorption_cycle`

Required roles: `substrate`, `gas_adsorbate`, `adsorbed_complex` (aliases such as `Cu13`, `adsorbate_gas` and `complex` are normalized). The energy cycle is

\[
E_{\mathrm{ads}}=E_{\mathrm{substrate+adsorbate}}-E_{\mathrm{substrate}}-E_{\mathrm{gas\ adsorbate}}.
\]

Use the same electronic/grid/boundary/SCF/occupation/energy convention for each member. For metal/open-shell groups, uniform DIAGONALIZATION+SMEAR applies also to the gas-phase molecule. Species-specific charge, multiplicity and element sets may differ; the common treatment and each common element's basis/potential must not.

### `transition_state_pathway`

Required roles: `initial_state` (IS), `final_state` (FS), one declared `path_method` (CI-NEB or DIMER), and the resulting `transition_state` (TS). Lock the same XC/dispersion, element-wise basis/potential, numerical grid, SCF/spin/smearing, boundary, supercell and k mesh across endpoints, path replicas and TS. Lock algorithm-specific `path_parameters` across replicas. For CI-NEB, explicitly lock image count, spring convention and endpoint constraints; do not impose NEB-only fields on DIMER, whose own controls are recorded in `path_parameters`. Validate the TS stationary point and its vibrational signature; the highest-energy NEB image alone is not proof of a first-order saddle.

### `implicit_solvation`

Required roles: `gas_reference` and `solvated_target`. The gas reference has `sccs.enabled=false`; the solvated target has `sccs.enabled=true`. This activation switch is an intentional role-specific difference. All underlying electronic-structure fields, including reference electronic-energy definition, remain locked. For every solvated member explicitly lock relative permittivity/dielectric, SCCS method, `ALPHA`, `BETA`, `GAMMA`, `DELTA_RHO`, derivative method, core-fill convention and `CORE_FILL_SPREAD`. Also lock SCCS polarization convergence (`EPS_SCCS`, `EPS_SCF`) and declare the method-specific subsection parameters and per-kind core-fill overrides; use an explicit empty mapping when no overrides are present. This covers, for example, `SAA_ANDREUSSI` cavity controls such as `RHO_MIN`, `RHO_MAX`, `F0` and `R_SOLV`. Do not rely on an implicit solvent default. `ALPHA`, `BETA` and `GAMMA` have physical energy contributions and are not harmless numerical tuning knobs. SCCS `MIXING` and `MAX_ITER` may adapt per target only if the locked convergence thresholds are actually met.

### `thermochemistry_vib`

Required roles: `optimized_structure`, `vibrational_analysis` and `electronic_reference`. Lock finite-difference displacement (`DX`, stored in one canonical length unit), temperature, pressure/standard-state convention, frozen-atom *policy*, reference electronic-energy method and reference-geometry policy. Atom indices may differ between systems, but the physical freezing policy must be the same and documented. ZPE/Gibbs terms must be combined with the electronic energy for the exact optimized geometry and declared energy level. State whether the result uses harmonic/RRHO assumptions and how low-frequency modes are treated. CP2K's vibrational-analysis documentation notes that finite differences require tight SCF convergence and a stationary minimum/TS; thermochemistry is model-dependent, especially for very low frequencies/flexible systems.

### `standalone_single_target`

One independent target, with no cross-task energy-difference constraint. Per-system classification, convergence and execution validation still apply. Multiple targets should not be hidden inside one standalone contract; create one contract per independent target or choose an explicit cross-task group.

## 4. API

```python
from pipeline_contracts.cp2k_comparability import (
    classify_cp2k_system,
    resolve_comparison_group_policy,
    check_group_comparability,
)

classification = classify_cp2k_system({
    "system_kind": "finite_cluster",
    "elements": ["Cu"],
    "atom_count": 13,
    "periodic": False,
    "is_metal": True,
})

contract = resolve_comparison_group_policy(
    "adsorption_cycle",
    target_specs=[
        {"target_id": "Cu13", "role": "substrate", "system_type": "isolated_cluster_metal"},
        {"target_id": "H2CCO", "role": "gas_adsorbate", "system_type": "isolated_molecule_closed_shell"},
        {"target_id": "Cu13-H2CCO", "role": "adsorbed_complex", "system_type": "isolated_cluster_metal"},
    ],
    group_id="adsorption-Cu13-H2CCO",
)
report = check_group_comparability(contract, complete_target_specs)
assert report["status"] in {
    "PASS", "SCIENTIFIC_TRADEOFF_CONFLICT", "LOCKED_FIELD_MISMATCH"
}
```

`ComparisonGroupContract` exposes `group_locked_fields` and `target_adaptive_fields`; `to_dict()` returns a serialization-friendly snapshot. `check_group_comparability` does not change the specs. The report contains:

- `status`: `PASS`, `SCIENTIFIC_TRADEOFF_CONFLICT` or `LOCKED_FIELD_MISMATCH`.
- `conflicts`: missing required roles/fields, locked-value mismatches and role-specific switch violations.
- `scientific_tradeoffs`: SCF/occupation/metal-group decisions and finite-box convergence-bound violations.
- `validation_requirements`: e.g. the controlled-OT single-point equivalence receipt.
- `recommendations`, `group_locked_fields` and `target_adaptive_fields`.

A `SCIENTIFIC_TRADEOFF_CONFLICT` takes precedence when at least one scientific trade-off remains unresolved; otherwise a literal or missing locked-field issue returns `LOCKED_FIELD_MISMATCH`. A clean complete group returns `PASS`. `PASS` means the contract data is internally comparable; it does not certify that CP2K converged or that the selected model is physically correct.

## 5. Canonical target-spec fields

Prefer dotted nested dictionaries. The module also accepts common short aliases, but production callers should persist explicit canonical paths.

```json
{
  "target_id": "target-id",
  "role": "substrate",
  "system_type": "isolated_cluster_metal",
  "xc": {"functional": "PBE"},
  "dispersion": {"model": "D3(BJ)"},
  "basis": {"by_element": {"Cu": "DZVP-MOLOPT-SR-GTH"}},
  "potential": {"by_element": {"Cu": "GTH-PBE-q11"}},
  "numerics": {
    "cutoff_ry": 600,
    "rel_cutoff_ry": 60,
    "ngrids": 5,
    "eps_default": 1e-12
  },
  "scf": {
    "method": "DIAGONALIZATION",
    "eps_scf": 1e-7,
    "smearing": {"enabled": true, "method": "FERMI_DIRAC", "temperature_k": 300}
  },
  "electronic_state": {"spin_treatment": "UKS"},
  "energy": {"quantity": "ELECTRONIC_TOTAL_ENERGY"},
  "electrostatics": {
    "periodic": "NONE", "psolver": "MT", "dipole_correction": "OFF"
  },
  "kpoints": {"mesh": [1, 1, 1]},
  "cell": {
    "box_lengths_angstrom": [20, 20, 20],
    "effective_diameter_angstrom": 6,
    "vacuum_margin_angstrom": 6
  },
  "resources": {"mpi_ranks": 32, "nodes": 1, "memory_per_rank_mb": 4000}
}
```

The per-element mapping must declare the basis and pseudopotential for the elements actually present in each target. Across different fragments the mapping keys need not be identical; the same element must resolve to the same choice wherever it occurs.

## 6. CP2K/HPC practice notes

1. Separate physical choices from performance settings. Preserve immutable input and record the exact CP2K version, basis/potential resource identities, input SHA and execution environment through the existing Pipeline/HPC provenance path.
2. Converge `CUTOFF`, `REL_CUTOFF`, multigrid setup, SCF tolerance, k mesh and smearing against the property of interest. Reuse the converged values group-wide; do not lower precision for a difficult target only.
3. For metals, compare the same reported energy functional (free energy, entropy correction or extrapolated quantity) and document occupation/smearing choices. A smaller iteration count is not evidence of equivalent physics.
4. A restart/initial guess, MPI layout, node count or memory change may be target-specific. Confirm final total energies, forces, electron count and magnetic moments are invariant within the declared tolerance.
5. For vibrational analysis, converge the underlying geometry and electronic energy more tightly than a routine exploratory SCF. Store DX plus its unit, the finite-difference stencil if applicable, temperature, pressure, frozen-atom policy, and the exact energy-reference identity.
6. Never let a parser PASS be interpreted as an energy-comparability PASS, SCF convergence PASS, geometry convergence PASS or scientific approval.

## 7. Cross-system non-periodic box alignment

For a series of structures that must share an equivalent real-space grid, call
`harmonize_series_box(structures, poisson_solver="WAVELET", padding_angstrom=16.0)`.
It uses the largest per-structure Cartesian span and returns one even-integer cubic
length for the complete series. The helper is geometric policy only: callers
remain responsible for applying the returned length to each deck and recording
the shared box in the calculation provenance. WAVELET uses span plus padding;
MT uses twice span plus padding, matching the single-structure non-periodic
box policy.

## 8. References

- CP2K OT overview and practical limitations: <https://manual.cp2k.org/trunk/methods/dft/orbital_transformation.html>
- CP2K electrostatics and Poisson solver domains: <https://manual.cp2k.org/trunk/methods/dft/electrostatics/index.html>
- CP2K `&SCCS` parameters (including core-fill and convergence settings): <https://manual.cp2k.org/trunk/CP2K_INPUT/FORCE_EVAL/DFT/SCCS.html>
- CP2K `&SCCS / &SAA_ANDREUSSI` cavity parameters: <https://manual.cp2k.org/trunk/CP2K_INPUT/FORCE_EVAL/DFT/SCCS/SAA_ANDREUSSI.html>
- CP2K `&VIBRATIONAL_ANALYSIS` parameters: <https://manual.cp2k.org/trunk/CP2K_INPUT/VIBRATIONAL_ANALYSIS.html>
- CP2K `&POISSON` input reference: <https://manual.cp2k.org/trunk/CP2K_INPUT/FORCE_EVAL/DFT/POISSON.html>

The linked manual describes CP2K input behavior. Project-specific comparability locks and the compact-box inequality above are explicit Pipeline policy layered on top of that documentation.
