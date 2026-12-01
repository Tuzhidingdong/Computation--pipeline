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
from .lattice_reference import (
    LATTICE_RESOLVER_VERSION,
    LATTICE_RESULT_SCHEMA_VERSION,
    CachedCODLatticeRecord,
    LatticeCacheIntegrityError,
    LatticeReferenceError,
    LatticeReferenceRequest,
    cache_cod_lattice_entry,
    load_cod_lattice_cache,
    refresh_cod_lattice_cache,
    resolve_lattice_reference,
    validate_lattice_reference_result,
)

__all__ = [
    "CODClient", "CODEntry", "CODSearchPage", "CODSearchResult",
    "CODHTTPError", "CODParseError", "CODHashMismatch", "CODFormulaMismatch",
    "CODNetworkError", "CODResponseTruncatedError",
    "CODDiscoveryClient", "CODDiscoverySearchResult", "CODQuerySpec",
    "fetch_cod_source_record", "search_corr_v41_motifs", "search_corr_v41_discovery",
    "analyze_with_mofstructure",
    "LATTICE_RESOLVER_VERSION", "LATTICE_RESULT_SCHEMA_VERSION",
    "CachedCODLatticeRecord", "LatticeCacheIntegrityError", "LatticeReferenceError",
    "LatticeReferenceRequest", "cache_cod_lattice_entry", "load_cod_lattice_cache",
    "refresh_cod_lattice_cache", "resolve_lattice_reference",
    "validate_lattice_reference_result",
]

from .artifact_custody import (
    ArtifactCustodyError,
    DataAnalysisAPI,
    ProjectRunContext,
    VerifiedSourceArtifact,
    production_data_analysis_api,
    read_verified_source_artifact,
    register_source_bytes,
)
from .fragment_extractor import (
    FragmentExtractionError,
    FragmentExtractionIssue,
    FragmentExtractionRequest,
    FragmentExtractionResult,
    extract_fragment_records,
)
from .source_fragment_handoff import (
    SourceFragmentHandoffError,
    SourceFragmentHandoffResult,
    handoff_discovered_source_to_fragments,
)

__all__ += [
    "ArtifactCustodyError", "DataAnalysisAPI", "ProjectRunContext",
    "VerifiedSourceArtifact", "production_data_analysis_api",
    "read_verified_source_artifact", "register_source_bytes",
    "FragmentExtractionError", "FragmentExtractionIssue",
    "FragmentExtractionRequest", "FragmentExtractionResult",
    "extract_fragment_records", "SourceFragmentHandoffError",
    "SourceFragmentHandoffResult", "handoff_discovered_source_to_fragments",
]
