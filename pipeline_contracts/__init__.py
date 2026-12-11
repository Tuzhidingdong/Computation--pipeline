"""Pipeline contracts, adapters and calculation-plan workflow controller."""
from .adapters import CSTAdapter, DataAnalysisAdapter, HpcAdapter
from .integration import MockIntegrationResult, run_mock_integration
from .mocks import MockCSTAdapter, MockDataAnalysisAdapter, MockHpcAdapter
from .real_adapters import RealCSTAdapter, RealDataAnalysisAdapter, load_data_analysis_api
from .runner import CSTValidationSpec, PipelineRunner, PipelineStageResult, PipelineTaskManifest, PipelineTaskResult
from .calculation_plan import CalculationPlan, PlanValidationError, compile_initial_tasks, compile_energy_task
from .workflow import ExecutionResult, MockCP2KWorkflowAdapter, WorkflowController, WorkflowStore

__all__ = [
    "CSTAdapter", "DataAnalysisAdapter", "HpcAdapter", "MockIntegrationResult", "run_mock_integration",
    "MockCSTAdapter", "MockDataAnalysisAdapter", "MockHpcAdapter", "RealCSTAdapter",
    "RealDataAnalysisAdapter", "load_data_analysis_api", "CSTValidationSpec", "PipelineRunner",
    "PipelineStageResult", "PipelineTaskManifest", "PipelineTaskResult", "CalculationPlan",
    "PlanValidationError", "compile_initial_tasks", "compile_energy_task", "ExecutionResult",
    "MockCP2KWorkflowAdapter", "WorkflowController", "WorkflowStore",
]

from .calculation_plan import CalculationPlan, PlanValidationError, compile_initial_tasks, compile_energy_task
from .workflow import ExecutionResult, MockCP2KWorkflowAdapter, WorkflowController, WorkflowStore

__all__ += ["CalculationPlan", "PlanValidationError", "compile_initial_tasks", "compile_energy_task",
            "ExecutionResult", "MockCP2KWorkflowAdapter", "WorkflowController", "WorkflowStore"]

from .project_lifecycle import ProjectLifecycle
from .plan_compiler import CompilationResult, compile_confirmed_manifest, compile_docx, write_manifest

__all__ += ["ProjectLifecycle", "CompilationResult", "compile_confirmed_manifest",
            "compile_docx", "write_manifest"]


from .project_adapters import (
    PROJECT_ADAPTER_API_VERSION,
    PROJECT_ADAPTER_CAPABILITY_VERSION,
    ProjectAdapter,
    ProjectAdapterCompatibilityError,
    ProjectAdapterNotFoundError,
    ProjectAdapterRegistry,
    register_project_adapter,
    get_project_adapter,
)

__all__ += [
    "PROJECT_ADAPTER_API_VERSION", "PROJECT_ADAPTER_CAPABILITY_VERSION", "ProjectAdapter",
    "ProjectAdapterCompatibilityError", "ProjectAdapterNotFoundError",
    "ProjectAdapterRegistry", "register_project_adapter", "get_project_adapter",
]

from .models import AnalysisRequest, HpcJobRecord, JobRecord, JobReference
from .job_analysis import (
    JOB_ANALYSIS_CONTRACT_ID, JOB_ANALYSIS_CONTRACT_VERSION,
    build_job_analysis_request, validate_job_analysis_response,
)
from .project_result_intake import (
    RESULT_INTAKE_CONTRACT_ID, RESULT_INTAKE_CONTRACT_VERSION,
    ProjectResultIntakeRequest, ProjectResultIntakeReceipt, ProjectResultIntakeService,
)
__all__ += [
    "AnalysisRequest", "HpcJobRecord", "JobRecord", "JobReference",
    "JOB_ANALYSIS_CONTRACT_ID", "JOB_ANALYSIS_CONTRACT_VERSION",
    "build_job_analysis_request", "validate_job_analysis_response",
    "RESULT_INTAKE_CONTRACT_ID", "RESULT_INTAKE_CONTRACT_VERSION",
    "ProjectResultIntakeRequest", "ProjectResultIntakeReceipt", "ProjectResultIntakeService",
]

from .project_result_delivery import (
    ARTIFACT_OBJECT_TYPE, RESULT_DELIVERY_CONTRACT_ID,
    RESULT_DELIVERY_CONTRACT_VERSION, ArtifactObjectRef,
    ProjectResultDeliveryRequest, RegisteredVisualizationExecutor,
    ResultDeliveryError, ResultDeliveryResult, VisualizationRequest,
    deliver_project_result,
)
__all__ += [
    "ARTIFACT_OBJECT_TYPE", "RESULT_DELIVERY_CONTRACT_ID",
    "RESULT_DELIVERY_CONTRACT_VERSION", "ArtifactObjectRef",
    "ProjectResultDeliveryRequest", "RegisteredVisualizationExecutor",
    "ResultDeliveryError", "ResultDeliveryResult", "VisualizationRequest",
    "deliver_project_result",
]

from .data_analysis_artifact_readback import (
    DataAnalysisArtifactCapabilityError,
    DataAnalysisArtifactReadBack,
    DataAnalysisArtifactVerificationError,
    read_data_analysis_artifact,
)
__all__ += [
    "DataAnalysisArtifactCapabilityError", "DataAnalysisArtifactReadBack",
    "DataAnalysisArtifactVerificationError", "read_data_analysis_artifact",
]

from .input_generation_tiers import (
    INPUT_GENERATION_TIER_SCHEMA_VERSION,
    INPUT_GENERATION_TIERS,
    build_input_generation_tiers,
    validate_input_generation_overrides,
    resolve_input_generation_selection,
)
__all__ += [
    "INPUT_GENERATION_TIER_SCHEMA_VERSION",
    "INPUT_GENERATION_TIERS",
    "build_input_generation_tiers",
    "validate_input_generation_overrides",
    "resolve_input_generation_selection",
]

from .cp2k_electronic_workflows import (
    ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION,
    CP2KElectronicWorkflowError,
    build_electronic_properties_handoff_manifest,
    validate_electronic_properties_handoff_manifest,
    prepare_cdd_fragment_inputs,
    prepare_fukui_single_points,
)

__all__ += [
    "ELECTRONIC_PROPERTIES_HANDOFF_SCHEMA_VERSION",
    "CP2KElectronicWorkflowError",
    "build_electronic_properties_handoff_manifest",
    "validate_electronic_properties_handoff_manifest",
    "prepare_cdd_fragment_inputs",
    "prepare_fukui_single_points",
]

from .coordination_motifs import place_adsorbate_on_site

__all__ += ["place_adsorbate_on_site"]


from .cp2k_vibrational_workflows import (
    CP2KVibrationalWorkflowError,
    build_cp2k_vibrational_input,
    parse_cp2k_vibrational_output,
    compute_harmonic_thermochemistry,
)

__all__ += [
    "CP2KVibrationalWorkflowError",
    "build_cp2k_vibrational_input",
    "parse_cp2k_vibrational_output",
    "compute_harmonic_thermochemistry",
]

from .academic_methods_renderer import (
    ComputationalMethodsSpec,
    MethodsValidationError,
    PhysicalQuantity,
    render_academic_methods,
    render_computational_methods,
)

__all__ += [
    "ComputationalMethodsSpec",
    "MethodsValidationError",
    "PhysicalQuantity",
    "render_academic_methods",
    "render_computational_methods",
]
