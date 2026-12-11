"""Calculation input backend plugins and explicit deferred-engine declarations."""

from __future__ import annotations

from typing import Any, Mapping

from .cp2k import CP2KCalculationInputBackend, CP2K_REQUIRED_METHOD


class DeclaredOnlyCalculationInputBackend:
    """Visible engine route with no parser/generator implementation yet."""

    def __init__(
        self,
        backend_id: str,
        *,
        input_format: str,
        operations: tuple[str, ...],
        engine_name: str,
        categories: tuple[str, ...],
    ) -> None:
        from ..calculation_input import BackendCapability

        self.capability = BackendCapability(
            backend_id=backend_id,
            backend_version="0.0.0-declared-only",
            input_formats=(input_format,),
            operations=operations,
            capabilities=("declared_only",),
            executable_names=(),
            version_policy="Wave 0 local probe required before implementation",
            metadata={
                "engine_name": engine_name,
                "engine_categories": list(categories),
                "implementation_status": "DECLARED_ONLY",
                "wave": "Wave 1/2 pending Wave 0 local probe",
                "fail_closed_code": "UNSUPPORTED_ENGINE_CAPABILITY",
            },
        )

    def _unsupported(self, operation: str) -> None:
        from ..calculation_input import CalculationInputError

        declared = ", ".join(self.capability.operations)
        raise CalculationInputError(
            f"{self.capability.metadata['engine_name']} input backend is declared but not implemented; "
            f"{operation} is unavailable. Declared task operations: {declared}. "
            "No CP2K fallback is permitted; implement only after the Wave 0 local probe.",
            code="UNSUPPORTED_ENGINE_CAPABILITY",
        )

    def validate_plan(self, plan: Any) -> list[str]:
        operations = [
            str(item.get("operation") or "")
            for item in (getattr(plan, "calculations", ()) or ())
            if isinstance(item, Mapping)
        ]
        unknown = sorted(set(operations) - set(self.capability.operations))
        if unknown:
            self._unsupported("unregistered task operation(s): " + ", ".join(unknown))
        self._unsupported("calculation-input preparation")

    def parse_input(
        self, input_path: Any, *, format_id: str, context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self._unsupported("input parsing")

    def validate_input(
        self, input_path: Any, *, format_id: str,
        parsed: Mapping[str, Any], context: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        self._unsupported("input validation")


ORCA_DECLARATION = DeclaredOnlyCalculationInputBackend(
    "orca",
    input_format="orca_input",
    operations=("orca.sp", "orca.opt", "orca.freq"),
    engine_name="ORCA",
    categories=("quantum_chemistry", "finite_system"),
)

LAMMPS_DECLARATION = DeclaredOnlyCalculationInputBackend(
    "lammps",
    input_format="lammps_input",
    operations=("lammps.minimize", "lammps.nvt", "lammps.npt"),
    engine_name="LAMMPS",
    categories=("classical_md", "reactive_md", "mlip_md"),
)

__all__ = [
    "CP2KCalculationInputBackend",
    "CP2K_REQUIRED_METHOD",
    "DeclaredOnlyCalculationInputBackend",
    "ORCA_DECLARATION",
    "LAMMPS_DECLARATION",
]
