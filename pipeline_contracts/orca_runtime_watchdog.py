"""Small, read-only ORCA stdout watchdog for common terminal failures."""
from __future__ import annotations

import re
from typing import Any

_MEMORY_RE = re.compile(
    r"(?i)(?:out\s+of\s+memory|not\s+enough\s+memory|insufficient\s+memory|"
    r"memory\s+allocation\s+failed|cannot\s+allocate\s+memory|failed\s+to\s+allocate)"
)
_SCF_FAILURE_RE = re.compile(
    r"(?i)(?:SCF\s+(?:NOT\s+CONVERGED|DID\s+NOT\s+CONVERGE|CONVERGENCE\s+FAILURE)|"
    r"SCF\s+FAILED\s+TO\s+CONVERGE|THE\s+SCF\s+NOT\s+CONVERGED)"
)
_ERROR_TERMINATION_RE = re.compile(r"(?i)ORCA\s+finished\s+by\s+error\s+termination")
_NORMAL_RE = re.compile(r"(?i)ORCA\s+TERMINATED\s+NORMALLY")


def inspect_orca_runtime_health(output_text: str, *, job_id: str | None = None) -> dict[str, Any]:
    """Classify only explicit ORCA runtime markers; never infer healthy completion."""
    if not isinstance(output_text, str):
        raise TypeError("output_text must be a string")
    lines = output_text.splitlines()
    rules = (
        ("ORCA_OUT_OF_MEMORY", "FAILED_TERMINAL", "STOP_AND_ESCALATE", _MEMORY_RE),
        ("ORCA_ERROR_TERMINATION", "FAILED_TERMINAL", "STOP_AND_ESCALATE", _ERROR_TERMINATION_RE),
        ("ORCA_SCF_NOT_CONVERGED", "FAILED_TERMINAL", "REVIEW_SCF_SETTINGS", _SCF_FAILURE_RE),
    )
    for code, status, action, pattern in rules:
        matches = [
            {"line": index + 1, "text": line.strip()}
            for index, line in enumerate(lines) if pattern.search(line)
        ]
        if matches:
            return {
                "schema_version": "1.0.0",
                "engine": "ORCA",
                "status": status,
                "pathology_code": code,
                "recommended_action": action,
                "evidence_lines": matches[-8:],
                "job_id": job_id,
            }
    normal = [
        {"line": index + 1, "text": line.strip()}
        for index, line in enumerate(lines) if _NORMAL_RE.search(line)
    ]
    if normal:
        return {
            "schema_version": "1.0.0",
            "engine": "ORCA",
            "status": "COMPLETED",
            "pathology_code": None,
            "recommended_action": "NO_ACTION",
            "evidence_lines": normal[-1:],
            "job_id": job_id,
        }
    return {
        "schema_version": "1.0.0",
        "engine": "ORCA",
        "status": "INCOMPLETE",
        "pathology_code": None,
        "recommended_action": "CONTINUE_MONITORING",
        "evidence_lines": [],
        "job_id": job_id,
    }


__all__ = ["inspect_orca_runtime_health"]
