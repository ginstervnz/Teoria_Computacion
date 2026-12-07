"""
Bilingual (English/Spanish) YAML parser constructing unified domain models.

Auto-detects and instantiates:
  - `DFA` (Chomsky Type 3 — 5-tuple)
  - `PDA` (Chomsky Type 2 — 7-tuple with LIFO stack)
  - `PetriNet` (5-tuple with sparse `Place`, `Transition`, and `Resource` objects)
  - `SupervisedPetriNet` (when GMEC supervisory constraints are declared)

Supports both bipartite arc-list specifications (`arcs` / `arcos`) and sparse
transition specifications (`transitions` / `transiciones_petri` with `pre`/`post`).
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
    """Stateless factory translating validated YAML specs into `WorkflowModel` instances."""

    @classmethod
    def parse_file(cls, yaml_path: str | Path) -> WorkflowModel:
        """Validates and parses a YAML file into a domain `WorkflowModel`."""
        report = WorkflowValidator.validate_file(yaml_path)
        return cls._instantiate(report)

    @classmethod
    def parse_string(
        cls,
        yaml_content: str,
        source_name: str = "workflow_model",
    ) -> WorkflowModel:
        """Validates and parses a raw YAML string into a domain `WorkflowModel`."""
        report = WorkflowValidator.validate_yaml(yaml_content, source_name=source_name)
        return cls._instantiate(report)

    @classmethod
    def parse_dict(
        cls,
        spec: Mapping[str, Any],
        source_name: str = "workflow_model",
    ) -> WorkflowModel:
        """Validates and parses an in-memory dictionary into a domain `WorkflowModel`."""
        report = WorkflowValidator.validate_dict(spec, source_name=source_name)
        return cls._instantiate(report)

    @classmethod
    def parse_file_with_report(
        cls,
        yaml_path: str | Path,
    ) -> tuple[WorkflowModel, ValidationReport]:
        """Parses a YAML file and returns both the `WorkflowModel` and `ValidationReport`."""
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
    """Convenience entrypoint parsing a YAML file into a domain `WorkflowModel`."""
    return YamlWorkflowParser.parse_file(yaml_path)
