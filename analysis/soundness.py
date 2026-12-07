"""
Deploy-time formal soundness, boundedness, and structural invariant analyzer.

Combines BFS reachability & Karp-Miller omega-dominance over R(M0) with
van der Aalst's three workflow soundness criteria and structural analysis:
  1. Option to Complete (backward BFS from accepted markings separating
     deadlocks from livelocks).
  2. Proper Completion (no residual tokens in intermediate process places).
  3. No Dead Transitions (every t in T is at least L1-live from M0).
  4. Boundedness (Karp-Miller ancestor dominance), 1-Safeness, minimal-support
     P-Invariants (y^T * C = 0), and emptied siphons (*S subset S*).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from itertools import combinations
from typing import Any

from unified_engine.domain.models import PetriNet, WorkflowDomainError


@dataclass(frozen=True)
class SoundnessReport:
    """Structured deploy-time formal verification report for a `PetriNet`."""

    is_sound: bool
    is_bounded: bool
    is_safe: bool
    option_to_complete: bool
    proper_completion: bool
    reachable_states: int
    max_tokens: int
    place_bounds: dict[str, int]
    unbounded_places: list[str] = field(default_factory=list)
    dead_transitions: list[str] = field(default_factory=list)
    deadlocks: list[dict[str, int]] = field(default_factory=list)
    livelocks: list[dict[str, int]] = field(default_factory=list)
    improper_completions: list[dict[str, int]] = field(default_factory=list)
    p_invariants: list[str] = field(default_factory=list)
    emptied_siphons: list[list[str]] = field(default_factory=list)
    truncated: bool = False
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_sound": self.is_sound,
            "is_bounded": self.is_bounded,
            "is_safe": self.is_safe,
            "option_to_complete": self.option_to_complete,
            "proper_completion": self.proper_completion,
            "reachable_states": self.reachable_states,
            "max_tokens": self.max_tokens,
            "place_bounds": dict(self.place_bounds),
            "unbounded_places": list(self.unbounded_places),
            "dead_transitions": list(self.dead_transitions),
            "deadlocks": [dict(d) for d in self.deadlocks],
            "livelocks": [dict(l) for l in self.livelocks],
            "improper_completions": [dict(ic) for ic in self.improper_completions],
            "p_invariants": list(self.p_invariants),
            "emptied_siphons": [list(s) for s in self.emptied_siphons],
            "truncated": self.truncated,
            "errors": list(self.errors),
        }


class SoundnessError(WorkflowDomainError):
    """Mandatory deploy-time gate exception raised when a Petri Net is unsound."""

    def __init__(self, errors: list[str], report: SoundnessReport) -> None:
        self.errors: list[str] = list(errors)
        self.report: SoundnessReport = report
        bullet_list = "\n  - ".join(self.errors)
        super().__init__(f"[DEPLOY-TIME REJECTION: UNSOUND PETRI NET]\n  - {bullet_list}")


class SoundnessAnalyzer:
    """Formal verifier over R(M0) for `PetriNet` and `SupervisedPetriNet` models."""

    DEFAULT_MAX_STATES: int = 10000

    @classmethod
    def analyze(
        cls,
        pn: PetriNet,
        *,
        max_states: int = DEFAULT_MAX_STATES,
        require_1_safe: bool = False,
        raise_on_error: bool = True,
    ) -> SoundnessReport:
        """
        Executes full BFS reachability, soundness, boundedness, and P-invariant checks.
        Raises `SoundnessError` when `raise_on_error=True` and verification fails.
        """
        place_ids = list(pn.places.keys())
        p_index = {p_id: idx for idx, p_id in enumerate(place_ids)}
        num_p = len(place_ids)
        final_places = pn.get_final_places()

        # Precompute sparse pre-conditions and sparse net deltas per transition
        trans_specs: list[tuple[str, list[tuple[int, int]], list[tuple[int, int]]]] = []
        for t in pn.transitions.values():
            pre_idx = [(p_index[p_id], w) for p_id, w in t.pre.items()]
            delta_idx = [(p_index[p_id], d) for p_id, d in t.sparse_incidence().items()]
            trans_specs.append((t.id, pre_idx, delta_idx))

        def to_sparse(key: tuple[int, ...]) -> dict[str, int]:
            return {place_ids[i]: key[i] for i in range(num_p) if key[i] > 0}

        init_sparse = pn.get_initial_config()
        init_key = tuple(init_sparse.get(p_id, 0) for p_id in place_ids)

        queue: deque[tuple[int, ...]] = deque([init_key])
        visited: set[tuple[int, ...]] = {init_key}
        parent_map: dict[tuple[int, ...], tuple[int, ...] | None] = {init_key: None}
        forward_adj: dict[tuple[int, ...], set[tuple[int, ...]]] = {init_key: set()}
        reverse_adj: dict[tuple[int, ...], set[tuple[int, ...]]] = {init_key: set()}

        accepted_keys: set[tuple[int, ...]] = set()
        fired_transitions: set[str] = set()
        improper_completions: list[dict[str, int]] = []
        unbounded_places: list[str] = []
        is_bounded = True
        truncated = False

        # 1. Forward BFS over R(M0) with Karp-Miller ancestor omega-dominance check
        while queue:
            curr_key = queue.popleft()
            curr_sparse = to_sparse(curr_key)

            if pn.is_accepted(curr_sparse):
                accepted_keys.add(curr_key)
            elif cls._is_improper_completion(pn, curr_sparse, final_places):
                improper_completions.append(curr_sparse)

            for t_id, pre_idx, delta_idx in trans_specs:
                if not all(curr_key[idx] >= req for idx, req in pre_idx):
                    continue

                fired_transitions.add(t_id)
                nxt_list = list(curr_key)
                for idx, delta in delta_idx:
                    nxt_list[idx] += delta
                next_key = tuple(nxt_list)

                forward_adj.setdefault(curr_key, set()).add(next_key)
                reverse_adj.setdefault(next_key, set()).add(curr_key)

                if next_key not in visited:
                    # Check Karp-Miller strict dominance M' >= M_anc along ancestor chain
                    omega_cols = cls._check_ancestor_dominance(curr_key, next_key, parent_map)
                    if omega_cols:
                        is_bounded = False
                        unbounded_places = [place_ids[i] for i in omega_cols]
                        break

                    if len(visited) >= max_states:
                        truncated = True
                        break

                    visited.add(next_key)
                    parent_map[next_key] = curr_key
                    forward_adj.setdefault(next_key, set())
                    queue.append(next_key)

            if not is_bounded or truncated:
                break

        # 2. Backward BFS from accepted markings to verify Option to Complete
        can_complete: set[tuple[int, ...]] = set(accepted_keys)
        back_queue: deque[tuple[int, ...]] = deque(accepted_keys)
        while back_queue:
            st = back_queue.popleft()
            for pred in reverse_adj.get(st, ()):
                if pred not in can_complete:
                    can_complete.add(pred)
                    back_queue.append(pred)

        non_completing = visited - can_complete
        deadlocks = [
            to_sparse(k)
            for k in non_completing
            if len(forward_adj.get(k, ())) == 0
        ]
        livelocks = [
            to_sparse(k)
            for k in non_completing
            if len(forward_adj.get(k, ())) > 0
        ]

        # 3. Dead transitions (L0) & k-boundedness metrics
        dead_transitions = [
            t_id for t_id in pn.transitions if t_id not in fired_transitions
        ]
        place_bounds = {
            place_ids[i]: max((st[i] for st in visited), default=0)
            for i in range(num_p)
        }
        max_tokens = max(place_bounds.values(), default=0)
        is_safe = is_bounded and max_tokens <= 1

        # 4. Structural P-Invariants (minimal support) and emptied siphons
        p_invariants = cls._compute_minimal_p_invariants(pn, place_ids)
        emptied_siphons = (
            cls._detect_emptied_siphons(pn, place_ids, visited) if is_bounded else []
        )

        # 5. Assemble diagnostics and soundness verdict
        option_to_complete = (
            is_bounded
            and not truncated
            and len(accepted_keys) > 0
            and len(non_completing) == 0
        )
        proper_completion = len(improper_completions) == 0

        errors: list[str] = []
        if not is_bounded:
            errors.append(
                f"Unbounded Petri Net (omega detected in places {unbounded_places}); state space is infinite."
            )
        if truncated:
            errors.append(
                f"Reachability exploration exceeded max_states={max_states} before closing R(M0)."
            )
        if is_bounded and not truncated and len(accepted_keys) == 0:
            errors.append("No accepted final marking is reachable from initial marking M0.")
        if deadlocks:
            errors.append(
                f"Deadlock detected in {len(deadlocks)} reachable state(s); example: {deadlocks[0]}."
            )
        if livelocks:
            errors.append(
                f"Livelock detected in {len(livelocks)} reachable state(s) trapped without exit; example: {livelocks[0]}."
            )
        if improper_completions:
            errors.append(
                f"Improper completion (residual process tokens) detected; example: {improper_completions[0]}."
            )
        if dead_transitions:
            errors.append(
                f"Dead transitions (L0, never enabled from M0): {dead_transitions}."
            )
        if require_1_safe and not is_safe:
            errors.append(
                f"1-Safeness required, but maximum token count reached {max_tokens}."
            )

        is_sound = (
            is_bounded
            and not truncated
            and option_to_complete
            and proper_completion
            and len(deadlocks) == 0
            and len(livelocks) == 0
            and len(dead_transitions) == 0
        )

        report = SoundnessReport(
            is_sound=is_sound,
            is_bounded=is_bounded,
            is_safe=is_safe,
            option_to_complete=option_to_complete,
            proper_completion=proper_completion,
            reachable_states=len(visited),
            max_tokens=max_tokens,
            place_bounds=place_bounds,
            unbounded_places=unbounded_places,
            dead_transitions=dead_transitions,
            deadlocks=deadlocks,
            livelocks=livelocks,
            improper_completions=improper_completions,
            p_invariants=p_invariants,
            emptied_siphons=emptied_siphons,
            truncated=truncated,
            errors=errors,
        )

        if raise_on_error and errors:
            raise SoundnessError(errors, report)

        return report

    @classmethod
    def inspect(cls, pn: PetriNet, *, max_states: int = DEFAULT_MAX_STATES) -> SoundnessReport:
        """Non-throwing convenience wrapper returning `SoundnessReport` directly."""
        return cls.analyze(pn, max_states=max_states, raise_on_error=False)

    @staticmethod
    def _check_ancestor_dominance(
        parent_key: tuple[int, ...],
        next_key: tuple[int, ...],
        parent_map: dict[tuple[int, ...], tuple[int, ...] | None],
    ) -> list[int]:
        """Checks Karp-Miller dominance M' >= M_anc (M' != M_anc) along the BFS tree branch."""
        anc: tuple[int, ...] | None = parent_key
        num_p = len(next_key)
        while anc is not None:
            if next_key != anc and all(next_key[i] >= anc[i] for i in range(num_p)):
                return [i for i in range(num_p) if next_key[i] > anc[i]]
            anc = parent_map.get(anc)
        return []

    @staticmethod
    def _is_improper_completion(
        pn: PetriNet,
        sparse_marking: dict[str, int],
        final_places: list[str],
    ) -> bool:
        """Detects markings that fulfill sink targets while leaving residual process tokens."""
        if pn.final_marking:
            sinks = [p for p, cnt in pn.final_marking.items() if cnt > 0]
            if sinks and all(sparse_marking.get(s, 0) >= pn.final_marking[s] for s in sinks):
                return True
            return False

        return any(sparse_marking.get(p_id, 0) > 0 for p_id in final_places)

    @staticmethod
    def _compute_minimal_p_invariants(pn: PetriNet, place_ids: list[str]) -> list[str]:
        """
        Finds minimal-support binary P-invariants S subset P satisfying
        sum_{p in S} C(p, t) = 0 for all t in T, evaluated strictly via sparse incidence.
        """
        sparse_cols = [t.sparse_incidence() for t in pn.transitions.values()]
        init_cfg = pn.get_initial_config()
        minimal_supports: list[frozenset[str]] = []
        formatted: list[str] = []

        max_card = min(len(place_ids), 4)
        for r in range(1, max_card + 1):
            for combo in combinations(place_ids, r):
                cand = frozenset(combo)
                if any(existing.issubset(cand) for existing in minimal_supports):
                    continue

                is_invariant = all(
                    sum(col.get(p_id, 0) for p_id in combo) == 0
                    for col in sparse_cols
                )
                if is_invariant:
                    minimal_supports.append(cand)
                    token_sum = sum(init_cfg.get(p_id, 0) for p_id in combo)
                    lhs = " + ".join(f"M({p_id})" for p_id in combo)
                    formatted.append(f"{lhs} = {token_sum}")

        return formatted

    @staticmethod
    def _detect_emptied_siphons(
        pn: PetriNet,
        place_ids: list[str],
        visited: set[tuple[int, ...]],
    ) -> list[list[str]]:
        """Detects minimal siphons S (*S subset S*) that become completely unmarked in R(M0)."""
        p_index = {p_id: idx for idx, p_id in enumerate(place_ids)}
        emptied: list[frozenset[str]] = []
        result: list[list[str]] = []

        # Precompute *p (transitions producing into p) and p* (transitions consuming from p)
        pre_p: dict[str, set[str]] = {p_id: set() for p_id in place_ids}
        post_p: dict[str, set[str]] = {p_id: set() for p_id in place_ids}
        for t in pn.transitions.values():
            for p_id in t.post:
                pre_p[p_id].add(t.id)
            for p_id in t.pre:
                post_p[p_id].add(t.id)

        max_card = min(len(place_ids), 4)
        for r in range(1, max_card + 1):
            for combo in combinations(place_ids, r):
                s_set = frozenset(combo)
                if any(prev.issubset(s_set) for prev in emptied):
                    continue

                entering_t = set().union(*(pre_p[p] for p in combo))
                leaving_t = set().union(*(post_p[p] for p in combo))
                if entering_t and entering_t.issubset(leaving_t):
                    indices = [p_index[p] for p in combo]
                    if any(sum(st[idx] for idx in indices) == 0 for st in visited):
                        emptied.append(s_set)
                        result.append(list(combo))

        return result
