"""Local-only real execution configuration. No secrets belong in the repository."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping


class RuntimeConfigError(RuntimeError):
    pass


def _resolve(value: str | None, *, base: Path) -> Path | None:
    if not value:
        return None
    expanded = os.path.expandvars(os.path.expanduser(str(value)))
    path = Path(expanded)
    return (path if path.is_absolute() else base / path).resolve()


def load_runtime_config(path: str | Path) -> dict[str, Any]:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise RuntimeConfigError(
            f"Real execution configuration not found: {source}. "
            "Create .pipeline/runtime.local.json from .pipeline/runtime.local.example.json."
        )
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"Cannot read runtime configuration {source}: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("schema_version") != "1.0":
        raise RuntimeConfigError("runtime config must be a JSON object with schema_version='1.0'")
    payload["_config_path"] = str(source)
    payload["_config_dir"] = str(source.parent)
    base = source.parent

    for key in ("active_project_root", "python_executable"):
        if payload.get(key):
            resolved = _resolve(payload[key], base=base)
            payload[key] = str(resolved)

    data = payload.setdefault("data_analysis", {})
    if not isinstance(data, dict):
        raise RuntimeConfigError("data_analysis must be an object")
    for key in ("source_root", "project_root"):
        if data.get(key):
            data[key] = str(_resolve(data[key], base=base))

    cst = payload.setdefault("chem_scitoolkit", {})
    if not isinstance(cst, dict):
        raise RuntimeConfigError("chem_scitoolkit must be an object")
    if cst.get("source_root"):
        cst["source_root"] = str(_resolve(cst["source_root"], base=base))

    input_files = payload.setdefault("input_files", {})
    if not isinstance(input_files, dict):
        raise RuntimeConfigError("input_files must be an object")
    for key in ("basis", "potential"):
        if input_files.get(key):
            input_files[key] = str(_resolve(input_files[key], base=base))

    backends = payload.setdefault("hpc_backends", {})
    if not isinstance(backends, dict):
        raise RuntimeConfigError("hpc_backends must be an object")
    for backend_name, profile in backends.items():
        if not isinstance(profile, dict):
            raise RuntimeConfigError(f"hpc_backends.{backend_name} must be an object")
        command = profile.get("command", [])
        if not isinstance(command, list):
            raise RuntimeConfigError(f"hpc_backends.{backend_name}.command must be an argv array")
        profile["command"] = [
            os.path.expandvars(os.path.expanduser(str(part))) for part in command
        ]
        if profile.get("job_record_project_root"):
            profile["job_record_project_root"] = str(
                _resolve(profile["job_record_project_root"], base=base)
            )
    return payload


def validate_runtime_for_backend(
    config: Mapping[str, Any], backend_id: str, resource_profile: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve only the native callable and backend-owned resource-profile ID.

    Connection settings, remote paths, credentials, launch scripts and scheduler
    policy deliberately do not exist in the Pipeline runtime configuration.
    """
    if backend_id not in {"ucas", "beilong"}:
        raise RuntimeConfigError(f"unsupported HPC backend {backend_id!r}")
    backend = dict((config.get("hpc_backends") or {}).get(backend_id) or {})
    if not backend:
        raise RuntimeConfigError(f"No local runtime profile configured for HPC backend {backend_id!r}")
    if backend.get("enabled") is not True:
        raise RuntimeConfigError(f"HPC backend {backend_id!r} is not enabled in local runtime config")
    command = backend.get("command")
    if not isinstance(command, list) or not command or any(
        not isinstance(part, str) or not part.strip() for part in command
    ):
        raise RuntimeConfigError(
            f"HPC backend {backend_id!r} has no native callable command; expected hpc_backends.{backend_id}.command as a non-empty argv array"
        )
    profiles = config.get("resource_profiles") or {}
    if not isinstance(profiles, Mapping) or resource_profile not in profiles:
        raise RuntimeConfigError(
            f"Backend-owned resource profile {resource_profile!r} is not declared in local runtime config"
        )
    declared = profiles[resource_profile]
    if isinstance(declared, str):
        declared_backend = declared
    elif isinstance(declared, Mapping):
        declared_backend = str(declared.get("backend_id") or "")
    else:
        declared_backend = ""
    if declared_backend != backend_id:
        raise RuntimeConfigError(
            f"Resource profile {resource_profile!r} is not owned by backend {backend_id!r}"
        )
    return backend, {"backend_id": backend_id, "profile": resource_profile}
