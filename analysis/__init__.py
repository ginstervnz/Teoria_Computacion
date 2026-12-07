"""
Capa de análisis Deploy-Time y diagnóstico operativo del Motor Unificado.

Agrupa la validación en dos niveles, el parser YAML bilingüe, la aduana formal
de Soundness (van der Aalst / Karp-Miller / P-invariantes) y el módulo CPM/Watchdogs.
"""

from unified_engine.analysis.diagnostics import (
    CriticalPathReport,
    DiagnosticFinding,
    DiagnosticsReport,
    PetriDiagnostics,
    WatchdogAlert,
)
from unified_engine.analysis.parser import YamlWorkflowParser, parse_yaml_workflow
from unified_engine.analysis.soundness import (
    SoundnessAnalyzer,
    SoundnessError,
    SoundnessReport,
)
from unified_engine.analysis.validator import (
    ValidationError,
    ValidationReport,
    WorkflowValidator,
)

__all__ = [
    "CriticalPathReport",
    "DiagnosticFinding",
    "DiagnosticsReport",
    "PetriDiagnostics",
    "SoundnessAnalyzer",
    "SoundnessError",
    "SoundnessReport",
    "ValidationError",
    "ValidationReport",
    "WatchdogAlert",
    "WorkflowValidator",
    "YamlWorkflowParser",
    "parse_yaml_workflow",
]
