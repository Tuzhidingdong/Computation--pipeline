"""Structured CP2K AST construction and deterministic serialization."""
from __future__ import annotations

import copy
import io
import re
from pathlib import Path
from collections.abc import Mapping, MutableMapping, Sequence
from typing import Any



class _UnitPrefixedFloat(float):
    """Numeric AST value retaining the lexical unit prefix for serialization."""

    def __new__(cls, value: float, unit: str, lexical_value: str):
        instance = super().__new__(cls, value)
        instance.unit = str(unit)
        instance.lexical_value = str(lexical_value)
        return instance

    def __str__(self) -> str:
        return f"[{self.unit}] {self.lexical_value}"

    def __reduce__(self):
        """Preserve explicit units when AST trees are copied or deep-copied."""
        return (type(self), (float(self), self.unit, self.lexical_value))


class CP2KASTError(ValueError):
    """Raised when a structured CP2K tree edit is ambiguous or malformed."""


def _parts(path: str | Sequence[str]) -> list[str]:
    if isinstance(path, str):
        values = [item for item in path.replace("/", ".").split(".") if item]
    elif isinstance(path, Sequence) and not isinstance(path, (bytes, bytearray)):
        values = [str(item).strip() for item in path]
    else:
        raise CP2KASTError("CP2K AST path must be a dotted string or sequence")
    if not values or any(not item or item != item.strip() for item in values):
        raise CP2KASTError("CP2K AST path contains an empty section name")
    return values


def _normal(name: str) -> str:
    return str(name).lstrip("+").casefold()


def _key(mapping: Mapping[str, Any], name: str) -> str | None:
    matches = [key for key in mapping if _normal(str(key)) == _normal(name)]
    if len(matches) > 1:
        raise CP2KASTError(f"ambiguous CP2K AST key {name!r}: {matches!r}")
    return matches[0] if matches else None


def _mapping_at(tree: MutableMapping[str, Any], path: Sequence[str], *, create: bool) -> MutableMapping[str, Any]:
    node: MutableMapping[str, Any] = tree
    for name in path:
        key = _key(node, name)
        if key is None:
            if not create:
                raise CP2KASTError(f"CP2K AST section {name!r} does not exist")
            key = name.casefold()
            node[key] = {}
        value = node[key]
        if isinstance(value, list):
            if len(value) != 1 or not isinstance(value[0], MutableMapping):
                raise CP2KASTError(f"CP2K AST path {name!r} resolves to repeated sections")
            value = value[0]
        if not isinstance(value, MutableMapping):
            raise CP2KASTError(f"CP2K AST path {name!r} is not a section")
        node = value
    return node


def _normalize_legacy_cell_units(deck_text: str) -> str:
    """Translate legacy CELL/UNIT syntax to CP2K 2025.2 per-keyword units.

    CP2K 2025.2 input XML declares CELL/A, B and C with angstrom defaults
    and no CELL/UNIT keyword. Older decks used a section-level UNIT token.
    Moving that unit onto A/B/C preserves the physical vectors and lets the
    strict 2025.2 parser validate the normalized input.
    """
    lines = deck_text.splitlines(keepends=True)
    section_stack: list[str] = []
    cell_unit: str | None = None
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("&"):
            tokens = stripped[1:].split()
            if tokens and tokens[0].casefold() == "end":
                closing = tokens[1].casefold() if len(tokens) > 1 else None
                if section_stack and (closing is None or section_stack[-1] == closing):
                    section_stack.pop()
                    if not any(name == "cell" for name in section_stack):
                        cell_unit = None
                output.append(line)
                continue
            section_name = tokens[0].casefold() if tokens else ""
            section_stack.append(section_name)
            if section_name == "cell":
                cell_unit = None
            output.append(line)
            continue

        if section_stack and section_stack[-1] == "cell":
            commentless, marker, comment = line.partition("!")
            fields = commentless.split()
            if fields and fields[0].casefold() == "unit":
                if len(fields) != 2 or not fields[1]:
                    raise CP2KASTError("legacy CELL/UNIT must declare exactly one unit token")
                cell_unit = fields[1]
                continue
            if cell_unit and fields and fields[0].casefold() in {"a", "b", "c"}:
                has_inline_unit = any(
                    token.startswith("[") and token.endswith("]") for token in fields[1:]
                )
                if not has_inline_unit:
                    indent = line[:len(line) - len(line.lstrip())]
                    remainder = commentless.lstrip().split(None, 1)
                    values = remainder[1] if len(remainder) > 1 else ""
                    replacement = f"{indent}{fields[0]} [{cell_unit}] {values}".rstrip()
                    if marker:
                        replacement += "!" + comment
                    elif line.endswith(("\n", "\r")):
                        replacement += "\n"
                    output.append(replacement)
                    continue
        # CP2K 2025.2's XML enum uses DFTD3(BJ). Normalize the legacy
        # shorthand while parsing older decks so the AST never contains an
        # enum value rejected by the target schema.
        if section_stack and section_stack[-1] == "pair_potential":
            commentless, marker, comment = line.partition("!")
            fields = commentless.split()
            if len(fields) >= 2 and fields[0].casefold() == "type" and fields[1].casefold() == "d3(bj)":
                indent = line[:len(line) - len(line.lstrip())]
                replacement = f"{indent}{fields[0]} DFTD3(BJ)"
                if len(fields) > 2:
                    replacement += " " + " ".join(fields[2:])
                if marker:
                    replacement += "!" + comment
                elif line.endswith(("\n", "\r")):
                    replacement += "\n"
                output.append(replacement)
                continue
        output.append(line)
    return "".join(output)



def _scan_cp2k_structure(lines: Sequence[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Scan section blocks and direct keywords without imposing CP2K schema rules."""
    stack: list[dict[str, Any]] = []
    sections: list[dict[str, Any]] = []
    keywords: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        source = line.split("!", 1)[0].strip()
        if not source:
            continue
        if source.startswith("&"):
            match = re.match(r"^&([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*))?$", source)
            if not match:
                continue
            name = match.group(1).upper()
            if name == "END":
                if stack:
                    closing = (match.group(2) or "").strip().split()
                    if not closing or closing[0].upper() == stack[-1]["name"]:
                        stack[-1]["end"] = index
                        stack.pop()
                continue
            record = {
                "name": name,
                "start": index,
                "end": None,
                "parent": stack[-1] if stack else None,
            }
            sections.append(record)
            stack.append(record)
            continue
        if stack:
            match = re.match(r"^([A-Za-z][A-Za-z0-9_-]*)\s+(.+?)\s*$", source)
            if match:
                keywords.append({
                    "name": match.group(1).upper(),
                    "index": index,
                    "value": match.group(2),
                    "parent": stack[-1],
                })
    return sections, keywords


def _reindent_block(block: Sequence[str], target_indent: int) -> list[str]:
    """Shift a section block's indentation while preserving relative nesting."""
    if not block:
        return []
    first = block[0]
    current_indent = len(first) - len(first.lstrip(" \t"))
    delta = target_indent - current_indent
    shifted: list[str] = []
    for line in block:
        if not line.strip():
            shifted.append(line)
            continue
        if delta >= 0:
            shifted.append((" " * delta) + line)
        else:
            remove = min(-delta, len(line) - len(line.lstrip(" \t")))
            shifted.append(line[remove:])
    return shifted


def _move_section_block(
    lines: list[str],
    section: Mapping[str, Any],
    insertion_index: int,
    target_indent: int,
) -> list[str]:
    start = int(section["start"])
    end = section.get("end")
    if end is None or int(end) < start:
        return lines
    end = int(end)
    block = _reindent_block(lines[start:end + 1], target_indent)
    remaining = lines[:start] + lines[end + 1:]
    if insertion_index > end:
        insertion_index -= (end - start + 1)
    insertion_index = max(0, min(insertion_index, len(remaining)))
    return remaining[:insertion_index] + block + remaining[insertion_index:]


def normalize_legacy_cp2k_deck(deck_text: str) -> str:
    """Move known legacy misplaced CP2K nodes before strict schema parsing.

    This is a syntax migration, not a permissive parser: ambiguous duplicates
    remain untouched and are rejected by CP2KInputParserSimplified.
    """
    if not isinstance(deck_text, str) or not deck_text:
        return deck_text
    lines = deck_text.splitlines()
    if not lines:
        return deck_text

    # EXT_RESTART is a root-level section. Older generated decks placed it
    # below GLOBAL or FORCE_EVAL; move the complete section without losing its
    # restart controls or comments.
    sections, _keywords = _scan_cp2k_structure(lines)
    misplaced_ext = [
        item for item in sections
        if item["name"] == "EXT_RESTART" and item["parent"] is not None
        and item.get("end") is not None
    ]
    for item in sorted(misplaced_ext, key=lambda value: int(value["start"]), reverse=True):
        sections_now, _ = _scan_cp2k_structure(lines)
        current = next(
            (candidate for candidate in sections_now
             if candidate["name"] == "EXT_RESTART" and candidate["parent"] is not None
             and candidate.get("end") is not None
             and candidate["start"] < len(lines)
             and lines[int(candidate["start"])].lstrip().upper().startswith("&EXT_RESTART")),
            None,
        )
        if current is None or current["parent"] is None:
            continue
        top_force_eval = next(
            (candidate for candidate in sections_now
             if candidate["name"] == "FORCE_EVAL" and candidate["parent"] is None),
            None,
        )
        insertion = int(top_force_eval["start"]) if top_force_eval else 0
        lines = _move_section_block(lines, current, insertion, 0)

    # A few legacy writers emitted SCF as a FORCE_EVAL sibling of DFT. CP2K
    # requires it inside DFT; move only when the owning FORCE_EVAL has exactly
    # one DFT target, leaving ambiguity for the strict parser to reject.
    sections, _keywords = _scan_cp2k_structure(lines)
    misplaced_scf = [
        item for item in sections
        if item["name"] == "SCF" and item["parent"] is not None
        and item["parent"]["name"] == "FORCE_EVAL" and item.get("end") is not None
    ]
    for item in sorted(misplaced_scf, key=lambda value: int(value["start"]), reverse=True):
        sections_now, _ = _scan_cp2k_structure(lines)
        current = next(
            (candidate for candidate in sections_now
             if candidate["name"] == "SCF" and candidate.get("end") is not None
             and candidate["parent"] is not None
             and candidate["parent"]["name"] == "FORCE_EVAL"),
            None,
        )
        if current is None:
            continue
        force_eval = current["parent"]
        targets = [
            candidate for candidate in sections_now
            if candidate["name"] == "DFT" and candidate["parent"] is force_eval
            and candidate.get("end") is not None
        ]
        if len(targets) != 1:
            continue
        dft = targets[0]
        dft_indent = len(lines[int(dft["start"])]) - len(lines[int(dft["start"])].lstrip(" \t"))
        lines = _move_section_block(
            lines, current, int(dft["end"]), dft_indent + 2
        )

    # WFN_RESTART_FILE_NAME is a direct DFT keyword, not an SCF keyword.
    # Retain the full value/comment and place it before the SCF child.
    sections, keywords = _scan_cp2k_structure(lines)
    misplaced_wfn = [
        item for item in keywords
        if item["name"] == "WFN_RESTART_FILE_NAME"
        and item["parent"]["name"] == "SCF"
        and item["parent"].get("parent") is not None
        and item["parent"]["parent"]["name"] == "DFT"
    ]
    for item in sorted(misplaced_wfn, key=lambda value: int(value["index"]), reverse=True):
        sections_now, keywords_now = _scan_cp2k_structure(lines)
        current = next(
            (candidate for candidate in keywords_now
             if candidate["name"] == "WFN_RESTART_FILE_NAME"
             and candidate["parent"]["name"] == "SCF"
             and candidate["index"] < len(lines)),
            None,
        )
        if current is None:
            continue
        scf = current["parent"]
        dft = scf["parent"]
        dft_indent = len(lines[int(dft["start"])]) - len(lines[int(dft["start"])].lstrip(" \t"))
        original = lines[int(current["index"])]
        content = original.lstrip(" \t")
        replacement = (" " * (dft_indent + 2)) + content
        lines.pop(int(current["index"]))
        scf_start = int(scf["start"])
        lines.insert(scf_start, replacement)

    # Legacy templates sometimes put MGRID-only cutoff keywords directly in
    # DFT. Move them into its single MGRID child, creating that section only
    # when no MGRID exists. Multiple MGRID targets are not guessed or merged.
    sections, keywords = _scan_cp2k_structure(lines)
    misplaced_grid = [
        item for item in keywords
        if item["name"] in {"CUTOFF", "REL_CUTOFF"}
        and item["parent"]["name"] == "DFT"
    ]
    dft_groups: dict[int, list[dict[str, Any]]] = {}
    for item in misplaced_grid:
        dft = item["parent"]
        dft_groups.setdefault(int(dft["start"]), []).append(item)
    for dft_start in sorted(dft_groups, reverse=True):
        sections_now, keywords_now = _scan_cp2k_structure(lines)
        dft = next(
            (candidate for candidate in sections_now
             if candidate["name"] == "DFT" and candidate["start"] == dft_start
             and candidate.get("end") is not None),
            None,
        )
        if dft is None:
            continue
        direct = [
            candidate for candidate in keywords_now
            if candidate["parent"] is dft and candidate["name"] in {"CUTOFF", "REL_CUTOFF"}
        ]
        if not direct:
            continue
        mgrid = [
            candidate for candidate in sections_now
            if candidate["name"] == "MGRID" and candidate["parent"] is dft
            and candidate.get("end") is not None
        ]
        if len(mgrid) > 1:
            continue
        dft_indent = len(lines[int(dft["start"])]) - len(lines[int(dft["start"])].lstrip(" \t"))
        raw_lines = [lines[int(item["index"])] for item in direct]
        for item in sorted(direct, key=lambda value: int(value["index"]), reverse=True):
            lines.pop(int(item["index"]))
        if mgrid:
            # Re-scan after deleting the misplaced DFT-level keyword lines so
            # the MGRID end index remains correct even when those lines came
            # before the existing MGRID section.
            sections_after, _ = _scan_cp2k_structure(lines)
            dft_after = next(
                (candidate for candidate in sections_after
                 if candidate["name"] == "DFT" and candidate["start"] == dft_start
                 and candidate.get("end") is not None),
                None,
            )
            targets_after = [
                candidate for candidate in sections_after
                if dft_after is not None and candidate["name"] == "MGRID"
                and candidate["parent"] is dft_after and candidate.get("end") is not None
            ]
            if len(targets_after) != 1:
                continue
            target = targets_after[0]
            target_indent = len(lines[int(target["start"])]) - len(lines[int(target["start"])].lstrip(" \t")) + 2
            moved = _reindent_block(raw_lines, target_indent)
            end_index = int(target["end"])
            lines[end_index:end_index] = moved
        else:
            moved = _reindent_block(raw_lines, dft_indent + 4)
            block = [
                (" " * (dft_indent + 2)) + "&MGRID",
                *moved,
                (" " * (dft_indent + 2)) + "&END MGRID",
            ]
            # Re-scan after removing the keywords because line numbers shifted.
            sections_after, _ = _scan_cp2k_structure(lines)
            dft_after = next(
                (candidate for candidate in sections_after
                 if candidate["name"] == "DFT" and candidate.get("end") is not None
                 and candidate["start"] == dft_start),
                None,
            )
            if dft_after is not None:
                lines[int(dft_after["end"]):int(dft_after["end"])] = block

    return "\n".join(lines) + ("\n" if deck_text.endswith(("\n", "\r")) else "")


def _restore_explicit_vibrational_units(tree: dict[str, Any], deck_text: str) -> None:
    """Keep requested unit prefixes for vibration controls in the simplified AST."""
    sections, keywords = _scan_cp2k_structure(deck_text.splitlines())
    for section in sections:
        if section["name"] != "VIBRATIONAL_ANALYSIS":
            continue
        node = _mapping_at(tree, ("vibrational_analysis",), create=False)
        for item in keywords:
            if item["parent"] is not section:
                continue
            name = item["name"]
            if name not in {"DX", "TC_TEMPERATURE", "TC_PRESSURE"}:
                continue
            match = re.match(
                r"^\s*(?:DX|TC_TEMPERATURE|TC_PRESSURE)\s+\[([^\]]+)\]\s+"
                r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?)\s*$",
                deck_text.splitlines()[int(item["index"])],
                re.IGNORECASE,
            )
            if not match:
                continue
            key = _key(node, name)
            if key is not None:
                # Keep the explicit lexical value/unit while retaining a real
                # numeric object for float(), comparisons and arithmetic.
                node[key] = _UnitPrefixedFloat(
                    float(match.group(2)), match.group(1), match.group(2)
                )


def _restore_explicit_aliases(tree: dict[str, Any], deck_text: str) -> None:
    """Preserve explicit CP2K keyword aliases across parser/serializer round-trips."""
    if re.search(r"(?im)^[ \t]*PSOLVER\b", deck_text):
        try:
            poisson = _mapping_at(tree, ("force_eval", "dft", "poisson"), create=False)
        except CP2KASTError:
            poisson = None
        if poisson is not None:
            canonical = _key(poisson, "poisson_solver")
            alias = _key(poisson, "psolver")
            if canonical is not None and alias is None:
                poisson["psolver"] = poisson.pop(canonical)

    # CP2K 2025.2 names this keyword NBUFFER and lists NBROYDEN as an alias.
    # Preserve caller spelling so an AST reparse does not create both fields
    # when the runtime policy upserts the explicitly requested NBROYDEN value.
    if re.search(r"(?im)^[ \t]*NBROYDEN\b", deck_text):
        try:
            mixing = _mapping_at(tree, ("force_eval", "dft", "scf", "mixing"), create=False)
        except CP2KASTError:
            mixing = None
        if mixing is not None:
            canonical = _key(mixing, "nbuffer")
            alias = _key(mixing, "nbroyden")
            if canonical is not None and alias is None:
                mixing["nbroyden"] = mixing.pop(canonical)



def _section_parameter_headers(ast: Mapping[str, Any]) -> dict[str, str]:
    """Return CP2K lexical forms for boolean section parameters."""
    overrides: dict[str, str] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for value in node:
                walk(value)
            return
        if not isinstance(node, Mapping):
            return
        for key, value in node.items():
            if isinstance(value, Mapping):
                name = str(key).lstrip("&+").upper()
                parameter = value.get("_", None)
                if parameter is not None:
                    truth = str(parameter).strip().casefold() in {
                        "true", "t", ".true.", "1", "yes", "y", "on"
                    }
                    false = str(parameter).strip().casefold() in {
                        "false", "f", ".false.", "0", "no", "n", "off"
                    }
                    if name == "SMEAR" and (truth or false):
                        overrides[name] = "ON" if truth else "OFF"
                    elif name == "CENTER_COORDINATES" and (truth or false):
                        overrides[name] = "T" if truth else "F"
                walk(value)
            elif isinstance(value, list):
                walk(value)

    walk(ast)
    return overrides


def _normalize_integral_float_tokens(rendered: str) -> str:
    """Avoid unstable '.0' spellings for integer-valued CP2K keyword arguments."""
    output: list[str] = []
    for line in rendered.splitlines():
        match = re.match(r"^([ \t]*)([A-Z][A-Z0-9_]*)\s+(.*)$", line)
        if match and match.group(2) in {"ABC", "A", "B", "C"}:
            values = re.sub(r"(?<![\w.])([+-]?\d+)\.0(?=\s|$)", r"\1", match.group(3))
            line = f"{match.group(1)}{match.group(2)} {values}"
        output.append(line)
    return "\n".join(output) + ("\n" if rendered.endswith(("\n", "\r")) else "")

def parse_to_ast(deck_text: str, *, base_dir: str | Path | None = None) -> dict[str, Any]:
    """Parse a CP2K input deck into the cp2k-input-tools simplified AST."""
    if not isinstance(deck_text, str) or not deck_text.strip():
        raise CP2KASTError("CP2K input deck must be non-empty text")
    try:
        # Keep the CP2K-only runtime dependency lazy: importing the common
        # pipeline package must not make ORCA/LAMMPS users install CP2K tools.
        from cp2k_input_tools.parser import CP2KInputParserSimplified

        normalized_text = normalize_legacy_cp2k_deck(_normalize_legacy_cell_units(deck_text))
        tree = CP2KInputParserSimplified(
            base_dir=str(base_dir) if base_dir is not None else "."
        ).parse(io.StringIO(normalized_text))
    except Exception as exc:
        raise CP2KASTError(f"CP2K AST parse failed: {type(exc).__name__}: {exc}") from exc
    if not isinstance(tree, Mapping):
        raise CP2KASTError("CP2K parser returned a non-mapping AST")
    result = copy.deepcopy(dict(tree))
    _restore_explicit_aliases(result, normalized_text)
    _restore_explicit_vibrational_units(result, normalized_text)
    return result


def _merge(target: MutableMapping[str, Any], values: Mapping[str, Any]) -> None:
    for name, value in values.items():
        existing = _key(target, str(name))
        key = existing if existing is not None else str(name).casefold()
        if isinstance(value, Mapping):
            previous = target.get(key)
            if not isinstance(previous, MutableMapping):
                previous = {}
                target[key] = previous
            _merge(previous, value)
        else:
            target[key] = copy.deepcopy(value)


def upsert_section(
    ast: MutableMapping[str, Any],
    section_path: str | Sequence[str],
    values: Mapping[str, Any] | None = None,
    *,
    replace: bool = False,
) -> MutableMapping[str, Any]:
    """Create or merge a section at the full path and return the section."""
    parts = _parts(section_path)
    parent = _mapping_at(ast, parts[:-1], create=True)
    name = parts[-1]
    key = _key(parent, name)
    if key is None:
        key = name.casefold()
        parent[key] = {}
    current = parent[key]
    if isinstance(current, list):
        if len(current) != 1 or not isinstance(current[0], MutableMapping):
            raise CP2KASTError(f"ambiguous repeated section {'.'.join(parts)!r}")
        current = current[0]
    if not isinstance(current, MutableMapping):
        raise CP2KASTError(f"section {'.'.join(parts)!r} conflicts with a keyword")
    if replace:
        current.clear()
    if values is not None:
        if not isinstance(values, Mapping):
            raise CP2KASTError("section values must be a mapping")
        _merge(current, values)
    return current


def upsert_keyword(
    ast: MutableMapping[str, Any],
    section_path: str | Sequence[str],
    keyword: str,
    value: Any,
) -> MutableMapping[str, Any]:
    """Set a direct keyword, replacing its previous value."""
    section = _mapping_at(ast, _parts(section_path), create=True)
    existing = _key(section, keyword)
    section[existing or keyword.casefold()] = copy.deepcopy(value)
    return section


def remove_section(ast: MutableMapping[str, Any], section_path: str | Sequence[str]) -> int:
    """Remove an addressed section, or every matching section for a bare name."""
    parts = _parts(section_path)
    if len(parts) == 1:
        wanted = _normal(parts[0])
        removed = 0
        def walk(node: MutableMapping[str, Any]) -> None:
            nonlocal removed
            for key in list(node):
                value = node[key]
                if _normal(str(key)) == wanted and isinstance(value, (Mapping, list)):
                    del node[key]
                    removed += 1
                elif isinstance(value, MutableMapping):
                    walk(value)
                elif isinstance(value, list):
                    for child in value:
                        if isinstance(child, MutableMapping):
                            walk(child)
        walk(ast)
        return removed
    parent = _mapping_at(ast, parts[:-1], create=False)
    key = _key(parent, parts[-1])
    if key is None or not isinstance(parent[key], (Mapping, list)):
        return 0
    del parent[key]
    return 1


def upsert_kind_bs(
    ast: MutableMapping[str, Any],
    kind_label: str,
    occupations: Mapping[str, Any],
) -> MutableMapping[str, Any]:
    """Upsert a KIND BS/ALPHA/BETA tree using explicit integer occupations."""
    if not isinstance(kind_label, str) or not kind_label.strip() or not isinstance(occupations, Mapping):
        raise CP2KASTError("KIND label and BS occupations must be explicit")
    kind_root = _mapping_at(ast, ("force_eval", "subsys"), create=False)
    kind_key = _key(kind_root, "kind")
    if kind_key is None:
        raise CP2KASTError("FORCE_EVAL/SUBSYS has no KIND section")
    raw_kinds = kind_root[kind_key]
    selected: MutableMapping[str, Any] | None = None
    if isinstance(raw_kinds, MutableMapping):
        default = raw_kinds.get("_", raw_kinds.get("*"))
        if isinstance(default, str) and default.casefold() == kind_label.casefold():
            selected = raw_kinds
        else:
            label_key = _key(raw_kinds, kind_label)
            if label_key is not None and isinstance(raw_kinds[label_key], MutableMapping):
                selected = raw_kinds[label_key]
            else:
                candidates = [
                    value for value in raw_kinds.values()
                    if isinstance(value, MutableMapping)
                    and str(value.get("_", value.get("*", ""))).casefold() == kind_label.casefold()
                ]
                if len(candidates) == 1:
                    selected = candidates[0]
    elif isinstance(raw_kinds, list):
        candidates = [
            value for value in raw_kinds
            if isinstance(value, MutableMapping)
            and str(value.get("_", value.get("*", ""))).casefold() == kind_label.casefold()
        ]
        if len(candidates) == 1:
            selected = candidates[0]
    if selected is None:
        raise CP2KASTError(f"could not resolve exactly one existing KIND {kind_label!r}")
    bs: dict[str, Any] = {}
    for spin in ("alpha", "beta"):
        values = occupations.get(spin)
        if not isinstance(values, Mapping) or set(values) != {"nel", "l", "n"}:
            raise CP2KASTError(f"KIND {kind_label} BS {spin} must contain explicit nel, l and n")
        normalized: dict[str, list[int]] = {}
        for field in ("nel", "l", "n"):
            raw = values[field]
            sequence = raw if isinstance(raw, (list, tuple)) else [raw]
            if not sequence or any(isinstance(item, bool) or not isinstance(item, int) for item in sequence):
                raise CP2KASTError(f"KIND {kind_label} BS {spin}.{field} must contain integers")
            normalized[field] = list(sequence)
        if len({len(items) for items in normalized.values()}) != 1:
            raise CP2KASTError(f"KIND {kind_label} BS {spin} arrays nel/l/n must have equal lengths")
        bs[spin] = normalized
    _merge(selected, {"bs": bs})
    return selected


def _canonicalize_section_order(ast: dict[str, Any], generator: Any) -> dict[str, Any]:
    """Compensate for CP2KInputGenerator's LIFO sibling-section emission.

    The upstream generator pushes sibling sections in input order and emits
    them from a stack, reversing them on every parse/serialize round-trip.
    Reverse section entries (and repeated section instances) in the tree
    before handing it to the generator. The emitted deck then retains the
    parsed section order and becomes byte-stable after the first serialization.
    """

    def section_xml(parent_xml: Any, key: str) -> Any | None:
        name = str(key)[1:] if str(key).startswith(("&", "+")) else str(key)
        try:
            return generator._get_section(name.upper(), parent_xml)
        except Exception as exc:
            # Only a missing schema section means this is a keyword.
            if type(exc).__name__ == "SectionNotFoundError":
                return None
            raise

    def normalize_section_value(value: Any, section_node: Any) -> Any:
        if isinstance(value, list):
            # Repeated sections are also pushed as a list and later popped LIFO.
            return [
                normalize_mapping(copy.deepcopy(item), section_node)
                if isinstance(item, dict) else copy.deepcopy(item)
                for item in reversed(value)
            ]
        if not isinstance(value, dict):
            return copy.deepcopy(value)

        parameter_node = section_node.find("./SECTION_PARAMETERS")
        if parameter_node is not None and value and all(
            isinstance(item, dict) for item in value.values()
        ):
            valid_names = [
                item.text for item in (
                    list(section_node.iterfind("./KEYWORD/NAME"))
                    + list(section_node.iterfind("./SECTION/NAME"))
                ) if item.text
            ]
            valid_names += [f"+{name}" for name in valid_names]
            # This is the simplified repeated-section form:
            # KIND: {H: {...}, Cu_site: {...}}. Reverse parameter order for
            # the same LIFO reason, then recurse into every parameter payload.
            if not any(str(key).upper() in valid_names for key in value):
                return {
                    key: normalize_mapping(copy.deepcopy(item), section_node)
                    for key, item in reversed(list(value.items()))
                }
        return normalize_mapping(copy.deepcopy(value), section_node)

    def normalize_mapping(content: dict[str, Any], parent_xml: Any) -> dict[str, Any]:
        section_items: list[tuple[str, Any]] = []
        keyword_items: list[tuple[str, Any]] = []
        for key, value in content.items():
            section_node = section_xml(parent_xml, key)
            if section_node is None:
                keyword_items.append((key, copy.deepcopy(value)))
            else:
                section_items.append((key, normalize_section_value(value, section_node)))
        # line_iter emits the last queued sibling first, so reverse them here.
        return dict(list(reversed(section_items)) + keyword_items)

    return normalize_mapping(copy.deepcopy(ast), generator._parse_tree.getroot())


def serialize_ast(ast: Mapping[str, Any]) -> str:
    """Serialize a merged tree using CP2KInputGenerator."""
    if not isinstance(ast, Mapping) or not ast:
        raise CP2KASTError("CP2K AST must be a non-empty mapping")
    try:
        from cp2k_input_tools.generator import CP2KInputGenerator

        # Existing pipeline consumers and CP2K deck fixtures use a 2-space
        # section nesting convention; cp2k-input-tools defaults to 3.
        generator = CP2KInputGenerator(indent_shift=2)
        normalized = _canonicalize_section_order(copy.deepcopy(dict(ast)), generator)
        rendered = "\n".join(
            str(line).rstrip()
            for line in generator.line_iter(normalized)
        ).rstrip() + "\n"
        for name, parameter in _section_parameter_headers(ast).items():
            rendered = re.sub(
                rf"(?im)^(?P<indent>[ \t]*)&{name}\b[^\r\n]*$",
                lambda match: f"{match.group('indent')}&{name} {parameter}",
                rendered,
            )
        rendered = _normalize_integral_float_tokens(rendered)
    except Exception as exc:
        raise CP2KASTError(f"CP2K AST serialization failed: {type(exc).__name__}: {exc}") from exc
    if not rendered.strip():
        raise CP2KASTError("CP2K AST serialization produced an empty deck")
    return rendered


def upsert_interface_sections(
    ast: MutableMapping[str, Any],
    *,
    sccs: Mapping[str, Any] | None = None,
    fixed_atom_indices: Sequence[int] | None = None,
    atom_count: int | None = None,
    components_to_fix: str | Sequence[str] = "XYZ",
    restart_history: Mapping[str, Any] | None = None,
) -> MutableMapping[str, Any]:
    """Insert CP2K 2025.2 interface sections as native AST mappings."""
    if sccs is not None:
        if not isinstance(sccs, Mapping) or not sccs:
            raise CP2KASTError("method.sccs must be a non-empty mapping of CP2K SCCS keywords")
        aliases = {
            "dielectric_constant": "relative_permittivity",
            "epsilon_relative": "relative_permittivity",
            "epsilon_solvent": "relative_permittivity",
        }
        allowed = {
            "alpha", "beta", "delta_rho", "derivative_method", "eps_sccs",
            "eps_scf", "gamma", "max_iter", "method", "mixing",
            "relative_permittivity", "dielectric_constant", "epsilon_relative",
            "epsilon_solvent",
        }
        values: dict[str, Any] = {}
        for raw_name, raw_value in sccs.items():
            if not isinstance(raw_name, str):
                raise CP2KASTError("method.sccs keys must be strings")
            name = raw_name.strip().casefold()
            if name in {"_", "enabled", "on", "section_parameter"}:
                raise CP2KASTError(
                    "method.sccs accepts SCCS keywords only; boolean section parameters such as ON are forbidden"
                )
            if name not in allowed:
                raise CP2KASTError(f"unsupported CP2K 2025.2 SCCS keyword {raw_name!r}")
            canonical = aliases.get(name, name)
            if canonical in values:
                raise CP2KASTError(f"duplicate CP2K SCCS keyword after alias normalization: {canonical}")
            if canonical == "method":
                token = str(raw_value).strip().upper()
                if token not in {"ANDREUSSI", "FATTEBERT-GYGI"}:
                    raise CP2KASTError("SCCS METHOD must be ANDREUSSI or FATTEBERT-GYGI")
                values[canonical] = token
            elif canonical == "derivative_method":
                token = str(raw_value).strip().upper()
                if token not in {"FFT", "CD3", "CD5", "CD7"}:
                    raise CP2KASTError("SCCS DERIVATIVE_METHOD must be FFT, CD3, CD5 or CD7")
                values[canonical] = token
            elif canonical == "max_iter":
                if isinstance(raw_value, bool) or not isinstance(raw_value, int) or raw_value < 1:
                    raise CP2KASTError("SCCS MAX_ITER must be a positive integer")
                values[canonical] = raw_value
            else:
                if isinstance(raw_value, bool):
                    raise CP2KASTError(f"SCCS {canonical.upper()} must be a finite numeric value")
                try:
                    number = float(raw_value)
                except (TypeError, ValueError, OverflowError) as exc:
                    raise CP2KASTError(f"SCCS {canonical.upper()} must be a finite numeric value") from exc
                import math
                if not math.isfinite(number):
                    raise CP2KASTError(f"SCCS {canonical.upper()} must be finite")
                if canonical in {"eps_sccs", "eps_scf", "relative_permittivity", "delta_rho"} and number <= 0:
                    raise CP2KASTError(f"SCCS {canonical.upper()} must be positive")
                values[canonical] = number
        # CP2K 2025.2 defines SCCS SECTION_PARAMETERS as logical=false.
        # A populated SCCS configuration must explicitly enable the model;
        # the valid native spelling is "&SCCS ON".
        values["_"] = "ON"
        upsert_section(ast, "force_eval.dft.sccs", values, replace=True)

    if fixed_atom_indices is not None:
        if atom_count is None or isinstance(atom_count, bool) or not isinstance(atom_count, int) or atom_count < 1:
            raise CP2KASTError("fixed atom generation requires an explicit positive atom_count")
        if isinstance(fixed_atom_indices, (str, bytes)) or not isinstance(fixed_atom_indices, Sequence):
            raise CP2KASTError("fixed_atom_indices must be a zero-based integer list")
        indices: list[int] = []
        seen_zero_based: set[int] = set()
        for value in fixed_atom_indices:
            if isinstance(value, bool) or not isinstance(value, int):
                raise CP2KASTError("fixed_atom_indices must contain only zero-based integers")
            if value < 0 or value >= atom_count:
                raise CP2KASTError(
                    f"fixed atom index {value} is outside the valid zero-based range 0..{atom_count - 1}"
                )
            if value in seen_zero_based:
                raise CP2KASTError(f"fixed_atom_indices contains duplicate atom index {value}")
            seen_zero_based.add(value)
            indices.append(value + 1)
        if not indices:
            raise CP2KASTError("fixed_atom_indices must not be empty when supplied")
        if isinstance(components_to_fix, str):
            component_token = components_to_fix.strip().upper()
        elif isinstance(components_to_fix, Sequence):
            component_token = "".join(str(value).strip().upper() for value in components_to_fix)
        else:
            raise CP2KASTError("fixed atom components must be XYZ or a subset of X/Y/Z")
        if (
            not component_token
            or any(letter not in "XYZ" for letter in component_token)
            or len(set(component_token)) != len(component_token)
        ):
            raise CP2KASTError("fixed atom components must be a unique subset of XYZ")
        component_token = "".join(letter for letter in "XYZ" if letter in component_token)
        upsert_section(
            ast,
            "motion.constraint.fixed_atoms",
            {"components_to_fix": component_token, "list": indices},
            replace=True,
        )

    if restart_history is not None:
        if not isinstance(restart_history, Mapping):
            raise CP2KASTError("method.restart_history must be an object")
        unknown = sorted(set(restart_history) - {"enabled", "each_geo_opt"})
        if unknown:
            raise CP2KASTError("unsupported restart_history field(s): " + ", ".join(map(str, unknown)))
        enabled = restart_history.get("enabled")
        each = restart_history.get("each_geo_opt")
        if enabled is not None and not isinstance(enabled, bool):
            raise CP2KASTError("restart_history.enabled must be a boolean")
        if each is not None and (
            isinstance(each, bool) or not isinstance(each, int) or each < 1
        ):
            raise CP2KASTError("restart_history.each_geo_opt must be a positive integer")
        if enabled is False and each is not None:
            raise CP2KASTError("restart_history.enabled=false conflicts with each_geo_opt")
        if enabled is False:
            section_values: dict[str, Any] = {"_": "OFF"}
        elif each is not None:
            section_values = {"_": "ON", "each": {"geo_opt": each}}
        elif enabled is True:
            section_values = {"_": "ON"}
        else:
            raise CP2KASTError("restart_history requires enabled or each_geo_opt")
        upsert_section(ast, "motion.print.restart_history", section_values, replace=True)

    return ast



def transform_deck(deck_text: str, editor: Any) -> str:
    """Parse, apply a tree editor, and serialize once."""
    tree = parse_to_ast(deck_text)
    editor(tree)
    return serialize_ast(tree)


__all__ = [
    "CP2KASTError", "parse_to_ast", "upsert_section", "upsert_keyword",
    "remove_section", "upsert_kind_bs", "upsert_interface_sections", "serialize_ast", "transform_deck",
    "normalize_legacy_cp2k_deck",
]
