"""Strict CP2K syntax validation using the official cp2k-input-tools parser and linter.

The parser loads the bundled CP2K XML input schema and builds a typed AST.  The
CLI linter is also run so that its schema/lint rules are part of the same gate.
No dependency absence is treated as a successful validation.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

def _strip_cp2k_comments(text: str) -> str:
    """Remove CP2K inline comments while preserving quoted include filenames."""
    cleaned: list[str] = []
    for raw_line in text.splitlines():
        quoted = False
        quote_char = ""
        line = raw_line
        for index, char in enumerate(raw_line):
            if char in {"'", '"'}:
                if not quoted:
                    quoted, quote_char = True, char
                elif char == quote_char:
                    quoted, quote_char = False, ""
            elif char in {"!", "#"} and not quoted:
                line = raw_line[:index]
                break
        cleaned.append(line.rstrip())
    return "\n".join(cleaned) + ("\n" if text.endswith(("\n", "\r")) else "")



def validate_cp2k_deck_syntax(
    deck_text: str,
    *,
    cp2k_version: str | None = None,
    strict: bool = True,
) -> dict[str, Any]:
    """Validate CP2K input syntax, schema placement, values and lint rules.

    Returns PASS, FAIL, or BLOCKED.  BLOCKED is intentionally distinct from a
    valid deck and must be propagated by callers in strict mode.
    """
    if not isinstance(deck_text, str) or not deck_text.strip():
        return {"status": "FAIL", "errors": ["CP2K deck must be non-empty UTF-8 text"]}
    try:
        from cp2k_input_tools.parser import CP2KInputParserSimplified
    except ImportError as exc:
        return {
            "status": "BLOCKED",
            "errors": [f"missing required dependency cp2k-input-tools: {exc}"],
            "hint": "Install cp2k-input-tools==0.9.3; strict CP2K syntax validation cannot be skipped.",
            "cp2k_version": cp2k_version,
        }

    parser = CP2KInputParserSimplified()
    normalized_text = _strip_cp2k_comments(deck_text)
    try:
        # The CP2K XML parser expects comment-free statements. Normalize both
        # inline comment markers without touching quoted filenames.
        ast = parser.parse(io.StringIO(normalized_text))
    except Exception as exc:  # upstream parser exceptions carry line/context details
        return {
            "status": "FAIL",
            "errors": [f"CP2K XML-schema AST parse failed: {type(exc).__name__}: {exc}"],
            "cp2k_version": cp2k_version,
        }

    linter = shutil.which("cp2klint")
    if not linter:
        if strict:
            return {
                "status": "BLOCKED",
                "errors": ["cp2klint executable is unavailable although cp2k-input-tools imported"],
                "hint": "Install the cp2k-input-tools package with its console scripts on PATH.",
                "cp2k_version": cp2k_version,
            }
        return {"status": "PASS", "ast": ast, "lint": "NOT_RUN", "cp2k_version": cp2k_version}

    with tempfile.TemporaryDirectory(prefix="cp2k-ast-guard-") as directory:
        deck_path = Path(directory) / "input.inp"
        deck_path.write_text(normalized_text, encoding="utf-8", newline="\n")
        try:
            completed = subprocess.run(
                [linter, str(deck_path)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "status": "BLOCKED",
                "errors": [f"cp2klint could not run: {type(exc).__name__}: {exc}"],
                "cp2k_version": cp2k_version,
            }
    if completed.returncode != 0:
        detail = (completed.stdout + "\n" + completed.stderr).strip()
        return {
            "status": "FAIL",
            "errors": [detail or f"cp2klint exited with status {completed.returncode}"],
            "cp2k_version": cp2k_version,
        }
    return {
        "status": "PASS",
        "ast": ast,
        "lint": "PASS",
        "cp2klint_returncode": completed.returncode,
        "cp2k_version": cp2k_version,
        "schema_source": "cp2k-input-tools bundled CP2K XML schema",
    }


__all__ = ["validate_cp2k_deck_syntax"]
