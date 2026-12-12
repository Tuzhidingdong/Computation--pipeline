"""Direct, versioned local-process boundary for native HPC backend CLIs.

Pipeline owns request construction, timeout classification and typed state mapping.
Backend CLIs own every connection, scheduler, job-record and retrieval operation.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse
from urllib.request import url2pathname

CONTRACT_ID = "pipeline-hpc-call"
CONTRACT_VERSION = "1.0.0"
OPERATIONS = frozenset({"capabilities", "preflight", "prepare", "validate_input", "submit", "status", "reconcile", "collect"})
STATES = frozenset({
    "READY", "PREPARED", "SUBMITTED", "QUEUED", "RUNNING",
    "SUBMISSION_UNKNOWN", "COMPLETED", "VALIDATED", "PENDING", "AWAITING_VALIDATION", "UNKNOWN", "FAILED", "BLOCKED", "UNAVAILABLE",
})
_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")

def file_uri_to_path(uri: str) -> Path:
    """Convert a file URI to a native path, including Windows drive/UNC forms.

    urlparse().path alone is not a filesystem path on Windows: a URI such as
    file:///C:/work/result.out has a leading slash before the drive.
    url2pathname performs platform-specific conversion and percent decoding.
    A non-local authority is preserved as a UNC host on Windows and rejected
    on POSIX rather than silently dropping the host.
    """
    parsed = urlparse(str(uri or ""))
    if parsed.scheme.lower() != "file" or not parsed.path:
        raise BackendCallableError("expected a non-empty file:// URI")
    if parsed.query or parsed.fragment:
        raise BackendCallableError("file URI must not include a query or fragment")

    authority = parsed.netloc
    if authority and authority.lower() != "localhost":
        if os.name != "nt":
            raise BackendCallableError("file URI authority is not a local POSIX path")
        # nturl2path expects four leading slashes to preserve a UNC server.
        uri_path = f"////{authority}{parsed.path}"
    else:
        uri_path = parsed.path
    try:
        native_value = url2pathname(uri_path)
    except (OSError, TypeError, UnicodeError, ValueError) as exc:
        raise BackendCallableError("file URI cannot be converted to a native path") from exc
    if not native_value or "\x00" in native_value:
        raise BackendCallableError("file URI resolved to an invalid local path")
    native_path = Path(native_value)
    if not native_path.is_absolute():
        raise BackendCallableError("file URI must resolve to an absolute local path")
    return native_path

class BackendCallableError(RuntimeError):
    """A backend invocation failed before a trustworthy lifecycle result was obtained."""


class BackendCallableUnavailable(BackendCallableError):
    """The configured local backend CLI is missing, incompatible or unavailable."""


class BackendCallableBlocked(BackendCallableError):
    """The backend explicitly blocked an operation or required authorization is absent."""


class BackendSubmissionUnknown(BackendCallableError):
    """Submit may have reached the backend; reconciliation is required, never blind retry."""

    def __init__(self, backend_id: str, invocation_id: str, idempotency_key: str, message: str):
        self.backend_id = backend_id
        self.invocation_id = invocation_id
        self.idempotency_key = idempotency_key
        super().__init__(message)


@dataclass(frozen=True)
class BackendResponse:
    backend_id: str
    operation: str
    invocation_id: str
    state: str
    package_sha256: str | None = None
    backend_interface_version: str | None = None
    backend_workflow_revision: str | None = None
    prepared_reference: str | None = None
    job_reference: Mapping[str, Any] | None = None
    outputs: tuple[Mapping[str, Any], ...] = ()
    diagnostics: tuple[Mapping[str, Any], ...] = ()
    raw: Mapping[str, Any] | None = None


def extract_supported_operations(response_or_payload: Any) -> set[str]:
    """Normalize the published UCAS and BeiLong capability response shapes."""
    payload = getattr(response_or_payload, "raw", None)
    if not isinstance(payload, Mapping):
        payload = response_or_payload if isinstance(response_or_payload, Mapping) else {}
    advertised = payload.get("capabilities") or {}
    if isinstance(advertised, Mapping):
        declared = advertised.get("supported_operations")
        if isinstance(declared, (list, tuple, set)):
            return {str(item) for item in declared if isinstance(item, str) and item.strip()}
        return {
            str(name) for name, detail in advertised.items()
            if isinstance(detail, Mapping) and detail.get("supported") is True
        }
    if isinstance(advertised, (list, tuple, set)):
        return {str(item) for item in advertised if isinstance(item, str) and item.strip()}
    return set()


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def package_identity(package: Mapping[str, Any]) -> tuple[str, str]:
    """Return stable package ID/digest without embedding workstation paths."""
    if not isinstance(package, Mapping):
        raise BackendCallableError("package must be an object")
    inputs = package.get("inputs")
    dependencies = package.get("dependencies", [])
    if not isinstance(inputs, list) or not inputs:
        raise BackendCallableError("package.inputs must be a non-empty array")
    if not isinstance(dependencies, list):
        raise BackendCallableError("package.dependencies must be an array")
    identity = {
        "calculation_operation": str(package.get("calculation_operation") or ""),
        "resource_profile": str(package.get("resource_profile") or ""),
        "requested_outputs": sorted(str(x) for x in package.get("requested_outputs", [])),
        "inputs": [
            {k: item.get(k) for k in ("artifact_id", "sha256", "format_id", "role")}
            for item in inputs if isinstance(item, Mapping)
        ],
        "dependencies": [
            {k: item.get(k) for k in ("reference", "sha256", "format_id", "role", "name")}
            for item in dependencies if isinstance(item, Mapping)
        ],
    }
    if not identity["calculation_operation"] or not identity["resource_profile"]:
        raise BackendCallableError("package must declare calculation_operation and resource_profile")
    for item in identity["inputs"] + identity["dependencies"]:
        if not isinstance(item.get("sha256"), str) or not _HEX_SHA256.fullmatch(item["sha256"]):
            raise BackendCallableError("every package input/dependency must carry a lowercase SHA-256")
    digest = canonical_sha256(identity)
    supplied_digest = package.get("package_sha256")
    if supplied_digest is not None:
        if not isinstance(supplied_digest, str) or not _HEX_SHA256.fullmatch(supplied_digest):
            raise BackendCallableError("supplied package_sha256 must be 64 lowercase hexadecimal characters")
        if package.get("source_kind") == "USER_SUPPLIED":
            # User authorization is already bound to the immutable package
            # receipt/digest; preserve that owner-issued digest for backend
            # authorization verification. All selected file bytes are still
            # independently re-hashed against the manifest below.
            digest = supplied_digest
        elif supplied_digest != digest:
            raise BackendCallableError("supplied package_sha256 differs from the canonical immutable manifest digest")
    package_id = str(package.get("package_id") or ("pkg-" + digest[:24]))
    return package_id, digest


def stable_idempotency_key(backend_id: str, pipeline_reference: Mapping[str, Any], package_sha256: str) -> str:
    if not _HEX_SHA256.fullmatch(str(package_sha256)):
        raise BackendCallableError("package_sha256 must be 64 lowercase hexadecimal characters")
    return canonical_sha256({
        "backend_id": str(backend_id),
        "pipeline_reference": dict(pipeline_reference),
        "package_sha256": str(package_sha256),
    })


def local_file_descriptor(
    path: str | Path, *, role: str, artifact_id: str | None = None,
    format_id: str | None = None, name: str | None = None,
) -> dict[str, Any]:
    """Build a local-only request descriptor after rejecting symlinks and hashing bytes."""
    supplied = Path(path).expanduser()
    if supplied.is_symlink():
        raise BackendCallableError(f"input file for role {role!r} must not be a symlink")
    try:
        resolved = supplied.resolve(strict=True)
    except OSError as exc:
        raise BackendCallableError(f"input file for role {role!r} is unavailable") from exc
    if not resolved.is_file():
        raise BackendCallableError(f"input file for role {role!r} is not a regular file")
    digest = hashlib.sha256()
    with resolved.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    descriptor = {
        "role": str(role),
        "name": str(name or resolved.name),
        "local_path": str(resolved),
        "sha256": digest.hexdigest(),
        "size_bytes": resolved.stat().st_size,
    }
    if artifact_id:
        descriptor["artifact_id"] = str(artifact_id)
    if format_id:
        descriptor["format_id"] = str(format_id)
    return descriptor


class BackendCallableClient:
    """Invoke one backend's configured native CLI without a shell or hidden fallback."""

    def __init__(
        self,
        backend_id: str,
        config: Mapping[str, Any],
        *,
        timeout_seconds: int = 120,
        runner: Any | None = None,
        temp_dir: str | Path | None = None,
    ):
        self.backend_id = str(backend_id)
        self.config = dict(config)
        default_protocol = "beilong_hpc_cli_v1" if self.backend_id == "beilong" else "pipeline_hpc_callable_v1"
        self.protocol = str(self.config.get("protocol") or default_protocol)
        if self.protocol not in {"pipeline_hpc_callable_v1", "ucas_hpc_cli_v1", "beilong_hpc_cli_v1"}:
            raise BackendCallableUnavailable(f"unsupported native backend protocol {self.protocol!r}")
        if self.protocol == "beilong_hpc_cli_v1" and self.backend_id != "beilong":
            raise BackendCallableUnavailable("beilong_hpc_cli_v1 can only be used with backend_id='beilong'")
        if self.protocol == "ucas_hpc_cli_v1" and self.backend_id != "ucas":
            raise BackendCallableUnavailable("ucas_hpc_cli_v1 can only be used with backend_id='ucas'")
        self.timeout_seconds = max(1, min(int(timeout_seconds), 900))
        command = self.config.get("command")
        if not isinstance(command, list) or not command or any(
            not isinstance(part, str) or not part.strip() for part in command
        ):
            raise BackendCallableUnavailable(
                f"{self.backend_id} native callable is not configured: hpc_backends.{self.backend_id}.command must be a non-empty argv array"
            )
        self.command = [part.strip() for part in command]
        self.runner = runner or subprocess.run
        self.temp_dir = Path(temp_dir).expanduser().resolve() if temp_dir else None

    def invoke(
        self,
        operation: str,
        *,
        invocation_id: str,
        idempotency_key: str,
        pipeline_reference: Mapping[str, Any],
        package: Mapping[str, Any] | None = None,
        package_sha256: str | None = None,
        authorization: Mapping[str, Any] | None = None,
        authorization_source: str | None = None,
        prepared_reference: str | None = None,
        backend_job_reference: Mapping[str, Any] | None = None,
        resource_overrides: Mapping[str, Any] | None = None,
        engine_name: str | None = None,
    ) -> BackendResponse:
        operation = str(operation)
        if operation not in OPERATIONS:
            raise BackendCallableError(f"unsupported backend operation: {operation}")
        if not invocation_id or not idempotency_key:
            raise BackendCallableError("invocation_id and idempotency_key are required")
        if not isinstance(pipeline_reference, Mapping):
            raise BackendCallableError("pipeline_reference must be an object")
        # UCAS keeps the historical local protocol selector for configuration
        # compatibility, but its CLI now consumes the shared Pipeline contract.
        package_payload = dict(package) if package is not None else None
        body: dict[str, Any] = {
            "contract_id": CONTRACT_ID,
            "contract_version": CONTRACT_VERSION,
            "backend_id": self.backend_id,
            "operation": operation,
            "invocation_id": str(invocation_id),
            "idempotency_key": str(idempotency_key),
            "pipeline_reference": dict(pipeline_reference),
            "package": package_payload,
            "package_sha256": package_sha256,
            "authorization": dict(authorization) if authorization is not None else None,
            "prepared_reference": prepared_reference,
            "backend_job_reference": dict(backend_job_reference) if backend_job_reference is not None else None,
        }
        selected_engine_name = (
            engine_name
            or (package_payload or {}).get("engine_name")
            or pipeline_reference.get("engine_name")
        )
        if selected_engine_name is not None:
            if not isinstance(selected_engine_name, str) or not selected_engine_name.strip():
                raise BackendCallableError("engine_name must be a non-empty string when supplied")
            normalized_engine = selected_engine_name.strip().casefold()
            operation_name = str((package_payload or {}).get("calculation_operation") or "")
            operation_engine = operation_name.split(".", 1)[0].casefold() if "." in operation_name else None
            if operation_engine and operation_engine != normalized_engine:
                raise BackendCallableError(
                    f"engine_name {normalized_engine!r} does not match calculation_operation {operation_name!r}"
                )
            body["engine_name"] = normalized_engine
        if operation in {"prepare", "submit"}:
            source = authorization_source
            if source is None and isinstance(authorization, Mapping):
                source = authorization.get("authorization_source")
            if source is None and package_payload is not None and package_payload.get("source_kind") == "USER_SUPPLIED":
                source = "USER_SUPPLIED"
            if source is not None:
                if not isinstance(source, str) or not source.strip():
                    raise BackendCallableBlocked("authorization_source must be a non-empty string")
                body["authorization_source"] = source.strip()

        if self.protocol == "beilong_hpc_cli_v1" and operation in {"prepare", "submit"}:
            supplied_overrides = resource_overrides
            if supplied_overrides is None and package_payload is not None:
                supplied_overrides = package_payload.get("resource_overrides")
            if supplied_overrides is not None:
                if not isinstance(supplied_overrides, Mapping):
                    raise BackendCallableBlocked("BeiLong resource_overrides must be an object")
                overrides = dict(supplied_overrides)
                if set(overrides) - {"ntasks", "cpus_per_task", "memory"}:
                    raise BackendCallableBlocked("BeiLong resource_overrides contains unsupported fields")
                for key in ("ntasks", "cpus_per_task"):
                    if key in overrides and (
                        isinstance(overrides[key], bool)
                        or not isinstance(overrides[key], int)
                        or overrides[key] <= 0
                    ):
                        raise BackendCallableBlocked(
                            f"BeiLong resource_overrides.{key} must be a positive integer"
                        )
                if "memory" in overrides:
                    memory_value = overrides["memory"]
                    if isinstance(memory_value, bool):
                        raise BackendCallableBlocked("BeiLong resource_overrides.memory must be positive")
                    if isinstance(memory_value, str):
                        memory_text = memory_value.strip()
                        memory_match = re.fullmatch(
                            r"([0-9]+(?:\.[0-9]+)?)\s*[KMGTP]?(?:B)?",
                            memory_text,
                            re.IGNORECASE,
                        )
                        if memory_match is None:
                            raise BackendCallableBlocked(
                                "BeiLong resource_overrides.memory has an invalid format"
                            )
                        memory_amount = float(memory_match.group(1))
                        if not math.isfinite(memory_amount) or memory_amount <= 0:
                            raise BackendCallableBlocked("BeiLong resource_overrides.memory must be positive")
                        overrides["memory"] = memory_text
                    elif (
                        not isinstance(memory_value, (int, float))
                        or (isinstance(memory_value, float) and not math.isfinite(memory_value))
                        or memory_value <= 0
                    ):
                        raise BackendCallableBlocked("BeiLong resource_overrides.memory must be positive")
                if package_payload is None:
                    raise BackendCallableBlocked(
                        "BeiLong resource_overrides require an immutable package object"
                    )
                # The override is a separately validated scheduler handoff, not
                # part of the frozen package identity. Mirror it into both schema
                # locations so prepare and submit consume the same value.
                package_payload["resource_overrides"] = overrides
                body["resource_overrides"] = overrides
        if self.protocol == "beilong_hpc_cli_v1" and backend_job_reference is not None:
            if not isinstance(backend_job_reference, Mapping):
                raise BackendCallableBlocked("BeiLong backend_job_reference must be an opaque reference object")
            opaque_ref = backend_job_reference.get("opaque_id") or backend_job_reference.get("value")
            if not isinstance(opaque_ref, str) or not opaque_ref.startswith((
                "beilong-job:", "beilong-prepared:", "beilong-record:"
            )):
                raise BackendCallableBlocked("BeiLong operations require a typed opaque BeiLong job/prepared/record reference")
            body["backend_job_reference"] = opaque_ref
        if operation == "submit":
            if not isinstance(authorization, Mapping):
                raise BackendCallableBlocked("submit requires an explicit backend authorization reference")
            source_package = dict(package or {})
            if source_package.get("source_kind") == "USER_SUPPLIED":
                receipt = authorization.get("receipt")
                if (
                    not isinstance(receipt, Mapping)
                    or authorization.get("package_sha256") != receipt.get("package_digest")
                    or authorization.get("package_sha256") != source_package.get("parent_package_sha256")
                ):
                    raise BackendCallableBlocked("USER_SUPPLIED submit authorization is not bound to the exact parent package receipt")
            elif authorization.get("package_sha256") != package_sha256:
                raise BackendCallableBlocked("submit authorization is not bound to the exact package SHA-256")
            if not authorization.get("authorization_ref") or not authorization.get("calculation_operation"):
                raise BackendCallableBlocked("submit authorization_ref and calculation_operation are required")
            if authorization.get("calculation_operation") != source_package.get("calculation_operation"):
                raise BackendCallableBlocked("submit authorization calculation_operation does not match the exact package operation")

        request_bytes = _canonical_json(body)
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix="pipeline-hpc-", suffix=".json",
                dir=str(self.temp_dir) if self.temp_dir else None, delete=False,
            ) as stream:
                request_path = Path(stream.name)
                stream.write(request_bytes)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                try:
                    os.chmod(request_path, 0o600)
                except OSError:
                    # Windows ACLs govern access; the file is still created in the user temp directory.
                    pass
                argv = [*self.command, operation, "--request", str(request_path)]
                completed = self.runner(
                    argv, shell=False, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=self.timeout_seconds,
                    check=False,
                )
            except subprocess.TimeoutExpired as exc:
                if operation == "submit":
                    raise BackendSubmissionUnknown(
                        self.backend_id, str(invocation_id), str(idempotency_key),
                        "Backend submit call timed out; state is SUBMISSION_UNKNOWN. Reconcile this invocation; do not submit again.",
                    ) from exc
                raise BackendCallableUnavailable(
                    f"{self.backend_id} {operation} call timed out"
                ) from exc
            except OSError as exc:
                raise BackendCallableUnavailable(
                    f"{self.backend_id} native callable could not be started: {type(exc).__name__}: {exc}"
                ) from exc
        finally:
            try:
                request_path.unlink(missing_ok=True)
            except (OSError, UnboundLocalError):
                pass

        stdout = str(getattr(completed, "stdout", "") or "")
        stderr = str(getattr(completed, "stderr", "") or "")
        returncode = int(getattr(completed, "returncode", 1))
        if returncode != 0 and operation == "submit" and not (
            self.protocol == "beilong_hpc_cli_v1" and returncode in {3, 4}
        ):
            raise BackendSubmissionUnknown(
                self.backend_id, str(invocation_id), str(idempotency_key),
                f"{self.backend_id} submit exited {returncode}; reconcile idempotency_key before any further action. {stderr[-1200:]}",
            )
        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            if operation == "submit":
                raise BackendSubmissionUnknown(
                    self.backend_id, str(invocation_id), str(idempotency_key),
                    "Backend submit returned no valid JSON receipt; reconcile idempotency_key and do not resubmit.",
                ) from exc
            raise BackendCallableUnavailable(
                f"{self.backend_id} {operation} did not return one JSON response object"
            ) from exc
        if returncode != 0 and not (
            (self.protocol == "ucas_hpc_cli_v1" and returncode in {4, 5})
            or (self.protocol == "beilong_hpc_cli_v1" and returncode in {3, 4, 5})
        ):
            raise BackendCallableUnavailable(
                f"{self.backend_id} {operation} exited {returncode}: {stderr[-1200:] or stdout[-1200:]}"
            )
        try:
            if self.protocol == "beilong_hpc_cli_v1":
                return self._validate_beilong_response(payload, operation, invocation_id, package_sha256)
            return self._validate_response(payload, operation, invocation_id, package_sha256)
        except BackendCallableUnavailable as exc:
            if operation == "submit":
                raise BackendSubmissionUnknown(
                    self.backend_id, str(invocation_id), str(idempotency_key),
                    "Backend submit returned an invalid or unverifiable receipt; reconcile the same idempotency key and do not resubmit. " + str(exc),
                ) from exc
            raise

    def _validate_beilong_response(
        self, payload: Any, operation: str, invocation_id: str, package_sha256: str | None,
    ) -> BackendResponse:
        """Normalize BeiLong's published opaque string references into Pipeline refs."""
        if not isinstance(payload, Mapping):
            raise BackendCallableUnavailable("BeiLong response must be a JSON object")
        normalized = dict(payload)
        job_ref = normalized.get("job_reference")
        if isinstance(job_ref, str):
            if not job_ref.startswith(("beilong-job:", "beilong-prepared:", "beilong-record:")):
                raise BackendCallableUnavailable("BeiLong job_reference is not a recognized opaque reference")
            normalized["job_reference"] = {"opaque_id": job_ref, "reference_type": "beilong"}
        elif job_ref is not None and not isinstance(job_ref, Mapping):
            raise BackendCallableUnavailable("BeiLong job_reference must be an opaque string or null")
        return self._validate_response(normalized, operation, invocation_id, package_sha256)

    def _validate_response(
        self, payload: Any, operation: str, invocation_id: str, package_sha256: str | None,
    ) -> BackendResponse:
        if not isinstance(payload, Mapping):
            raise BackendCallableUnavailable("backend response must be a JSON object")
        expected = {
            "contract_id": CONTRACT_ID,
            "contract_version": CONTRACT_VERSION,
            "backend_id": self.backend_id,
            "operation": operation,
            "invocation_id": str(invocation_id),
        }
        state = str(payload.get("state") or "").upper()
        for key, value in expected.items():
            # BeiLong's published capabilities response is intentionally
            # correlation-free (invocation_id=null).  Error returns from a
            # backend may also omit the correlation ID; preserve their original
            # BLOCKED/FAILED/UNAVAILABLE diagnostic instead of masking it as an
            # invocation mismatch.  A non-null mismatch and every success-state
            # response still fail closed.
            if key == "invocation_id" and payload.get(key) is None:
                if operation == "capabilities":
                    continue
                if state in {"BLOCKED", "FAILED", "UNAVAILABLE", "SUBMISSION_UNKNOWN"}:
                    continue
            if payload.get(key) != value:
                raise BackendCallableUnavailable(f"backend response {key} does not match the request")
        if state not in STATES:
            raise BackendCallableUnavailable(f"backend response contains unsupported state {state!r}")
        returned_digest = payload.get("package_sha256")
        if package_sha256 and returned_digest is not None and returned_digest != package_sha256:
            raise BackendCallableUnavailable("backend response package_sha256 differs from the request")
        if package_sha256 and returned_digest is None and state not in {
            "BLOCKED", "FAILED", "UNAVAILABLE", "SUBMISSION_UNKNOWN"
        }:
            raise BackendCallableUnavailable("backend response omitted the expected package_sha256")
        outputs = payload.get("outputs", [])
        diagnostics = payload.get("diagnostics", [])
        if not isinstance(outputs, list) or not isinstance(diagnostics, list):
            raise BackendCallableUnavailable("backend response outputs and diagnostics must be arrays")
        normalized_outputs: list[Mapping[str, Any]] = []
        for item in outputs:
            if not isinstance(item, Mapping):
                raise BackendCallableUnavailable("backend output descriptor must be an object")
            digest = item.get("sha256")
            if not isinstance(digest, str) or not _HEX_SHA256.fullmatch(digest):
                raise BackendCallableUnavailable("backend output descriptor is missing a valid SHA-256")
            if not item.get("artifact_id") or not item.get("role"):
                raise BackendCallableUnavailable("backend output descriptor requires artifact_id and role")
            normalized_outputs.append(dict(item))
        if any(not isinstance(item, Mapping) for item in diagnostics):
            raise BackendCallableUnavailable("backend diagnostics must be typed objects")
        job_ref = payload.get("job_reference")
        if job_ref is not None and not isinstance(job_ref, Mapping):
            raise BackendCallableUnavailable("backend job_reference must be an object or null")
        if state in {"SUBMITTED", "QUEUED", "RUNNING", "COMPLETED"} and operation in {"submit", "status", "reconcile"}:
            if not isinstance(job_ref, Mapping) or not job_ref.get("opaque_id"):
                raise BackendCallableUnavailable(f"backend state {state} requires an opaque job_reference.opaque_id")
        return BackendResponse(
            backend_id=self.backend_id,
            operation=operation,
            invocation_id=str(invocation_id),
            state=state,
            package_sha256=str(returned_digest) if returned_digest else None,
            backend_interface_version=str(payload.get("backend_interface_version") or "") or None,
            backend_workflow_revision=str(payload.get("backend_workflow_revision") or "") or None,
            prepared_reference=str(payload.get("prepared_reference") or "") or None,
            job_reference=dict(job_ref) if isinstance(job_ref, Mapping) else None,
            outputs=tuple(normalized_outputs),
            diagnostics=tuple(dict(item) for item in diagnostics),
            raw=dict(payload),
        )


def _authorization_source_from_payload(
    payload: Mapping[str, Any], package: Mapping[str, Any] | None = None,
) -> Any:
    """Resolve only the authorization provenance label for prepare/submit requests."""
    authorization = payload.get("authorization")
    candidates = [payload.get("authorization_source")]
    if isinstance(authorization, Mapping):
        candidates.append(authorization.get("authorization_source"))
    for key in ("prepared_input_handoff", "user_supplied_input_handoff"):
        handoff = payload.get(key)
        if isinstance(handoff, Mapping):
            candidates.append(handoff.get("authorization_source"))
            if handoff.get("source_kind") == "USER_SUPPLIED":
                candidates.append("USER_SUPPLIED")
    candidates.append(payload.get("source_kind"))
    if isinstance(package, Mapping):
        candidates.append(package.get("authorization_source"))
        candidates.append(package.get("source_kind"))
    for candidate in candidates:
        if candidate is not None:
            return candidate
    return None


class BackendCallableHpcAdapter:
    """Pipeline-facing facade over the native callable; it contains no HPC operations."""

    def __init__(
        self, backend_id: str, config: Mapping[str, Any], *,
        project_root: str | Path, command_runner: Any | None = None,
    ):
        self.backend_id = str(backend_id)
        self.project_root = Path(project_root).expanduser().resolve()
        timeout = int(config.get("timeout_seconds", 120))
        self.client = BackendCallableClient(
            self.backend_id, config, timeout_seconds=timeout, runner=command_runner,
        )
        self._tasks: dict[str, dict[str, Any]] = {}
        self._preflight_response: dict[str, Any] = {}

    def _refs(self, task_id: str, manifest: Any) -> tuple[str, str, dict[str, Any], dict[str, Any]]:
        payload = dict(manifest.payload)
        package = dict(payload.get("backend_package") or {})
        if package:
            # The backend receives local source paths only in the private request
            # file. Every path is re-hashed here and bound to the package's
            # immutable Artifact/dependency descriptor before invocation.
            inputs = [dict(x) for x in package.get("inputs", [])]
            dependencies = [dict(x) for x in package.get("dependencies", [])]
            files = list(payload.get("local_files") or [])
            for item in files:
                role = str(item.get("role") or "")
                actual = local_file_descriptor(item["path"], role=role, name=item.get("name"))
                candidates = inputs if any(
                    x.get("role") == role and x.get("sha256") == actual["sha256"]
                    for x in inputs
                ) else dependencies
                match = next((
                    x for x in candidates
                    if x.get("role") == role and x.get("sha256") == actual["sha256"]
                    and (not x.get("name") or x.get("name") == actual["name"])
                ), None)
                if match is None:
                    raise BackendCallableError(
                        f"local file for role {role!r} does not match the immutable package descriptor"
                    )
                match["local_path"] = actual["local_path"]
            package["inputs"] = inputs
            package["dependencies"] = dependencies
        if not package:
            files = list(payload.get("local_files") or [])
            inputs = []
            dependencies = []
            registered = list(payload.get("registered_input_artifacts") or [])
            for item in files:
                role = str(item.get("role") or (
                    "primary_input" if item.get("name") == payload.get("input_filename") else
                    str(item.get("name") or "dependency")
                ))
                desc = local_file_descriptor(item["path"], role=role, name=item.get("name"))
                artifact_match = next(
                    (ref for ref in registered
                     if str(ref.get("staged_name") or Path(str(ref.get("uri") or "")).name) == str(item.get("name") or "")),
                    None,
                )
                if artifact_match:
                    desc.update({
                        "artifact_id": str(artifact_match["artifact_id"]),
                        "format_id": artifact_match.get("format_id"),
                    })
                    inputs.append(desc)
                else:
                    desc["reference"] = "sha256:" + desc["sha256"]
                    dependencies.append(desc)
            if not inputs and files:
                inputs.append(dependencies.pop(0))
            package.setdefault("inputs", inputs)
            package.setdefault("dependencies", dependencies)
            raw_operation = payload.get("calculation_operation") or payload.get("run_type")
            if not package.get("calculation_operation") and payload.get("engine_name") and not raw_operation:
                raise BackendCallableError(
                    "an explicit engine_name requires an explicit calculation_operation; "
                    "the adapter will not infer a CP2K operation"
                )
            package.setdefault("calculation_operation", raw_operation or "cp2k")
            package.setdefault("resource_profile", payload.get("resource_profile") or "")
            package.setdefault("requested_outputs", payload.get("requested_outputs") or list((payload.get("output_files") or {}).keys()))
        calculation_operation = str(package.get("calculation_operation") or "")
        operation_engine = (
            calculation_operation.split(".", 1)[0].strip().casefold()
            if "." in calculation_operation
            else calculation_operation.strip().casefold()
            if calculation_operation.strip().casefold() in {"cp2k", "orca", "lammps"}
            else None
        )
        declared_engine = payload.get("engine_name") or package.get("engine_name")
        if declared_engine is not None and (
            not isinstance(declared_engine, str) or not declared_engine.strip()
        ):
            raise BackendCallableError("engine_name must be a non-empty string")
        selected_engine = str(declared_engine).strip().casefold() if declared_engine else (operation_engine or "cp2k")
        if operation_engine and selected_engine != operation_engine:
            raise BackendCallableError(
                f"engine_name {selected_engine!r} does not match calculation_operation "
                f"{calculation_operation!r}"
            )
        package["engine_name"] = selected_engine
        package_id, digest = package_identity(package)
        package.setdefault("package_id", package_id)
        package.setdefault("package_sha256", digest)
        if package["package_sha256"] != digest:
            raise BackendCallableError("prepared package digest differs from its immutable descriptors")
        pipeline_ref = dict(payload.get("pipeline_reference") or {})
        pipeline_ref.setdefault("task_id", str(task_id))
        pipeline_ref.setdefault("stage_id", str(payload.get("stage_id") or ""))
        idempotency_key = stable_idempotency_key(self.backend_id, pipeline_ref, digest)
        invocation_id = str(payload.get("invocation_id") or ("inv-" + uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key).hex))
        return invocation_id, idempotency_key, pipeline_ref, package

    def preflight(self):
        invocation_id = "inv-" + uuid.uuid4().hex
        pipeline_ref = {"task_id": "preflight", "stage_id": "preflight"}
        idempotency = canonical_sha256({"backend_id": self.backend_id, "operation": "preflight"})
        caps = self.client.invoke(
            "capabilities", invocation_id=invocation_id, idempotency_key=idempotency,
            pipeline_reference=pipeline_ref,
        )
        available = extract_supported_operations(caps)
        required = {"capabilities", "preflight", "prepare", "validate_input", "submit", "status", "reconcile", "collect"}
        missing = required - available
        if missing:
            from .models import Diagnostic, DiagnosticSeverity, HpcPreflight
            return HpcPreflight(
                backend_id=self.backend_id, ready=False,
                diagnostics=(Diagnostic("BACKEND_CAPABILITY_MISSING", "Missing native operation(s): " + ", ".join(sorted(missing)), DiagnosticSeverity.ERROR),),
            )
        response = self.client.invoke(
            "preflight", invocation_id=invocation_id + "-preflight",
            idempotency_key=idempotency, pipeline_reference=pipeline_ref,
        )
        from .models import Diagnostic, DiagnosticSeverity, HpcPreflight
        diagnostics = tuple(
            Diagnostic(str(x.get("code") or "BACKEND_PREFLIGHT"), str(x.get("message") or x.get("code") or "backend preflight blocked"),
                       DiagnosticSeverity.ERROR if str(x.get("severity") or "error").lower() == "error" else DiagnosticSeverity.WARNING)
            for x in response.diagnostics
        )
        self._preflight_response = dict(response.raw or {})
        return HpcPreflight(
            backend_id=self.backend_id,
            ready=response.state == "READY",
            capabilities=tuple(sorted(available)),
            diagnostics=diagnostics,
        )

    def validate_user_supplied_input(
        self, task: Mapping[str, Any], verified: Mapping[str, Any], *,
        resource_profile: str,
    ) -> Mapping[str, Any]:
        """Run backend-owned read-only CP2K --version/--check for one exact USER_SUPPLIED case."""
        case = dict(verified.get("case") or {})
        deck_ref = verified.get("deck_ref")
        deck_path = verified.get("deck_path")
        if deck_ref is None or deck_path is None:
            raise BackendCallableError("USER_SUPPLIED validate_input requires the verified primary deck and Artifact reference")
        primary = local_file_descriptor(
            deck_path, role="primary_input", artifact_id=str(deck_ref.artifact_id),
            format_id="cp2k_input", name=Path(deck_path).name,
        )
        dependencies = []
        for item in verified.get("dependencies", []):
            path = item.get("path_object")
            role = str(item.get("path") or "")
            descriptor = local_file_descriptor(
                path, role=role, artifact_id=str(item.get("artifact_id") or ""),
                name=role,
            )
            descriptor["reference"] = str(item.get("artifact_id") or "")
            dependencies.append(descriptor)
        case_id = str(case.get("case_id") or task.get("task_id") or "case")
        parent = verified.get("package")
        parent_digest = str(getattr(parent, "package_digest", "") or "")
        package = {
            "source_kind": "USER_SUPPLIED",
            "package_id": "validate-" + re.sub(r"[^A-Za-z0-9._-]+", "-", case_id)[:72],
            "parent_package_sha256": parent_digest,
            "calculation_operation": "cp2k.validate_input",
            "resource_profile": str(resource_profile),
            "inputs": [primary],
            "dependencies": dependencies,
            "requested_outputs": [],
        }
        _, package_sha = package_identity(package)
        package["package_sha256"] = package_sha
        pipeline_reference = {
            "task_id": str(task.get("task_id") or case_id),
            "workflow_run_id": str(task.get("workflow_run_id") or task.get("task_id") or case_id),
            "stage_id": str(task.get("stage_id") or "validate-input"),
        }
        pipeline_reference["stage_id"] = str(pipeline_reference["stage_id"]) + "-validate-input"
        idempotency_key = stable_idempotency_key(self.backend_id, pipeline_reference, package_sha)
        invocation_id = "inv-" + uuid.uuid5(uuid.NAMESPACE_URL, idempotency_key).hex
        response = self.client.invoke(
            "validate_input",
            invocation_id=invocation_id,
            idempotency_key=idempotency_key,
            pipeline_reference=pipeline_reference,
            package=package,
            package_sha256=package_sha,
            engine_name="cp2k",
        )
        if response.state != "VALIDATED":
            raise BackendCallableBlocked(
                f"{self.backend_id} validate_input did not return VALIDATED: {response.diagnostics}"
            )
        validation = dict((response.raw or {}).get("validation") or {})
        required = ("cp2k_version", "cp2k_executable_path", "cp2k_executable_sha256", "cp2k_check_status")
        if any(not validation.get(key) for key in required):
            raise BackendCallableError("backend validate_input omitted version, executable identity or CP2K --check evidence")
        if str(validation.get("cp2k_check_status")).lower() != "passed":
            raise BackendCallableBlocked("backend CP2K --check did not pass")
        return validation

    def attach_task(
        self, manifest: Any, prepared_reference: str | None = None,
        runtime_state: Mapping[str, Any] | None = None,
        backend_job_reference: Mapping[str, Any] | None = None,
    ) -> None:
        invocation_id, idempotency_key, pipeline_reference, package = self._refs(str(manifest.task_id), manifest)
        persisted = dict(runtime_state or {})
        self._tasks[str(manifest.task_id)] = {
            "manifest": manifest,
            "invocation_id": persisted.get("invocation_id") or invocation_id,
            "idempotency_key": persisted.get("idempotency_key") or idempotency_key,
            "pipeline_reference": persisted.get("pipeline_reference") or pipeline_reference,
            "package": package,
            "prepared_reference": prepared_reference or persisted.get("prepared_reference"),
            "job_reference": dict(backend_job_reference or persisted.get("backend_job_reference") or {"opaque_id": str(persisted.get("job_id") or "")}) if (backend_job_reference or persisted.get("backend_job_reference") or persisted.get("job_id")) else None,
            "backend_interface_version": persisted.get("backend_interface_version"),
            "backend_workflow_revision": persisted.get("backend_workflow_revision"),
            "engine_name": package.get("engine_name"),
        }

    def stage_inputs(self, task_manifest: Any):
        from .models import HpcStageResult
        task_id = str(task_manifest.task_id)
        invocation_id, idempotency, pipeline_ref, package = self._refs(task_id, task_manifest)
        payload = dict(task_manifest.payload)
        response = self.client.invoke(
            "prepare", invocation_id=invocation_id, idempotency_key=idempotency,
            pipeline_reference=pipeline_ref, package=package,
            package_sha256=package["package_sha256"],
            resource_overrides=payload.get("resource_overrides"),
            authorization_source=_authorization_source_from_payload(payload, package),
            engine_name=package.get("engine_name"),
        )
        if response.state == "BLOCKED":
            raise BackendCallableBlocked(f"{self.backend_id} prepare was blocked: {response.diagnostics}")
        if response.state == "UNAVAILABLE":
            raise BackendCallableUnavailable(f"{self.backend_id} prepare is unavailable: {response.diagnostics}")
        if response.state != "PREPARED" or not response.prepared_reference:
            raise BackendCallableError(
                f"{self.backend_id} prepare did not return PREPARED with an opaque prepared_reference"
            )
        self._tasks[task_id] = {
            "manifest": task_manifest, "invocation_id": invocation_id,
            "idempotency_key": idempotency, "pipeline_reference": pipeline_ref,
            "package": package, "prepared_reference": response.prepared_reference,
            "engine_name": package.get("engine_name"),
        }
        return HpcStageResult(task_id, tuple(task_manifest.input_artifacts), response.prepared_reference)

    def submit(self, task_manifest: Any, *, on_submission_intent=None, on_job_submitted=None):
        from .models import JobReference
        context = self._tasks.get(str(task_manifest.task_id))
        if not context:
            raise BackendCallableError("backend prepare must complete before submit")
        package = context["package"]
        payload = dict(task_manifest.payload)
        auth = dict(payload.get("authorization") or {})
        resource_overrides = payload.get("resource_overrides")
        if not auth:
            raise BackendCallableBlocked("no explicit backend authorization reference was supplied; submission is blocked")
        if package.get("source_kind") == "USER_SUPPLIED":
            receipt = auth.get("receipt")
            if (
                not isinstance(receipt, Mapping)
                or auth.get("package_sha256") != receipt.get("package_digest")
                or auth.get("package_sha256") != package.get("parent_package_sha256")
            ):
                raise BackendCallableBlocked("USER_SUPPLIED authorization does not match the exact parent package receipt")
        elif auth.get("package_sha256") != package["package_sha256"]:
            raise BackendCallableBlocked("authorization digest does not match the prepared package")
        if auth.get("calculation_operation") != package.get("calculation_operation"):
            raise BackendCallableBlocked("authorization operation does not match the prepared package")
        details = {
            "backend_id": self.backend_id,
            "engine_name": context.get("engine_name"),
            "backend_interface_version": (context.get("backend_interface_version") or ""),
            "invocation_id": context["invocation_id"],
            "idempotency_key": context["idempotency_key"],
            "package_sha256": package["package_sha256"],
            "prepared_reference": context["prepared_reference"],
        }
        if on_submission_intent:
            on_submission_intent(details)
        response = self.client.invoke(
            "submit", invocation_id=context["invocation_id"],
            idempotency_key=context["idempotency_key"],
            pipeline_reference=context["pipeline_reference"], package=package,
            package_sha256=package["package_sha256"], authorization=auth,
            prepared_reference=context["prepared_reference"],
            resource_overrides=resource_overrides,
            authorization_source=_authorization_source_from_payload(payload, package),
            engine_name=context.get("engine_name"),
        )
        if response.state == "SUBMISSION_UNKNOWN":
            raise BackendSubmissionUnknown(
                self.backend_id, context["invocation_id"], context["idempotency_key"],
                "Backend reported SUBMISSION_UNKNOWN; reconcile the same invocation before any further action.",
            )
        if response.state == "BLOCKED":
            raise BackendCallableBlocked(f"backend submit was blocked: {response.diagnostics}")
        if response.state == "UNAVAILABLE":
            raise BackendCallableUnavailable(f"backend submit is unavailable: {response.diagnostics}")
        if response.state not in {"SUBMITTED", "QUEUED", "RUNNING", "COMPLETED"} or not response.job_reference:
            raise BackendCallableError(f"backend submit returned non-submitted state {response.state}")
        opaque_id = str(response.job_reference["opaque_id"])
        context["job_reference"] = dict(response.job_reference)
        context["backend_interface_version"] = response.backend_interface_version
        context["backend_workflow_revision"] = response.backend_workflow_revision
        submitted_details = {
            **details,
            "backend_job_reference": dict(response.job_reference),
            "backend_interface_version": response.backend_interface_version,
            "backend_workflow_revision": response.backend_workflow_revision,
        }
        if on_job_submitted:
            on_job_submitted(opaque_id, submitted_details)
        return JobReference(opaque_id, str(task_manifest.task_id), self.backend_id)

    def reconcile_submission(self, invocation_id: str, idempotency_key: str, pipeline_reference: Mapping[str, Any], package_sha256: str):
        context = self._tasks.get(str(pipeline_reference.get("task_id") or ""), {})
        backend_reference = context.get("job_reference")
        if backend_reference is None and context.get("prepared_reference"):
            backend_reference = {"opaque_id": context["prepared_reference"]}
        request = {
            "invocation_id": invocation_id,
            "idempotency_key": idempotency_key,
            "pipeline_reference": pipeline_reference,
            "package_sha256": package_sha256,
            "engine_name": context.get("engine_name") or pipeline_reference.get("engine_name"),
            "prepared_reference": context.get("prepared_reference"),
            "backend_job_reference": backend_reference,
        }
        if self.backend_id == "ucas":
            package = context.get("package")
            if not isinstance(package, Mapping):
                raise BackendCallableError("reconcile requires the immutable package manifest from persisted task context")
            if package.get("package_sha256") != package_sha256:
                raise BackendCallableError("reconcile package_sha256 differs from the persisted immutable package")
            request["package"] = package
        response = self.client.invoke("reconcile", **request)
        if response.state == "SUBMISSION_UNKNOWN":
            return None
        if response.job_reference and response.state in {"SUBMITTED", "QUEUED", "RUNNING", "COMPLETED"}:
            context = self._tasks.get(str(pipeline_reference.get("task_id") or ""))
            if context:
                context["job_reference"] = dict(response.job_reference)
                context["backend_interface_version"] = response.backend_interface_version
                context["backend_workflow_revision"] = response.backend_workflow_revision
            return str(response.job_reference["opaque_id"])
        if response.state in {"BLOCKED", "FAILED", "UNAVAILABLE"}:
            raise BackendCallableError(f"backend reconcile returned {response.state}")
        return None

    def get_status(self, job_reference: Any):
        from .models import Diagnostic, DiagnosticSeverity, HpcState, HpcStatus
        context = self._tasks.get(str(job_reference.task_id))
        if not context:
            raise BackendCallableError("no persisted invocation context is available for this backend Job")
        if self.backend_id == "ucas" and not isinstance(context.get("package"), Mapping):
            raise BackendCallableError("status requires the immutable package manifest from persisted task context")
        request = {
            "invocation_id": context["invocation_id"],
            "idempotency_key": context["idempotency_key"],
            "pipeline_reference": context["pipeline_reference"],
            "package_sha256": context["package"]["package_sha256"],
            "engine_name": context.get("engine_name"),
            "backend_job_reference": context.get("job_reference") or {"opaque_id": job_reference.job_id},
        }
        if self.backend_id == "ucas":
            package = context.get("package")
            if not isinstance(package, Mapping):
                raise BackendCallableError("status requires the immutable package manifest from persisted task context")
            request["package"] = package
            request["prepared_reference"] = context.get("prepared_reference")
        response = self.client.invoke("status", **request)
        state_map = {
            "SUBMITTED": HpcState.SUBMITTED, "QUEUED": HpcState.QUEUED,
            "PENDING": HpcState.QUEUED, "RUNNING": HpcState.RUNNING,
            "AWAITING_VALIDATION": HpcState.AWAITING_VALIDATION,
            "COMPLETED": HpcState.AWAITING_VALIDATION,
            "FAILED": HpcState.FAILED, "SUBMISSION_UNKNOWN": HpcState.UNKNOWN,
            "UNKNOWN": HpcState.UNKNOWN,
            "BLOCKED": HpcState.FAILED, "UNAVAILABLE": HpcState.UNKNOWN,
            "READY": HpcState.UNKNOWN, "PREPARED": HpcState.UNKNOWN,
            "VALIDATED": HpcState.UNKNOWN,
        }
        diagnostics = tuple(
            Diagnostic(str(x.get("code") or "BACKEND_STATUS"), str(x.get("message") or x.get("code") or "backend status diagnostic"),
                       DiagnosticSeverity.ERROR if str(x.get("severity") or "error").lower() == "error" else DiagnosticSeverity.WARNING)
            for x in response.diagnostics
        )
        context["last_response"] = dict(response.raw or {})
        if response.job_reference:
            context["job_reference"] = dict(response.job_reference)
        return HpcStatus(
            job_reference=job_reference, state=state_map[response.state],
            scheduler_state=str((response.raw or {}).get("scheduler_state") or response.state),
            application_state=str((response.raw or {}).get("application_state") or "unknown"),
            hashes_verified=False, diagnostics=diagnostics,
        )

    def get_record(self, job_reference: Any):
        from .models import HpcJobRecord
        context = self._tasks.get(str(job_reference.task_id), {})
        raw = dict(context.get("last_response") or {})
        return HpcJobRecord(
            job_reference=job_reference,
            scheduler_state=str(raw.get("scheduler_state") or raw.get("state") or "UNKNOWN"),
            application_state=str(raw.get("application_state") or raw.get("state") or "unknown"),
            application_exit_code=(
                0 if str(raw.get("state") or "").upper() == "COMPLETED"
                else -1 if str(raw.get("state") or "").upper() == "FAILED"
                else (
                    int(raw["application_exit_code"])
                    if raw.get("application_exit_code") is not None
                    and str(raw.get("application_exit_code")).lstrip("-").isdigit()
                    else None
                )
            ),
            completion_evidence=raw.get("completion_evidence"),
            output_artifacts=(),
        )

    def retrieve_selected_outputs(self, job_reference: Any, output_selection: Sequence[str]):
        from .models import ArtifactRef
        context = self._tasks.get(str(job_reference.task_id))
        if not context:
            raise BackendCallableError("no invocation context is available for output collection")
        request = {
            "invocation_id": context["invocation_id"],
            "idempotency_key": context["idempotency_key"],
            "pipeline_reference": context["pipeline_reference"],
            "package_sha256": context["package"]["package_sha256"],
            "engine_name": context.get("engine_name"),
            "backend_job_reference": context.get("job_reference") or {"opaque_id": job_reference.job_id},
        }
        if self.backend_id == "ucas":
            request["package"] = context["package"]
            request["prepared_reference"] = context.get("prepared_reference")
        response = self.client.invoke("collect", **request)
        outputs = {str(item.get("role")): item for item in response.outputs}
        missing = set(output_selection) - set(outputs)
        if missing:
            raise BackendCallableError("backend did not return requested output role(s): " + ", ".join(sorted(missing)))
        result = []
        if response.state != "COMPLETED":
            raise BackendCallableError(
                f"backend collect returned {response.state}; selected outputs are not confirmed complete"
            )
        for role in output_selection:
            item = outputs[role]
            local_path = item.get("local_path")
            if local_path:
                path = Path(str(local_path)).expanduser().resolve(strict=True)
            else:
                uri = str(item.get("uri") or "")
                parsed = urlparse(uri)
                if parsed.scheme.lower() == "file":
                    path = file_uri_to_path(uri).resolve(strict=True)
                else:
                    # BeiLong intentionally returns no absolute workstation path.
                    # Its safe basename is resolved beside the already-verified
                    # primary input and is re-hashed before Artifact registration.
                    relative_name = str(item.get("local_relative_path") or "")
                    primary = next((
                        x for x in context["package"].get("inputs", [])
                        if x.get("role") == "primary_input" and x.get("local_path")
                    ), None)
                    if self.backend_id != "beilong" or not relative_name or primary is None:
                        raise BackendCallableError(
                            f"backend output {role!r} needs a local_path, file:// URI or BeiLong safe relative locator"
                        )
                    from pathlib import PurePosixPath
                    relative = PurePosixPath(relative_name)
                    if (
                        relative.is_absolute()
                        or len(relative.parts) != 1
                        or relative.name in {"", ".", ".."}
                        or any(char in relative_name for char in ("\\\\", "/", ":"))
                        or any(ord(char) < 32 or ord(char) == 127 for char in relative_name)
                    ):
                        raise BackendCallableError(f"backend output {role!r} returned an unsafe relative locator")
                    parent = Path(str(primary["local_path"])).expanduser().resolve(strict=True).parent
                    candidate = parent / relative.name
                    if candidate.is_symlink():
                        raise BackendCallableError(f"backend output {role!r} is a symlink")
                    path = candidate.resolve(strict=True)
                    try:
                        path.relative_to(parent)
                    except ValueError as exc:
                        raise BackendCallableError(f"backend output {role!r} escaped the primary-input directory") from exc
            if not path.is_file() or path.is_symlink():
                raise BackendCallableError(f"backend output {role!r} is not a regular, non-symlink file")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest != item["sha256"]:
                raise BackendCallableError(f"backend output {role!r} bytes do not match returned SHA-256")
            result.append(ArtifactRef(
                artifact_id=str(item["artifact_id"]), sha256=digest,
                format_id=item.get("format_id"), uri=path.as_uri(),
                source_system=f"HPC:{self.backend_id}",
            ))
        context["last_outputs"] = tuple(result)
        return tuple(result)

    def verify_hashes(self, manifest: Sequence[Any]):
        from .models import HashVerification
        checked, failures = [], []
        for item in manifest:
            parsed = urlparse(str(item.uri or ""))
            if parsed.scheme.lower() != "file":
                failures.append(f"{item.artifact_id}: output has no local owner-resolvable file URI")
                continue
            try:
                path = file_uri_to_path(item.uri).resolve(strict=True)
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except (BackendCallableError, OSError) as exc:
                failures.append(f"{item.artifact_id}: {type(exc).__name__}")
                continue
            if not item.sha256 or digest != item.sha256:
                failures.append(f"{item.artifact_id}: SHA-256 mismatch")
            else:
                checked.append(item.artifact_id)
        return HashVerification(not failures, tuple(checked), tuple(failures), "backend_receipt_and_local_sha256")

    def execution_state(self, task_id: str) -> dict[str, Any]:
        context = self._tasks.get(str(task_id), {})
        package = context.get("package") or {}
        state = {
            key: context[key]
            for key in (
                "backend_id", "invocation_id", "idempotency_key",
                "pipeline_reference", "prepared_reference", "engine_name",
                "job_reference", "backend_interface_version",
                "backend_workflow_revision",
            )
            if context.get(key) is not None
        }
        state["backend_id"] = self.backend_id
        if package.get("package_sha256"):
            state["package_sha256"] = package["package_sha256"]
        return state

    def cp2k_executable_identity(self):
        context = self._preflight_response or {}
        identity = context.get("cp2k_executable_identity")
        if not isinstance(identity, Mapping):
            raise BackendCallableUnavailable("backend preflight did not provide CP2K executable identity")
        return dict(identity)

    def cancel(self, job_reference: Any):
        raise BackendCallableError("backend cancellation is not part of the shared callable contract")
