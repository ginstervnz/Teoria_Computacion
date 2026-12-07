"""
Planificación nominal (CPM), supervisión Watchdog y diagnóstico causal de cuellos de botella.

Implementa las tres fases operativas del motor de supervisión:
  - Fase 1 (Planificación): Método de la Ruta Crítica (CPM) mediante ordenamiento
    topológico de Kahn sobre el subgrafo de proceso (excluyendo lazos cíclicos de
    lugares 'resource' y 'monitor') para calcular el Lead Time nominal teórico.
  - Fase 2 (Supervisión)  : Reconstrucción de tiempos de residencia y alertas Watchdog
    exclusivamente a partir de la secuencia de `HistoryDelta` persistida.
  - Fase 3 (Diagnóstico)  : Clasificación causal de demoras (contención de recursos,
    lazos de retrabajo/calidad, inhibición del supervisor SCT o variabilidad operativa)
    reproduciendo los deltas desde M0 sin depender de estado en memoria.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from unified_engine.domain.models import PetriNet
from unified_engine.domain.order import HistoryDelta

REWORK_KEYWORDS: tuple[str, ...] = (
    "rework",
    "retrabajo",
    "retrabajar",
    "defect",
    "defecto",
    "reject",
    "rechazo",
    "retry",
)


@dataclass(frozen=True)
class CriticalPathReport:
    """Reporte de Fase 1: ruta crítica (CPM) y Lead Time nominal teórico."""

    is_acyclic: bool
    lead_time: float
    critical_transitions: list[str]
    target_place: str | None
    place_earliest_times: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_acyclic": self.is_acyclic,
            "lead_time": self.lead_time,
            "critical_transitions": list(self.critical_transitions),
            "target_place": self.target_place,
            "place_earliest_times": dict(self.place_earliest_times),
        }


@dataclass(frozen=True)
class WatchdogAlert:
    """Alerta de Fase 2 cuando una ficha activa excede su cota temporal SLA T_max(p)."""

    place_id: str
    tokens: int
    elapsed_seconds: float
    threshold_seconds: float
    excess_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "place_id": self.place_id,
            "tokens": self.tokens,
            "elapsed_seconds": self.elapsed_seconds,
            "threshold_seconds": self.threshold_seconds,
            "excess_seconds": self.excess_seconds,
        }


@dataclass(frozen=True)
class DiagnosticFinding:
    """Hallazgo causal individual aislado durante la reproducción cronológica de la traza."""

    step: int
    symbol: str
    root_cause: str
    elapsed_seconds: float
    nominal_seconds: float
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "symbol": self.symbol,
            "root_cause": self.root_cause,
            "elapsed_seconds": self.elapsed_seconds,
            "nominal_seconds": self.nominal_seconds,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class DiagnosticsReport:
    """Reporte consolidado de Fases 2 y 3 reconstruido a partir de `HistoryDelta`."""

    primary_cause: str
    total_elapsed_seconds: float
    total_nominal_duration: float
    bottleneck_transition: str | None
    reconstructed_marking: dict[str, int]
    step_timings: list[dict[str, Any]] = field(default_factory=list)
    findings: list[DiagnosticFinding] = field(default_factory=list)
    active_watchdog_alerts: list[WatchdogAlert] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary_cause": self.primary_cause,
            "total_elapsed_seconds": self.total_elapsed_seconds,
            "total_nominal_duration": self.total_nominal_duration,
            "bottleneck_transition": self.bottleneck_transition,
            "reconstructed_marking": dict(self.reconstructed_marking),
            "step_timings": [dict(s) for s in self.step_timings],
            "findings": [f.to_dict() for f in self.findings],
            "active_watchdog_alerts": [w.to_dict() for w in self.active_watchdog_alerts],
        }


class PetriDiagnostics:
    """Planificador CPM, monitor Watchdog y analizador causal stateless sobre `HistoryDelta`."""

    # =========================================================================
    # FASE 1: MÉTODO DE LA RUTA CRÍTICA (ORDENAMIENTO TOPOLÓGICO DE KAHN)
    # =========================================================================

    @classmethod
    def compute_critical_path(cls, pn: PetriNet) -> CriticalPathReport:
        """
        Calcula el Lead Time nominal teórico y la Ruta Crítica mediante el ordenamiento
        topológico de Kahn sobre el subgrafo bipartito de lugares 'process' (excluyendo
        lugares 'resource' y 'monitor' que introducen ciclos de retorno).

        Si el subgrafo de proceso contiene ciclos propios de retrabajo (`is_acyclic=False`),
        recurre a relajación de caminos simples sin retorno a ancestros para estimar el
        Lead Time nominal sin retrabajos.
        """
        process_places = {
            p.id for p in pn.places.values() if p.place_type == "process"
        }
        trans_ids = list(pn.transitions.keys())
        nodes = list(process_places) + trans_ids

        adj: dict[str, list[str]] = {n: [] for n in nodes}
        in_degree: dict[str, int] = {n: 0 for n in nodes}

        for t in pn.transitions.values():
            for p_in in t.pre:
                if p_in in process_places:
                    adj[p_in].append(t.id)
                    in_degree[t.id] += 1
            for p_out in t.post:
                if p_out in process_places:
                    adj[t.id].append(p_out)
                    in_degree[p_out] += 1

        # Ordenamiento topológico de Kahn sobre el subgrafo de proceso (O(|V| + |E|))
        queue: deque[str] = deque(n for n in nodes if in_degree[n] == 0)
        topo_order: list[str] = []
        while queue:
            u = queue.popleft()
            topo_order.append(u)
            for v in adj[u]:
                in_degree[v] -= 1
                if in_degree[v] == 0:
                    queue.append(v)

        sink_candidates = [
            p_id
            for p_id in (list(pn.final_marking.keys()) or pn.get_final_places())
            if p_id in process_places
        ]
        if not sink_candidates:
            sink_candidates = [p for p in process_places if not adj[p]] or list(process_places)

        if len(topo_order) == len(nodes):
            dist: dict[str, float] = {n: 0.0 for n in nodes}
            parent: dict[str, str | None] = {n: None for n in nodes}

            for u in topo_order:
                dur = pn.transitions[u].nominal_duration if u in pn.transitions else 0.0
                u_finish = dist[u] + dur
                for v in adj[u]:
                    if u_finish > dist[v] or (u_finish == dist[v] and parent[v] is None):
                        dist[v] = u_finish
                        parent[v] = u

            target = max(sink_candidates, key=lambda n: dist[n]) if sink_candidates else None
            lead_time = dist[target] if target is not None else 0.0

            crit_transitions: list[str] = []
            curr = target
            while curr is not None:
                if curr in pn.transitions:
                    crit_transitions.append(curr)
                curr = parent[curr]
            crit_transitions.reverse()

            place_times = {p: dist[p] for p in process_places}
            return CriticalPathReport(
                is_acyclic=True,
                lead_time=lead_time,
                critical_transitions=crit_transitions,
                target_place=target,
                place_earliest_times=place_times,
            )

        # Alternativa para subgrafos de proceso con ciclos de retrabajo:
        # relaja caminos simples más largos evitando regresar a lugares ancestros.
        place_dist: dict[str, float] = {p: 0.0 for p in process_places}
        place_path: dict[str, list[str]] = {p: [] for p in process_places}
        place_visited: dict[str, set[str]] = {p: {p} for p in process_places}

        for _ in range(len(process_places)):
            changed = False
            for t in pn.transitions.values():
                in_proc = [p for p in t.pre if p in process_places]
                out_proc = [p for p in t.post if p in process_places]
                if not in_proc or not out_proc:
                    continue
                crit_in = max(in_proc, key=lambda p: place_dist[p])
                if t.id in place_path[crit_in]:
                    continue
                cand_time = place_dist[crit_in] + t.nominal_duration
                for p_out in out_proc:
                    if p_out in place_visited[crit_in]:
                        continue
                    if cand_time > place_dist[p_out]:
                        place_dist[p_out] = cand_time
                        place_path[p_out] = place_path[crit_in] + [t.id]
                        place_visited[p_out] = place_visited[crit_in] | {p_out}
                        changed = True
            if not changed:
                break

        target = max(sink_candidates, key=lambda p: place_dist[p]) if sink_candidates else None
        return CriticalPathReport(
            is_acyclic=False,
            lead_time=place_dist[target] if target is not None else 0.0,
            critical_transitions=place_path[target] if target is not None else [],
            target_place=target,
            place_earliest_times=place_dist,
        )

    # =========================================================================
    # FASES 2 Y 3: RECONSTRUCCIÓN DE TRAZA, WATCHDOGS Y DIAGNÓSTICO CAUSAL
    # =========================================================================

    @classmethod
    def evaluate_watchdogs(
        cls,
        pn: PetriNet,
        history: Sequence[HistoryDelta],
        *,
        current_time: datetime | None = None,
        place_slas: Mapping[str, float] | None = None,
        tolerance_factor: float = 1.5,
        initial_marking: Mapping[str, int] | None = None,
        order_created_at: datetime | None = None,
    ) -> list[WatchdogAlert]:
        """
        Reconstruye los tiempos de entrada de las fichas activas únicamente desde `history`
        y evalúa su tiempo de residencia contra la cota SLA T_max(p).
        """
        marking, entry_times, _ = cls._replay_history(
            pn,
            history,
            initial_marking=initial_marking,
            order_created_at=order_created_at,
        )
        if not entry_times:
            return []

        now = current_time or datetime.now(timezone.utc)
        alerts: list[WatchdogAlert] = []

        for p_id, tokens in marking.items():
            place = pn.places.get(p_id)
            if place is None or place.place_type != "process" or tokens <= 0:
                continue
            entered_at = entry_times.get(p_id)
            if entered_at is None:
                continue

            threshold = cls._resolve_place_threshold(pn, p_id, place_slas, tolerance_factor)
            if threshold <= 0.0:
                continue

            elapsed = max(0.0, cls._seconds_between(entered_at, now))
            if elapsed > threshold:
                alerts.append(
                    WatchdogAlert(
                        place_id=p_id,
                        tokens=tokens,
                        elapsed_seconds=round(elapsed, 3),
                        threshold_seconds=round(threshold, 3),
                        excess_seconds=round(elapsed - threshold, 3),
                    )
                )

        return alerts

    @classmethod
    def diagnose(
        cls,
        pn: PetriNet,
        history: Sequence[HistoryDelta],
        *,
        place_slas: Mapping[str, float] | None = None,
        tolerance_factor: float = 1.25,
        initial_marking: Mapping[str, int] | None = None,
        order_created_at: datetime | None = None,
        current_time: datetime | None = None,
    ) -> DiagnosticsReport:
        """
        Reconstruye tiempos reales transcurridos y clasifica causas raíz de demoras
        exclusivamente a partir de la secuencia ordenada de `HistoryDelta`:
          - QUALITY_REWORK_LOOP     : Transición de defecto/reproceso o ciclo repetido.
          - RESOURCE_CONTENTION     : Demora sobre cota SLA con algún lugar 'resource' en 0 fichas.
          - SUPERVISOR_INHIBITION   : Demora bajo bloqueo de un monitor GMEC ('monitor' en 0 fichas).
          - OPERATIONAL_VARIABILITY : Demora intrínseca con todos los recursos y monitores disponibles.
        """
        if not history:
            init_m = dict(initial_marking) if initial_marking is not None else pn.get_initial_config()
            alerts = (
                cls.evaluate_watchdogs(
                    pn,
                    history,
                    current_time=current_time,
                    place_slas=place_slas,
                    tolerance_factor=tolerance_factor,
                    initial_marking=init_m,
                    order_created_at=order_created_at,
                )
                if order_created_at is not None
                else []
            )
            return DiagnosticsReport(
                primary_cause="NO_EVENTS_RECORDED",
                total_elapsed_seconds=0.0,
                total_nominal_duration=0.0,
                bottleneck_transition=None,
                reconstructed_marking={p: int(v) for p, v in init_m.items() if int(v) > 0},
                active_watchdog_alerts=alerts,
            )

        resource_places = [p.id for p in pn.places.values() if p.place_type == "resource"]
        monitor_places = [p.id for p in pn.places.values() if p.place_type == "monitor"]

        final_marking, _, step_records = cls._replay_history(
            pn,
            history,
            initial_marking=initial_marking,
            order_created_at=order_created_at,
        )

        findings: list[DiagnosticFinding] = []
        firing_counts: dict[str, int] = {}
        total_nominal = 0.0
        max_excess = 0.0
        bottleneck_t: str | None = None

        # Tamaño base del lote inicial para distinguir procesamiento paralelo de lazos de retrabajo
        init_cfg = initial_marking if initial_marking is not None else pn.get_initial_config()
        batch_size = max(
            1,
            sum(
                int(tok)
                for p_id, tok in init_cfg.items()
                if p_id in pn.places and pn.places[p_id].place_type == "process"
            ),
        )

        for rec in step_records:
            step_num: int = rec["step"]
            t_id: str = rec["symbol"]
            elapsed_s: float = rec["elapsed_seconds"]
            residence_s: float = rec["residence_seconds"]
            effective_s: float = max(elapsed_s, residence_s)
            nominal_s: float = rec["nominal_duration"]
            marking_before: dict[str, int] = rec["marking_before"]
            waited_on_resource: list[str] = rec["waited_on_resource"]

            total_nominal += nominal_s
            firing_counts[t_id] = firing_counts.get(t_id, 0) + 1

            excess = effective_s - nominal_s
            if excess > max_excess or (bottleneck_t is None and effective_s > 0):
                max_excess = max(max_excess, excess)
                bottleneck_t = t_id

            # 1. Detección de lazos de calidad / retrabajo
            t_obj = pn.transitions.get(t_id)
            label_lower = f"{t_id} {t_obj.trigger if t_obj else ''}".lower()
            is_rework_keyword = any(kw in label_lower for kw in REWORK_KEYWORDS)
            is_repeated_cycle = firing_counts[t_id] > batch_size

            if is_rework_keyword or is_repeated_cycle:
                findings.append(
                    DiagnosticFinding(
                        step=step_num,
                        symbol=t_id,
                        root_cause="QUALITY_REWORK_LOOP",
                        elapsed_seconds=effective_s,
                        nominal_seconds=nominal_s,
                        detail=(
                            f"Rework/deviation transition '{t_id}' fired at step #{step_num} "
                            f"(count={firing_counts[t_id]})."
                        ),
                    )
                )

            # 2. Resolución de cota SLA (SLA explícito -> duración nominal -> duración aguas arriba)
            input_proc_places = [
                p_in
                for p_in in (t_obj.pre if t_obj else ())
                if p_in in pn.places and pn.places[p_in].place_type == "process"
            ]
            sla_candidates = [
                cls._resolve_place_threshold(pn, p_in, place_slas, tolerance_factor)
                for p_in in input_proc_places
            ]
            if nominal_s > 0.0:
                sla_candidates.append(nominal_s * tolerance_factor)
            threshold = max(sla_candidates, default=0.0)

            if threshold > 0.0 and effective_s > threshold:
                exhausted_resources = list(
                    dict.fromkeys(
                        waited_on_resource
                        + [r_id for r_id in resource_places if marking_before.get(r_id, 0) == 0]
                    )
                )
                exhausted_monitors = [
                    m_id for m_id in monitor_places if marking_before.get(m_id, 0) == 0
                ]

                if exhausted_resources:
                    findings.append(
                        DiagnosticFinding(
                            step=step_num,
                            symbol=t_id,
                            root_cause="RESOURCE_CONTENTION",
                            elapsed_seconds=effective_s,
                            nominal_seconds=nominal_s,
                            detail=(
                                f"Step #{step_num} ('{t_id}') took {effective_s:.2f}s (threshold {threshold:.2f}s) "
                                f"under contention on resource(s) {exhausted_resources}."
                            ),
                        )
                    )
                elif exhausted_monitors:
                    findings.append(
                        DiagnosticFinding(
                            step=step_num,
                            symbol=t_id,
                            root_cause="SUPERVISOR_INHIBITION",
                            elapsed_seconds=effective_s,
                            nominal_seconds=nominal_s,
                            detail=(
                                f"Step #{step_num} ('{t_id}') waited {effective_s:.2f}s (threshold {threshold:.2f}s) "
                                f"under GMEC monitor lock {exhausted_monitors}."
                            ),
                        )
                    )
                else:
                    findings.append(
                        DiagnosticFinding(
                            step=step_num,
                            symbol=t_id,
                            root_cause="OPERATIONAL_VARIABILITY",
                            elapsed_seconds=effective_s,
                            nominal_seconds=nominal_s,
                            detail=(
                                f"Step #{step_num} ('{t_id}') took {effective_s:.2f}s (threshold {threshold:.2f}s) "
                                f"with all resources available."
                            ),
                        )
                    )

        start_anchor = order_created_at or history[0].timestamp
        total_elapsed = max(0.0, cls._seconds_between(start_anchor, history[-1].timestamp))

        watchdog_alerts = (
            cls.evaluate_watchdogs(
                pn,
                history,
                current_time=current_time,
                place_slas=place_slas,
                tolerance_factor=tolerance_factor,
                initial_marking=initial_marking,
                order_created_at=order_created_at,
            )
            if current_time is not None
            else []
        )

        primary = findings[0].root_cause if findings else "NOMINAL_ON_TIME"
        step_timings_public = [
            {
                "step": r["step"],
                "symbol": r["symbol"],
                "elapsed_seconds": r["elapsed_seconds"],
                "nominal_duration": r["nominal_duration"],
                "sender": r["sender"],
                "receiver": r["receiver"],
                "timestamp": r["timestamp"],
                "marking_after": r["marking_after"],
            }
            for r in step_records
        ]

        return DiagnosticsReport(
            primary_cause=primary,
            total_elapsed_seconds=round(total_elapsed, 3),
            total_nominal_duration=round(total_nominal, 3),
            bottleneck_transition=bottleneck_t,
            reconstructed_marking=final_marking,
            step_timings=step_timings_public,
            findings=findings,
            active_watchdog_alerts=watchdog_alerts,
        )

    # =========================================================================
    # AUXILIARES INTERNOS DE REPRODUCCIÓN DE DELTAS
    # =========================================================================

    @classmethod
    def _replay_history(
        cls,
        pn: PetriNet,
        history: Sequence[HistoryDelta],
        *,
        initial_marking: Mapping[str, int] | None = None,
        order_created_at: datetime | None = None,
    ) -> tuple[dict[str, int], dict[str, datetime], list[dict[str, Any]]]:
        """Reproduce los deltas desde M0 para reconstruir marcados dispersos y tiempos de residencia."""
        init_src = initial_marking if initial_marking is not None else pn.get_initial_config()
        marking: dict[str, int] = {
            str(p): int(v) for p, v in init_src.items() if int(v) > 0
        }

        anchor_ts: datetime | None = order_created_at or (
            history[0].timestamp if history else None
        )
        entry_times: dict[str, datetime] = (
            {p_id: anchor_ts for p_id in marking} if anchor_ts is not None else {}
        )

        step_records: list[dict[str, Any]] = []
        prev_ts: datetime | None = order_created_at
        resource_ids = [p.id for p in pn.places.values() if p.place_type == "resource"]
        starved_since: dict[str, datetime] = {
            r_id: anchor_ts
            for r_id in resource_ids
            if anchor_ts is not None and marking.get(r_id, 0) == 0
        }

        for idx, item in enumerate(history, start=1):
            before_snapshot = dict(marking)
            elapsed = (
                max(0.0, cls._seconds_between(prev_ts, item.timestamp))
                if prev_ts is not None
                else 0.0
            )
            prev_ts = item.timestamp

            t_obj = pn.transitions.get(item.symbol)
            nominal = t_obj.nominal_duration if t_obj is not None else 0.0

            # Calcula el tiempo real de residencia de fichas en los lugares de proceso de entrada antes del disparo
            residence = 0.0
            waited_on_res: list[str] = []
            if t_obj is not None:
                proc_inputs = [
                    p_in
                    for p_in in t_obj.pre
                    if p_in in pn.places and pn.places[p_in].place_type == "process"
                ]
                for p_in in proc_inputs:
                    entered = entry_times.get(p_in)
                    if entered is not None:
                        residence = max(residence, max(0.0, cls._seconds_between(entered, item.timestamp)))
                        for r_id in t_obj.pre:
                            if r_id in resource_ids and r_id in starved_since:
                                if cls._seconds_between(entered, item.timestamp) > 0:
                                    waited_on_res.append(r_id)

            # Aplica el delta disperso registrado: M_{k+1} = M_k + delta_k (poda lugares en 0)
            delta_map = item.delta if item.delta else (t_obj.sparse_incidence() if t_obj else {})
            for p_id, raw_change in delta_map.items():
                if not isinstance(raw_change, int):
                    continue
                was_positive = marking.get(p_id, 0) > 0
                updated = marking.get(p_id, 0) + raw_change
                if updated > 0:
                    marking[p_id] = updated
                    if not was_positive:
                        entry_times[p_id] = item.timestamp
                    if p_id in resource_ids:
                        starved_since.pop(p_id, None)
                else:
                    marking.pop(p_id, None)
                    entry_times.pop(p_id, None)
                    if p_id in resource_ids:
                        starved_since[p_id] = item.timestamp

            step_records.append(
                {
                    "step": idx,
                    "symbol": item.symbol,
                    "elapsed_seconds": round(elapsed, 3),
                    "residence_seconds": round(residence, 3),
                    "nominal_duration": nominal,
                    "sender": item.sender,
                    "receiver": item.receiver,
                    "timestamp": item.timestamp.isoformat(),
                    "marking_before": before_snapshot,
                    "marking_after": dict(marking),
                    "waited_on_resource": waited_on_res,
                }
            )

        return marking, entry_times, step_records

    @staticmethod
    def _resolve_place_threshold(
        pn: PetriNet,
        place_id: str,
        place_slas: Mapping[str, float] | None,
        tolerance_factor: float,
    ) -> float:
        if place_slas and place_id in place_slas:
            return float(place_slas[place_id])
        outgoing_durations = [
            t.nominal_duration
            for t in pn.transitions.values()
            if place_id in t.pre and t.nominal_duration > 0.0
        ]
        if outgoing_durations:
            return max(outgoing_durations) * tolerance_factor
        incoming_durations = [
            t.nominal_duration
            for t in pn.transitions.values()
            if place_id in t.post and t.nominal_duration > 0.0
        ]
        return max(incoming_durations, default=0.0) * tolerance_factor

    @staticmethod
    def _seconds_between(start: datetime, end: datetime) -> float:
        if start.tzinfo is None and end.tzinfo is not None:
            start = start.replace(tzinfo=end.tzinfo)
        elif start.tzinfo is not None and end.tzinfo is None:
            end = end.replace(tzinfo=start.tzinfo)
        return (end - start).total_seconds()
