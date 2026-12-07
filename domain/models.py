"""
Core formal workflow models and PPR (Product-Process-Resource) domain entities.

Formalisms implemented:
  - WorkflowModel: Abstract polymorphic contract for stateless formal models.
  - DFA (Chomsky Type 3): 5-tuple A = (Q, Sigma, delta, q0, F).
  - PDA (Chomsky Type 2): 7-tuple P = (Q, Sigma, Gamma, delta, q0, Z0, F).
  - PetriNet: 5-tuple PN = (P, T, F, W, M0) using sparse Place and Transition
    objects, evaluating M_{k+1} = M_k + C * u_k strictly on affected places.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

PlaceType = Literal["process", "resource", "monitor"]
VALID_PLACE_TYPES: frozenset[str] = frozenset({"process", "resource", "monitor"})


class WorkflowDomainError(ValueError):
    """Base exception for formal workflow domain rule violations."""


class AlphabetError(WorkflowDomainError):
    """Raised when an input event or trigger is outside the formal alphabet."""


class TransitionNotEnabledError(WorkflowDomainError):
    """Raised when an event/trigger is disabled under the current configuration."""


class NonDeterministicConflictError(WorkflowDomainError):
    """Raised when multiple enabled transitions share the same observable trigger."""


@dataclass(frozen=True)
class EvaluationResult:
    """
    Immutable outcome of evaluating a single discrete event or trigger.

    Carries the updated runtime configuration, sparse state/marking delta,
    holonic resource handoff metadata, and optional inter-process trigger.
    """

    next_config: dict[str, Any]
    symbol: str
    trigger: str
    delta: dict[str, Any]
    sender_resource: str | None = None
    receiver_resource: str | None = None
    nominal_duration: float = 0.0
    target_process_trigger: str | None = None


class WorkflowModel(ABC):
    """
    Abstract stateless formal model governing workflow instance evolution.

    Runtime state is never stored inside the model; configurations are passed
    in and returned as plain dictionaries so models remain safely cacheable.
    """

    def __init__(
        self,
        id: str,
        name: str,
        model_type: str,
        version: str = "1.0",
        description: str = "",
    ) -> None:
        if not id:
            raise WorkflowDomainError("WorkflowModel 'id' cannot be empty.")
        self.id: str = id
        self.name: str = name or id
        self.model_type: str = model_type
        self.version: str = version
        self.description: str = description

    @abstractmethod
    def get_initial_config(self) -> dict[str, Any]:
        """Returns the canonical initial configuration (q0, q0 + [Z0], or sparse M0)."""

    @abstractmethod
    def get_enabled_actions(self, config: Mapping[str, Any]) -> list[str]:
        """Returns all observable events or triggers enabled under `config`."""

    @abstractmethod
    def evaluate(self, config: Mapping[str, Any], action: str) -> EvaluationResult:
        """Evaluates `action` from `config` and returns an `EvaluationResult`."""

    @abstractmethod
    def is_accepted(self, config: Mapping[str, Any]) -> bool:
        """Returns True iff `config` satisfies the formal acceptance criterion."""

    @abstractmethod
    def to_dict(self) -> dict[str, Any]:
        """Serializes the formal model definition into a plain dictionary."""


class DFA(WorkflowModel):
    """
    Deterministic Finite Automaton (Chomsky Type 3):
        A = (Q, Sigma, delta, q0, F),  delta: Q x Sigma -> Q
    """

    def __init__(
        self,
        id: str,
        name: str,
        states: Iterable[str],
        alphabet: Iterable[str],
        transitions: Mapping[tuple[str, str], str] | Iterable[Mapping[str, Any]],
        initial_state: str,
        final_states: Iterable[str],
        controllable_events: Iterable[str] | None = None,
        version: str = "1.0",
        description: str = "",
    ) -> None:
        super().__init__(id=id, name=name, model_type="DFA", version=version, description=description)

        self.states: tuple[str, ...] = tuple(dict.fromkeys(states))
        self._state_set: frozenset[str] = frozenset(self.states)
        if initial_state not in self._state_set:
            raise WorkflowDomainError(
                f"Initial state '{initial_state}' does not belong to Q in DFA '{id}'."
            )

        self.initial_state: str = initial_state
        self.final_states: frozenset[str] = frozenset(final_states)
        if not self.final_states.issubset(self._state_set):
            unknown = self.final_states - self._state_set
            raise WorkflowDomainError(f"Final states {sorted(unknown)} are not in Q for DFA '{id}'.")

        # Normalize delta into a deterministic lookup table: (from_state, event) -> to_state
        norm_transitions: dict[tuple[str, str], str] = {}
        if isinstance(transitions, Mapping):
            for (src, ev), dst in transitions.items():
                norm_transitions[(str(src), str(ev))] = str(dst)
        else:
            for item in transitions:
                src = str(item["from"])
                ev = str(item["event"])
                dst = str(item["to"])
                if (src, ev) in norm_transitions and norm_transitions[(src, ev)] != dst:
                    raise NonDeterministicConflictError(
                        f"Non-deterministic DFA rule for ({src!r}, {ev!r}) in '{id}'."
                    )
                norm_transitions[(src, ev)] = dst

        inferred_events = [ev for (_, ev) in norm_transitions]
        raw_alphabet = list(alphabet)
        self.alphabet: tuple[str, ...] = tuple(dict.fromkeys(raw_alphabet or inferred_events))
        self._alphabet_set: frozenset[str] = frozenset(self.alphabet)

        for (src, ev), dst in norm_transitions.items():
            if src not in self._state_set or dst not in self._state_set:
                raise WorkflowDomainError(
                    f"Transition ({src!r}, {ev!r}) -> {dst!r} references an unknown state."
                )
            if ev not in self._alphabet_set:
                raise WorkflowDomainError(
                    f"Transition event '{ev}' is not declared in Sigma for DFA '{id}'."
                )

        self.transitions: dict[tuple[str, str], str] = norm_transitions
        self.controllable_events: frozenset[str] = (
            frozenset(controllable_events)
            if controllable_events is not None
            else self._alphabet_set
        )

    def get_initial_config(self) -> dict[str, Any]:
        return {"state": self.initial_state}

    def get_enabled_actions(self, config: Mapping[str, Any]) -> list[str]:
        state = config.get("state")
        if not isinstance(state, str):
            return []
        return [ev for (src, ev) in self.transitions if src == state]

    def evaluate(self, config: Mapping[str, Any], action: str) -> EvaluationResult:
        if action not in self._alphabet_set:
            raise AlphabetError(f"Event '{action}' is outside alphabet Sigma of DFA '{self.id}'.")

        state = config.get("state")
        if not isinstance(state, str) or state not in self._state_set:
            raise WorkflowDomainError(f"Invalid current state '{state}' for DFA '{self.id}'.")

        next_state = self.transitions.get((state, action))
        if next_state is None:
            raise TransitionNotEnabledError(
                f"No transition defined for delta('{state}', '{action}') in DFA '{self.id}'."
            )

        return EvaluationResult(
            next_config={"state": next_state},
            symbol=action,
            trigger=action,
            delta={"from": state, "to": next_state},
        )

    def is_accepted(self, config: Mapping[str, Any]) -> bool:
        state = config.get("state")
        return isinstance(state, str) and state in self.final_states

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "model_type": self.model_type,
            "version": self.version,
            "description": self.description,
            "states": list(self.states),
            "alphabet": list(self.alphabet),
            "initial_state": self.initial_state,
            "final_states": sorted(self.final_states),
            "controllable_events": sorted(self.controllable_events),
            "transitions": [
                {"from": src, "event": ev, "to": dst}
                for (src, ev), dst in self.transitions.items()
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> DFA:
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            states=data["states"],
            alphabet=data.get("alphabet", []),
            transitions=data["transitions"],
            initial_state=str(data["initial_state"]),
            final_states=data.get("final_states", []),
            controllable_events=data.get("controllable_events"),
            version=str(data.get("version", "1.0")),
            description=str(data.get("description", "")),
        )


class PDA(WorkflowModel):
    """
    Deterministic Pushdown Automaton (Chomsky Type 2):
        P = (Q, Sigma, Gamma, delta, q0, Z0, F)
        delta: Q x Sigma x Gamma -> Q x Gamma*

    Uses LIFO stack convention where `stack[-1]` is the top of the stack and
    `push[0]` becomes the new top after popping the matched top symbol.
    """

    def __init__(
        self,
        id: str,
        name: str,
        states: Iterable[str],
        alphabet: Iterable[str],
        stack_alphabet: Iterable[str],
        transitions: (
            Mapping[tuple[str, str, str], tuple[str, Iterable[str]]]
            | Iterable[Mapping[str, Any]]
        ),
        initial_state: str,
        initial_stack_symbol: str,
        final_states: Iterable[str],
        controllable_events: Iterable[str] | None = None,
        version: str = "1.0",
        description: str = "",
    ) -> None:
        super().__init__(id=id, name=name, model_type="PDA", version=version, description=description)

        self.states: tuple[str, ...] = tuple(dict.fromkeys(states))
        self._state_set: frozenset[str] = frozenset(self.states)
        if initial_state not in self._state_set:
            raise WorkflowDomainError(
                f"Initial state '{initial_state}' does not belong to Q in PDA '{id}'."
            )

        self.stack_alphabet: tuple[str, ...] = tuple(dict.fromkeys(stack_alphabet))
        self._stack_alphabet_set: frozenset[str] = frozenset(self.stack_alphabet)
        if initial_stack_symbol not in self._stack_alphabet_set:
            raise WorkflowDomainError(
                f"Initial stack symbol '{initial_stack_symbol}' does not belong to Gamma in PDA '{id}'."
            )

        self.initial_state: str = initial_state
        self.initial_stack_symbol: str = initial_stack_symbol
        self.final_states: frozenset[str] = frozenset(final_states)
        if not self.final_states.issubset(self._state_set):
            unknown = self.final_states - self._state_set
            raise WorkflowDomainError(f"Final states {sorted(unknown)} are not in Q for PDA '{id}'.")

        norm_transitions: dict[tuple[str, str, str], tuple[str, tuple[str, ...]]] = {}
        if isinstance(transitions, Mapping):
            for (src, ev, top), (dst, push_seq) in transitions.items():
                norm_transitions[(str(src), str(ev), str(top))] = (
                    str(dst),
                    tuple(str(sym) for sym in push_seq),
                )
        else:
            for item in transitions:
                key = (str(item["from"]), str(item["event"]), str(item["stack_top"]))
                val = (
                    str(item["to"]),
                    tuple(str(sym) for sym in item.get("push", ())),
                )
                if key in norm_transitions and norm_transitions[key] != val:
                    raise NonDeterministicConflictError(
                        f"Non-deterministic PDA rule for {key} in '{id}'."
                    )
                norm_transitions[key] = val

        inferred_events = [ev for (_, ev, _) in norm_transitions]
        raw_alphabet = list(alphabet)
        self.alphabet: tuple[str, ...] = tuple(dict.fromkeys(raw_alphabet or inferred_events))
        self._alphabet_set: frozenset[str] = frozenset(self.alphabet)

        for (src, ev, top), (dst, push_seq) in norm_transitions.items():
            if src not in self._state_set or dst not in self._state_set:
                raise WorkflowDomainError(
                    f"PDA transition ({src!r}, {ev!r}, {top!r}) -> {dst!r} references an unknown state."
                )
            if ev not in self._alphabet_set:
                raise WorkflowDomainError(
                    f"PDA transition event '{ev}' is not declared in Sigma for '{id}'."
                )
            if top not in self._stack_alphabet_set:
                raise WorkflowDomainError(
                    f"PDA stack_top '{top}' is not declared in Gamma for '{id}'."
                )
            for sym in push_seq:
                if sym not in self._stack_alphabet_set:
                    raise WorkflowDomainError(
                        f"PDA pushed symbol '{sym}' is not declared in Gamma for '{id}'."
                    )

        self.transitions: dict[tuple[str, str, str], tuple[str, tuple[str, ...]]] = norm_transitions
        self.controllable_events: frozenset[str] = (
            frozenset(controllable_events)
            if controllable_events is not None
            else self._alphabet_set
        )

    def get_initial_config(self) -> dict[str, Any]:
        return {"state": self.initial_state, "stack": [self.initial_stack_symbol]}

    def get_enabled_actions(self, config: Mapping[str, Any]) -> list[str]:
        state = config.get("state")
        stack = config.get("stack")
        if not isinstance(state, str) or not isinstance(stack, list) or not stack:
            return []
        stack_top = stack[-1]
        return [
            ev
            for (src, ev, top) in self.transitions
            if src == state and top == stack_top
        ]

    def evaluate(self, config: Mapping[str, Any], action: str) -> EvaluationResult:
        if action not in self._alphabet_set:
            raise AlphabetError(f"Event '{action}' is outside alphabet Sigma of PDA '{self.id}'.")

        state = config.get("state")
        stack = config.get("stack")
        if not isinstance(state, str) or state not in self._state_set:
            raise WorkflowDomainError(f"Invalid current state '{state}' for PDA '{self.id}'.")
        if not isinstance(stack, list) or not stack:
            raise TransitionNotEnabledError(
                f"PDA '{self.id}' cannot fire '{action}' because the LIFO stack is empty."
            )

        stack_top = str(stack[-1])
        rule = self.transitions.get((state, action, stack_top))
        if rule is None:
            raise TransitionNotEnabledError(
                f"Context violation: no rule for delta(state='{state}', event='{action}', top='{stack_top}') in PDA '{self.id}'."
            )

        next_state, push_symbols = rule
        next_stack = list(stack)
        popped = next_stack.pop()
        for sym in reversed(push_symbols):
            next_stack.append(sym)

        return EvaluationResult(
            next_config={"state": next_state, "stack": next_stack},
            symbol=action,
            trigger=action,
            delta={
                "from": state,
                "to": next_state,
                "popped": popped,
                "pushed": list(push_symbols),
            },
        )

    def is_accepted(self, config: Mapping[str, Any]) -> bool:
        """Requires q in F AND balanced LIFO stack restored to [Z0]."""
        state = config.get("state")
        stack = config.get("stack")
        return (
            isinstance(state, str)
            and state in self.final_states
            and stack == [self.initial_stack_symbol]
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "model_type": self.model_type,
            "version": self.version,
            "description": self.description,
            "states": list(self.states),
            "alphabet": list(self.alphabet),
            "stack_alphabet": list(self.stack_alphabet),
            "initial_state": self.initial_state,
            "initial_stack_symbol": self.initial_stack_symbol,
            "final_states": sorted(self.final_states),
            "controllable_events": sorted(self.controllable_events),
            "transitions": [
                {"from": src, "event": ev, "stack_top": top, "to": dst, "push": list(push_seq)}
                for (src, ev, top), (dst, push_seq) in self.transitions.items()
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PDA:
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            states=data["states"],
            alphabet=data.get("alphabet", []),
            stack_alphabet=data["stack_alphabet"],
            transitions=data["transitions"],
            initial_state=str(data["initial_state"]),
            initial_stack_symbol=str(data["initial_stack_symbol"]),
            final_states=data.get("final_states", []),
            controllable_events=data.get("controllable_events"),
            version=str(data.get("version", "1.0")),
            description=str(data.get("description", "")),
        )


@dataclass
class Resource:
    """Holonic plant or business resource (equipment, operator, or organizational unit)."""

    id: str
    name: str
    resource_type: str = "equipment"
    capacity: int = 1

    def __post_init__(self) -> None:
        if not self.id:
            raise WorkflowDomainError("Resource 'id' cannot be empty.")
        self.name = self.name or self.id
        self.capacity = int(self.capacity)
        if self.capacity < 1:
            raise WorkflowDomainError(
                f"Resource '{self.id}' capacity must be >= 1 (got {self.capacity})."
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "resource_type": self.resource_type,
            "capacity": self.capacity,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Resource:
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            resource_type=str(data.get("resource_type", "equipment")),
            capacity=int(data.get("capacity", 1)),
        )


@dataclass
class Place:
    """
    Place node p in P of a Petri Net.

    `place_type` partitions P into:
      - 'process' : Workflow execution stages (subject to proper-completion checks).
      - 'resource': Reusable capacity pools (exempt from empty-process-token checks).
      - 'monitor' : Synthesized supervisory control slack places (SCT / GMEC).
    """

    id: str
    name: str
    place_type: PlaceType = "process"
    initial_tokens: int = 0
    is_final: bool = False

    def __post_init__(self) -> None:
        if not self.id:
            raise WorkflowDomainError("Place 'id' cannot be empty.")
        self.name = self.name or self.id
        if self.place_type not in VALID_PLACE_TYPES:
            raise WorkflowDomainError(
                f"Invalid place_type '{self.place_type}' on Place '{self.id}'. "
                f"Expected one of {sorted(VALID_PLACE_TYPES)}."
            )
        self.initial_tokens = int(self.initial_tokens)
        if self.initial_tokens < 0:
            raise WorkflowDomainError(
                f"Place '{self.id}' initial_tokens cannot be negative ({self.initial_tokens})."
            )
        self.is_final = bool(self.is_final)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "place_type": self.place_type,
            "initial_tokens": self.initial_tokens,
            "is_final": self.is_final,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Place:
        raw_type = str(data.get("place_type", "process"))
        if raw_type not in VALID_PLACE_TYPES:
            raise WorkflowDomainError(f"Invalid place_type '{raw_type}'.")
        p_type: PlaceType = raw_type  # type: ignore[assignment]
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            place_type=p_type,
            initial_tokens=int(data.get("initial_tokens", 0)),
            is_final=bool(data.get("is_final", False)),
        )


@dataclass
class Transition:
    """
    Transition node t in T of a Petri Net with strictly sparse input/output arc maps.

    `pre` (C-) and `post` (C+) store ONLY strictly positive arc weights (W > 0);
    zero-weight entries are stripped so no dense incidence matrix is ever allocated.
    """

    id: str
    name: str
    trigger: str
    pre: dict[str, int] = field(default_factory=dict)
    post: dict[str, int] = field(default_factory=dict)
    sender_resource: str | None = None
    receiver_resource: str | None = None
    nominal_duration: float = 0.0
    is_controllable: bool = True
    target_process_trigger: str | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise WorkflowDomainError("Transition 'id' cannot be empty.")
        self.name = self.name or self.id
        self.trigger = self.trigger or self.id
        self.pre = self._sanitize_sparse_arcs(self.pre, "pre")
        self.post = self._sanitize_sparse_arcs(self.post, "post")
        self.nominal_duration = float(self.nominal_duration)
        if self.nominal_duration < 0.0:
            raise WorkflowDomainError(
                f"Transition '{self.id}' nominal_duration cannot be negative ({self.nominal_duration})."
            )
        self.is_controllable = bool(self.is_controllable)

    def _sanitize_sparse_arcs(self, arcs: Mapping[str, int], kind: str) -> dict[str, int]:
        sparse: dict[str, int] = {}
        for p_id, raw_weight in (arcs or {}).items():
            weight = int(raw_weight)
            if weight < 0:
                raise WorkflowDomainError(
                    f"Transition '{self.id}' {kind}-arc weight for place '{p_id}' must be >= 0 (got {weight})."
                )
            if weight > 0:
                sparse[str(p_id)] = weight
        return sparse

    @property
    def affected_places(self) -> set[str]:
        """Returns the support (*t U t*) of places touched by this transition."""
        return set(self.pre.keys()) | set(self.post.keys())

    def sparse_incidence(self) -> dict[str, int]:
        """Computes the non-zero column entries C(p, t) = Post(p, t) - Pre(p, t)."""
        col: dict[str, int] = {}
        for p_id in self.pre.keys() | self.post.keys():
            diff = self.post.get(p_id, 0) - self.pre.get(p_id, 0)
            if diff != 0:
                col[p_id] = diff
        return col

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "trigger": self.trigger,
            "pre": dict(self.pre),
            "post": dict(self.post),
            "sender_resource": self.sender_resource,
            "receiver_resource": self.receiver_resource,
            "nominal_duration": self.nominal_duration,
            "is_controllable": self.is_controllable,
            "target_process_trigger": self.target_process_trigger,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Transition:
        t_id = str(data["id"])
        return cls(
            id=t_id,
            name=str(data.get("name", t_id)),
            trigger=str(data.get("trigger") or t_id),
            pre=dict(data.get("pre") or {}),
            post=dict(data.get("post") or {}),
            sender_resource=data.get("sender_resource"),
            receiver_resource=data.get("receiver_resource"),
            nominal_duration=float(data.get("nominal_duration", 0.0)),
            is_controllable=bool(data.get("is_controllable", True)),
            target_process_trigger=data.get("target_process_trigger"),
        )


class PetriNet(WorkflowModel):
    """
    5-tuple Petri Net PN = (P, T, F, W, M0) built over sparse Place and Transition objects.

    Runtime configurations represent markings M_k as sparse dictionaries
    `{place_id: tokens}` storing ONLY active places with `tokens > 0`.
    Firing evaluates M_{k+1} = M_k + C * u_k in O(|*t U t*|) time.
    """

    def __init__(
        self,
        id: str,
        name: str,
        places: Iterable[Place] | Mapping[str, Place],
        transitions: Iterable[Transition] | Mapping[str, Transition],
        resources: Iterable[Resource] | Mapping[str, Resource] | None = None,
        final_marking: Mapping[str, int] | None = None,
        version: str = "1.0",
        description: str = "",
        model_type: str = "PETRI",
    ) -> None:
        super().__init__(
            id=id,
            name=name,
            model_type=model_type,
            version=version,
            description=description,
        )

        place_list = list(places.values()) if isinstance(places, Mapping) else list(places)
        trans_list = (
            list(transitions.values()) if isinstance(transitions, Mapping) else list(transitions)
        )
        res_list = (
            list(resources.values())
            if isinstance(resources, Mapping)
            else list(resources or ())
        )

        self.places: dict[str, Place] = {}
        for p in place_list:
            if p.id in self.places:
                raise WorkflowDomainError(f"Duplicate Place ID '{p.id}' in PetriNet '{id}'.")
            self.places[p.id] = p

        self.transitions: dict[str, Transition] = {}
        for t in trans_list:
            if t.id in self.transitions:
                raise WorkflowDomainError(f"Duplicate Transition ID '{t.id}' in PetriNet '{id}'.")
            if t.id in self.places:
                raise WorkflowDomainError(
                    f"Identifier '{t.id}' violates P intersect T = empty in PetriNet '{id}'."
                )
            self._validate_transition_places(t)
            self.transitions[t.id] = t

        self.resources: dict[str, Resource] = {r.id: r for r in res_list}

        # Sparse explicit goal marking (optional; used for multi-token resource cells)
        self.final_marking: dict[str, int] = {}
        if final_marking:
            for p_id, count in final_marking.items():
                if p_id not in self.places:
                    raise WorkflowDomainError(
                        f"final_marking references unknown Place '{p_id}' in PetriNet '{id}'."
                    )
                c_int = int(count)
                if c_int < 0:
                    raise WorkflowDomainError(
                        f"final_marking token count for '{p_id}' cannot be negative ({c_int})."
                    )
                if c_int > 0:
                    self.final_marking[p_id] = c_int

    def _validate_transition_places(self, transition: Transition) -> None:
        for p_id in transition.pre.keys() | transition.post.keys():
            if p_id not in self.places:
                raise WorkflowDomainError(
                    f"Transition '{transition.id}' references undefined Place '{p_id}' in PetriNet '{self.id}'."
                )

    def get_initial_config(self) -> dict[str, int]:
        """Returns sparse M0 containing ONLY places where initial_tokens > 0."""
        return {
            p.id: p.initial_tokens
            for p in self.places.values()
            if p.initial_tokens > 0
        }

    def is_transition_enabled(self, config: Mapping[str, Any], transition_id: str) -> bool:
        """Enabling rule: t in T_hab(M_k) iff forall p in *t, M_k(p) >= Pre(p, t)."""
        transition = self.transitions.get(transition_id)
        if transition is None:
            return False
        return all(
            int(config.get(p_id, 0)) >= weight
            for p_id, weight in transition.pre.items()
        )

    def get_enabled_transitions(self, config: Mapping[str, Any]) -> list[Transition]:
        """Returns all Transition objects in T_hab(M_k)."""
        return [
            t for t in self.transitions.values() if self.is_transition_enabled(config, t.id)
        ]

    def get_enabled_actions(self, config: Mapping[str, Any]) -> list[str]:
        """Returns deduplicated triggers enabled under sparse marking `config`."""
        triggers = [t.trigger for t in self.get_enabled_transitions(config)]
        return list(dict.fromkeys(triggers))

    def evaluate(self, config: Mapping[str, Any], action: str) -> EvaluationResult:
        """
        Resolves `action` (trigger or transition ID) against T_hab(M_k) with
        marking-conditioned determinism and applies sparse M_{k+1} = M_k + C * u_k.
        """
        known_triggers = {t.trigger for t in self.transitions.values()}
        if action not in self.transitions and action not in known_triggers:
            raise AlphabetError(
                f"Trigger or transition '{action}' is not recognized in PetriNet '{self.id}'."
            )

        enabled = self.get_enabled_transitions(config)
        direct_id_matches = [t for t in enabled if t.id == action]
        if direct_id_matches:
            fired = direct_id_matches[0]
        else:
            candidates = [t for t in enabled if t.trigger == action]
            if not candidates:
                active_summary = {p: int(v) for p, v in config.items() if int(v) > 0}
                raise TransitionNotEnabledError(
                    f"Physical-digital incoherence: '{action}' is not enabled under marking {active_summary} "
                    f"in PetriNet '{self.id}'."
                )
            if len(candidates) > 1:
                conflict_ids = [t.id for t in candidates]
                raise NonDeterministicConflictError(
                    f"Non-deterministic conflict: multiple enabled transitions {conflict_ids} "
                    f"share trigger '{action}' in PetriNet '{self.id}'."
                )
            fired = candidates[0]

        # Clone active places (> 0) and apply sparse column C(., fired) = post - pre
        next_marking: dict[str, int] = {
            str(p_id): int(tokens)
            for p_id, tokens in config.items()
            if int(tokens) > 0
        }
        delta = fired.sparse_incidence()

        for p_id, change in delta.items():
            updated = next_marking.get(p_id, 0) + change
            if updated < 0:
                raise TransitionNotEnabledError(
                    f"Insufficient tokens in place '{p_id}' while firing '{fired.id}'."
                )
            if updated > 0:
                next_marking[p_id] = updated
            else:
                next_marking.pop(p_id, None)

        return EvaluationResult(
            next_config=next_marking,
            symbol=fired.id,
            trigger=fired.trigger,
            delta=delta,
            sender_resource=fired.sender_resource,
            receiver_resource=fired.receiver_resource,
            nominal_duration=fired.nominal_duration,
            target_process_trigger=fired.target_process_trigger,
        )

    def get_final_places(self) -> list[str]:
        """Returns IDs of all places marked with `is_final=True`."""
        return [p.id for p in self.places.values() if p.is_final]

    def is_accepted(self, config: Mapping[str, Any]) -> bool:
        """
        Verifies proper workflow completion under sparse marking `config`:
          - If `final_marking` is defined: all target places hold their expected token
            counts and all other plant 'process' places hold zero tokens (monitor places
            synthesized by SCT are exempt).
          - Otherwise: exactly one token resides across `is_final=True` places and zero
            residual tokens remain in intermediate 'process' places.
        """
        if self.final_marking:
            for p_id, expected in self.final_marking.items():
                if int(config.get(p_id, 0)) != expected:
                    return False
            for p in self.places.values():
                if p.place_type == "process" and p.id not in self.final_marking:
                    if int(config.get(p.id, 0)) > 0:
                        return False
            return True

        final_places = self.get_final_places()
        if not final_places:
            return False

        total_final_tokens = sum(int(config.get(p_id, 0)) for p_id in final_places)
        if total_final_tokens != 1:
            return False

        final_set = set(final_places)
        for p in self.places.values():
            if p.place_type == "process" and p.id not in final_set:
                if int(config.get(p.id, 0)) > 0:
                    return False
        return True

    def is_deadlock(self, config: Mapping[str, Any]) -> bool:
        """Returns True iff no transition is enabled and the marking is not accepted."""
        return len(self.get_enabled_transitions(config)) == 0 and not self.is_accepted(config)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "model_type": self.model_type,
            "version": self.version,
            "description": self.description,
            "places": [p.to_dict() for p in self.places.values()],
            "transitions": [t.to_dict() for t in self.transitions.values()],
            "resources": [r.to_dict() for r in self.resources.values()],
            "final_marking": dict(self.final_marking),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PetriNet:
        return cls(
            id=str(data["id"]),
            name=str(data.get("name", data["id"])),
            places=[Place.from_dict(p) for p in data.get("places", [])],
            transitions=[Transition.from_dict(t) for t in data.get("transitions", [])],
            resources=[Resource.from_dict(r) for r in data.get("resources", [])],
            final_marking=data.get("final_marking"),
            version=str(data.get("version", "1.0")),
            description=str(data.get("description", "")),
        )
