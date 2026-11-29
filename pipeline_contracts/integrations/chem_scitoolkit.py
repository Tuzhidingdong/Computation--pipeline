"""Pinned chem-scitoolkit PR #1 adapter for local finite-system CP2K input preparation."""
from __future__ import annotations

import importlib
import importlib.metadata
import inspect
from pathlib import Path
import subprocess
import sys
from typing import Any

EXPECTED_CHEM_SCI_TOOLKIT_COMMIT = "fcdb0405b0336a50bab46947039a700505a2a00a"
EXPECTED_REPOSITORY = "Tuzhidingdong/chem-scitoolkit"


class ChemSciToolkitIntegrationUnavailable(RuntimeError):
    code = "CHEM_SCI_TOOLKIT_API_UNAVAILABLE"


def _git(checkout: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(checkout), *args],
        check=True, capture_output=True, text=True, timeout=15,
    )
    return result.stdout.strip()


def build_chem_scitoolkit_integration(source_root: str | Path) -> dict[str, Any]:
    """Load only the exact reviewed PR #1 source tree; never launch CP2K or a scheduler."""
    checkout = Path(source_root).expanduser().resolve(strict=True)
    builder_file = checkout / "my_sci_toolkit" / "simulation" / "cp2k" / "builder.py"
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

    package_root = checkout / "my_sci_toolkit"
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
        builder_module = importlib.import_module("my_sci_toolkit.simulation.cp2k.builder")
        workflow_module = importlib.import_module("my_sci_toolkit.simulation.cp2k.dft_workflows")
        builder_class = getattr(builder_module, "CP2KInputBuilder")
        validator = getattr(workflow_module, "validate_cp2k_input")
    except (ImportError, AttributeError) as exc:
        raise ChemSciToolkitIntegrationUnavailable(
            f"pinned Builder/linter import failed: {type(exc).__name__}: {exc}"
        ) from exc

    build = getattr(builder_class, "build_finite_system", None)
    if not callable(build) or not callable(validator):
        raise ChemSciToolkitIntegrationUnavailable("pinned Builder/linter is not callable")
    required = {
        "atoms", "cell", "kind_definitions", "total_charge", "multiplicity", "uks",
        "cell_periodicity", "poisson_periodicity", "poisson_solver", "center_coordinates",
        "basis_file_name", "potential_file_name", "xc_functional", "cutoff_ry",
        "rel_cutoff_ry", "run_type", "scf_method", "eps_scf", "max_scf",
    }
    missing = required.difference(inspect.signature(build).parameters)
    if missing:
        raise ChemSciToolkitIntegrationUnavailable(
            "build_finite_system missing public parameters: " + ", ".join(sorted(missing))
        )
    validator_parameters = inspect.signature(validator).parameters
    if "input_path" not in validator_parameters:
        raise ChemSciToolkitIntegrationUnavailable("validate_cp2k_input signature is incompatible")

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
        "builder_origin": str(origins["builder"]),
        "validator_origin": str(origins["validator"]),
        "status": "AVAILABLE",
    }


__all__ = [
    "EXPECTED_CHEM_SCI_TOOLKIT_COMMIT",
    "ChemSciToolkitIntegrationUnavailable",
    "build_chem_scitoolkit_integration",
]
