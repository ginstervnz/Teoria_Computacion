"""
Parser YAML bilingüe (inglés/español) que construye modelos de dominio orientados a objetos.

Autodetecta e instancia a partir de la especificación validada:
  - `DFA` (Chomsky Tipo 3 — 5-tupla)
  - `PDA` (Chomsky Tipo 2 — 7-tupla con pila LIFO)
  - `PetriNet` (5-tupla sobre objetos dispersos `Place`, `Transition` y `Resource`)
  - `SupervisedPetriNet` (cuando existen restricciones lineales GMEC de Control Supervisor)

Admite tanto el formato de lista de arcos (`arcs` / `arcos`) como el formato disperso
en línea (`pre` / `post` dentro de cada transición).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from unified_engine.analysis.validator import ValidationReport, WorkflowValidator
from unified_engine.domain.models import (
    DFA,
    PDA,
    PetriNet,
    Place,
    Resource,
    Transition,
    WorkflowModel,
)
from unified_engine.domain.supervisor import GMECConstraint, SupervisedPetriNet


class YamlWorkflowParser:
    """Fábrica sin estado que traduce especificaciones YAML validadas en instancias `WorkflowModel`."""

    @classmethod
    def parse_file(cls, yaml_path: str | Path) -> WorkflowModel:
        """Valida en dos niveles y parsea un archivo YAML hacia su `WorkflowModel` de dominio."""
        report = WorkflowValidator.validate_file(yaml_path)
        return cls._instantiate(report)

    @classmethod
    def parse_string(
        cls,
        yaml_content: str,
        source_name: str = "workflow_model",
    ) -> WorkflowModel:
        """Valida y parsea una cadena YAML cruda hacia su `WorkflowModel` de dominio."""
        report = WorkflowValidator.validate_yaml(yaml_content, source_name=source_name)
        return cls._instantiate(report)

    @classmethod
    def parse_dict(
        cls,
        spec: Mapping[str, Any],
        source_name: str = "workflow_model",
    ) -> WorkflowModel:
        """Valida y parsea un diccionario en memoria hacia su `WorkflowModel` de dominio."""
        report = WorkflowValidator.validate_dict(spec, source_name=source_name)
        return cls._instantiate(report)

    @classmethod
    def parse_file_with_report(
        cls,
        yaml_path: str | Path,
    ) -> tuple[WorkflowModel, ValidationReport]:
        """Parsea un archivo YAML retornando tanto el `WorkflowModel` como el `ValidationReport`."""
        report = WorkflowValidator.validate_file(yaml_path)
        return cls._instantiate(report), report

    @staticmethod
    def _instantiate(report: ValidationReport) -> WorkflowModel:
        norm = report.normalized_spec
        kind = report.detected_type

        if kind == "DFA":
            return DFA(
                id=norm["id"],
                name=norm["name"],
                states=norm["states"],
                alphabet=norm["alphabet"],
                transitions=norm["transitions"],
                initial_state=norm["initial_state"],
                final_states=norm["final_states"],
                controllable_events=norm["controllable_events"],
                version=norm["version"],
                description=norm["description"],
            )

        if kind == "PDA":
            return PDA(
                id=norm["id"],
                name=norm["name"],
                states=norm["states"],
                alphabet=norm["alphabet"],
                stack_alphabet=norm["stack_alphabet"],
                transitions=norm["transitions"],
                initial_state=norm["initial_state"],
                initial_stack_symbol=norm["initial_stack_symbol"],
                final_states=norm["final_states"],
                controllable_events=norm["controllable_events"],
                version=norm["version"],
                description=norm["description"],
            )

        places = [Place.from_dict(p) for p in norm["places"]]
        transitions = [Transition.from_dict(t) for t in norm["transitions"]]
        resources = [Resource.from_dict(r) for r in norm["resources"]]
        final_marking = norm["final_marking"] or None

        if kind == "SUPERVISED_PETRI":
            constraints = [GMECConstraint.from_dict(c) for c in norm["constraints"]]
            return SupervisedPetriNet(
                id=norm["id"],
                name=norm["name"],
                places=places,
                transitions=transitions,
                constraints=constraints,
                resources=resources,
                final_marking=final_marking,
                version=norm["version"],
                description=norm["description"],
            )

        return PetriNet(
            id=norm["id"],
            name=norm["name"],
            places=places,
            transitions=transitions,
            resources=resources,
            final_marking=final_marking,
            version=norm["version"],
            description=norm["description"],
        )


def parse_yaml_workflow(yaml_path: str | Path) -> WorkflowModel:
    """Función de entrada directa para parsear un archivo YAML en un `WorkflowModel`."""
    return YamlWorkflowParser.parse_file(yaml_path)
