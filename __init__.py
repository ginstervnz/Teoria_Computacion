"""
Unified Formal Workflow Engine package.

Combines Chomsky Type-3 (DFA), Chomsky Type-2 (PDA), Labelled Timed/Resource
Petri Nets, Ramadge-Wonham Supervisory Control Theory (GMEC monitors),
deploy-time formal analysis & diagnostics, normalized MySQL persistence, and
a stateless three-phase `WorkflowEngine` orchestrator.
"""

from unified_engine.analysis import (
    CriticalPathReport,
    DiagnosticFinding,
    DiagnosticsReport,
    PetriDiagnostics,
    SoundnessAnalyzer,
    SoundnessError,
    SoundnessReport,
    ValidationError,
    ValidationReport,
    WatchdogAlert,
    WorkflowValidator,
    YamlWorkflowParser,
    parse_yaml_workflow,
)
from unified_engine.domain import (
    AlphabetError,
    DFA,
    EvaluationResult,
    GMECConstraint,
    HistoryDelta,
    NonDeterministicConflictError,
    Order,
    OrderClosedError,
    OrderStatus,
    PDA,
    PetriNet,
    Place,
    PlaceType,
    Resource,
    SupervisedPetriNet,
    SupervisorAdmissibilityError,
    Transition,
    TransitionNotEnabledError,
    WorkflowDomainError,
    WorkflowModel,
)
from unified_engine.engine import WorkflowEngine
from unified_engine.persistence import (
    SCHEMA_DDL,
    WorkflowRepository,
    get_db_connection,
    init_db,
)

__all__ = [
    "AlphabetError",
    "CriticalPathReport",
    "DFA",
    "DiagnosticFinding",
    "DiagnosticsReport",
    "EvaluationResult",
    "GMECConstraint",
    "HistoryDelta",
    "NonDeterministicConflictError",
    "Order",
    "OrderClosedError",
    "OrderStatus",
    "PDA",
    "PetriDiagnostics",
    "PetriNet",
    "Place",
    "PlaceType",
    "Resource",
    "SCHEMA_DDL",
    "SoundnessAnalyzer",
    "SoundnessError",
    "SoundnessReport",
    "SupervisedPetriNet",
    "SupervisorAdmissibilityError",
    "Transition",
    "TransitionNotEnabledError",
    "ValidationError",
    "ValidationReport",
    "WatchdogAlert",
    "WorkflowDomainError",
    "WorkflowEngine",
    "WorkflowModel",
    "WorkflowRepository",
    "WorkflowValidator",
    "YamlWorkflowParser",
    "get_db_connection",
    "init_db",
    "parse_yaml_workflow",
]
