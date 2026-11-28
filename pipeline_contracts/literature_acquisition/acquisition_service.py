"""Native Pipeline literature acquisition coordinator.

Owns no workflow, state database, or Artifact Store. It orchestrates the directly
migrated harvester/preprocessor and delegates Artifact registration to the
existing caller-supplied Data_analysis API.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Mapping, Sequence

from ..models import ArtifactRef
from .contracts import (
    AcquisitionConfig, AcquisitionStatus, ArtifactRegistrationStatus,
    LiteratureTarget, decide_si_requirement, doi_storage_id, now_utc, sha256_file,
)
from .package_builder import build_source_package, write_failed_source_package
from .paper_harvester import PaperHarvester
from .publisher_registry import detect_publisher, publisher_support_matrix
from .vpn_session import (
    BrowserSessionError, BrowserUnavailable, PublisherAccessBlocked,
    VpnBrowserSession, discover_cookie_accounts, resolve_browser_executable,
)


class LiteratureAcquisitionService:
    def __init__(
        self,
        config: AcquisitionConfig,
        *,
        data_analysis_api: Any = None,
        data_analysis_project_root: str | Path | None = None,
        session_factory: Callable[..., Any] = VpnBrowserSession,
        harvester_factory: Callable[..., PaperHarvester] = PaperHarvester,
        package_builder: Callable[..., dict] = build_source_package,
        account_discoverer: Callable[[str | Path], list[dict[str, str]]] = discover_cookie_accounts,
        sleeper: Callable[[float], None] = time.sleep,
        random_uniform: Callable[[float, float], float] = random.SystemRandom().uniform,
    ):
        self.config = config
        self.data_analysis_api = data_analysis_api
        self.data_analysis_project_root = (
            Path(data_analysis_project_root).expanduser().resolve()
            if data_analysis_project_root else None
        )
        self.session_factory = session_factory
        self.harvester_factory = harvester_factory
        self.package_builder = package_builder
        self.account_discoverer = account_discoverer
        self.sleeper = sleeper
        self.random_uniform = random_uniform
        self._blocked_publishers: set[str] = set()
        self._blocked_lock = threading.RLock()
        self._access_denied = threading.Event()
        # Serialize candidate requests so a denial can stop all queued workers
        # before any other candidate is sent to a publisher.
        self._candidate_lock = threading.Lock()

    def _output_root(self, run_root: str | Path) -> Path:
        configured = Path(self.config.output_dir).expanduser()
        if not configured.is_absolute():
            configured = Path(run_root).expanduser().resolve() / configured
        result = configured.resolve()
        result.mkdir(parents=True, exist_ok=True)
        return result

    @staticmethod
    def _safe_record(target: LiteratureTarget, publisher_key: str | None,
                     status: str, diagnostic: str | None = None) -> dict[str, Any]:
        return {
            "doi": target.doi, "record_id": target.record_id, "title": target.title,
            "publisher": publisher_key, "status": status,
            "requires_si": target.requires_si,
            "si_requirement_basis": target.si_requirement_basis,
            "diagnostics": ([{"stage": "ACQUISITION", "status": status,
                              "diagnostic": diagnostic}] if diagnostic else []),
        }

    def _register_original_artifact(
        self, *, source_path: Path, role: str, target: LiteratureTarget,
        source_url: str | None, publication_version: str | None = None,
    ) -> dict[str, Any]:
        """Register one raw source file and require resolver-confirmed byte identity."""
        if not source_path.is_file() or source_path.is_symlink():
            return {
                "status": "FAILED", "role": role, "doi": target.doi,
                "paper_title": target.title, "publication_year": target.year,
                "publication_version": publication_version,
                "original_name": source_path.name, "source_url": source_url,
                "reason": "RAW_SOURCE_FILE_MISSING_OR_SYMLINK",
            }
        before = sha256_file(source_path)
        api = self.data_analysis_api
        project_root = self.data_analysis_project_root
        publisher_info = detect_publisher({"doi": target.doi})
        source_label = (
            f"DOI={target.doi}; role={role}; title={target.title}; year={target.year}; "
            f"version={publication_version or 'not-reported'}; "
            f"source_url={source_url or 'not-recorded'}; "
            f"publisher={publisher_info.key if publisher_info else 'unknown'}"
        )
        identity = {
            "role": role, "doi": target.doi, "paper_title": target.title,
            "publication_year": target.year, "publication_version": publication_version,
            "original_name": source_path.name, "file_extension": source_path.suffix.casefold(),
            "mime_type": __import__("mimetypes").guess_type(source_path.name)[0],
            # Data_analysis's own registry performs content-based format detection
            # during register_inputs. Do not assert an unverified local format ID.
            "format_id": str(dict(self.config.artifact_format_ids or {}).get(self._format_key(source_path)) or "") or None,
            "source_url": source_url, "sha256": before, "raw_file_sha256": before,
            "received_from": source_label,
            "publisher": publisher_info.key if publisher_info else None,
        }
        if (api is None or project_root is None or not project_root.is_dir()
                or not callable(getattr(api, "register_inputs", None))
                or not callable(getattr(api, "resolve_artifact_path", None))):
            return {
                **identity, "status": "UNAVAILABLE", "verified": False,
                "reason": "DATA_ANALYSIS_API_UNAVAILABLE_OR_REGISTER_INPUTS_MISSING",
            }
        try:
            manifest = api.register_inputs(
                str(project_root), str(source_path.resolve(strict=True)),
                source_class="literature_document", received_from=source_label,
            )
            if not isinstance(manifest, Mapping):
                raise RuntimeError("register_inputs returned a non-object response")
            ids = list(manifest.get("artifact_ids") or [])
            if manifest.get("registered_count") != 1 or len(ids) != 1 or manifest.get("failures"):
                raise RuntimeError("register_inputs did not produce exactly one original Artifact")
            artifact_id = str(ids[0])
            resolved = Path(api.resolve_artifact_path(str(project_root), artifact_id)).resolve(strict=True)
            after = sha256_file(resolved)
            if before.lower() != after.lower():
                raise RuntimeError("resolved original Artifact bytes differ from the downloaded source SHA-256")
            is_mock = bool(
                getattr(api, "execution_mode", None) == "mock"
                or str(artifact_id).startswith("mock-")
            )
            return {
                **identity, "status": "REGISTERED", "artifact_id": artifact_id,
                "resolved_path": str(resolved), "verified": True, "mock": is_mock,
                "artifact_ref": asdict(ArtifactRef(
                    artifact_id=artifact_id, sha256=before,
                    format_id=identity["format_id"],
                    media_type=identity["mime_type"],
                    uri=(f"mock://data-analysis/{artifact_id}" if is_mock else resolved.as_uri()),
                    storage_mode="mock" if is_mock else "managed",
                    source_system="Mock:Data_analysis" if is_mock else "Data_analysis",
                    mock=is_mock,
                )),
            }
        except Exception as exc:
            return {
                **identity, "status": "FAILED", "verified": False,
                "reason": f"{type(exc).__name__}: original Artifact registration or resolver verification failed",
            }

    def _register_artifacts(
        self, *, package_dir: Path, package: Mapping[str, Any],
        target: LiteratureTarget, run_root: Path,
        original_artifacts: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Register every usable preprocessed file under Data_analysis data/derived."""
        api = self.data_analysis_api
        project_root = self.data_analysis_project_root
        originals = [dict(item) for item in original_artifacts if item.get("status") == "REGISTERED"]
        parent_ids = sorted({str(item["artifact_id"]) for item in originals if item.get("artifact_id")})
        original_by_role = {str(item.get("role")): item for item in originals}
        by_relative: dict[str, dict[str, Any]] = {}
        for role, item in original_by_role.items():
            ref = dict(item.get("artifact_ref") or {})
            if ref.get("artifact_id"):
                registered_original = {
                    **item, "verified": True, "role": role, "artifact_ref": ref,
                    "relative_path": None, "local_path": item.get("resolved_path"),
                }
                by_relative[role] = registered_original
                if role in {"SI", "SI_ARCHIVE"}:
                    by_relative["SI_SOURCE"] = registered_original
                elif role == "MAIN":
                    by_relative["MAIN_PDF"] = registered_original
        if (api is None or project_root is None or not project_root.is_dir()
                or not callable(getattr(api, "register_derived_artifact", None))
                or not callable(getattr(api, "resolve_artifact_path", None))):
            return {
                "status": ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value,
                "reason": "DATA_ANALYSIS_API_UNAVAILABLE",
                "original_artifacts": list(original_artifacts),
                "artifacts": [], "by_relative_path": by_relative,
                "mock_only": False,
            }
        if not parent_ids:
            return {
                "status": ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value,
                "reason": "NO_VERIFIED_ORIGINAL_PARENT_ARTIFACTS",
                "original_artifacts": list(original_artifacts),
                "artifacts": [], "by_relative_path": by_relative,
                "mock_only": False,
            }
        formats = dict(self.config.artifact_format_ids or {})
        derived_root = (project_root / "data" / "derived" / "pipeline_literature" /
                        "source_packages" / doi_storage_id(target.doi) / uuid.uuid4().hex)
        artifacts: list[dict[str, Any]] = []
        errors: list[str] = []
        mock_mode = any(bool(item.get("mock")) for item in originals)
        excluded_roots = {"source_files", "source_archives", "failed_attempts"}
        files = []
        for path in sorted(package_dir.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(package_dir)
            if relative.parts and relative.parts[0] in excluded_roots:
                continue
            # The package keeps a byte-for-byte local mirror of each original SI
            # source. The original SI Artifact was already registered with
            # register_inputs; do not mislabel this duplicate copy as derived.
            if relative.parts and relative.parts[0].casefold() == "supplementary" and any(
                part.casefold() == "original" for part in relative.parts[1:]
            ):
                continue
            if relative.as_posix() == "PREPROCESSING_INPUTS.json":
                continue
            files.append((relative.as_posix(), path))
        if not files:
            errors.append("Source Package contains no registerable derived files")
        def parents_for_derived(relative: str) -> list[str]:
            normalized = relative.replace("\\", "/").casefold()
            main_id = original_by_role.get("MAIN", {}).get("artifact_id")
            si_id = (original_by_role.get("SI") or original_by_role.get("SI_ARCHIVE") or {}).get("artifact_id")
            if (normalized.startswith("main_analysis") or "/main/" in normalized
                    or normalized.startswith("main/") or normalized.startswith("page_text/main_")):
                return [str(main_id)] if main_id else parent_ids
            if (normalized.startswith("si_analysis") or "source_si_unpacked/" in normalized
                    or "supplementary/" in normalized or "/si/" in normalized
                    or normalized.startswith("si/") or normalized.startswith("page_text/si_")):
                return [str(si_id)] if si_id else parent_ids
            # Index/QC/manifests summarize both inputs, so both are genuine parents.
            return parent_ids

        for relative, source_path in files:
            format_key = self._format_key(source_path)
            # Data_analysis owns content detection. A caller may provide a
            # known registry format ID; otherwise let the API persist its own
            # detected/unknown format rather than inventing a Literature type.
            format_id = str(formats.get(format_key) or "") or None
            derived_parent_ids = parents_for_derived(relative)
            destination = derived_root.joinpath(*Path(relative).parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(source_path, destination)
                destination = destination.resolve(strict=True)
                destination.relative_to((project_root / "data" / "derived").resolve())
                before = sha256_file(source_path)
                if sha256_file(destination).lower() != before.lower():
                    raise RuntimeError("staged data/derived copy has a different SHA-256")
                result = api.register_derived_artifact(
                    str(project_root), str(destination),
                    source_artifact_ids=derived_parent_ids,
                    format_id=format_id, source_class="other",
                    parser_id="pipeline-literature-source-preprocessor",
                    parser_version="1.0.0",
                    provenance={
                        "component": "PipelineLiteratureAcquisition",
                        "artifact_role": relative,
                        "doi": target.doi,
                        "source_artifact_ids": derived_parent_ids,
                        "source_file_sha256s": {
                            str(item.get("role")): item.get("sha256") for item in originals
                        },
                        "parser_id": "pipeline-literature-source-preprocessor",
                        "parser_version": "1.0.0",
                        "project_run_id": run_root.name,
                    },
                    parse_status="parsed",
                    parse_assurance="structurally_validated",
                    limitations=["Deterministic preprocessing output; not a scientific interpretation."],
                )
                if (not isinstance(result, Mapping) or not result.get("artifact_id")
                        or str(result.get("sha256", "")).lower() != before.lower()):
                    raise RuntimeError("register_derived_artifact response ID/SHA mismatch")
                artifact_id = str(result["artifact_id"])
                resolved = Path(api.resolve_artifact_path(str(project_root), artifact_id)).resolve(strict=True)
                if sha256_file(resolved).lower() != before.lower():
                    raise RuntimeError("resolved derived Artifact bytes differ from registered SHA-256")
                is_mock = bool(result.get("mock") or result.get("execution_mode") == "mock"
                               or artifact_id.startswith("mock-"))
                mock_mode = mock_mode or is_mock
                artifact_ref = ArtifactRef(
                    artifact_id=artifact_id, sha256=before, format_id=str(result.get("format_id") or format_id or "unknown"),
                    media_type=__import__("mimetypes").guess_type(destination.name)[0],
                    uri=(f"mock://data-analysis/{artifact_id}" if is_mock
                         else str(result.get("uri") or resolved.as_uri())),
                    storage_mode=str(result.get("storage_mode") or ("mock" if is_mock else "managed")),
                    source_system="Mock:Data_analysis" if is_mock else "Data_analysis",
                    mock=is_mock,
                )
                item = {
                    "artifact_id": artifact_id, "sha256": before,
                    "size_bytes": destination.stat().st_size, "format_id": str(result.get("format_id") or format_id or "unknown"),
                    "uri": artifact_ref.uri, "source_system": artifact_ref.source_system,
                    "artifact_ref": asdict(artifact_ref), "verified": True, "mock": is_mock,
                    "role": relative, "relative_path": relative,
                    "local_path": str(destination), "resolved_path": str(resolved),
                    "parent_artifact_ids": derived_parent_ids,
                }
                artifacts.append(item)
                by_relative[relative] = item
            except Exception as exc:
                errors.append(f"{relative}: {type(exc).__name__}: derived registration/resolver verification failed")
        if errors and artifacts:
            status = ArtifactRegistrationStatus.PARTIAL.value
        elif errors:
            status = ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value
        else:
            status = ArtifactRegistrationStatus.REGISTERED.value
        return {
            "status": status, "reason": "; ".join(errors) if errors else None,
            "original_artifacts": list(original_artifacts),
            "artifacts": artifacts, "by_relative_path": by_relative,
            "mock_only": mock_mode,
        }

    @staticmethod
    def _format_key(path: Path) -> str:
        suffix = path.suffix.casefold()
        if suffix == ".pdf":
            return "pdf"
        if suffix == ".docx":
            return "docx"
        if suffix == ".zip":
            return "zip"
        if suffix in {".md", ".markdown"}:
            return "markdown"
        if suffix == ".json":
            return "json"
        if suffix == ".csv":
            return "csv"
        if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}:
            return "image"
        if suffix in {".txt", ".xml", ".tei"}:
            return "text"
        return "binary"

    def _process_target(self, target: LiteratureTarget, publisher, vpn,
                        harvester: PaperHarvester, output_root: Path,
                        run_root: Path) -> dict[str, Any]:
        resource_id = self.config.publisher_resource_ids.get(publisher.resource_key)
        if not self.config.portal_url or not resource_id:
            return self._safe_record(
                target, publisher.key, "UNAVAILABLE",
                "WEBVPN_PORTAL_URL_OR_PUBLISHER_RESOURCE_ID_NOT_CONFIGURED",
            )
        with self._blocked_lock:
            if publisher.key in self._blocked_publishers:
                return self._safe_record(
                    target, publisher.key, "UNAVAILABLE",
                    "PUBLISHER_COOLDOWN_AFTER_ACCESS_DENIAL_OR_RATE_LIMIT",
                )
        base = vpn.get_proxy_base(
            publisher.resource_key, resource_id=int(resource_id),
            portal_url=self.config.portal_url,
        )
        acquisition = harvester.acquire(asdict(target), publisher.key, vpn, base)
        main_value = acquisition.get("main_pdf")
        if not main_value:
            return {**self._safe_record(
                target, publisher.key, acquisition.get("status") or "FAILED",
                "; ".join(str(x.get("diagnostic")) for x in acquisition.get("diagnostics", [])),
            ), "acquisition": acquisition}

        main_path = Path(main_value).resolve(strict=True)
        si_value = acquisition.get("si_file")
        si_download_path = (
            Path(si_value).resolve(strict=True)
            if acquisition.get("si_available") is True and si_value and Path(si_value).is_file()
            else None
        )
        source_urls = list(target.source_urls or [])
        # Prefer the public bibliographic URL supplied by the metadata provider.
        # Do not persist a browser/WebVPN route, tokenized proxy URL or session URL.
        main_url = str(source_urls[0] if source_urls else f"https://doi.org/{target.doi}")
        main_original = self._register_original_artifact(
            source_path=main_path, role="MAIN", target=target, source_url=main_url,
            publication_version=str(acquisition.get("publication_version") or acquisition.get("version") or "") or None,
        )
        if main_original.get("status") != "REGISTERED":
            return {
                **self._safe_record(target, publisher.key, "PARTIAL",
                                    "MAIN_ORIGINAL_ARTIFACT_UNVERIFIED"),
                "main_pdf": str(main_path),
                "acquisition": acquisition,
                "downloaded_main_path": str(main_path),
                "downloaded_main_sha256": sha256_file(main_path),
                "original_artifacts": [main_original],
                "source_package_status": "BLOCKED_MAIN_ARTIFACT_UNVERIFIED",
                "artifact_registration_status": ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value,
                "diagnostics": [{"stage": "ORIGINAL_ARTIFACT", "status": main_original.get("status"),
                                 "diagnostic": main_original.get("reason")}],
            }

        original_artifacts = [main_original]
        verified_si_path = None
        si_original = None
        if si_download_path is not None:
            si_role = "SI_ARCHIVE" if si_download_path.suffix.casefold() == ".zip" else "SI"
            si_url = str(source_urls[0] if source_urls else f"https://doi.org/{target.doi}")
            si_original = self._register_original_artifact(
                source_path=si_download_path, role=si_role, target=target, source_url=si_url,
                publication_version=str(acquisition.get("publication_version") or acquisition.get("version") or "") or None,
            )
            original_artifacts.append(si_original)
            if si_original.get("status") == "REGISTERED":
                verified_si_path = Path(si_original["resolved_path"]).resolve(strict=True)

        record = {
            **acquisition,
            "doi": target.doi, "record_id": target.record_id,
            "title": target.title, "publisher": publisher.key,
            "requires_si": target.requires_si,
            "si_requirement_basis": target.si_requirement_basis,
            "original_artifacts": original_artifacts,
            "original_artifact_registration_status": (
                "REGISTERED" if all(x.get("status") == "REGISTERED" for x in original_artifacts)
                else "PARTIAL"
            ),
            "si_dependency_status": (
                "SATISFIED" if not target.requires_si else
                "MISSING_REQUIRED_SI" if verified_si_path is None else "PENDING_PREPROCESSING"
            ),
            "registration": {
                "status": ArtifactRegistrationStatus.NOT_REQUESTED.value,
                "reason": "PREPROCESSING_NOT_COMPLETED",
                "original_artifacts": original_artifacts,
                "artifacts": [],
                "by_relative_path": {},
                "mock_only": any(bool(x.get("mock")) for x in original_artifacts),
            },
            "artifact_registration_status": ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value,
        }
        if si_download_path is not None and verified_si_path is None:
            record["status"] = "PARTIAL"
            record.setdefault("diagnostics", []).append({
                "stage": "ORIGINAL_ARTIFACT", "status": "SI_REGISTRATION_FAILED",
                "diagnostic": "SI bytes were downloaded but not accepted as a verified Data_analysis original Artifact; they were excluded from preprocessing.",
            })
        if target.requires_si and verified_si_path is None:
            record["status"] = "PARTIAL"
            record["si_dependency_status"] = "MISSING_REQUIRED_SI"
            record.setdefault("diagnostics", []).append({
                "stage": "SI_DEPENDENCY", "status": "MISSING_REQUIRED_SI",
                "diagnostic": "ResearchPlan requires SI evidence. MAIN is retained and preprocessing continues without unverified SI.",
            })

        verified_main_path = Path(main_original["resolved_path"]).resolve(strict=True)
        if not self.config.preprocessing_enabled:
            record["source_package_status"] = "NOT_REQUESTED"
            record["si_dependency_status"] = (
                "MISSING_REQUIRED_SI_EVIDENCE" if target.requires_si and verified_si_path is None
                else "AVAILABLE_NOT_PREPROCESSED" if verified_si_path is not None
                else "MISSING_OPTIONAL_SI"
            )
            record["registration"]["status"] = ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value
            record["registration"]["reason"] = "PREPROCESSING_DISABLED"
            return record

        try:
            package_result = self.package_builder(
                main_pdf=verified_main_path,
                supplementary_files=[verified_si_path] if verified_si_path is not None else [],
                output_dir=output_root / "source_packages",
                doi=target.doi, title=target.title, publication_year=target.year,
                config={
                    "grobid_enabled": self.config.grobid_enabled,
                    "grobid_url": self.config.grobid_url,
                    "grobid_timeout_seconds": self.config.grobid_timeout_seconds,
                    "max_zip_member_bytes": self.config.max_zip_member_bytes,
                    "max_zip_total_bytes": self.config.max_zip_total_bytes,
                    "max_zip_members": self.config.max_zip_members,
                },
            )
        except Exception as exc:
            failed_id = doi_storage_id(target.doi)
            failed_dir = (
                output_root / "source_packages" / failed_id / "failed_attempts" /
                f"attempt-{uuid.uuid4().hex}" / "01_preprocessing"
            )
            write_failed_source_package(
                doi=target.doi, title=target.title, output_dir=failed_dir,
                main_pdf=verified_main_path,
                supplementary_files=[verified_si_path] if verified_si_path else [],
                error=f"{type(exc).__name__}: {exc}", paper_id=failed_id,
            )
            record.update({
                "status": "PARTIAL",
                "si_dependency_status": (
                    "MISSING_OR_UNPARSED_REQUIRED_SI" if target.requires_si
                    else "AVAILABLE_UNPARSED" if verified_si_path is not None
                    else "MISSING_OPTIONAL_SI"
                ),
                "source_package_status": "FAILED",
                "source_package_id": failed_id,
                "source_package_path": str(failed_dir),
                "source_package_sha256": sha256_file(failed_dir / "evidence_index.json"),
                "registration": {
                    "status": ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value,
                    "reason": "PREPROCESSING_FAILED; original files remain registered",
                    "original_artifacts": original_artifacts, "artifacts": [],
                    "by_relative_path": {}, "mock_only": any(bool(x.get("mock")) for x in original_artifacts),
                },
                "artifact_registration_status": ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value,
                "diagnostics": list(record.get("diagnostics", [])) + [{
                    "stage": "PREPROCESSING", "status": "FAILED",
                    "diagnostic": f"{type(exc).__name__}: {exc}",
                }],
            })
            return record

        package = package_result["package"]
        package_dir = Path(package_result["package_dir"]).resolve(strict=True)
        registration = self._register_artifacts(
            package_dir=package_dir, package=package, target=target,
            run_root=run_root, original_artifacts=original_artifacts,
        )
        si_items = list((package.get("inventory") or {}).get("supplementary_files") or [])
        parsed_docx = any(
            str(item.get("format") or "").upper() == "DOCX"
            and item.get("processing_status") == "PARSED"
            for item in si_items
        )
        readable_si_pages = any(
            page.get("doc_type") == "SI" and not page.get("is_scanned")
            and int(page.get("char_count") or 0) > 0
            for page in package.get("pages", [])
        )
        structured_si = any(
            item.get("doc_type") == "SI"
            for item in (package.get("tables", []) + package.get("figures", []))
        )
        si_parsed = bool(parsed_docx or readable_si_pages or structured_si)
        if verified_si_path is not None and si_parsed:
            record["si_dependency_status"] = "SATISFIED" if target.requires_si else "AVAILABLE_PARSED"
        elif verified_si_path is not None:
            record["si_dependency_status"] = (
                "MISSING_OR_UNPARSED_REQUIRED_SI" if target.requires_si else "AVAILABLE_UNPARSED"
            )
        elif target.requires_si:
            record["si_dependency_status"] = "MISSING_REQUIRED_SI_EVIDENCE"
        else:
            record["si_dependency_status"] = "MISSING_OPTIONAL_SI"
        if any(item.get("status") != "REGISTERED" for item in original_artifacts):
            registration["status"] = (
                ArtifactRegistrationStatus.PARTIAL.value
                if registration.get("artifacts") else ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value
            )
            registration["reason"] = "; ".join(
                str(item.get("reason") or f"{item.get('role')}: original Artifact not registered")
                for item in original_artifacts if item.get("status") != "REGISTERED"
            )
        record.update({
            "source_package_status": package_result["status"],
            "preprocessing_action": package_result["action"],
            "source_package_id": package_result["paper_id"],
            "source_package_path": str(package_dir),
            "source_package_sha256": sha256_file(package_dir / "evidence_index.json"),
            "source_package_counts": {
                "main_pages": package.get("processing_summary", {}).get("total_main_pages", 0),
                "si_pages": package.get("processing_summary", {}).get("total_si_pages", 0),
                "tables": package.get("processing_summary", {}).get("total_tables_detected", 0),
                "figures": package.get("processing_summary", {}).get("total_figures_detected", 0),
                "scanned_pages": package.get("processing_summary", {}).get("scanned_pages_detected", 0),
            },
            "registration": registration,
            "artifact_registration_status": registration["status"],
        })
        if registration["status"] != ArtifactRegistrationStatus.REGISTERED.value:
            record["status"] = "PARTIAL"
            record.setdefault("diagnostics", []).append({
                "stage": "DERIVED_ARTIFACT_REGISTRATION", "status": registration["status"],
                "diagnostic": registration.get("reason") or "one or more derived outputs were not registered and resolver-verified",
            })
        if si_download_path is not None and verified_si_path is None:
            record["status"] = "PARTIAL"
        if package_result["status"] in {"FAILED", "PARTIAL_SI_UNSUPPORTED", "WARNING_SCANNED_PAGES"}:
            record["status"] = "PARTIAL"
        if record.get("si_dependency_status") in {
            "MISSING_REQUIRED_SI", "MISSING_OR_UNPARSED_REQUIRED_SI",
            "MISSING_REQUIRED_SI_EVIDENCE",
        }:
            record["status"] = "PARTIAL"
        if record.get("si_source_status") == "PARTIAL_SI_UNSUPPORTED":
            # Keep incomplete multi-file provenance visible even when the first
            # downloaded SI file parsed successfully.
            record["si_dependency_status"] = "PARTIAL_SI_UNSUPPORTED"
            record["status"] = "PARTIAL"
        return record

    def acquire(
        self, records: Sequence[Mapping[str, Any]], *, run_root: str | Path,
        context: Mapping[str, Any], profile: Mapping[str, Any] | None = None,
        enabled_override: bool = False, max_candidates: int | None = None,
        project_run_id: str | None = None,
    ) -> dict[str, Any]:
        root = Path(run_root).expanduser().resolve()
        output_root = self._output_root(root)
        self._access_denied.clear()
        enabled = bool(self.config.enabled or enabled_override)
        targets: list[tuple[LiteratureTarget, Any]] = []
        skipped: list[dict[str, Any]] = []

        for record in records:
            if not isinstance(record, Mapping):
                continue
            target = LiteratureTarget.from_record(record)
            if not target.doi:
                continue
            publisher = detect_publisher(record)
            if publisher is None:
                skipped.append(self._safe_record(
                    target, None, "NOT_IMPLEMENTED",
                    "NO_VALIDATED_PUBLISHER_ROUTE_FOR_RETRIEVED_SOURCE_METADATA",
                ))
                continue
            if not publisher.supported:
                skipped.append(self._safe_record(
                    target, publisher.key, "NOT_IMPLEMENTED",
                    f"{publisher.key.upper()}_DOWNLOADER_NOT_IMPLEMENTED",
                ))
                continue
            requires_si, basis = decide_si_requirement(self.config, context=context, profile=profile)
            target = replace(target, requires_si=requires_si, si_requirement_basis=basis)
            targets.append((target, publisher))

        limit = int(max_candidates or self.config.max_full_text_candidates)
        eligible = targets[:limit]
        for target, publisher in targets[limit:]:
            skipped.append(self._safe_record(
                target, publisher.key, "UNAVAILABLE", "MAX_FULL_TEXT_CANDIDATE_LIMIT_REACHED",
            ))

        report: dict[str, Any] = {
            "schema_version": "1.0",
            "project_run_id": project_run_id,
            "created_at": now_utc(),
            "source_repository": "Tuzhidingdong/chem-literature",
            "source_commit": "e099406adb689281c0337bcacc7868c3ccdbc438",
            "enabled": enabled,
            "configuration": self.config.report_settings(),
            "publisher_support_matrix": publisher_support_matrix(),
            "candidate_count": len(eligible),
            "records": list(skipped),
            "summary": {},
            "security": {
                "cookie_contents_logged": False,
                "cookie_contents_artifacted": False,
                "daily_browser_profile_used": False,
                "open_access_fallback_claimed": False,
            },
        }
        integration_info = getattr(self.data_analysis_api, "integration_info", None)
        if callable(integration_info):
            try:
                report["data_analysis_integration"] = dict(integration_info())
            except Exception:
                report["data_analysis_integration"] = {"status": "UNAVAILABLE"}
        if not enabled:
            report["status"] = "SKIPPED_DISABLED"
            report["summary"] = {"processed": 0, "unavailable": 0, "not_implemented": len(skipped)}
            return self._write_report(output_root, report)
        if not eligible:
            report["status"] = "NOT_REQUIRED"
            report["summary"] = {"processed": 0, "unavailable": 0, "not_implemented": len(skipped)}
            return self._write_report(output_root, report)

        cookie_accounts = self.account_discoverer(self.config.cookie_dir)
        report["authorized_cookie_account_count"] = len(cookie_accounts)
        if not cookie_accounts:
            report["records"].extend(self._safe_record(
                target, publisher.key, "UNAVAILABLE",
                "NO_AUTHORIZED_WEBVPN_COOKIE_FOUND; OA_FALLBACK_NOT_IMPLEMENTED",
            ) for target, publisher in eligible)
            report["status"] = "UNAVAILABLE"
            report["summary"] = {"processed": 0, "unavailable": len(eligible),
                                 "not_implemented": len(skipped)}
            return self._write_report(output_root, report)

        browser = resolve_browser_executable(self.config.browser_executable)
        if not browser and self.session_factory is VpnBrowserSession:
            report["records"].extend(self._safe_record(
                target, publisher.key, "UNAVAILABLE",
                "EDGE_OR_CHROMIUM_EXECUTABLE_NOT_FOUND",
            ) for target, publisher in eligible)
            report["status"] = "UNAVAILABLE"
            report["summary"] = {"processed": 0, "unavailable": len(eligible),
                                 "not_implemented": len(skipped)}
            return self._write_report(output_root, report)

        worker_count = min(self.config.max_workers, len(cookie_accounts), len(eligible))
        accounts = cookie_accounts[:worker_count]
        buckets: list[list[tuple[LiteratureTarget, Any]]] = [[] for _ in accounts]
        for index, item in enumerate(eligible):
            buckets[index % worker_count].append(item)

        results: list[dict[str, Any]] = []
        def worker(account: Mapping[str, str], assigned: list[tuple[LiteratureTarget, Any]]) -> list[dict[str, Any]]:
            account_id = str(account["account_id"])
            harvested: list[dict[str, Any]] = []
            failures = 0
            harvester = self.harvester_factory(output_root / "raw" / account_id)
            try:
                with self.session_factory(
                    account["cookie_file"], config=self.config, account_id=account_id,
                    workspace_dir=output_root / "browser_sessions",
                ) as vpn:
                    for position, (target, publisher) in enumerate(assigned):
                        if self._access_denied.is_set():
                            harvested.append(self._safe_record(
                                target, publisher.key, "UNAVAILABLE",
                                "STOPPED_AFTER_UNRECOVERABLE_PUBLISHER_ACCESS_BLOCK",
                            ) | {"account_id": account_id})
                            continue
                        with self._blocked_lock:
                            is_blocked = publisher.key in self._blocked_publishers
                        if is_blocked:
                            harvested.append(self._safe_record(
                                target, publisher.key, "UNAVAILABLE",
                                "PUBLISHER_COOLDOWN_AFTER_ACCESS_DENIAL_OR_RATE_LIMIT",
                            ))
                            continue
                        if failures >= self.config.max_consecutive_failures:
                            harvested.append(self._safe_record(
                                target, publisher.key, "UNAVAILABLE",
                                f"ACCOUNT_COOLDOWN_AFTER_{failures}_CONSECUTIVE_FAILURES",
                            ))
                            continue
                        if position:
                            self.sleeper(self.random_uniform(
                                self.config.min_delay_seconds, self.config.max_delay_seconds
                            ))
                        try:
                            with self._candidate_lock:
                                if self._access_denied.is_set():
                                    result = self._safe_record(
                                        target, publisher.key, "UNAVAILABLE",
                                        "STOPPED_AFTER_UNRECOVERABLE_PUBLISHER_ACCESS_BLOCK",
                                    )
                                else:
                                    try:
                                        result = self._process_target(
                                            target, publisher, vpn, harvester, output_root, root,
                                        )
                                    except PublisherAccessBlocked:
                                        # Set the event before releasing the candidate lock.
                                        self._access_denied.set()
                                        raise
                                    if any(
                                        item.get("status") == "BLOCKED"
                                        for item in result.get("diagnostics", [])
                                    ):
                                        self._access_denied.set()
                            status = result.get("status")
                            if status in {"FAILED", "UNAVAILABLE", "NOT_IMPLEMENTED"}:
                                failures += 1
                            else:
                                failures = 0
                            for diagnostic in result.get("diagnostics", []):
                                if diagnostic.get("status") == "BLOCKED":
                                    self._access_denied.set()
                                    with self._blocked_lock:
                                        self._blocked_publishers.add(publisher.key)
                            result["account_id"] = account_id
                            harvested.append(result)
                        except PublisherAccessBlocked as exc:
                            self._access_denied.set()
                            with self._blocked_lock:
                                self._blocked_publishers.add(publisher.key)
                            harvested.append({
                                **self._safe_record(target, publisher.key, "BLOCKED",
                                                    f"ACCESS_BLOCKED: {exc}"),
                                "account_id": account_id, "access_blocked": True,
                                "unrecoverable": True,
                            })
                            break
                        except BrowserSessionError as exc:
                            # One bounded CDP/browser recovery; no repeated retries.
                            try:
                                if hasattr(vpn, "recover"):
                                    vpn.recover()
                                    with self._candidate_lock:
                                        if self._access_denied.is_set():
                                            result = self._safe_record(
                                                target, publisher.key, "UNAVAILABLE",
                                                "STOPPED_AFTER_UNRECOVERABLE_PUBLISHER_ACCESS_BLOCK",
                                            )
                                        else:
                                            try:
                                                result = self._process_target(
                                                    target, publisher, vpn, harvester, output_root, root,
                                                )
                                            except PublisherAccessBlocked:
                                                self._access_denied.set()
                                                raise
                                            if any(
                                                item.get("status") == "BLOCKED"
                                                for item in result.get("diagnostics", [])
                                            ):
                                                self._access_denied.set()
                                    result["account_id"] = account_id
                                    result.setdefault("diagnostics", []).append({
                                        "stage": "CDP_RECOVERY", "status": "RECOVERED",
                                        "diagnostic": "The isolated CDP session recovered once.",
                                    })
                                    harvested.append(result)
                                    failures = 0 if result.get("main_pdf") else failures + 1
                                    continue
                            except PublisherAccessBlocked as blocked:
                                self._access_denied.set()
                                with self._blocked_lock:
                                    self._blocked_publishers.add(publisher.key)
                                harvested.append({
                                    **self._safe_record(target, publisher.key, "BLOCKED",
                                                        f"ACCESS_BLOCKED_DURING_RECOVERY: {blocked}"),
                                    "account_id": account_id, "access_blocked": True,
                                    "unrecoverable": True,
                                })
                                break
                            except Exception as recovery_error:
                                exc = BrowserSessionError(
                                    f"browser/CDP operation failed; bounded recovery failed: {type(recovery_error).__name__}"
                                )
                            failures += 1
                            harvested.append(self._safe_record(
                                target, publisher.key, "FAILED",
                                f"{type(exc).__name__}: {exc}",
                            ) | {"account_id": account_id})
                        except Exception as exc:
                            failures += 1
                            harvested.append(self._safe_record(
                                target, publisher.key, "FAILED",
                                f"{type(exc).__name__}: {exc}",
                            ) | {"account_id": account_id})
            except PublisherAccessBlocked as exc:
                self._access_denied.set()
                if assigned:
                    first_target, first_publisher = assigned[0]
                    harvested.append(self._safe_record(
                        first_target, first_publisher.key, "BLOCKED",
                        f"ACCESS_BLOCKED_DURING_SESSION_START: {exc}",
                    ) | {"account_id": account_id, "access_blocked": True, "unrecoverable": True})
                    for target, publisher in assigned[1:]:
                        harvested.append(self._safe_record(
                            target, publisher.key, "UNAVAILABLE",
                            "STOPPED_AFTER_UNRECOVERABLE_PUBLISHER_ACCESS_BLOCK",
                        ) | {"account_id": account_id})
            except BrowserUnavailable as exc:
                harvested.extend(self._safe_record(
                    target, publisher.key, "UNAVAILABLE", str(exc),
                ) | {"account_id": account_id} for target, publisher in assigned)
            except Exception as exc:
                harvested.extend(self._safe_record(
                    target, publisher.key, "FAILED",
                    f"{type(exc).__name__}: {exc}",
                ) | {"account_id": account_id} for target, publisher in assigned)
            return harvested

        with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="literature-vpn") as pool:
            futures = [
                pool.submit(worker, account, bucket)
                for account, bucket in zip(accounts, buckets)
            ]
            for future in as_completed(futures):
                try:
                    results.extend(future.result())
                except Exception as exc:
                    # A worker exception is isolated; other accounts still complete.
                    report.setdefault("worker_errors", []).append(
                        f"{type(exc).__name__}: account worker failed"
                    )
        report["records"].extend(results)
        counts: dict[str, int] = {}
        for record in report["records"]:
            status = str(record.get("status") or "UNKNOWN")
            counts[status] = counts.get(status, 0) + 1
        report["summary"] = {
            "processed": len(results), "by_status": counts,
            "local_unregistered": sum(
                1 for item in results
                if item.get("artifact_registration_status") == ArtifactRegistrationStatus.LOCAL_UNREGISTERED.value
            ),
            "registered_artifact_count": sum(
                len((item.get("registration") or {}).get("artifacts") or []) for item in results
            ),
        }
        report["security"]["publisher_access_blocked"] = self._access_denied.is_set()
        report["status"] = (
            "BLOCKED" if self._access_denied.is_set() else
            "COMPLETE" if results and all(item.get("status") in {
                "FULL_TEXT_PLUS_SI", "FULL_TEXT_ONLY"
            } for item in results) else
            "PARTIAL" if any(item.get("main_pdf") or item.get("status") == "PARTIAL" for item in results) else
            "UNAVAILABLE"
        )
        return self._write_report(output_root, report)

    @staticmethod
    def _write_report(output_root: Path, report: dict[str, Any]) -> dict[str, Any]:
        output_root.mkdir(parents=True, exist_ok=True)
        path = output_root / "acquisition_report.json"
        descriptor, temporary = tempfile.mkstemp(prefix=".acquisition-report.", suffix=".part", dir=output_root)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(report, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
        report["report_path"] = str(path)
        report["report_sha256"] = sha256_file(path)
        return report
