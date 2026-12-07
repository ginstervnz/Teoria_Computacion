"""
Paquete principal del Motor Unificado de Flujos de Trabajo Formales.

Integra bajo una arquitectura orientada a objetos sin estado (stateless):
  - Autómatas Finitos Deterministas (Chomsky Tipo 3 — DFA)
  - Autómatas de Pila Deterministas (Chomsky Tipo 2 — PDA con pila LIFO)
  - Redes de Petri Etiquetadas y Temporizadas con Recursos (PPR)
  - Teoría de Control Supervisor de Ramadge-Wonham (monitores GMEC)
  - Verificación formal Deploy-Time, diagnóstico operativo y persistencia MySQL normalizada.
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
