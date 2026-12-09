# CP2K Runtime Health Watchdog and Fail-Fast Remediation

Status: generic deterministic runtime policy. Inspection is read-only; the planner
does not authorize parameter changes, scheduler operations or execution.

## Scope and contract

pipeline_contracts/cp2k_runtime_watchdog.py inspects CP2K stdout for common numerical
and convergence pathologies and emits JSON-serializable health and audit records. It
contains no material, molecule, composition, project, job-name or cluster hardcoding.
It does not poll Slurm, write an input deck, call scancel, register Artifacts or submit.

CLI:

    python -m pipeline_contracts.cli inspect-cp2k-health --output-file <CP2K_OUTPUT_FILE> [--expected-multiplicity M] [--has-bs] [--job-id JOB_ID] [--attempt-index N] [--max-remediations 2] [--json]

The output is read-only. JSON output contains health_report and remediation_plan.
Evidence is preserved as one-based output line references.

## Detected conditions

| Pathology code | Deterministic trigger | Result |
|---|---|---|
| RSPACE_CHARGE_LEAKAGE | Absolute r-space charge above 0.05 with four consecutive increasing observations, or one observation above 0.5; the aligned energy rise must also exceed 0.5 Ha | ABORT_AND_REMEDIATE |
| SCF_CHARGE_SLOSHING | At least max_slosh_scf_steps SCF iterations in the latest geometry step, with the minimum residual in the last 50 iterations still above 1e-3; a healthy monotonic OT tail is excluded | ABORT_AND_REMEDIATE |
| OT_OUTER_SCF_EXHAUSTED | OT reports "outer SCF loop FAILED to converge" and the final RMS/max gradient is below 1e-4, or energy descends monotonically with observed r-space charge remaining at or below 0.05 | ABORT_AND_REMEDIATE |
| SCF_NUMERICAL_EXPLOSION | NaN, Infinity, Cholesky decomposition failure, or adjacent reported energy jump above 50 Ha | FAILED_TERMINAL / STOP_AND_ESCALATE |
| GEO_OPT_STALL | At least 15 maximum-force / gradient samples remain at or above 0.05 Ha/Bohr with a non-negative linear trend | WARNING |
| SPIN_COLLAPSE_WARNING | After SCF convergence, UKS with declared multiplicity above one has spin-density deviation above 0.5 from multiplicity minus one; a declared BS run with near-zero net spin density is also flagged | WARNING |
| SOFT_WALLTIME_TIMEOUT | CP2K reports exceeded requested execution time / graceful walltime termination | SOFT_TIMEOUT_RESUME (checked before warning-only stall/spin flags) |

A normal output is HEALTHY; a normally terminated output containing PROGRAM ENDED
AT is COMPLETED. Ambiguous or absent measurements are not fabricated and do not
satisfy a pathology threshold.

## Deterministic remediation ladder

plan_cp2k_remediation(report, current_policy, attempt_index=0,
max_auto_remediations=2) returns the action, allow-listed parameter_diff, retry-budget
accounting and RemediationAuditRecord (job_id, pathology code, evidence lines,
attempt index, parameter diff and decision).

| Pathology | Attempt index 0 | Attempt index 1 |
|---|---|---|
| RSPACE_CHARGE_LEAKAGE | OT; PRECONDITIONER FULL_SINGLE_INVERSE; ENERGY_GAP 0.05; LINESEARCH 3PNT; OUTER_SCF MAX_SCF 40 | DIAGONALIZATION; Fermi-Dirac smearing at 300 K; Broyden mixing (ALPHA 0.1, BETA 1.5, NBROYDEN 8) |
| SCF_CHARGE_SLOSHING | DIAGONALIZATION; Broyden (0.1, 1.5, 8); 600 K; ADDED_MOS at least 150; MAX_SCF 300 | DIAGONALIZATION; Broyden (0.05, 1.5, 8); 1000 K; ADDED_MOS at least 200 |
| OT_OUTER_SCF_EXHAUSTED | Keep OT; OUTER_SCF MAX_SCF 50; prefer a verified existing .wfn restart | Keep OT; OUTER_SCF MAX_SCF 80; optionally use LINESEARCH 3PNT and ENERGY_GAP 0.05; prefer a verified existing .wfn restart |

An OT run with tail residual below 1e-4, or with a residual drop of at least one
order of magnitude plus monotonically decreasing SCF energy, is treated as
HEALTHY / CONTINUE_MONITORING even after max_slosh_scf_steps iterations. The
watchdog does not switch that converging OT run to DIAGONALIZATION/Broyden.

For OT_OUTER_SCF_EXHAUSTED the planner emits a separate restart_directive preferring
an existing WFN. The consumer must verify the WFN bytes, SHA-256 and exact parent
Run lineage before binding it. The planner itself does not locate files, bind
Artifacts or authorize execution; when no valid lineage-bound WFN exists, the
consumer must obtain an explicit restart strategy rather than silently restarting
from scratch.

SOFT_WALLTIME_TIMEOUT returns RESUME_FROM_RESTART and consumes_retry_budget=false
when the hard fuse permits. For every pathology, attempt_index >=
max_auto_remediations returns STOP_AND_ESCALATE. The default cap of two is a hard
boundary: callers may lower it but cannot raise it above two. Warnings and numerical
terminal failures do not trigger generic retries.

## Policy application and idempotency

pipeline_contracts.cp2k_input_policy.apply_cp2k_runtime_overrides(deck, overrides)
accepts only an explicit runtime allow-list. It replaces direct keyword values,
upserts OT, DIAGONALIZATION, SMEAR, MIXING and OUTER_SCF sections, rejects ambiguous
duplicate target sections and leaves MULLIKEN / HIRSHFELD population output untouched.
Reapplication with identical overrides produces identical deck text.
apply_cp2k_input_policy(..., runtime_overrides=...) exposes the same behavior within
the existing preparation policy. The existing outer_scf_max_scf allow-list value
updates only OUTER_SCF/MAX_SCF. Generic OT generation defaults this to 50 for
systems with at least 60 atoms or at least two transition-metal atoms, while
respecting an explicit owner value; smaller unqualified systems retain 20.

These functions build a deterministic text candidate only. The normal preparation
route must still register the new exact input Artifact, retain digest lineage, run
technical validation and satisfy existing scientific approval / Owner authorization
before --authorize-submit can be used.

## Agent protocol

Every Agent polling a CP2K job must invoke inspect-cp2k-health against the latest
available output at each polling cycle. On ABORT_AND_REMEDIATE, cancel the original
job through configured native HPC cancellation; route the returned allow-listed
override through official input preparation, validation, authorization and
--authorize-submit. Never hand-edit .inp or invoke sbatch directly.

On SOFT_TIMEOUT_RESUME, verify restart / WFN bytes and SHA-256, bind the Artifact to
the exact parent_run_id and resume with #374 --resume-from-restart. This is a
continuation, not a fresh remediation attempt. Missing restart evidence, mismatched
digest or mismatched parent Run is a hard failure. Warnings, terminal numerical
failures and exhausted retry budgets do not auto-resubmit.

No scheduler state can override a pathology finding, and no health result grants
scientific approval, input approval, backend authorization or submission permission.
