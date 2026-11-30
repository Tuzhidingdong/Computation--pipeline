"""Source-first retrieval of experimental crystal structures from the COD.

The connector preserves the deposited CIF bytes and treats formula search results as
candidates, never as proof of structural identity or scientific interchangeability.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from importlib import metadata as importlib_metadata
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
import hashlib
import json
import math
import os
import re
import time


COD_BASE_URL = "https://www.crystallography.net/cod"
COD_REST_API_URL = f"{COD_BASE_URL}/result"
COD_LICENSE = "CC0 1.0; COD-contributed structure data are dedicated to the public domain."
COD_LICENSE_URL = "https://creativecommons.org/publicdomain/zero/1.0/"
COD_REST_API_DOC = "https://wiki.crystallography.net/RESTful_API/"
COD_PARSER_ID = "ase-cif"
COD_PARSER_CONTRACT_VERSION = "1.0.0"
_COD_ID_RE = re.compile(r"^[0-9]{1,8}$")
_ELEMENT_RE = re.compile(r"^[A-Z][a-z]?$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


class CODError(RuntimeError):
    """Base exception for COD retrieval and parsing failures."""


class CODHTTPError(CODError):
    def __init__(self, status: int, url: str, detail: str = "") -> None:
        self.status = int(status)
        self.url = url
        super().__init__(f"COD HTTP {status} for {url}" + (f": {detail}" if detail else ""))


class CODParseError(CODError):
    """Raised when a downloaded CIF cannot be parsed into a periodic structure."""


class CODHashMismatch(CODError):
    """Raised when downloaded bytes do not match an expected SHA-256."""


class CODFormulaMismatch(CODError):
    """Raised when parsed CIF composition disagrees with an explicit expected formula."""


class CODNetworkError(CODError):
    """Raised when the COD endpoint cannot be reached after bounded retries."""


class CODResponseTruncatedError(CODError):
    """Raised when the COD response exceeds the configured byte cap."""

    def __init__(self, url: str, status: int, byte_cap: int) -> None:
        self.url = url
        self.status = int(status)
        self.byte_cap = int(byte_cap)
        super().__init__(
            f"COD response exceeded max_response_bytes={byte_cap} "
            f"(HTTP {status}); response is truncated at the client byte cap"
        )


@dataclass(frozen=True)
class HTTPResponse:
    status_code: int
    content: bytes
    headers: Mapping[str, str]
    url: str


@dataclass(frozen=True)
class CODSearchPage:
    page_index: int
    records: tuple[Mapping[str, Any], ...]
    next_cursor: str | None


@dataclass(frozen=True)
class CODSearchResult:
    query_url: str
    records: tuple[Mapping[str, Any], ...]
    total_records: int
    truncated: bool
    page_size: int

    def iter_pages(self) -> Iterator[CODSearchPage]:
        """Slice the one documented COD response locally; this is not server paging."""
        if self.page_size < 1:
            raise ValueError("page_size must be positive")
        for page_index, start in enumerate(range(0, len(self.records), self.page_size)):
            end = min(start + self.page_size, len(self.records))
            next_cursor = str(end) if end < len(self.records) else None
            yield CODSearchPage(
                page_index=page_index,
                records=self.records[start:end],
                next_cursor=next_cursor,
            )


@dataclass(frozen=True)
class CODEntry:
    record: Mapping[str, Any]
    cif_bytes: bytes
    structure_bytes: bytes
    atoms: Any

    def as_record(self) -> dict[str, Any]:
        return json.loads(json.dumps(self.record, ensure_ascii=False))


class _UrllibTransport:
    def __init__(self, *, max_response_bytes: int) -> None:
        self.max_response_bytes = int(max_response_bytes)

    def get(self, url: str, *, timeout: float, headers: Mapping[str, str]) -> HTTPResponse:
        request = Request(url, headers=dict(headers), method="GET")
        try:
            with urlopen(request, timeout=timeout) as response:
                return HTTPResponse(
                    status_code=int(response.status),
                    content=response.read(self.max_response_bytes + 1),
                    headers=dict(response.headers.items()),
                    url=str(response.geturl()),
                )
        except HTTPError as exc:
            return HTTPResponse(
                status_code=int(exc.code),
                content=exc.read(self.max_response_bytes + 1),
                headers=dict(exc.headers.items()) if exc.headers else {},
                url=str(exc.geturl()),
            )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _normalise_metadata_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, Mapping):
        rows = None
        for key in ("results", "data", "entries", "records"):
            value = payload.get(key)
            if isinstance(value, list):
                rows = value
                break
        if rows is None and any(key in payload for key in ("file", "id", "cod_id")):
            rows = [payload]
        if rows is None:
            raise CODError("COD JSON response has no recognised result list")
    else:
        raise CODError("COD JSON response must be an array or result object")

    output: list[dict[str, Any]] = []
    for item in rows:
        if isinstance(item, Mapping):
            output.append(dict(item))
    return output


def _record_cod_id(record: Mapping[str, Any]) -> str | None:
    for key in ("file", "cod_id", "id", "COD_ID"):
        value = record.get(key)
        if value is not None and _COD_ID_RE.fullmatch(str(value).strip()):
            return str(value).strip()
    return None


def _deduplicate_records(records: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    unique: dict[str, dict[str, Any]] = {}
    for record in records:
        cod_id = _record_cod_id(record)
        if cod_id is None:
            continue
        if cod_id not in unique:
            unique[cod_id] = dict(record)
    return list(unique.values())


def _formula_counts(formula: str) -> dict[str, float]:
    """Parse ordinary and fractional CIF formulas without losing source coefficients."""
    try:
        from ase.formula import Formula
    except ImportError as exc:
        raise ImportError("COD CIF parsing requires ASE; install requirements-cod-source.txt") from exc
    text = re.sub(r"\s+", "", str(formula).strip().strip("'\""))
    try:
        counts = Formula(text).count()
        return {
            str(element): float(amount)
            for element, amount in counts.items()
            if float(amount) > 0
        }
    except Exception as ase_error:
        # ASE's formula parser does not accept all fractional empirical formulas
        # used by COD (for example, C5.14 Cu O5.27). Accept only a complete,
        # simple element/count tokenization as a conservative fallback.
        token_pattern = re.compile(r"([A-Z][a-z]?)(\d+(?:\.\d+)?|\.\d+)?")
        tokens = list(token_pattern.finditer(text))
        if tokens and "".join(match.group(0) for match in tokens) == text:
            fallback: dict[str, float] = {}
            for match in tokens:
                element = match.group(1)
                amount = float(match.group(2) or 1.0)
                if not _ELEMENT_RE.fullmatch(element) or not math.isfinite(amount) or amount <= 0:
                    break
                fallback[element] = fallback.get(element, 0.0) + amount
            else:
                return fallback
        raise CODParseError(
            f"could not parse chemical formula {formula!r}: {ase_error}"
        ) from ase_error


def _hill_formula(counts: Mapping[str, float]) -> str:
    elements = list(counts)
    if "C" in elements:
        ordered = ["C"] + (["H"] if "H" in elements else [])
        ordered += sorted(element for element in elements if element not in {"C", "H"})
    else:
        ordered = sorted(elements)
    parts = []
    for element in ordered:
        amount = float(counts[element])
        amount_text = str(int(round(amount))) if math.isclose(amount, round(amount), abs_tol=1e-8) else f"{amount:g}"
        parts.append(element + ("" if amount_text == "1" else amount_text))
    return " ".join(parts)


def _same_stoichiometry(left: Mapping[str, float], right: Mapping[str, float], *, tol: float = 1e-5) -> bool:
    keys = set(left) | set(right)
    if not keys:
        return False
    ltotal = sum(float(left.get(key, 0.0)) for key in keys)
    rtotal = sum(float(right.get(key, 0.0)) for key in keys)
    if ltotal <= 0 or rtotal <= 0:
        return False
    return all(
        abs(float(left.get(key, 0.0)) / ltotal - float(right.get(key, 0.0)) / rtotal) <= tol
        for key in keys
    )


def _tag(tags: Mapping[str, Any], *keys: str) -> Any:
    # CIF data names are case-insensitive; ASE normalizes parsed tags to lowercase.
    lowered_tags = {str(name).lower(): value for name, value in tags.items()}
    for key in keys:
        value = lowered_tags.get(key.lower())
        if value is not None:
            if isinstance(value, (list, tuple)):
                return value[0] if value else None
            return value
    return None


def _tag_column(tags: Mapping[str, Any], key: str) -> list[Any] | None:
    """Return a CIF loop column without collapsing its original row values."""
    value = tags.get(key)
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _optional_source_float(value: Any, *, field: str, row_index: int) -> float | None:
    if value is None or str(value).strip() in {".", "?"}:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CODParseError(
            f"invalid numeric value in CIF {field} at atom-site row {row_index}: {value!r}"
        ) from exc
    if not math.isfinite(number):
        raise CODParseError(
            f"non-finite value in CIF {field} at atom-site row {row_index}: {value!r}"
        )
    return number


def _source_atom_site_records(tags: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Preserve each original CIF atom-site row before ASE groups coincident sites.

    ASE's Atoms representation is useful for a periodic structure and its occupancy
    map, but alternate species at the same coordinates may be represented by one
    Atoms site.  The CIF tag columns retained by store_tags=True remain the
    authoritative source-row evidence and must not be replaced by that projection.
    """
    columns = {
        key: values
        for key, value in tags.items()
        if key.startswith("_atom_site_") and not key.startswith("_atom_site_aniso_")
        and (values := _tag_column(tags, key)) is not None
    }
    count_keys = (
        "_atom_site_label",
        "_atom_site_type_symbol",
        "_atom_site_fract_x",
        "_atom_site_cartn_x",
    )
    lengths = [len(columns[key]) for key in count_keys if key in columns]
    if not lengths or max(lengths) < 1:
        raise CODParseError("CIF parser did not retain source _atom_site loop columns")
    record_count = max(lengths)
    for key, values in columns.items():
        if len(values) != record_count:
            raise CODParseError(
                f"CIF source atom-site column {key} has {len(values)} rows; "
                f"expected {record_count}"
            )

    fractional_keys = (
        "_atom_site_fract_x",
        "_atom_site_fract_y",
        "_atom_site_fract_z",
    )
    cartesian_keys = (
        "_atom_site_cartn_x",
        "_atom_site_cartn_y",
        "_atom_site_cartn_z",
    )
    if all(key in columns for key in fractional_keys):
        coordinate_kind = "fractional"
        coordinate_keys = fractional_keys
    elif all(key in columns for key in cartesian_keys):
        coordinate_kind = "cartesian"
        coordinate_keys = cartesian_keys
    else:
        raise CODParseError(
            "CIF source atom-site rows do not contain a complete fractional or Cartesian coordinate set"
        )

    records: list[dict[str, Any]] = []
    for row_index in range(record_count):
        fields = {key: values[row_index] for key, values in columns.items()}
        raw_label = fields.get("_atom_site_label")
        raw_symbol = fields.get("_atom_site_type_symbol", raw_label)
        match = re.search(r"([A-Z][a-z]?)", str(raw_symbol or ""))
        if match is None or not _ELEMENT_RE.fullmatch(match.group(1)):
            raise CODParseError(
                f"invalid element identity in CIF atom-site row {row_index}: {raw_symbol!r}"
            )
        symbol = match.group(1)
        coordinates = [
            _optional_source_float(fields.get(key), field=key, row_index=row_index)
            for key in coordinate_keys
        ]
        if any(value is None for value in coordinates):
            raise CODParseError(
                f"incomplete coordinates in CIF atom-site row {row_index}: {coordinates!r}"
            )

        if "_atom_site_occupancy" in fields:
            occupancy = _optional_source_float(
                fields["_atom_site_occupancy"],
                field="_atom_site_occupancy",
                row_index=row_index,
            )
        else:
            occupancy = 1.0

        label = str(raw_label) if raw_label not in (None, ".", "?") else None
        site_id = label or f"atom_site_{row_index + 1:04d}"
        records.append({
            "site_index": row_index,
            "source_record_index": row_index,
            "site_id": site_id,
            "label": label,
            "type_symbol": str(raw_symbol),
            "element": symbol,
            "coordinate_kind": coordinate_kind,
            "fractional_coordinates": coordinates if coordinate_kind == "fractional" else None,
            "cartesian_coordinates_angstrom": coordinates if coordinate_kind == "cartesian" else None,
            "occupancy": occupancy,
            "occupancies": {symbol: occupancy} if occupancy is not None else {},
            "occupancy_sum": occupancy,
            "mixed_occupancy": False,
            "partial_occupancy": (
                occupancy is not None and not math.isclose(occupancy, 1.0, abs_tol=1e-3)
            ),
            "source_fields": fields,
        })
    return records


def _composition_from_atoms(atoms: Any) -> tuple[dict[str, float], list[dict[str, Any]]]:
    symbols = list(atoms.get_chemical_symbols())
    occupancy = atoms.info.get("occupancy", {})
    # ASE expands asymmetric CIF sites through the space-group operations. Its
    # occupancy dictionary is indexed by the original site "kind", while the
    # Atoms object contains one row per expanded atom. Indexing occupancy by the
    # expanded atom position silently assigns another site's occupancy to later
    # symmetry mates and corrupts the composition. Map each expanded atom back
    # through ASE's spacegroup_kinds array before applying fractional occupancy.
    kinds = atoms.arrays.get("spacegroup_kinds")
    if kinds is not None and len(kinds) != len(symbols):
        raise CODParseError(
            "ASE spacegroup_kinds length does not match the expanded atom count"
        )

    composition: dict[str, float] = {}
    site_checks: list[dict[str, Any]] = []
    for index, dominant_symbol in enumerate(symbols):
        kind = int(kinds[index]) if kinds is not None else index
        raw = occupancy.get(str(kind), occupancy.get(kind)) if isinstance(occupancy, Mapping) else None
        site: dict[str, float]
        if isinstance(raw, Mapping):
            try:
                site = {
                    str(key): float(value)
                    for key, value in raw.items()
                    if float(value) > 0
                }
            except (TypeError, ValueError, OverflowError) as exc:
                raise CODParseError(
                    f"invalid occupancy map for expanded atom {index}, source kind {kind}: {raw!r}"
                ) from exc
        else:
            site = {str(dominant_symbol): 1.0}
        total = sum(site.values())
        for element, amount in site.items():
            if not _ELEMENT_RE.fullmatch(element) or not math.isfinite(amount) or amount <= 0:
                raise CODParseError(
                    f"invalid occupancy at expanded atom {index} (source kind {kind}): {site!r}"
                )
            composition[element] = composition.get(element, 0.0) + amount
        site_checks.append({
            "site_index": index,
            "source_site_kind": kind,
            "occupancies": site,
            "occupancy_sum": total,
            "mixed_occupancy": len(site) > 1,
            "partial_occupancy": not math.isclose(total, 1.0, abs_tol=1e-3),
        })
    return composition, site_checks


def _parse_cif(cif_bytes: bytes, *, expected_formula: str | None = None) -> tuple[Any, dict[str, Any], bytes]:
    if not isinstance(cif_bytes, bytes) or not cif_bytes.strip():
        raise CODParseError("CIF response is empty")
    lowered = cif_bytes.lstrip()[:256].lower()
    if lowered.startswith(b"<!doctype html") or lowered.startswith(b"<html"):
        raise CODParseError("COD returned HTML instead of CIF bytes")
    try:
        from ase.io.cif import read_cif
        from ase.io import write as ase_write
    except ImportError as exc:
        raise ImportError("COD CIF parsing requires ASE; install requirements-cod-source.txt") from exc

    try:
        images = read_cif(
            BytesIO(cif_bytes),
            index=None,
            store_tags=True,
            primitive_cell=False,
            fractional_occupancies=True,
            reader="ase",
        )
        if not isinstance(images, list):
            images = [images]
        if not images:
            raise CODParseError("CIF contains no readable periodic structure block")
        if len(images) != 1:
            raise CODParseError(
                f"CIF contains {len(images)} structure blocks; explicit block selection is required"
            )
        atoms = images[0]
        if len(atoms) == 0:
            raise CODParseError("CIF contains no atom sites")
        tags = dict(atoms.info)
        # Keep the original CIF loop rows separate from ASE's structure-site projection.
        # ASE may combine alternative species at coincident coordinates into one
        # occupancy map; tags still retain each source atom-site row independently.
        source_site_records = _source_atom_site_records(tags)
        composition, structure_site_checks = _composition_from_atoms(atoms)
        cif_formula = _tag(tags, "_chemical_formula_sum", "_chemical_formula_moiety")
        formula_fraction_tolerance = 1e-3
        formula_consistency: dict[str, Any] = {
            "status": "MISSING",
            "declared_formula": str(cif_formula) if cif_formula is not None else None,
            "declared_composition": None,
            "atom_site_composition": composition,
            "comparison_scope": "normalized_elemental_fractions",
            "normalized_fraction_tolerance": formula_fraction_tolerance,
            "reason": "CIF has no _chemical_formula_sum or _chemical_formula_moiety tag.",
        }
        if cif_formula:
            try:
                declared_cif_counts = _formula_counts(str(cif_formula))
            except CODParseError as formula_error:
                formula_consistency = {
                    "status": "UNPARSEABLE",
                    "declared_formula": str(cif_formula),
                    "declared_composition": None,
                    "atom_site_composition": composition,
                    "comparison_scope": "normalized_elemental_fractions",
                    "normalized_fraction_tolerance": formula_fraction_tolerance,
                    "reason": str(formula_error),
                }
            else:
                formula_matches = _same_stoichiometry(
                    composition, declared_cif_counts, tol=formula_fraction_tolerance
                )
                formula_consistency = {
                    "status": "MATCH" if formula_matches else "MISMATCH",
                    "declared_formula": str(cif_formula),
                    "declared_composition": declared_cif_counts,
                    "atom_site_composition": composition,
                    "comparison_scope": "normalized_elemental_fractions",
                    "normalized_fraction_tolerance": formula_fraction_tolerance,
                    "reason": (
                        "ASE occupancy-derived composition agrees with the CIF formula tag."
                        if formula_matches else
                        "ASE occupancy-derived composition disagrees with the CIF formula tag; structure is retained for inspection but cannot pass candidate screening."
                    ),
                }
        if expected_formula:
            expected_counts = _formula_counts(expected_formula)
            if not _same_stoichiometry(composition, expected_counts):
                raise CODFormulaMismatch(
                    f"parsed CIF composition {_hill_formula(composition)!r} does not match "
                    f"expected formula {expected_formula!r}"
                )

        cellpar = [float(value) for value in atoms.cell.cellpar()]
        z_tag = _tag(tags, "_cell_formula_units_z")
        try:
            z_value = float(str(z_tag)) if z_tag is not None else None
        except (TypeError, ValueError, OverflowError):
            z_value = None
        if z_value is not None and (not math.isfinite(z_value) or z_value <= 0):
            z_value = None
        if (
            len(cellpar) != 6
            or not all(math.isfinite(value) for value in cellpar)
            or any(value <= 0 for value in cellpar[:3])
            or any(value <= 0 or value >= 180 for value in cellpar[3:])
        ):
            raise CODParseError("CIF does not define a valid positive periodic unit cell")
        symmetry_symbol = _tag(
            tags,
            "_space_group_name_H-M_alt",
            "_space_group_name_H-M_ref",
            "_symmetry_space_group_name_H-M",
        )
        symmetry_number = _tag(
            tags,
            "_space_group_IT_number",
            "_symmetry_Int_Tables_number",
        )
        disorder_status = (
            "MIXED_OR_PARTIAL_OCCUPANCY"
            if any(
                item["mixed_occupancy"] or item["partial_occupancy"]
                for item in (*source_site_records, *structure_site_checks)
            )
            else "ORDERED"
        )
        parser_version = importlib_metadata.version("ase")
        try:
            symmetry_number_value = int(float(symmetry_number)) if symmetry_number is not None else None
        except (TypeError, ValueError, OverflowError):
            symmetry_number_value = None
        parsed = {
            "formula": _hill_formula(composition),
            "composition": composition,
            "element_set": sorted(composition),
            # Source row count is distinct from ASE's normalized/expanded structure count.
            "atom_site_count": len(source_site_records),
            "structure_atom_count": int(len(atoms)),
            "ase_occupancy_site_count": len(structure_site_checks),
            "cell_formula_units_z": (
                int(z_value) if z_value is not None and z_value.is_integer() else z_value
            ),
            "cell": {
                "a_angstrom": cellpar[0],
                "b_angstrom": cellpar[1],
                "c_angstrom": cellpar[2],
                "alpha_degrees": cellpar[3],
                "beta_degrees": cellpar[4],
                "gamma_degrees": cellpar[5],
            },
            "symmetry": {
                "space_group_symbol": str(symmetry_symbol) if symmetry_symbol is not None else None,
                "space_group_number": symmetry_number_value,
            },
            "disorder_status": disorder_status,
            # Original CIF atom-site records preserve row identity, coordinates and
            # occupancies even when ASE combines coincident alternatives.
            "occupancy_sites": source_site_records,
            "ase_occupancy_sites": structure_site_checks,
            "structure_block_count": len(images),
            "cif_formula_tag": str(cif_formula) if cif_formula is not None else None,
            "formula_consistency": formula_consistency,
            "parser": {"id": COD_PARSER_ID, "version": parser_version},
        }
        output = StringIO()
        ase_write(output, atoms, format="extxyz")
        structure_bytes = output.getvalue().encode("utf-8")
        return atoms, parsed, structure_bytes
    except (CODFormulaMismatch, CODParseError):
        raise
    except Exception as exc:
        raise CODParseError(f"ASE could not parse COD CIF: {exc}") from exc


def _atomic_write(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if _sha256(path.read_bytes()) != _sha256(content):
            raise FileExistsError(f"refusing to overwrite different immutable COD bytes: {path}")
        return
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}")
    try:
        temporary.write_bytes(content)
        if _sha256(temporary.read_bytes()) != _sha256(content):
            raise IOError(f"temporary write verification failed: {temporary}")
        try:
            temporary.replace(path)
        except FileExistsError:
            if _sha256(path.read_bytes()) != _sha256(content):
                raise
    finally:
        temporary.unlink(missing_ok=True)


def _bibliography(metadata_row: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "title", "authors", "author", "journal", "year", "volume", "issue",
        "page", "pages", "doi", "publisher", "common_name", "name",
        "chemical_name", "mineral", "formula", "spacegroup", "space_group_number",
    )
    return {key: metadata_row[key] for key in keys if metadata_row.get(key) not in (None, "", [], {})}


class CODClient:
    """Polite, bounded COD REST client with injectable transport and clock."""

    def __init__(
        self,
        *,
        base_url: str = COD_BASE_URL,
        timeout: float = 20.0,
        max_retries: int = 3,
        backoff_seconds: float = 0.75,
        min_interval_seconds: float = 1.0,
        max_response_bytes: int = 24 * 1024 * 1024,
        user_agent: str = "Computation-pipeline-COD-source/1.0 (polite research client)",
        transport: Any | None = None,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        if timeout <= 0 or max_retries < 0 or backoff_seconds < 0 or min_interval_seconds < 0:
            raise ValueError("timeout/retry/backoff/interval settings must be non-negative and timeout positive")
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.max_retries = int(max_retries)
        self.backoff_seconds = float(backoff_seconds)
        self.min_interval_seconds = float(min_interval_seconds)
        if max_response_bytes < 1:
            raise ValueError("max_response_bytes must be positive")
        self.max_response_bytes = int(max_response_bytes)
        self.user_agent = user_agent
        self.transport = transport or _UrllibTransport(max_response_bytes=self.max_response_bytes)
        self._sleep = sleep
        self._clock = clock
        self._last_request_at: float | None = None

    def _get(self, url: str, *, accept: str) -> HTTPResponse:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": accept,
        }
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if self._last_request_at is not None:
                remaining = self.min_interval_seconds - (self._clock() - self._last_request_at)
                if remaining > 0:
                    self._sleep(remaining)
            self._last_request_at = self._clock()
            try:
                response = self.transport.get(url, timeout=self.timeout, headers=headers)
            except (URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt >= self.max_retries:
                    break
                self._sleep(self.backoff_seconds * (2 ** attempt))
                continue

            body = bytes(response.content)
            status = int(response.status_code)
            if status == 429 or 500 <= status <= 599:
                last_error = CODHTTPError(status, url, body[:200].decode("utf-8", "replace"))
                if attempt < self.max_retries:
                    retry_after = None
                    for key, value in response.headers.items():
                        if str(key).lower() == "retry-after":
                            try:
                                retry_after = max(0.0, float(value))
                            except (TypeError, ValueError):
                                try:
                                    retry_after = max(0.0, (parsedate_to_datetime(str(value)) - datetime.now(timezone.utc)).total_seconds())
                                except Exception:
                                    retry_after = None
                            break
                    delay = retry_after if retry_after is not None else self.backoff_seconds * (2 ** attempt)
                    self._sleep(delay)
                    continue
            if not 200 <= status < 300:
                raise CODHTTPError(status, url, body[:300].decode("utf-8", "replace"))
            if len(body) > self.max_response_bytes:
                raise CODResponseTruncatedError(url, status, self.max_response_bytes)
            return response

        if isinstance(last_error, CODHTTPError):
            raise last_error
        if isinstance(last_error, (URLError, TimeoutError, OSError)):
            raise CODNetworkError(
                f"COD network request failed after {self.max_retries + 1} attempts: {last_error}"
            ) from last_error
        raise CODError(f"COD request failed after {self.max_retries + 1} attempts: {last_error}") from last_error

    def build_query_url(
        self,
        *,
        formula: str | None = None,
        elements: Sequence[str] = (),
        free_text: str | None = None,
        smarts: str | None = None,
    ) -> str:
        params: list[tuple[str, str]] = [("format", "json")]
        if formula:
            if not str(formula).strip():
                raise ValueError("formula must not be blank")
            params.append(("formula", str(formula).strip()))
        if len(elements) > 8:
            raise ValueError("COD supports at most eight required element filters")
        for index, element in enumerate(elements, 1):
            if not _ELEMENT_RE.fullmatch(str(element)):
                raise ValueError(f"invalid element symbol: {element!r}")
            params.append((f"el{index}", str(element)))
        if free_text:
            params.append(("text", str(free_text).strip()))
        if smarts:
            params.append(("smarts", str(smarts).strip()))
        if len(params) == 1:
            raise ValueError("at least one COD query term is required")
        return f"{self.base_url}/result?{urlencode(params, quote_via=quote)}"

    def search(
        self,
        *,
        formula: str | None = None,
        elements: Sequence[str] = (),
        free_text: str | None = None,
        smarts: str | None = None,
        max_results: int = 100,
        page_size: int = 50,
    ) -> CODSearchResult:
        if max_results < 1 or page_size < 1:
            raise ValueError("max_results and page_size must be positive")
        if max_results > 1000:
            raise ValueError("max_results is capped at 1000 per query")
        url = self.build_query_url(formula=formula, elements=elements, free_text=free_text, smarts=smarts)
        response = self._get(url, accept="application/json")
        try:
            payload = json.loads(response.content.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CODError(f"COD returned invalid JSON for {url}: {exc}") from exc
        rows = _deduplicate_records(_normalise_metadata_rows(payload))
        total = len(rows)
        bounded = rows[:max_results]
        return CODSearchResult(
            query_url=url,
            records=tuple(bounded),
            total_records=total,
            truncated=total > max_results,
            page_size=page_size,
        )

    def fetch_cif_with_receipt(
        self,
        cod_id: str,
        *,
        expected_sha256: str | None = None,
    ) -> tuple[bytes, str, dict[str, Any]]:
        cod_id = str(cod_id).strip()
        if not _COD_ID_RE.fullmatch(cod_id):
            raise ValueError("COD ID must contain only 1-8 digits")
        url = f"{self.base_url}/{cod_id}.cif"
        requested_at = _now_utc()
        response = self._get(url, accept="chemical/x-cif, text/plain;q=0.9, */*;q=0.1")
        completed_at = _now_utc()
        content = bytes(response.content)
        if not content.strip():
            raise CODParseError(f"COD entry {cod_id} returned an empty CIF")
        digest = _sha256(content)
        if expected_sha256 and (
            not _SHA256_RE.fullmatch(expected_sha256)
            or digest.lower() != expected_sha256.lower()
        ):
            raise CODHashMismatch(
                f"COD CIF SHA-256 mismatch for {cod_id}: expected {expected_sha256}, got {digest}"
            )
        receipt = {
            "requested_at_utc": requested_at,
            "completed_at_utc": completed_at,
            "http_status": int(response.status_code),
            "response_url": response.url,
            "response_bytes": len(content),
            "sha256": digest,
            "byte_count": len(content),
        }
        return content, url, receipt

    def fetch_cif(
        self,
        cod_id: str,
        *,
        expected_sha256: str | None = None,
    ) -> tuple[bytes, str]:
        content, url, _ = self.fetch_cif_with_receipt(
            cod_id,
            expected_sha256=expected_sha256,
        )
        return content, url

    def fetch_entry(
        self,
        cod_id: str,
        *,
        metadata_row: Mapping[str, Any] | None = None,
        expected_formula: str | None = None,
        expected_sha256: str | None = None,
        output_dir: str | Path | None = None,
    ) -> CODEntry:
        cod_id = str(cod_id).strip()
        row = dict(metadata_row or {})
        if _record_cod_id(row) not in (None, cod_id):
            raise ValueError("metadata row COD ID does not match requested COD ID")
        cif_bytes, cif_url, cif_receipt = self.fetch_cif_with_receipt(
            cod_id, expected_sha256=expected_sha256
        )
        cif_sha = _sha256(cif_bytes)
        raw_path: Path | None = None
        structure_path: Path | None = None
        if output_dir is not None:
            root = Path(output_dir).expanduser().resolve()
            raw_path = root / "raw_cif" / f"{cod_id}.cif"
            _atomic_write(raw_path, cif_bytes)

        try:
            atoms, parsed, structure_bytes = _parse_cif(cif_bytes, expected_formula=expected_formula)
        except Exception as exc:
            # Preserve the authoritative original bytes even when CIF/ASE parsing fails.
            # The discovery report can then link the exact source and hash to the error.
            try:
                setattr(exc, "raw_cif_artifact", {
                    "artifact_id": f"COD-CIF:{cod_id}",
                    "format_id": "cif",
                    "media_type": "chemical/x-cif",
                    "uri": cif_url,
                    "sha256": cif_sha,
                    "byte_count": len(cif_bytes),
                    "local_path": str(raw_path) if raw_path else None,
                    "registration_status": "EXTERNAL_SOURCE_NOT_REGISTERED",
                    "retrieval_receipt": cif_receipt,
                })
            except Exception:
                pass
            raise

        structure_sha = _sha256(structure_bytes)
        if output_dir is not None:
            structure_path = root / "parsed_structures" / f"{cod_id}.extxyz"
            _atomic_write(structure_path, structure_bytes)

        evidence_id = f"COD-CIF-{cod_id}-{cif_sha[:16]}"
        external_source_id = f"COD-CIF:{cod_id}"
        record = {
            "schema_version": "1.0.0",
            "record_type": "COD_EXPERIMENTAL_STRUCTURE_SOURCE",
            "source": {
                "database": "Crystallography Open Database",
                "cod_id": cod_id,
                "query_used": row.get("_cod_query_url"),
                "canonical_uri": cif_url,
                "retrieved_at_utc": _now_utc(),
                "official_api_documentation": COD_REST_API_DOC,
                "license": COD_LICENSE,
                "license_url": COD_LICENSE_URL,
                "source_metadata": row,
                "bibliography": _bibliography(row),
                "cif_retrieval_receipt": cif_receipt,
            },
            "raw_cif_artifact": {
                "artifact_id": external_source_id,
                "format_id": "cif",
                "media_type": "chemical/x-cif",
                "uri": cif_url,
                "sha256": cif_sha,
                "byte_count": len(cif_bytes),
                "local_path": str(raw_path) if raw_path else None,
                "registration_status": "EXTERNAL_SOURCE_NOT_REGISTERED",
                "retrieval_receipt": cif_receipt,
            },
            "parsed_structure": parsed,
            "derived_structure_artifact": {
                "artifact_id": f"COD-ASE-EXTXYZ:{cod_id}:{structure_sha[:16]}",
                "format_id": "ase_extxyz",
                "media_type": "chemical/x-extxyz",
                "sha256": structure_sha,
                "byte_count": len(structure_bytes),
                "local_path": str(structure_path) if structure_path else None,
                "registration_status": "LOCAL_DERIVATIVE_NOT_REGISTERED",
                "derived_from": external_source_id,
            },
            "evidence_ref_candidate": {
                "evidence_id": evidence_id,
                "source_artifact_ids": [external_source_id],
                "source_hashes": {external_source_id: cif_sha},
                "source_locator": cif_url,
                "contract_id": "pipeline_contracts.models.EvidenceRef",
                "contract_version": "1.0.0",
                "status": "CANDIDATE_EXTERNAL_SOURCE_NOT_YET_REGISTERED",
            },
            "scientific_assessment": "NOT_ASSESSED",
            "owner_approval": "NOT_GRANTED",
            "limitations": [
                "A COD formula hit is not proof of compound identity or structural equivalence.",
                "The COD source bytes and locally parsed structure are not registered in Data_analysis by this connector.",
                "No analogue is approved for substitution; a project owner DecisionRecord is required.",
                "ASE parsing does not assess crystallographic refinement quality or scientific suitability.",
            ],
        }
        return CODEntry(record=record, cif_bytes=cif_bytes, structure_bytes=structure_bytes, atoms=atoms)


def fetch_cod_source_record(
    cod_id: str,
    *,
    client: CODClient | None = None,
    metadata_row: Mapping[str, Any] | None = None,
    expected_formula: str | None = None,
    output_dir: str | Path,
) -> dict[str, Any]:
    """Persist exact CIF bytes and return a JSON-serializable EvidenceRef-compatible record."""
    resolved_client = client or CODClient()
    return resolved_client.fetch_entry(
        cod_id,
        metadata_row=metadata_row,
        expected_formula=expected_formula,
        output_dir=output_dir,
    ).as_record()


def _profile_targets(profile_path: str | Path | None = None) -> list[dict[str, Any]]:
    if profile_path is None:
        profile_path = Path(__file__).resolve().parents[3] / "projects" / "corr_dft_v4_1" / "project_profile.json"
    profile = json.loads(Path(profile_path).read_text(encoding="utf-8"))
    targets: list[dict[str, Any]] = []
    for system_id, system in (profile.get("systems") or {}).items():
        motif = str(system.get("support_motif") or "")
        match = re.search(r"\[([^\]]+)\]", motif)
        if not match:
            continue
        motif_body = match.group(1)
        composition = _formula_counts(motif_body)
        ligands = []
        for ligand_formula, multiplicity in re.findall(r"\(([A-Za-z0-9]+\d*)\)(\d*)", motif_body):
            ligand_counts = _formula_counts(ligand_formula)
            # Water and other non-carbon fragments are part of the motif composition,
            # but are not organic ligands for the ligand-composition search lane.
            if "C" not in ligand_counts:
                continue
            ligands.append({
                "formula": _hill_formula(ligand_counts),
                "multiplicity": int(multiplicity or "1"),
                "composition": ligand_counts,
            })
        targets.append({
            "system_id": system_id,
            "support_motif": motif,
            "motif_formula": _hill_formula(composition),
            "motif_composition": composition,
            "ligand_compositions": ligands,
            "declared_source": "projects/corr_dft_v4_1/project_profile.json",
            "name_or_smarts_available": False,
        })
    return targets


def search_corr_v41_motifs(
    client: CODClient | None = None,
    *,
    profile_path: str | Path | None = None,
    max_results_per_query: int = 100,
    max_cif_retrievals: int = 30,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Run reproducible formula-only searches grounded in the checked-in v4.1 profile."""
    if max_cif_retrievals < 0 or max_cif_retrievals > 100:
        raise ValueError("max_cif_retrievals must be between 0 and 100")
    client = client or CODClient()
    targets = _profile_targets(profile_path)
    queries: list[dict[str, Any]] = []
    unique_hits: dict[str, dict[str, Any]] = {}

    for target in targets:
        target_queries = [
            ("motif_formula", target["motif_formula"], target["motif_formula"]),
        ]
        for ligand in target["ligand_compositions"]:
            target_queries.append(("ligand_composition", ligand["formula"], ligand["formula"]))
        for query_kind, query_formula, expected_formula in target_queries:
            result = client.search(formula=query_formula, max_results=max_results_per_query)
            rows = []
            for raw_row in result.records:
                cod_id = _record_cod_id(raw_row)
                if not cod_id:
                    continue
                row = dict(raw_row)
                row["_cod_query_url"] = result.query_url
                rows.append({"cod_id": cod_id, "metadata": row})
                hit = unique_hits.setdefault(cod_id, {
                    "cod_id": cod_id,
                    "metadata": row,
                    "query_contexts": [],
                })
                hit["query_contexts"].append({
                    "system_id": target["system_id"],
                    "query_kind": query_kind,
                    "query_formula": query_formula,
                    "target_formula": expected_formula,
                    "query_url": result.query_url,
                })
            queries.append({
                "system_id": target["system_id"],
                "query_kind": query_kind,
                "formula": query_formula,
                "query_url": result.query_url,
                "cod_result_count": result.total_records,
                "returned_count": len(result.records),
                "truncated_at_client_limit": result.truncated,
                "hits": rows,
                "status": "HITS_FOUND" if rows else "NO_MATCH_FOUND",
                "pagination": "CLIENT_SIDE_SLICING_ONLY; COD REST documentation does not specify server page/offset parameters",
            })

    entries: list[dict[str, Any]] = []
    for hit_index, (cod_id, hit) in enumerate(unique_hits.items()):
        if hit_index >= max_cif_retrievals:
            hit["cif_retrieval_status"] = "NOT_FETCHED_RETRIEVAL_LIMIT"
            entries.append(hit)
            continue
        try:
            entry = client.fetch_entry(cod_id, metadata_row=hit["metadata"], output_dir=output_dir)
            parsed = dict(entry.record["parsed_structure"])
            classes = []
            differences = []
            for context in hit["query_contexts"]:
                expected = _formula_counts(str(context["target_formula"]))
                compatible = _same_stoichiometry(parsed["composition"], expected)
                target_sha = None
                for target in targets:
                    if target["system_id"] == context["system_id"]:
                        target_sha = target.get("reference_cif_sha256")
                        break
                match_class = (
                    "exact_match"
                    if target_sha and str(target_sha).lower() == entry.record["raw_cif_artifact"]["sha256"].lower()
                    else "related_analogue" if compatible else "rejected_hit"
                )
                classes.append(match_class)
                differences.append({
                    "system_id": context["system_id"],
                    "query_kind": context["query_kind"],
                    "target_formula": context["target_formula"],
                    "candidate_formula": parsed["formula"],
                    "formula_composition_match": compatible,
                    "target_elements": sorted(expected),
                    "candidate_elements": parsed["element_set"],
                    "missing_elements": sorted(set(expected) - set(parsed["element_set"])),
                    "extra_elements": sorted(set(parsed["element_set"]) - set(expected)),
                    "reference_structure_available": bool(target_sha),
                    "structural_identity_status": (
                        "EXACT_CIF_BYTES_MATCH_REFERENCE"
                        if match_class == "exact_match"
                        else "NOT_COMPARABLE_NO_REFERENCE_ATOM_GRAPH_OR_REFERENCE_CIF"
                    ),
                })
            hit["cif_retrieval_status"] = "FETCHED_AND_PARSED"
            hit["source_record"] = entry.as_record()
            hit["match_class"] = (
                "exact_match" if "exact_match" in classes else
                "related_analogue" if "related_analogue" in classes else "rejected_hit"
            )
            hit["chemistry_differences"] = differences
            hit["decision_required_before_substitution"] = hit["match_class"] != "exact_match"
        except Exception as exc:
            hit["cif_retrieval_status"] = "FETCH_OR_PARSE_FAILED"
            hit["error"] = f"{type(exc).__name__}: {exc}"
        entries.append(hit)

    query_had_hits = any(item["status"] == "HITS_FOUND" for item in queries)
    any_truncated = any(item["truncated_at_client_limit"] for item in queries)
    return {
        "schema_version": "1.0.0",
        "project_id": "corr_dft_v4_1",
        "source_database": "Crystallography Open Database",
        "targets": targets,
        "queries": queries,
        "entries": entries,
        "overall_status": (
            "HITS_FOUND_BUT_REVIEW_REQUIRED" if query_had_hits else
            "SEARCH_TRUNCATED_NO_COMPLETE_NO_MATCH_CLAIM" if any_truncated else
            "NO_MATCH_FOUND"
        ),
        "ligand_name_and_smarts_queries": {
            "status": "SKIPPED_NOT_PRESENT_IN_DECLARED_SOURCE_EVIDENCE",
            "reason": "The frozen v4.1 project profile declares ligand formulas but no ligand name, atom graph, SMILES or substructure; no identity is inferred from formula.",
        },
        "safety": {
            "analogue_substitution_authorized": False,
            "scientific_approval_granted": False,
            "synthetic_coordinates_created": False,
            "csd_accessed": False,
        },
    }


def _component_summary(value: Any) -> Any:
    if hasattr(value, "get_chemical_formula") and hasattr(value, "get_chemical_symbols"):
        return {
            "formula": value.get_chemical_formula(mode="hill"),
            "atom_count": int(len(value)),
        }
    if isinstance(value, Mapping):
        return {str(key): _component_summary(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_component_summary(item) for item in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "tolist"):
        return value.tolist()
    return repr(value)


def analyze_with_mofstructure(cif_path: str | Path) -> dict[str, Any]:
    """Optionally deconstruct a known periodic MOF; never generates or repairs geometry."""
    path = Path(cif_path).expanduser().resolve(strict=True)
    if not path.is_file():
        raise FileNotFoundError(path)
    try:
        from mofstructure import structure as mof_structure
    except ImportError as exc:
        raise ImportError(
            "Optional SBU analysis requires mofstructure==0.1.9.1; "
            "install requirements-cod-sbu.txt"
        ) from exc
    try:
        mof = mof_structure.MOFstructure(filename=str(path))
        metal_sbus, organic_sbus = mof.get_sbu()
        metal_clusters, organic_ligands = mof.get_ligands()
        topology = mof.get_topology()
        open_metal_sites = mof.get_oms()
        try:
            version = importlib_metadata.version("mofstructure")
        except importlib_metadata.PackageNotFoundError:
            version = "UNKNOWN"
        return {
            "status": "ANALYZED",
            "input_cif_sha256": _sha256(path.read_bytes()),
            "package": "mofstructure",
            "package_version": version,
            "license": "MIT (upstream project declaration)",
            "source_repository": "https://github.com/bafgreat/mofstructure",
            "public_api": [
                "structure.MOFstructure(filename=...)",
                "get_sbu()",
                "get_ligands()",
                "get_topology()",
                "get_oms()",
            ],
            "metal_sbus": _component_summary(metal_sbus),
            "organic_sbus": _component_summary(organic_sbus),
            "metal_clusters": _component_summary(metal_clusters),
            "organic_ligands": _component_summary(organic_ligands),
            "topology": _component_summary(topology),
            "open_metal_sites": _component_summary(open_metal_sites),
            "geometry_generation": "NOT_PERFORMED",
            "scientific_assessment": "NOT_ASSESSED",
            "limitations": [
                "Deconstruction results depend on the input CIF geometry and the package's geometric bonding perception.",
                "Analysis does not establish that a structure is chemically interchangeable with a CORR target.",
                "This adapter is optional and is not used for simple COD retrieval or CIF parsing.",
            ],
        }
    except Exception as exc:
        return {
            "status": "ANALYSIS_FAILED_OR_UNSUPPORTED_STRUCTURE",
            "input_cif_sha256": _sha256(path.read_bytes()),
            "package": "mofstructure",
            "error": f"{type(exc).__name__}: {exc}",
            "geometry_generation": "NOT_PERFORMED",
            "scientific_assessment": "NOT_ASSESSED",
        }


__all__ = [
    "CODClient",
    "CODEntry",
    "CODSearchPage",
    "CODSearchResult",
    "CODError",
    "CODHTTPError",
    "CODParseError",
    "CODHashMismatch",
    "CODFormulaMismatch",
    "CODNetworkError",
    "CODResponseTruncatedError",
    "analyze_with_mofstructure",
    "search_corr_v41_motifs",
    "fetch_cod_source_record",
]