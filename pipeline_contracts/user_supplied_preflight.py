"""Read-only environment diagnostics for the USER_SUPPLIED CP2K hot path.

This preflight checks local prerequisites and the selected remote CP2K runtime.
It never imports a user package, registers Data_analysis Artifacts, creates a
Workflow, or submits a calculation. Scientific/input validation remains the
separate `user-supplied validate` step.
"""
from __future__ import annotations

import importlib
import importlib.metadata
import shutil
import sys
from pathlib import Path
from typing import Any


def diagnose_user_supplied_runtime(
    runtime_config_path: str | Path,
    *,
    backend_id: str,
    resource_profile: str,
    cp2k_version: str,
    data_analysis_source_root: str | Path | None = None,
    data_analysis_project_root: str | Path | None = None,
    command_runner: Any | None = None,
) -> dict[str, Any]:
    """Return actionable, categorized diagnostics without submitting work."""
    checks: list[dict[str, str]] = []

    def add(
        check_id: str,
        status: str,
        message: str,
        remediation: str = "",
    ) -> None:
        checks.append({
            "id": check_id,
            "category": "LOCAL_PREREQUISITE",
            "status": status,
            "message": str(message),
            "remediation": str(remediation),
        })

    def path_value(value: Any) -> Path | None:
        if value is None or not str(value).strip():
            return None
        return Path(str(value)).expanduser()

    config_path = Path(runtime_config_path).expanduser()
    if config_path.is_symlink():
        add(
            "runtime_config",
            "BLOCKED",
            "runtime config must not be a symlink",
            "Use a regular local .pipeline/runtime.local.json file.",
        )
        config = None
    else:
        try:
            from .runtime_config import load_runtime_config

            config = load_runtime_config(config_path)
            add(
                "runtime_config",
                "PASS",
                "runtime.local.json exists and its schema/paths are readable",
            )
        except Exception as exc:
            config = None
            add(
                "runtime_config",
                "BLOCKED",
                f"{type(exc).__name__}: {exc}",
                "Create .pipeline/runtime.local.json from .pipeline/runtime.local.example.json and fill in the real local paths; keep it out of Git.",
            )

    if config is None:
        return _report(checks)

    config["execution"] = {
        "backend": str(backend_id),
        "resources": {"profile": str(resource_profile)},
    }

    # The USER_SUPPLIED real executor reads structures through ASE.
    try:
        importlib.import_module("ase")
        add("ase", "PASS", "ASE is importable in the active Python environment")
    except Exception as exc:
        add(
            "ase",
            "BLOCKED",
            f"ASE is unavailable: {type(exc).__name__}: {exc}",
            "Activate the Pipeline Python environment and install the project's pinned requirements.",
        )

    # Check the same chem-scitoolkit validators used by validate/run, not Builder APIs.
    cst_cfg = dict(config.get("chem_scitoolkit") or {})
    cst_root = path_value(cst_cfg.get("source_root"))
    workflows = None
    if cst_root is None:
        add(
            "chem_scitoolkit",
            "BLOCKED",
            "chem_scitoolkit.source_root is not configured",
            "Set chem_scitoolkit.source_root to the local chem-scitoolkit checkout in runtime.local.json.",
        )
    elif not cst_root.is_dir():
        add(
            "chem_scitoolkit",
            "BLOCKED",
            f"chem_scitoolkit checkout does not exist: {cst_root}",
            "Point chem_scitoolkit.source_root to the checkout root containing my_sci_toolkit/ or src/my_sci_toolkit/.",
        )
    else:
        for candidate in (cst_root, cst_root / "src"):
            if candidate.is_dir() and str(candidate) not in sys.path:
                sys.path.insert(0, str(candidate))
        try:
            workflows = importlib.import_module("my_sci_toolkit.simulation.cp2k.dft_workflows")
            missing = [
                name for name in ("validate_cp2k_input", "validate_cp2k_output")
                if not callable(getattr(workflows, name, None))
            ]
            if missing:
                raise AttributeError("missing callable(s): " + ", ".join(missing))
            version = importlib.metadata.version("chem-scitoolkit")
            if not version or version.lower() == "unknown":
                raise importlib.metadata.PackageNotFoundError("chem-scitoolkit version metadata is unavailable")
            add(
                "chem_scitoolkit",
                "PASS",
                f"chem-scitoolkit CP2K input/output validators are importable (version {version})",
            )
        except Exception as exc:
            workflows = None
            add(
                "chem_scitoolkit",
                "BLOCKED",
                f"chem-scitoolkit CP2K validators unavailable: {type(exc).__name__}: {exc}",
                "Install/expose the project's pinned chem-scitoolkit checkout and confirm validate_cp2k_input/validate_cp2k_output are present.",
            )

    cp2klint = shutil.which("cp2klint")
    if cp2klint and Path(cp2klint).is_file():
        add("cp2klint", "PASS", f"cp2klint is available: {Path(cp2klint).resolve()}")
    else:
        add(
            "cp2klint",
            "BLOCKED",
            "cp2klint was not found on the local PATH",
            "Install the existing cp2k-input-tools validator in this Python environment and ensure cp2klint (or cp2klint.exe) is on PATH.",
        )

    # Validate the pinned Data_analysis checkout and public Artifact API without writing.
    data_cfg = dict(config.get("data_analysis") or {})
    da_source = path_value(data_analysis_source_root) or path_value(data_cfg.get("source_root"))
    da_project = path_value(data_analysis_project_root) or path_value(data_cfg.get("project_root"))
    if da_source is None or not da_source.is_dir():
        add(
            "data_analysis_checkout",
            "BLOCKED",
            "Data_analysis source checkout is not configured or does not exist",
            "Set data_analysis.source_root (or --data-analysis-source-root) to the clean, pinned Data_analysis PR #11 checkout.",
        )
    if da_project is None or not da_project.is_dir():
        add(
            "data_analysis_project",
            "BLOCKED",
            "Data_analysis project workspace is not configured or does not exist",
            "Set data_analysis.project_root (or --data-analysis-project-root) to the existing local Data_analysis project directory.",
        )
    if da_source is not None and da_source.is_dir() and da_project is not None and da_project.is_dir():
        try:
            from .integrations.data_analysis import build_data_analysis_integration

            integration = build_data_analysis_integration(
                project_root=da_project,
                run_root=da_project,
                source_root=da_source,
                data_analysis_project_root=da_project,
            )
            info = integration["data_analysis_integration"]
            add(
                "data_analysis_api",
                "PASS",
                "pinned Data_analysis Artifact API is importable and verified at "
                + str(info.get("api_commit")),
            )
        except Exception as exc:
            add(
                "data_analysis_api",
                "BLOCKED",
                f"{type(exc).__name__}: {exc}",
                "Use the clean Data_analysis checkout at the exact commit required by pipeline_contracts.integrations.data_analysis; verify its src/data_analysis API and keep the checkout unmodified.",
            )

    # The real executor stages the configured local BASIS/POTENTIAL files and
    # requires both to exist even when the user's package carries its own closure.
    input_cfg = dict(config.get("input_files") or {})
    basis_path = path_value(input_cfg.get("basis"))
    potential_path = path_value(input_cfg.get("potential"))
    for check_id, item in (("local_basis", basis_path), ("local_potential", potential_path)):
        if item is None or not item.is_file() or item.is_symlink():
            add(
                check_id,
                "BLOCKED",
                f"runtime input_files.{ 'basis' if check_id == 'local_basis' else 'potential' } is missing, not a regular file, or is a symlink",
                "Set the corresponding input_files path to the existing local CP2K basis/pseudopotential file required by the real executor.",
            )
        else:
            add(check_id, "PASS", f"configured file exists: {item.resolve()}")

    # Validate the selected backend/profile and local Skill/SSH paths.
    backend_config = None
    resources = None
    try:
        from .runtime_config import validate_runtime_for_backend

        backend_config, resources = validate_runtime_for_backend(
            config, str(backend_id), str(resource_profile),
        )
        add(
            "backend_config",
            "PASS",
            f"HPC backend {backend_id!r} and resource profile {resource_profile!r} satisfy the local runtime contract",
        )
    except Exception as exc:
        add(
            "backend_config",
            "BLOCKED",
            f"{type(exc).__name__}: {exc}",
            "Fill every required hpc_backends/resource_profiles field in runtime.local.json; do not use an inferred backend or resource profile.",
        )

    if backend_config is not None:
        for key, label in (("ssh_executable", "SSH"), ("scp_executable", "SCP")):
            raw = str(backend_config.get(key) or "")
            resolved = shutil.which(raw) if raw else None
            if not resolved and raw and Path(raw).is_file():
                resolved = str(Path(raw).resolve())
            if resolved:
                add(f"{label.lower()}_executable", "PASS", f"{label} executable is available: {resolved}")
            else:
                add(
                    f"{label.lower()}_executable",
                    "BLOCKED",
                    f"configured {label} executable cannot be found: {raw or '(empty)'}",
                    f"Set hpc_backends.{backend_id}.{key} to an existing executable or a command on PATH.",
                )

    # The backend adapter's preflight is read-only: SSH checks the selected module,
    # Slurm commands and target CP2K --version; it does not stage inputs or submit jobs.
    active_root = path_value(config.get("active_project_root")) or da_project
    if active_root is None or not active_root.is_dir():
        add(
            "active_project_root",
            "BLOCKED",
            "active_project_root is missing or is not an existing directory",
            "Set active_project_root to the local project workspace used by the selected HPC Skill.",
        )
    else:
        add("active_project_root", "PASS", f"local active project root exists: {active_root.resolve()}")

    remote_prerequisites_ready = (
        backend_config is not None
        and resources is not None
        and active_root is not None
        and active_root.is_dir()
        and basis_path is not None and basis_path.is_file() and not basis_path.is_symlink()
        and potential_path is not None and potential_path.is_file() and not potential_path.is_symlink()
        and bool(str(cp2k_version).strip())
        and all(item.get("status") == "PASS" for item in checks
                if item.get("id") in {"ssh_executable", "scp_executable"})
    )
    if not str(cp2k_version).strip():
        add(
            "target_cp2k_runtime",
            "BLOCKED",
            "target CP2K version must be supplied explicitly",
            "Pass --cp2k-version using the exact version expected on the selected HPC module.",
        )
    elif remote_prerequisites_ready:
        try:
            from .hpc_runtime import BeiLongHPCAdapter, UCASHPCAdapter

            backend_config["resource_profile"] = resources
            backend_config["required_cp2k_version"] = str(cp2k_version)
            if basis_path is not None and basis_path.is_file():
                backend_config["basis_file_name"] = basis_path.name
            if potential_path is not None and potential_path.is_file():
                backend_config["potential_file_name"] = potential_path.name
            adapter_cls = BeiLongHPCAdapter if backend_id == "beilong" else UCASHPCAdapter
            adapter = adapter_cls(backend_config, local_project_root=active_root, command_runner=command_runner)
            outcome = adapter.preflight()
            if outcome.ready:
                add(
                    "target_cp2k_runtime",
                    "PASS",
                    f"read-only SSH preflight verified the {backend_id} module, scheduler commands, target CP2K executable and requested version {cp2k_version}",
                )
            else:
                detail = "; ".join(item.message for item in getattr(outcome, "diagnostics", ()))
                add(
                    "target_cp2k_runtime",
                    "BLOCKED",
                    detail or "target HPC/CP2K preflight failed",
                    "Verify VPN/network access, SSH alias/config, remote module name, CP2K executable/version, Slurm commands and Skill paths.",
                )
        except Exception as exc:
            add(
                "target_cp2k_runtime",
                "BLOCKED",
                f"{type(exc).__name__}: {exc}",
                "Verify the selected remote module, CP2K executable/version and existing HPC Skill connection configuration.",
            )
    else:
        add(
            "target_cp2k_runtime",
            "SKIPPED",
            "remote check was not run because a required local/backend prerequisite is blocked",
            "Resolve the listed local/backend prerequisites and rerun preflight.",
        )

    return _report(checks)


def _report(checks: list[dict[str, str]]) -> dict[str, Any]:
    passed = sum(item["status"] == "PASS" for item in checks)
    blocked = sum(item["status"] == "BLOCKED" for item in checks)
    skipped = sum(item["status"] == "SKIPPED" for item in checks)
    ready = bool(checks) and blocked == 0 and skipped == 0
    return {
        "schema_version": "1.0.0",
        "source_kind": "USER_SUPPLIED",
        "status": "READY_FOR_VALIDATE" if ready else "BLOCKED",
        "submission_performed": False,
        "execution_authorization_created": False,
        "input_content_validation": {
            "status": "NOT_RUN",
            "category": "INPUT_CONTENT",
            "message": "This command checks environment prerequisites only. Run user-supplied validate to inspect CP2K syntax, dependency closure, preview markers, structure/deck consistency and target parser evidence.",
        },
        "summary": {"passed": passed, "blocked": blocked, "skipped": skipped},
        "checks": checks,
        "next_step": (
            "Import the user's unchanged structure/deck package, then run user-supplied validate."
            if ready else
            "Resolve every BLOCKED/SKIPPED local prerequisite and rerun this read-only preflight. No scientific/input-content validity is asserted."
        ),
    }


__all__ = ["diagnose_user_supplied_runtime"]
