"""Registration and discovery interface for calculation-engine parsers."""
from __future__ import annotations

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


class ParserRegistry:
    """Case-insensitive parser registry with fail-closed duplicate handling."""

    def __init__(self) -> None:
        self._parsers: dict[str, ParserRegistration] = {}

    def register(self, engine_id: str, parser: CalculationParser, *, version: str = "1.0.0",
                 replace: bool = False) -> None:
        key = engine_id.strip().upper()
        if not key:
            raise ValueError("engine_id must be non-empty")
        if not isinstance(parser, CalculationParser):
            raise TypeError("parser must implement the CalculationParser protocol")
        if key in self._parsers and not replace:
            raise ValueError(f"parser already registered for engine {key}")
        self._parsers[key] = ParserRegistration(key, parser, version)

    def get(self, engine_id: str) -> CalculationParser:
        key = engine_id.strip().upper()
        try:
            return self._parsers[key].parser
        except KeyError as exc:
            raise LookupError(f"no calculation parser registered for engine {key}") from exc

    def registrations(self) -> tuple[ParserRegistration, ...]:
        return tuple(self._parsers[key] for key in sorted(self._parsers))

    def parse(self, engine_id: str, output_text: str, input_text: str = "", **kwargs: Any) -> CalculationReport:
        parser = self.get(engine_id)
        return parser.parse(output_text, input_text, **kwargs)


class Cp2kParser:
    engine_id = "CP2K"

    def parse(self, output_text: str, input_text: str = "", **kwargs: Any) -> CalculationReport:
        from .cp2k_reporting import parse_cp2k_report
        return parse_cp2k_report(output_text, input_text, **kwargs)


_DEFAULT_REGISTRY: ParserRegistry | None = None


def default_parser_registry() -> ParserRegistry:
    """Return a fresh registry seeded with CP2K; callers may register more engines."""
    registry = ParserRegistry()
    registry.register("CP2K", Cp2kParser())
    return registry


def parse_calculation_report(engine_id: str, output_text: str, input_text: str = "", **kwargs: Any) -> CalculationReport:
    return default_parser_registry().parse(engine_id, output_text, input_text, **kwargs)


__all__ = [
    "CalculationParser", "ParserRegistration", "ParserRegistry",
    "Cp2kParser", "default_parser_registry", "parse_calculation_report",
]
