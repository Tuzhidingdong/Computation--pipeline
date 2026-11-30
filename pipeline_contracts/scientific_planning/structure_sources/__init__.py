"""Experimental crystal-structure source adapters for scientific planning."""

from .cod import (
    CODClient,
    CODEntry,
    CODFormulaMismatch,
    CODHashMismatch,
    CODHTTPError,
    CODParseError,
    CODNetworkError,
    CODResponseTruncatedError,
    CODSearchPage,
    CODSearchResult,
    analyze_with_mofstructure,
    fetch_cod_source_record,
    search_corr_v41_motifs,
)
from .cod_discovery import CODDiscoveryClient, CODDiscoverySearchResult, CODQuerySpec, search_corr_v41_discovery
from .artifact_custody import (
    ArtifactCustodyError,
    DataAnalysisAPI,
    DataAnalysisAPIUnavailableError,
    ProjectRunContext,
    VerifiedSourceArtifact,
    production_data_analysis_api,
    read_verified_source_artifact,
    register_cod_entry,
    register_source_bytes,
)

__all__ = [
    "CODClient", "CODEntry", "CODSearchPage", "CODSearchResult",
    "CODHTTPError", "CODParseError", "CODHashMismatch", "CODFormulaMismatch",
    "CODNetworkError", "CODResponseTruncatedError",
    "CODDiscoveryClient", "CODDiscoverySearchResult", "CODQuerySpec",
    "fetch_cod_source_record", "search_corr_v41_motifs", "search_corr_v41_discovery",
    "analyze_with_mofstructure",
    "ArtifactCustodyError", "DataAnalysisAPI", "DataAnalysisAPIUnavailableError",
    "ProjectRunContext", "VerifiedSourceArtifact", "production_data_analysis_api",
    "read_verified_source_artifact", "register_cod_entry", "register_source_bytes",
]
