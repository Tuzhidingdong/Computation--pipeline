"""Pipeline contracts, adapters and calculation-plan workflow controller."""
from .adapters import CSTAdapter, DataAnalysisAdapter, HpcAdapter
from .integration import MockIntegrationResult, run_mock_integration
from .mocks import MockCSTAdapter, MockDataAnalysisAdapter, MockHpcAdapter
from .real_adapters import RealCSTAdapter, RealDataAnalysisAdapter, load_data_analysis_api
from .runner import CSTValidationSpec, PipelineRunner, PipelineStageResult, PipelineTaskManifest, PipelineTaskResult
from .calculation_plan import CalculationPlan, PlanValidationError, compile_initial_tasks, compile_energy_task
from .workflow import ExecutionResult, MockCP2KWorkflowAdapter, WorkflowController, WorkflowStore
from .md_postprocessing import RealMDDataAnalysisAdapter, load_data_analysis_md_api, run_existing_md_analysis

__all__ = [
    "CSTAdapter", "DataAnalysisAdapter", "HpcAdapter", "MockIntegrationResult", "run_mock_integration",
    "MockCSTAdapter", "MockDataAnalysisAdapter", "MockHpcAdapter", "RealCSTAdapter",
    "RealDataAnalysisAdapter", "load_data_analysis_api", "CSTValidationSpec", "PipelineRunner",
    "PipelineStageResult", "PipelineTaskManifest", "PipelineTaskResult", "CalculationPlan",
    "PlanValidationError", "compile_initial_tasks", "compile_energy_task", "ExecutionResult",
    "MockCP2KWorkflowAdapter", "WorkflowController", "WorkflowStore",
    "RealMDDataAnalysisAdapter", "load_data_analysis_md_api", "run_existing_md_analysis",
]

from .calculation_plan import CalculationPlan, PlanValidationError, compile_initial_tasks, compile_energy_task
from .workflow import ExecutionResult, MockCP2KWorkflowAdapter, WorkflowController, WorkflowStore

__all__ += ["CalculationPlan", "PlanValidationError", "compile_initial_tasks", "compile_energy_task",
            "ExecutionResult", "MockCP2KWorkflowAdapter", "WorkflowController", "WorkflowStore"]
