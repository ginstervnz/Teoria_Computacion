"""
Ramadge-Wonham Supervisory Control Theory (SCT) via Moody & Antsaklis GMEC monitors.

Synthesizes monitor places P_c for Generalized Mutual Exclusion Constraints:
    sum_{p in P_plant} L[p] * M(p) <= b

Monitor incidence and initial slack marking (evaluated strictly sparsely):
    C_c(t) = -sum_{p in dom(L)} L[p] * (Post(p, t) - Pre(p, t))
    M_c0   = b - sum_{p in dom(L)} L[p] * M_0(p)

Ramadge-Wonham Admissibility Criterion (Sigma_uc subset S(w)):
    A monitor place may NEVER consume tokens (C_c(t) < 0) from an uncontrollable
    transition (t.is_controllable == False), nor yield M_c0 < 0.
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
    """Raised when a GMEC monitor violates Ramadge-Wonham controllability or M0 feasibility."""


@dataclass(frozen=True)
class GMECConstraint:
    """
    Generalized Mutual Exclusion Constraint: sum_{p} weights[p] * M(p) <= bound.

    `weights` is stored strictly sparsely (zero weights are stripped).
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
        """Computes L * M_p sparsely over places in dom(weights)."""
        return sum(
            weight * int(marking.get(p_id, 0))
            for p_id, weight in self.weights.items()
        )

    def is_satisfied(self, marking: Mapping[str, int]) -> bool:
        """Returns True iff L * M_p <= bound."""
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
    Petri Net extended with algebraic Ramadge-Wonham / Moody-Antsaklis GMEC supervisors.

    Dynamically synthesizes and injects `Place(place_type='monitor')` nodes and
    sparse control arcs into controllable plant transitions while guaranteeing
    that uncontrollable transitions are never inhibited.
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
        # Deep-copy transitions' pre/post maps so monitor arc injection does not mutate caller objects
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
        Validates Ramadge-Wonham admissibility and dynamically injects a monitor
        `Place(place_type='monitor')` enforcing `constraint` into the net.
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

        # 1. Sparse monitor row synthesis: C_c(t) = -sum_{p in dom(L)} L[p] * C_p(p, t)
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

        # 2. Ramadge-Wonham Admissibility Check:
        #    A monitor cannot consume tokens (C_c(t) < 0) from an uncontrollable transition.
        for t_id, c_val in sparse_c_row.items():
            t = self.transitions[t_id]
            if c_val < 0 and not t.is_controllable:
                raise SupervisorAdmissibilityError(
                    f"Inadmissible GMEC '{constraint.id}': attempts to inhibit uncontrollable "
                    f"transition '{t.id}' (trigger='{t.trigger}', C_c={c_val})."
                )

        # 3. Initial slack marking: M_c0 = b - L * M_p0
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

        # 4. Inject monitor place and sparse pre/post control arcs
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
        """Convenience builder matching Arturo's `add_gmec_monitor` signature in English."""
        constraint = GMECConstraint(
            id=monitor_id,
            weights=dict(weights),
            bound=bound,
            description=description,
        )
        return self.add_constraint(constraint)

    def sync_marking_monitors(self, marking: Mapping[str, int]) -> dict[str, int]:
        """
        Recomputes sparse slack tokens M_c = b - L * M_p for all active GMEC monitors
        given a live marking `marking` (useful after dynamic runtime monitor injection).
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

        # Strip already-synthesized monitor places and arcs so `add_constraint` re-injects cleanly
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
