"""Fail-closed adapter for the pinned Data_analysis public Artifact and DFT APIs.

The Data_analysis checkout and its artifact project workspace are deliberately
separate inputs. No local registry, fake API, or fallback implementation is
created here.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import importlib
import inspect
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
from functools import wraps
from typing import Any, Iterator, Mapping

EXPECTED_DATA_ANALYSIS_COMMIT = "b8118be37bf80274932c43dffc4710e0fb531ed8"
EXPECTED_DATA_ANALYSIS_TREE = "1dafdedf3c19201c9cb054e2c08bf8a45d80c5ca"
EXPECTED_DATA_ANALYSIS_REPOSITORY = "Tuzhidingdong/Data_analysis"
_CP2K_OUTPUT_COMPAT_LOCK = threading.RLock()


def _call_match_program_info_compatibly(matcher: Any, text: str, *args: Any, **kwargs: Any) -> Any:
    """Forward the upstream end bound to whichever public spelling is supported."""
    end_value = kwargs.pop("end", kwargs.pop("endpos", kwargs.pop("end_pos", None)))
    if end_value is None:
        return matcher(text, *args, **kwargs)
    try:
        signature = inspect.signature(matcher)
        parameters = signature.parameters
    except (TypeError, ValueError):
        return matcher(text, *args, end=end_value, **kwargs)
    if "end" in parameters:
        return matcher(text, *args, end=end_value, **kwargs)
    if "endpos" in parameters:
        return matcher(text, *args, endpos=end_value, **kwargs)
    if "end_pos" in parameters:
        return matcher(text, *args, end_pos=end_value, **kwargs)
    if any(item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters.values()):
        return matcher(text, *args, end=end_value, **kwargs)
    positional = [
        item for item in parameters.values()
        if item.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    if len(positional) >= 2 or any(
        item.kind == inspect.Parameter.VAR_POSITIONAL for item in parameters.values()
    ):
        return matcher(text, end_value, *args, **kwargs)
    return matcher(text, *args, **kwargs)


def wrap_cp2k_output_reader(read_dft_file: Any) -> Any:
    """Adapt cp2k_output_tools.match_program_info without caller-side process shims.

    Data_analysis CP2K output reader passes the end keyword to its matcher.
    Some cp2k-output-tools releases expose endpos or only a text argument.
    The wrapper applies the signature bridge under a process-local lock and
    restores the original module registry before returning to the caller.
    """
    if not callable(read_dft_file):
        return read_dft_file

    @wraps(read_dft_file)
    def compatible_reader(path: Any, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("format_id") != "cp2k_output":
            return read_dft_file(path, *args, **kwargs)
        try:
            blocks_api = importlib.import_module("cp2k_output_tools.blocks")
            getattr(blocks_api, "match_program_info")
            getattr(blocks_api, "builtin_matchers")
        except (ImportError, AttributeError):
            return read_dft_file(path, *args, **kwargs)

        with _CP2K_OUTPUT_COMPAT_LOCK:
            original_matcher = getattr(blocks_api, "match_program_info")
            original_registry = getattr(blocks_api, "builtin_matchers")

            def compatible_matcher(text: str, *matcher_args: Any, **matcher_kwargs: Any) -> Any:
                return _call_match_program_info_compatibly(
                    original_matcher, text, *matcher_args, **matcher_kwargs,
                )

            registry_items = list(original_registry)
            adapted_items = [
                compatible_matcher if item is original_matcher else item
                for item in registry_items
            ]
            adapted_registry: Any = tuple(adapted_items) if isinstance(original_registry, tuple) else adapted_items
            blocks_api.match_program_info = compatible_matcher
            blocks_api.builtin_matchers = adapted_registry
            try:
                return read_dft_file(path, *args, **kwargs)
            finally:
                blocks_api.match_program_info = original_matcher
                blocks_api.builtin_matchers = original_registry

    return compatible_reader


class DataAnalysisIntegrationUnavailable(RuntimeError):
    code = "DATA_ANALYSIS_API_UNAVAILABLE"

    def __init__(self, reason: str):
        self.reason = str(reason)
        super().__init__(f"{self.code}: {self.reason}")


def _git_commit(checkout: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD"],
            check=True, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DataAnalysisIntegrationUnavailable(
            f"cannot verify Data_analysis checkout revision: {type(exc).__name__}"
        ) from exc
    return result.stdout.strip().lower()


def _git_tree(checkout: Path) -> str:
    """Return the exact Git tree object for the checkout's HEAD."""
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), "rev-parse", "HEAD^{tree}"],
            check=True, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DataAnalysisIntegrationUnavailable(
            f"cannot verify Data_analysis checkout tree: {type(exc).__name__}"
        ) from exc
    tree_sha = result.stdout.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{40}", tree_sha):
        raise DataAnalysisIntegrationUnavailable("Git returned an invalid Data_analysis tree SHA")
    return tree_sha


def _verify_checkout_revision(checkout: Path) -> tuple[str, str, str]:
    """Prefer the pinned commit; otherwise accept only its exact immutable tree."""
    actual_commit = _git_commit(checkout)
    actual_tree = _git_tree(checkout)
    if actual_commit == EXPECTED_DATA_ANALYSIS_COMMIT:
        if actual_tree != EXPECTED_DATA_ANALYSIS_TREE:
            raise DataAnalysisIntegrationUnavailable(
                "Data_analysis pinned commit has an unexpected tree: "
                f"expected {EXPECTED_DATA_ANALYSIS_TREE}, got {actual_tree}"
            )
        return actual_commit, actual_tree, "commit"
    if actual_tree == EXPECTED_DATA_ANALYSIS_TREE:
        return actual_commit, actual_tree, "tree"
    raise DataAnalysisIntegrationUnavailable(
        "Data_analysis checkout revision/tree mismatch: "
        f"expected commit {EXPECTED_DATA_ANALYSIS_COMMIT} or exact tree {EXPECTED_DATA_ANALYSIS_TREE}, "
        f"got commit {actual_commit} and tree {actual_tree}"
    )


def _require_clean_checkout(checkout: Path) -> None:
    try:
        result = subprocess.run(
            ["git", "-C", str(checkout), "status", "--porcelain"],
            check=True, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise DataAnalysisIntegrationUnavailable(
            f"cannot verify Data_analysis checkout cleanliness: {type(exc).__name__}"
        ) from exc
    if result.stdout.strip():
        raise DataAnalysisIntegrationUnavailable(
            "Data_analysis checkout is not clean; use the unmodified pinned PR #96 commit"
        )


def _require_signature(function: Any, name: str, required: tuple[str, ...]) -> None:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError) as exc:
        raise DataAnalysisIntegrationUnavailable(f"{name} has no inspectable public signature") from exc
    parameters = signature.parameters
    accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
    missing = [item for item in required if item not in parameters and not accepts_kwargs]
    if missing:
        raise DataAnalysisIntegrationUnavailable(
            f"{name} signature is incompatible; missing parameters: {', '.join(missing)}"
        )


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


@dataclass(frozen=True)
class DataAnalysisArtifactAPI:
    """Bound facade over the pinned Data_analysis Artifact and DFT public APIs.

    The pinned upstream checkout names its DFT dispatcher run_dft_operation().
    run_dft_analysis() is the stable Pipeline-facing alias. Likewise,
    load_artifact_record() and open_artifact() are read-only facade helpers built
    on the upstream Artifact resolver; they do not bypass registry/path/SHA checks.
    """

    register_inputs_function: Any
    register_derived_artifact_function: Any
    resolve_artifact_path_function: Any
    checkout_root: Path
    checkout_commit: str
    module_origins: Mapping[str, str]
    # Defaults retain compatibility for explicit, test-only/injected facade construction.
    # build_data_analysis_integration always supplies the verified real Git tree and mode.
    checkout_tree_sha: str = ""
    pin_verification: str = "injected"
    list_dft_readers_function: Any | None = None
    list_dft_operations_function: Any | None = None
    get_dft_operation_function: Any | None = None
    run_dft_operation_function: Any | None = None
    dft_capabilities_function: Any | None = None
    load_artifact_record_function: Any | None = None
    open_artifact_function: Any | None = None
    read_dft_file_function: Any | None = None

    def register_inputs(self, project_root: str | Path, input_path: str | Path, **kwargs) -> dict:
        return self.register_inputs_function(project_root, input_path, **kwargs)

    def register_derived_artifact(self, project_root: str | Path, file_path: str | Path, **kwargs) -> dict:
        return self.register_derived_artifact_function(project_root, file_path, **kwargs)

    def resolve_artifact_path(self, project_root: str | Path, artifact_id: str) -> Path:
        return Path(self.resolve_artifact_path_function(project_root, artifact_id))

    def read_dft_file(self, path: str | Path, **kwargs: Any) -> dict[str, Any]:
        function = self._require_function(
            self.read_dft_file_function, "data_analysis.dft_readers.read_dft_file"
        )
        return function(path, **kwargs)

    @property
    def supports_dft_analysis(self) -> bool:
        return all(callable(function) for function in (
            self.list_dft_readers_function,
            self.list_dft_operations_function,
            self.get_dft_operation_function,
            self.run_dft_operation_function,
            self.dft_capabilities_function,
        ))

    @staticmethod
    def _require_function(function: Any, api_name: str) -> Any:
        if not callable(function):
            raise DataAnalysisIntegrationUnavailable(
                f"Data_analysis public API function is unavailable: {api_name}"
            )
        return function

    def list_dft_readers(self, format_id: str | None = None) -> list[dict[str, Any]]:
        function = self._require_function(
            self.list_dft_readers_function, "data_analysis.dft_readers.list_dft_readers"
        )
        return function(format_id)

    def list_dft_operations(self) -> list[dict[str, Any]]:
        function = self._require_function(
            self.list_dft_operations_function, "data_analysis.dft_operations.list_dft_operations"
        )
        return function()

    def get_dft_operation(self, operation_id: str) -> dict[str, Any] | None:
        function = self._require_function(
            self.get_dft_operation_function, "data_analysis.dft_operations.get_dft_operation"
        )
        return function(operation_id)

    def run_dft_operation(self, operation_id: str, **parameters: Any) -> dict[str, Any]:
        function = self._require_function(
            self.run_dft_operation_function, "data_analysis.dft_operations.run_dft_operation"
        )
        return function(operation_id, **parameters)

    def run_dft_analysis(self, operation_id: str, **parameters: Any) -> dict[str, Any]:
        """Pipeline-facing compatibility name for the pinned upstream dispatcher."""
        return self.run_dft_operation(operation_id, **parameters)

    def dft_capabilities(self, format_id: str | None = None) -> dict[str, Any]:
        function = self._require_function(
            self.dft_capabilities_function, "data_analysis.dft_operations.dft_capabilities"
        )
        return function(format_id)

    def read_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]:
        """Read one canonical Artifact registry record without bypassing the public resolver.

        The record is read only from Data_analysis's existing registry layout. Callers
        must also use resolve_artifact_path() to validate the stored path and bytes.
        """
        if not isinstance(artifact_id, str) or not re.fullmatch(r"ART-[A-F0-9]{16}", artifact_id):
            raise ValueError("unsafe Data_analysis Artifact ID")
        root = Path(project_root).expanduser().resolve(strict=True)
        registry_root = root / "registry"
        artifact_dir = registry_root / "artifacts"
        record_path = artifact_dir / f"{artifact_id}.json"
        if registry_root.is_symlink() or artifact_dir.is_symlink() or record_path.is_symlink():
            raise ValueError("Data_analysis Artifact registry paths must not contain symlinks")
        resolved_record = record_path.resolve(strict=True)
        try:
            resolved_record.relative_to(root)
        except ValueError as exc:
            raise ValueError("Data_analysis Artifact record escapes its project root") from exc
        if not resolved_record.is_file():
            raise FileNotFoundError(f"Data_analysis Artifact record is not a regular file: {artifact_id}")
        try:
            value = json.loads(resolved_record.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Data_analysis Artifact registry record is not valid UTF-8 JSON: {artifact_id}") from exc
        if not isinstance(value, dict) or value.get("artifact_id") != artifact_id:
            raise ValueError("Data_analysis Artifact registry record identity mismatch")
        return value

    def _load_artifact_and_path(
        self, project_root: str | Path, artifact_id: str,
    ) -> tuple[dict[str, Any], Path]:
        """Read a record and independently validate its official resolved file."""
        root = Path(project_root).expanduser().resolve(strict=True)
        record = self.read_artifact_record(root, artifact_id)
        supplied = self.resolve_artifact_path(root, artifact_id)
        lexical = Path(os.path.abspath(supplied))
        try:
            relative = lexical.relative_to(root)
        except ValueError as exc:
            raise ValueError("Data_analysis Artifact path escapes its project root") from exc
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink():
                raise ValueError("Data_analysis Artifact paths must not contain symlinks")
        resolved = lexical.resolve(strict=True)
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError("Data_analysis Artifact path escapes its project root") from exc
        if not resolved.is_file():
            raise FileNotFoundError(f"Data_analysis Artifact is not a regular file: {artifact_id}")
        expected_sha = record.get("sha256")
        if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha):
            raise ValueError(f"Data_analysis Artifact has an invalid SHA-256: {artifact_id}")
        digest = hashlib.sha256()
        with resolved.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest().lower() != expected_sha.lower():
            raise ValueError(f"Data_analysis Artifact SHA-256 mismatch: {artifact_id}")
        expected_size = record.get("size_bytes")
        if expected_size is not None and resolved.stat().st_size != expected_size:
            raise ValueError(f"Data_analysis Artifact size mismatch: {artifact_id}")
        return record, resolved

    def load_artifact_record(self, project_root: str | Path, artifact_id: str) -> dict[str, Any]:
        """Load an Artifact record through the upstream API when available, then verify it."""
        record, _ = self._load_artifact_and_path(project_root, artifact_id)
        if self.load_artifact_record_function is not None:
            upstream_record = self.load_artifact_record_function(project_root, artifact_id)
            if not isinstance(upstream_record, Mapping):
                raise ValueError(f"Data_analysis load_artifact_record returned an invalid record: {artifact_id}")
            if dict(upstream_record) != record:
                raise ValueError(f"Data_analysis Artifact record changed across public read-back: {artifact_id}")
        return record
        record, _ = self._load_artifact_and_path(project_root, artifact_id)
        return record

    @contextmanager
    def open_artifact(
        self, project_root: str | Path, artifact_id: str,
    ) -> Iterator[Any]:
        """Open one Artifact read-only using the upstream API or a verified fallback.

        The compatibility fallback is needed only for the older pinned checkout
        that predates its public load_artifact_record/open_artifact exports. It
        resolves through the official resolver, rejects symlink/path escapes,
        verifies the opened descriptor's size/SHA and exposes only a read-only
        binary stream. Newer checkouts delegate to the official context manager.
        """
        record, resolved = self._load_artifact_and_path(project_root, artifact_id)
        if self.open_artifact_function is not None:
            with self.open_artifact_function(project_root, artifact_id) as stream:
                yield stream
            return

        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(resolved, flags)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size != record.get("size_bytes"):
                raise ValueError(f"Data_analysis Artifact changed before opening: {artifact_id}")
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
            after = os.fstat(stream.fileno())
            if before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                raise ValueError(f"Data_analysis Artifact changed while opening: {artifact_id}")
            if digest.hexdigest().lower() != str(record.get("sha256", "")).lower():
                raise ValueError(f"Data_analysis Artifact SHA-256 mismatch during open: {artifact_id}")
            stream.seek(0)
            yield stream

    def integration_info(self) -> dict[str, Any]:
        return {
            "status": "AVAILABLE",
            "api_repository": EXPECTED_DATA_ANALYSIS_REPOSITORY,
            "api_commit": self.checkout_commit,
            "api_tree": self.checkout_tree_sha,
            "expected_commit": EXPECTED_DATA_ANALYSIS_COMMIT,
            "expected_tree": EXPECTED_DATA_ANALYSIS_TREE,
            "pin_verification": self.pin_verification,
            "module_origins": dict(self.module_origins),
        }


def build_data_analysis_integration(
    project_root: str | Path,
    run_root: str | Path,
    *,
    source_root: str | Path | None = None,
    data_analysis_project_root: str | Path | None = None,
) -> dict[str, Any]:
    """Load only the exact Data_analysis checkout and validate its public API.

    source_root is the Data_analysis Git checkout containing src/.
    data_analysis_project_root is the existing Data_analysis project whose
    Artifact Registry will be reused. It is never inferred from Pipeline run data.
    """
    del project_root, run_root  # Required by the generic Pipeline factory contract.
    supplied = source_root or os.environ.get("PIPELINE_DATA_ANALYSIS_SOURCE_ROOT")
    if not supplied:
        raise DataAnalysisIntegrationUnavailable(
            "set --data-analysis-source-root to the Data_analysis PR #96 checkout"
        )
    checkout = Path(supplied).expanduser().resolve(strict=True)
    package_root = checkout / "src"
    if not (package_root / "data_analysis" / "__init__.py").is_file():
        raise DataAnalysisIntegrationUnavailable(
            "source_root must be the Data_analysis repository root containing src/data_analysis"
        )
    actual_commit, actual_tree, pin_verification = _verify_checkout_revision(checkout)
    _require_clean_checkout(checkout)
    workspace = data_analysis_project_root or os.environ.get("PIPELINE_DATA_ANALYSIS_PROJECT_ROOT")
    if not workspace:
        raise DataAnalysisIntegrationUnavailable(
            "set --data-analysis-project-root to an existing Data_analysis project workspace"
        )
    workspace_path = Path(workspace).expanduser().resolve(strict=True)
    if not workspace_path.is_dir():
        raise DataAnalysisIntegrationUnavailable("Data_analysis project root is not a directory")

    cached = sys.modules.get("data_analysis")
    if cached is not None:
        cached_file = getattr(cached, "__file__", None)
        if not cached_file or not _inside(Path(cached_file), package_root):
            raise DataAnalysisIntegrationUnavailable(
                f"data_analysis is already imported from a different checkout: {cached_file or 'unknown origin'}"
            )
    path_text = str(package_root)
    if path_text not in sys.path:
        sys.path.insert(0, path_text)
    importlib.invalidate_caches()
    try:
        register_module = importlib.import_module("data_analysis.register")
        artifact_module = importlib.import_module("data_analysis.artifact_store")
        register_inputs = getattr(register_module, "register_inputs")
        register_derived = getattr(artifact_module, "register_derived_artifact")
        resolver = getattr(artifact_module, "resolve_artifact_path")
        dft_reader_module = importlib.import_module("data_analysis.dft_readers")
        dft_operation_module = importlib.import_module("data_analysis.dft_operations")
        list_dft_readers = getattr(dft_reader_module, "list_dft_readers")
        read_dft_file = wrap_cp2k_output_reader(getattr(dft_reader_module, "read_dft_file", None))
        list_dft_operations = getattr(dft_operation_module, "list_dft_operations")
        get_dft_operation = getattr(dft_operation_module, "get_dft_operation")
        run_dft_operation = getattr(dft_operation_module, "run_dft_operation")
        dft_capabilities = getattr(dft_operation_module, "dft_capabilities")
        load_artifact_record = getattr(artifact_module, "load_artifact_record", None)
        open_artifact = getattr(artifact_module, "open_artifact", None)
    except (ImportError, AttributeError) as exc:
        raise DataAnalysisIntegrationUnavailable(
            f"pinned Data_analysis public API import failed: {type(exc).__name__}"
        ) from exc

    _require_signature(register_inputs, "data_analysis.register.register_inputs",
                       ("project_root", "input_path", "source_class", "received_from",
                        "format_id", "format_overrides", "project_id", "project_run_id",
                        "task_id", "calculation_family", "metadata", "provenance"))
    _require_signature(register_derived, "data_analysis.artifact_store.register_derived_artifact",
                       ("project_root", "file_path", "source_artifact_ids", "format_id",
                        "source_class", "parser_id", "parser_version", "provenance",
                        "parse_status", "parse_assurance", "limitations"))
    _require_signature(resolver, "data_analysis.artifact_store.resolve_artifact_path",
                       ("project_root", "artifact_id"))
    _require_signature(list_dft_readers, "data_analysis.dft_readers.list_dft_readers",
                       ("format_id",))
    _require_signature(list_dft_operations, "data_analysis.dft_operations.list_dft_operations", ())
    _require_signature(get_dft_operation, "data_analysis.dft_operations.get_dft_operation",
                       ("operation_id",))
    _require_signature(run_dft_operation, "data_analysis.dft_operations.run_dft_operation",
                       ("operation_id",))
    _require_signature(dft_capabilities, "data_analysis.dft_operations.dft_capabilities",
                       ("format_id",))
    if load_artifact_record is not None:
        _require_signature(load_artifact_record, "data_analysis.artifact_store.load_artifact_record",
                           ("project_root", "artifact_id"))
    if open_artifact is not None:
        _require_signature(open_artifact, "data_analysis.artifact_store.open_artifact",
                           ("project_root", "artifact_id"))
    def _origin_file(function: Any) -> str:
        # contextmanager/functools wrappers report their decorator's source file;
        # unwrap to the function actually defined by the pinned checkout.
        current = function
        while getattr(current, "__wrapped__", None) is not None:
            current = current.__wrapped__
        source = inspect.getsourcefile(current)
        if not source:
            raise DataAnalysisIntegrationUnavailable(
                "a Data_analysis API function has no inspectable source file"
            )
        return str(Path(source).resolve())

    origins = {
        "data_analysis.register": _origin_file(register_inputs),
        "data_analysis.artifact_store": _origin_file(register_derived),
        "data_analysis.dft_readers": _origin_file(list_dft_readers),
        "data_analysis.dft_operations": _origin_file(run_dft_operation),
    }
    if load_artifact_record is not None:
        origins["data_analysis.artifact_store.load_artifact_record"] = _origin_file(load_artifact_record)
    if open_artifact is not None:
        origins["data_analysis.artifact_store.open_artifact"] = _origin_file(open_artifact)
    if any(not _inside(Path(value), package_root) for value in origins.values()):
        raise DataAnalysisIntegrationUnavailable(
            "one or more Data_analysis API functions were imported outside the pinned checkout"
        )
    api = DataAnalysisArtifactAPI(
        register_inputs_function=register_inputs,
        register_derived_artifact_function=register_derived,
        resolve_artifact_path_function=resolver,
        checkout_root=checkout,
        checkout_commit=actual_commit,
        checkout_tree_sha=actual_tree,
        pin_verification=pin_verification,
        module_origins=origins,
        list_dft_readers_function=list_dft_readers,
        list_dft_operations_function=list_dft_operations,
        get_dft_operation_function=get_dft_operation,
        run_dft_operation_function=run_dft_operation,
        dft_capabilities_function=dft_capabilities,
        load_artifact_record_function=load_artifact_record,
        open_artifact_function=open_artifact,
        read_dft_file_function=read_dft_file,
    )
    return {
        "data_analysis_api": api,
        "data_analysis_project_root": str(workspace_path),
        "data_analysis_integration": api.integration_info(),
    }


__all__ = [
    "EXPECTED_DATA_ANALYSIS_COMMIT", "EXPECTED_DATA_ANALYSIS_TREE", "DataAnalysisArtifactAPI",
    "DataAnalysisIntegrationUnavailable", "build_data_analysis_integration",
    "wrap_cp2k_output_reader",
]
