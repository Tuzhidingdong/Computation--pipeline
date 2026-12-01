"""Pinned chem-scitoolkit public CP2K API adapter for local input preparation."""
from __future__ import annotations

import importlib
import importlib.metadata
import inspect
from pathlib import Path
import subprocess
import sys
from typing import Any

EXPECTED_CHEM_SCI_TOOLKIT_COMMIT = "2f5a65d62529ba1477a185dd6d13c9a233fbdf06"
EXPECTED_REPOSITORY = "Tuzhidingdong/chem-scitoolkit"
CP2K_PUBLIC_API_MODULE = "my_sci_toolkit.simulation.cp2k"


class ChemSciToolkitIntegrationUnavailable(RuntimeError):
    code = "CHEM_SCI_TOOLKIT_API_UNAVAILABLE"


def _git(checkout: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(checkout), *args],
        check=True, capture_output=True, text=True, timeout=15,
    )
    return result.stdout.strip()


def _require_named_parameters(function: Any, required: set[str], label: str) -> None:
    try:
        parameters = inspect.signature(function).parameters
    except (TypeError, ValueError) as exc:
        raise ChemSciToolkitIntegrationUnavailable(
            f"{label} has no inspectable public signature"
        ) from exc
    missing = required.difference(parameters)
    if missing:
        raise ChemSciToolkitIntegrationUnavailable(
            f"{label} missing public parameters: " + ", ".join(sorted(missing))
        )


def build_chem_scitoolkit_integration(source_root: str | Path) -> dict[str, Any]:
    """Load only the exact reviewed runtime pin via its public CP2K package API."""
    checkout = Path(source_root).expanduser().resolve(strict=True)
    package_root = checkout / "my_sci_toolkit"
    builder_file = package_root / "simulation" / "cp2k" / "builder.py"
    if not builder_file.is_file():
        raise ChemSciToolkitIntegrationUnavailable(
            "source_root must be a chem-scitoolkit repository root containing my_sci_toolkit"
        )
    try:
        actual = _git(checkout, "rev-parse", "HEAD").lower()
        dirty = _git(checkout, "status", "--porcelain")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ChemSciToolkitIntegrationUnavailable(
            f"cannot verify chem-scitoolkit checkout: {type(exc).__name__}"
        ) from exc
    if actual != EXPECTED_CHEM_SCI_TOOLKIT_COMMIT:
        raise ChemSciToolkitIntegrationUnavailable(
            f"chem-scitoolkit revision mismatch: expected {EXPECTED_CHEM_SCI_TOOLKIT_COMMIT}, got {actual}"
        )
    if dirty:
        raise ChemSciToolkitIntegrationUnavailable("chem-scitoolkit checkout is dirty")

    cached = sys.modules.get("my_sci_toolkit")
    if cached is not None:
        origin = getattr(cached, "__file__", None)
        if not origin or not Path(origin).resolve().is_relative_to(package_root.resolve()):
            raise ChemSciToolkitIntegrationUnavailable(
                f"my_sci_toolkit already imported from another checkout: {origin or 'unknown'}"
            )
    if str(checkout) not in sys.path:
        sys.path.insert(0, str(checkout))
    importlib.invalidate_caches()
    try:
        cp2k_module = importlib.import_module(CP2K_PUBLIC_API_MODULE)
        builder_class = getattr(cp2k_module, "CP2KInputBuilder")
        validator = getattr(cp2k_module, "validate_cp2k_input")
    except (ImportError, AttributeError) as exc:
        raise ChemSciToolkitIntegrationUnavailable(
            f"pinned public CP2K Builder/linter import failed: {type(exc).__name__}: {exc}"
        ) from exc

    if not callable(builder_class) or not callable(validator):
        raise ChemSciToolkitIntegrationUnavailable("pinned public CP2K Builder/linter is not callable")
    module_origin = Path(getattr(cp2k_module, "__file__", "")).resolve()
    if not module_origin.is_file() or not module_origin.is_relative_to(package_root.resolve()):
        raise ChemSciToolkitIntegrationUnavailable(
            "CP2K public API module was imported from outside the pinned checkout"
        )

    constructor_required = {
        "project_name", "run_type", "functional", "cutoff_ry",
        "rel_cutoff_ry", "ot_method", "periodic",
    }
    _require_named_parameters(builder_class, constructor_required, "CP2KInputBuilder.__init__")
    build = getattr(builder_class, "build_finite_system", None)
    if not callable(build):
        raise ChemSciToolkitIntegrationUnavailable(
            "pinned CP2KInputBuilder.build_finite_system is not callable"
        )
    build_required = {
        "atoms", "cell", "kind_definitions", "total_charge", "multiplicity", "uks",
        "cell_periodicity", "poisson_periodicity", "poisson_solver", "center_coordinates",
        "basis_file_name", "potential_file_name", "xc_functional", "cutoff_ry",
        "rel_cutoff_ry", "run_type", "scf_method", "eps_scf", "max_scf",
    }
    _require_named_parameters(build, build_required, "CP2KInputBuilder.build_finite_system")
    _require_named_parameters(
        validator, {"input_path", "base_dir"}, "validate_cp2k_input(input_path, base_dir=...)"
    )

    origins = {
        "builder": Path(inspect.getsourcefile(builder_class)).resolve(),
        "validator": Path(inspect.getsourcefile(validator)).resolve(),
    }
    if any(not origin.is_relative_to(checkout) for origin in origins.values()):
        raise ChemSciToolkitIntegrationUnavailable("Builder/linter imported from outside pinned checkout")
    try:
        version = importlib.metadata.version("chem-scitoolkit")
    except importlib.metadata.PackageNotFoundError:
        version = "source@" + actual[:12]
    return {
        "builder_class": builder_class,
        "validator": validator,
        "library_version": version,
        "api_repository": EXPECTED_REPOSITORY,
        "api_commit": actual,
        "api_module": CP2K_PUBLIC_API_MODULE,
        "api_module_origin": str(module_origin),
        "builder_origin": str(origins["builder"]),
        "validator_origin": str(origins["validator"]),
        "status": "AVAILABLE",
    }


__all__ = [
    "EXPECTED_CHEM_SCI_TOOLKIT_COMMIT",
    "ChemSciToolkitIntegrationUnavailable",
    "build_chem_scitoolkit_integration",
]
