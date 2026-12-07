"""
Teoría de Control Supervisor (SCT) de Ramadge-Wonham mediante monitores GMEC (Moody & Antsaklis).

Sintetiza dinámicamente lugares monitores P_c a partir de restricciones lineales
de exclusión mutua generalizada (GMEC):
    sum_{p in P_planta} L[p] * M(p) <= b

Incidencia del monitor y holgura inicial (calculadas en forma estrictamente dispersa):
    C_c(t) = -sum_{p in dom(L)} L[p] * (Post(p, t) - Pre(p, t))
    M_c0   = b - sum_{p in dom(L)} L[p] * M_0(p)

Criterio de Admisibilidad de Ramadge-Wonham (Sigma_uc subconjunto de S(w)):
    Un lugar monitor JAMÁS puede consumir fichas (C_c(t) < 0) de una transición no
    controlable (`is_controllable == False`), ni producir holgura inicial M_c0 < 0.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from unified_engine.domain.models import (
    PetriNet,
    Place,
    Resource,
    Transition,
    WorkflowDomainError,
)


class SupervisorAdmissibilityError(WorkflowDomainError):
    """Se lanza cuando una restricción GMEC viola la controlabilidad de Ramadge-Wonham o la factibilidad en M0."""


@dataclass(frozen=True)
class GMECConstraint:
    """
    Restricción Lineal de Exclusión Mutua Generalizada: sum_{p} weights[p] * M(p) <= bound.

    El vector de pesos `weights` (L) se almacena de forma estrictamente dispersa (sin ceros).
    """

    id: str
    weights: dict[str, int] = field(default_factory=dict)
    bound: int = 1
    description: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            raise WorkflowDomainError("GMECConstraint 'id' cannot be empty.")

        sparse_weights: dict[str, int] = {}
        for p_id, raw_w in (self.weights or {}).items():
            w = int(raw_w)
            if w != 0:
                sparse_weights[str(p_id)] = w

        if not sparse_weights:
            raise WorkflowDomainError(
                f"GMECConstraint '{self.id}' must specify at least one non-zero place weight."
            )

        object.__setattr__(self, "weights", sparse_weights)
        object.__setattr__(self, "bound", int(self.bound))

    def evaluate_lhs(self, marking: Mapping[str, int]) -> int:
        """Evalúa el producto escalar disperso L * M_p sobre los lugares en dom(weights)."""
        return sum(
            weight * int(marking.get(p_id, 0))
            for p_id, weight in self.weights.items()
        )

    def is_satisfied(self, marking: Mapping[str, int]) -> bool:
        """Retorna True si el marcado satisface la desigualdad L * M_p <= bound."""
        return self.evaluate_lhs(marking) <= self.bound

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "weights": dict(self.weights),
            "bound": self.bound,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> GMECConstraint:
        return cls(
            id=str(data["id"]),
            weights=dict(data.get("weights") or data.get("pesos_L") or {}),
            bound=int(data["bound"] if "bound" in data else data["cota_b"]),
            description=str(data.get("description") or data.get("descripcion") or ""),
        )


class SupervisedPetriNet(PetriNet):
    """
    Red de Petri extendida con síntesis algebraica de supervisores SCT (Ramadge-Wonham / GMEC).

    Inyecta dinámicamente nodos `Place(place_type='monitor')` y arcos de control dispersos
    sobre las transiciones controlables de la planta, garantizando matemáticamente que
    ninguna transición no controlable (Sigma_uc) sea inhibida.
    """

    def __init__(
        self,
        id: str,
        name: str,
        places: Iterable[Place] | Mapping[str, Place],
        transitions: Iterable[Transition] | Mapping[str, Transition],
        constraints: Iterable[GMECConstraint] | None = None,
        resources: Iterable[Resource] | Mapping[str, Resource] | None = None,
        final_marking: Mapping[str, int] | None = None,
        version: str = "1.0",
        description: str = "",
    ) -> None:
        # Clona los mapas pre/post de cada transición para que la inyección de arcos no mute los objetos del llamador
        trans_source = (
            transitions.values() if isinstance(transitions, Mapping) else transitions
        )
        cloned_transitions = [
            Transition(
                id=t.id,
                name=t.name,
                trigger=t.trigger,
                pre=dict(t.pre),
                post=dict(t.post),
                sender_resource=t.sender_resource,
                receiver_resource=t.receiver_resource,
                nominal_duration=t.nominal_duration,
                is_controllable=t.is_controllable,
                target_process_trigger=t.target_process_trigger,
            )
            for t in trans_source
        ]

        super().__init__(
            id=id,
            name=name,
            places=places,
            transitions=cloned_transitions,
            resources=resources,
            final_marking=final_marking,
            version=version,
            description=description,
            model_type="SUPERVISED_PETRI",
        )

        self.constraints: dict[str, GMECConstraint] = {}
        self.monitor_incidence: dict[str, dict[str, int]] = {}

        for constraint in constraints or ():
            self.add_constraint(constraint)

    def add_constraint(self, constraint: GMECConstraint) -> Place:
        """
        Valida la admisibilidad de Ramadge-Wonham e inyecta dinámicamente un lugar
        `Place(place_type='monitor')` que impone `constraint` sobre la red de planta.
        """
        if constraint.id in self.places or constraint.id in self.transitions:
            raise WorkflowDomainError(
                f"Monitor ID '{constraint.id}' already exists in SupervisedPetriNet '{self.id}'."
            )

        for p_id in constraint.weights:
            place = self.places.get(p_id)
            if place is None:
                raise WorkflowDomainError(
                    f"GMECConstraint '{constraint.id}' references unknown place '{p_id}'."
                )
            if place.place_type == "monitor":
                raise WorkflowDomainError(
                    f"GMECConstraint '{constraint.id}' must reference plant places, not monitor '{p_id}'."
                )

        # 1. Síntesis dispersa de la fila del monitor: C_c(t) = -sum_{p in dom(L)} L[p] * C_p(p, t)
        sparse_c_row: dict[str, int] = {}
        weight_places = set(constraint.weights.keys())

        for t in self.transitions.values():
            overlap = weight_places & (t.pre.keys() | t.post.keys())
            if not overlap:
                continue

            c_val = -sum(
                constraint.weights[p_id] * (t.post.get(p_id, 0) - t.pre.get(p_id, 0))
                for p_id in overlap
            )
            if c_val != 0:
                sparse_c_row[t.id] = c_val

        # 2. Verificación de Admisibilidad de Ramadge-Wonham:
        #    Un monitor no puede consumir fichas (C_c(t) < 0) de una transición no controlable.
        for t_id, c_val in sparse_c_row.items():
            t = self.transitions[t_id]
            if c_val < 0 and not t.is_controllable:
                raise SupervisorAdmissibilityError(
                    f"Inadmissible GMEC '{constraint.id}': attempts to inhibit uncontrollable "
                    f"transition '{t.id}' (trigger='{t.trigger}', C_c={c_val})."
                )

        # 3. Marcado inicial de holgura del monitor: M_c0 = b - L * M_p0
        lhs_m0 = sum(
            weight * self.places[p_id].initial_tokens
            for p_id, weight in constraint.weights.items()
        )
        m0_c = constraint.bound - lhs_m0
        if m0_c < 0:
            raise SupervisorAdmissibilityError(
                f"Inconsistent GMEC '{constraint.id}': initial marking M0 already violates "
                f"L * M0 <= {constraint.bound} (M_c0 = {m0_c} < 0)."
            )

        # 4. Inyección del lugar monitor y sus arcos dispersos de entrada/salida (solo C_c != 0)
        monitor_place = Place(
            id=constraint.id,
            name=constraint.description or constraint.id,
            place_type="monitor",
            initial_tokens=m0_c,
            is_final=False,
        )
        self.places[monitor_place.id] = monitor_place

        for t_id, c_val in sparse_c_row.items():
            t = self.transitions[t_id]
            if c_val < 0:
                t.pre[monitor_place.id] = -c_val
            elif c_val > 0:
                t.post[monitor_place.id] = c_val

        self.constraints[constraint.id] = constraint
        self.monitor_incidence[constraint.id] = sparse_c_row
        return monitor_place

    def add_gmec_monitor(
        self,
        monitor_id: str,
        weights: Mapping[str, int],
        bound: int,
        description: str = "",
    ) -> Place:
        """Constructor de conveniencia para sintetizar e inyectar un monitor GMEC directamente."""
        constraint = GMECConstraint(
            id=monitor_id,
            weights=dict(weights),
            bound=bound,
            description=description,
        )
        return self.add_constraint(constraint)

    def sync_marking_monitors(self, marking: Mapping[str, int]) -> dict[str, int]:
        """
        Recalcula las fichas de holgura M_c = b - L * M_p de todos los monitores activos
        para un marcado vivo `marking` (útil al inyectar restricciones dinámicamente).
        """
        synced: dict[str, int] = {
            str(p_id): int(tokens)
            for p_id, tokens in marking.items()
            if int(tokens) > 0 and p_id not in self.constraints
        }
        for c_id, constraint in self.constraints.items():
            slack = constraint.bound - constraint.evaluate_lhs(synced)
            if slack < 0:
                raise SupervisorAdmissibilityError(
                    f"Live marking violates GMEC '{c_id}' (slack M_c = {slack} < 0)."
                )
            if slack > 0:
                synced[c_id] = slack
        return synced

    def to_dict(self) -> dict[str, Any]:
        base = super().to_dict()
        base["constraints"] = [c.to_dict() for c in self.constraints.values()]
        return base

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SupervisedPetriNet:
        constraints = [
            GMECConstraint.from_dict(c) for c in data.get("constraints", [])
        ]
        synthesized_ids = {c.id for c in constraints}

        # Descarta los lugares monitor y arcos ya sintetizados para que `add_constraint` los reconstruya sin duplicación
        plant_places = [
            Place.from_dict(p)
            for p in data.get("places", [])
            if str(p["id"]) not in synthesized_ids
        ]
        plant_transitions: list[Transition] = []
        for raw_t in data.get("transitions", []):
            t = Transition.from_dict(raw_t)
            t.pre = {k: v for k, v in t.pre.items() if k not in synthesized_ids}
            t.post = {k: v for k, v in t.post.items() if k not in synthesized_ids}
            plant_transitions.append(t)

        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            places=plant_places,
            transitions=plant_transitions,
            constraints=constraints,
            resources=[Resource.from_dict(r) for r in data.get("resources", [])],
            final_marking=data.get("final_marking"),
            version=str(data.get("version", "1.0")),
            description=str(data.get("description", "")),
        )
