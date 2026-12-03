"""Pipeline contracts, adapters and calculation-plan workflow controller."""
from .adapters import CSTAdapter, DataAnalysisAdapter, HpcAdapter
from .calculation_plan import (
    CalculationPlan, PlanValidationError, compile_initial_tasks, compile_energy_task,
)
from .integration import MockIntegrationResult, run_mock_integration
from .job_analysis import (
    JOB_ANALYSIS_CONTRACT_ID, JOB_ANALYSIS_CONTRACT_VERSION,
    build_job_analysis_request, validate_job_analysis_response,
)
from .mocks import MockCSTAdapter, MockDataAnalysisAdapter, MockHpcAdapter
from .models import AnalysisRequest, HpcJobRecord, JobRecord, JobReference
from .plan_compiler import CompilationResult, compile_confirmed_manifest, compile_docx, write_manifest
from .project_lifecycle import ProjectLifecycle
from .real_adapters import RealCSTAdapter, RealDataAnalysisAdapter, load_data_analysis_api
from .data_analysis_artifact_readback import (
    DataAnalysisArtifactCapabilityError,
    DataAnalysisArtifactReadBack,
    DataAnalysisArtifactVerificationError,
    read_data_analysis_artifact,
)
from .runner import CSTValidationSpec, PipelineRunner, PipelineStageResult, PipelineTaskManifest, PipelineTaskResult
from .workflow import ExecutionResult, MockCP2KWorkflowAdapter, WorkflowController, WorkflowStore

__all__ = [
    "CSTAdapter", "DataAnalysisAdapter", "HpcAdapter",
    "MockIntegrationResult", "run_mock_integration",
    "MockCSTAdapter", "MockDataAnalysisAdapter", "MockHpcAdapter",
    "RealCSTAdapter", "RealDataAnalysisAdapter", "load_data_analysis_api",
    "DataAnalysisArtifactCapabilityError", "DataAnalysisArtifactReadBack",
    "DataAnalysisArtifactVerificationError", "read_data_analysis_artifact",
    "CSTValidationSpec", "PipelineRunner", "PipelineStageResult",
    "PipelineTaskManifest", "PipelineTaskResult",
    "CalculationPlan", "PlanValidationError", "compile_initial_tasks", "compile_energy_task",
    "ExecutionResult", "MockCP2KWorkflowAdapter", "WorkflowController", "WorkflowStore",
    "JobRecord", "JobReference", "HpcJobRecord", "AnalysisRequest",
    "ProjectLifecycle", "CompilationResult", "compile_confirmed_manifest",
    "compile_docx", "write_manifest",
    "JOB_ANALYSIS_CONTRACT_ID", "JOB_ANALYSIS_CONTRACT_VERSION",
    "build_job_analysis_request", "validate_job_analysis_response",
]
