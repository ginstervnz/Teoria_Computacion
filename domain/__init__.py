"""
Capa de dominio en Python puro para el Motor Unificado de Flujos de Trabajo Formales.

Mantiene aislamiento total frente a infraestructura: cero SQL, cero Streamlit y cero
parseo de YAML. Define exclusivamente las entidades matemáticas y ontológicas PPR.
"""

from unified_engine.domain.models import (
    AlphabetError,
    DFA,
    EvaluationResult,
    NonDeterministicConflictError,
    PDA,
    PetriNet,
    Place,
    PlaceType,
    Resource,
    Transition,
    TransitionNotEnabledError,
    WorkflowDomainError,
    WorkflowModel,
)
from unified_engine.domain.order import (
    HistoryDelta,
    Order,
    OrderClosedError,
    OrderStatus,
)
from unified_engine.domain.supervisor import (
    GMECConstraint,
    SupervisedPetriNet,
    SupervisorAdmissibilityError,
)

__all__ = [
    "AlphabetError",
    "DFA",
    "EvaluationResult",
    "GMECConstraint",
    "HistoryDelta",
    "NonDeterministicConflictError",
    "Order",
    "OrderClosedError",
    "OrderStatus",
    "PDA",
    "PetriNet",
    "Place",
    "PlaceType",
    "Resource",
    "SupervisedPetriNet",
    "SupervisorAdmissibilityError",
    "Transition",
    "TransitionNotEnabledError",
    "WorkflowDomainError",
    "WorkflowModel",
]
