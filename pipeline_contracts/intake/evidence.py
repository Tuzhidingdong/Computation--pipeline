"""Owner-Intake evidence helpers for the task-agnostic compiler.

This module deliberately knows nothing about a domain, project, schema registry,
or downstream planner policy. It records exact source bytes and deterministic
TOML field/table locators.
"""
from __future__ import annotations

from datetime import date, datetime, time
import hashlib
import json
import re
from typing import Any, Mapping


def json_safe(value: Any) -> Any:
    """Convert TOML date/time values and nested containers to JSON-safe values."""
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(
        json_safe(value), sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False,
    )


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def stable_evidence_id(schema_pack_id: str, field_path: str) -> str:
    """Stable across source edits so an owner can cite a field in a DecisionRecord."""
    digest = hashlib.sha256(
        f"{schema_pack_id}:{field_path}".encode("utf-8")
    ).hexdigest()[:24]
    return f"intake-field-{digest}"


def _decode_key(raw: str) -> str:
    token = raw.strip()
    if token.startswith('"') and token.endswith('"'):
        try:
            return json.loads(token)
        except json.JSONDecodeError:
            return token[1:-1]
    if token.startswith("'") and token.endswith("'"):
        return token[1:-1]
    return token


def _split_dotted_key(raw: str) -> list[str]:
    """Split a TOML dotted key without splitting dots inside quoted keys."""
    parts: list[str] = []
    token: list[str] = []
    quote: str | None = None
    escaped = False
    index = 0
    while index < len(raw):
        char = raw[index]
        if quote:
            token.append(char)
            if quote == '"' and char == "\\" and not escaped:
                escaped = True
            elif char == quote and not escaped:
                quote = None
            else:
                escaped = False
        elif char in {"'", '"'}:
            quote = char
            token.append(char)
        elif char == ".":
            decoded = _decode_key("".join(token).strip())
            if decoded:
                parts.append(decoded)
            token = []
        else:
            token.append(char)
        index += 1
    decoded = _decode_key("".join(token).strip())
    if decoded:
        parts.append(decoded)
    return parts


def _strip_comment(line: str, multiline: list[str | None]) -> str:
    """Remove a TOML comment and track triple-quoted strings across lines."""
    result: list[str] = []
    quote: str | None = multiline[0]
    index = 0
    while index < len(line):
        if quote in {'"""', "'''"}:
            if quote == '"""' and line.startswith('\\"""', index):
                result.extend(['\\', '"', '"', '"'])
                index += 4
                continue
            if line.startswith(quote, index):
                result.extend(quote)
                index += 3
                quote = None
                continue
            result.append(line[index])
            index += 1
            continue

        char = line[index]
        if char == "#":
            break
        if char in {'"', "'"}:
            if line.startswith(char * 3, index):
                quote = char * 3
                result.extend(char * 3)
                index += 3
                continue
            result.append(char)
            index += 1
            while index < len(line):
                current = line[index]
                result.append(current)
                if char == '"' and current == "\\" and index + 1 < len(line):
                    index += 1
                    result.append(line[index])
                elif current == char:
                    index += 1
                    break
                index += 1
            continue
        result.append(char)
        index += 1
    multiline[0] = quote if quote in {'"""', "'''"} else None
    return "".join(result)


_TABLE = re.compile(r"^\s*(\[\[|\[)(.*?)(\]\]|\])\s*$")
_ASSIGNMENT = re.compile(
    r"""^\s*(?P<key>(?:[A-Za-z0-9_-]+|"(?:\\.|[^"])*"|'[^']*')"""
    r"""(?:\s*\.\s*(?:[A-Za-z0-9_-]+|"(?:\\.|[^"])*"|'[^']*'))*)\s*="""
)


def source_line_index(source_text: str) -> tuple[dict[str, int], dict[str, int]]:
    """Return assignment and table-header line maps using canonical dotted paths.

    Array-table instances use an internal #N segment. This is only an
    indexing convention for records such as decision_records; it is never
    exposed as a schema field path.
    """
    assignments: dict[str, int] = {}
    tables: dict[str, int] = {}
    current: list[str] = []
    array_counts: dict[str, int] = {}
    multiline: list[str | None] = [None]

    for line_number, raw_line in enumerate(source_text.splitlines(), start=1):
        if multiline[0] is not None:
            _strip_comment(raw_line, multiline)
            continue
        line = _strip_comment(raw_line, multiline).strip()
        if not line:
            continue

        table_match = _TABLE.match(line)
        if table_match:
            opening, raw_path, closing = table_match.groups()
            if (opening == "[[" and closing != "]]") or (opening == "[" and closing != "]"):
                continue
            parts = _split_dotted_key(raw_path)
            if not parts:
                continue
            base = ".".join(parts)
            if opening == "[[":
                index = array_counts.get(base, 0)
                array_counts[base] = index + 1
                current = [*parts, f"#{index}"]
            else:
                current = parts
            path = ".".join(current)
            tables.setdefault(path, line_number)
            continue

        assignment = _ASSIGNMENT.match(line)
        if not assignment:
            continue
        key_parts = _split_dotted_key(assignment.group("key"))
        if not key_parts:
            continue
        path = ".".join([*current, *key_parts])
        assignments.setdefault(path, line_number)

    return assignments, tables


def line_for_field(
    field_path: str,
    assignment_lines: Mapping[str, int],
    table_lines: Mapping[str, int],
) -> int | None:
    """Locate a scalar assignment or an object/table declaration."""
    if field_path in assignment_lines:
        return assignment_lines[field_path]
    if field_path in table_lines:
        return table_lines[field_path]
    return None


def owner_source_locator(file_name: str, line: int, field_path: str) -> dict[str, Any]:
    return {
        "file": file_name,
        "line": line,
        "record": f"line={line};field={field_path}",
        "field_path": field_path,
    }


def build_owner_evidence(
    *,
    evidence_id: str,
    file_name: str,
    line: int,
    field_path: str,
    raw_value: Any,
    parsed_value: Any,
    source_sha256: str,
    unit: str | None = None,
    block_kind: str = "toml_field",
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    locator = owner_source_locator(file_name, line, field_path)
    record: dict[str, Any] = {
        "evidence_id": evidence_id,
        "source": locator,
        "block_kind": block_kind,
        "source_type": "owner_intake",
        "source_sha256": source_sha256,
        "field_path": field_path,
        "original_field_name": field_path,
        "raw_value": json_safe(raw_value),
        "parsed_value": json_safe(parsed_value),
        "unit": unit,
    }
    if extra:
        record.update(json_safe(dict(extra)))
    return record
