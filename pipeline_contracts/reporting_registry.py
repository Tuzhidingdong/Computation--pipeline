"""Registration and discovery interface for calculation-engine parsers."""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .reporting import CalculationReport, ReportEnvelope


@runtime_checkable
class CalculationParser(Protocol):
    """Engine adapter contract. Implementations must be deterministic and read-only."""

    engine_id: str

    def parse(
        self,
        output_text: str,
        input_text: str = "",
        *,
        engine_name: str | None = None,
        envelope: ReportEnvelope | None = None,
        source_log_path: str | None = None,
        source_input_path: str | None = None,
    ) -> CalculationReport:
        ...


@dataclass(frozen=True)
class ParserRegistration:
    engine_id: str
    parser: CalculationParser
    version: str = "1.0.0"

    @property
    def engine_name(self) -> str:
        return self.engine_id


class ParserRegistry:
    """Case-insensitive parser registry with fail-closed duplicate handling."""

    def __init__(self) -> None:
        self._parsers: dict[str, ParserRegistration] = {}

    @staticmethod
    def _key(engine_name: str) -> str:
        key = str(engine_name).strip().upper()
        if not key:
            raise ValueError("engine_name must be non-empty")
        return key

    def register(
        self, engine_id: str, parser: CalculationParser, *,
        version: str = "1.0.0", replace: bool = False,
    ) -> None:
        key = self._key(engine_id)
        if not isinstance(parser, CalculationParser):
            raise TypeError("parser must implement the CalculationParser protocol")
        if key in self._parsers and not replace:
            raise ValueError(f"parser already registered for engine {key}")
        self._parsers[key] = ParserRegistration(key, parser, version)

    def get(self, engine_id: str) -> CalculationParser:
        key = self._key(engine_id)
        try:
            return self._parsers[key].parser
        except KeyError as exc:
            raise LookupError(f"no calculation parser registered for engine {key}") from exc

    def registrations(self) -> tuple[ParserRegistration, ...]:
        return tuple(self._parsers[key] for key in sorted(self._parsers))

    def parse(
        self, engine_id: str, output_text: str, input_text: str = "",
        **kwargs: Any,
    ) -> CalculationReport:
        engine_name = self._key(engine_id)
        parser = self.get(engine_name)
        supplied_name = kwargs.pop("engine_name", engine_name)
        if self._key(supplied_name) != engine_name:
            raise ValueError(
                "engine_name cannot override the parser selected by the registry: "
                f"{engine_name}"
            )
        try:
            parameters = inspect.signature(parser.parse).parameters
        except (TypeError, ValueError):
            parameters = {}
        accepts_kwargs = any(
            item.kind is inspect.Parameter.VAR_KEYWORD
            for item in parameters.values()
        )
        if "engine_name" in parameters or accepts_kwargs:
            kwargs["engine_name"] = engine_name
        return parser.parse(output_text, input_text, **kwargs)


class Cp2kParser:
    engine_id = "CP2K"

    def parse(
        self, output_text: str, input_text: str = "",
        *, engine_name: str = "CP2K", **kwargs: Any,
    ) -> CalculationReport:
        if ParserRegistry._key(engine_name) != self.engine_id:
            raise ValueError("Cp2kParser only accepts engine_name='CP2K'")
        from .cp2k_reporting import parse_cp2k_report
        return parse_cp2k_report(output_text, input_text, **kwargs)


def default_parser_registry() -> ParserRegistry:
    """Return a fresh registry seeded with the built-in CP2K, ORCA and LAMMPS parsers."""
    from .orca_reporting import OrcaParser
    from .lammps_reporting import LammpsParser

    registry = ParserRegistry()
    registry.register("CP2K", Cp2kParser())
    registry.register("ORCA", OrcaParser())
    registry.register("LAMMPS", LammpsParser())
    return registry


def parse_calculation_report(
    engine_id: str, output_text: str, input_text: str = "", **kwargs: Any,
) -> CalculationReport:
    return default_parser_registry().parse(engine_id, output_text, input_text, **kwargs)


__all__ = [
    "CalculationParser", "ParserRegistration", "ParserRegistry",
    "Cp2kParser", "default_parser_registry", "parse_calculation_report",
]
