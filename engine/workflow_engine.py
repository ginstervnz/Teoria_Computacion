"""
Orquestador stateless que impone la separación estricta del ciclo de vida en 3 fases.

Separación arquitectónica del ciclo de vida:
  - Fase 1 (`register_knowledge`): Parsea YAML -> Valida sintaxis y ontología ->
    Verifica Soundness y CPM (aduana obligatoria: redes no Sound jamás tocan MySQL) ->
    Persiste la definición normalizada una sola vez.
  - Fase 2 (`create_order`)      : Carga el modelo ya certificado desde MySQL (sin
    re-ejecutar BFS de Soundness) -> Instancia `Order` con configuración inicial dispersa (> 0).
  - Fase 3 (`evolve_order`)      : Carga `Order` + modelo -> Evalúa transición dispersa ->
    Persiste atómicamente `HistoryDelta` y configuración activa -> Opcionalmente encadena
    órdenes hijo/padre mediante `target_process_trigger` y `parent_order_id`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from unified_engine.analysis.diagnostics import CriticalPathReport, PetriDiagnostics
from unified_engine.analysis.parser import YamlWorkflowParser
from unified_engine.analysis.soundness import SoundnessAnalyzer, SoundnessReport
from unified_engine.domain.models import PetriNet, WorkflowDomainError, WorkflowModel
from unified_engine.domain.order import Order, OrderStatus
from unified_engine.domain.supervisor import SupervisedPetriNet
from unified_engine.persistence.database import get_db_connection
from unified_engine.persistence.repository import WorkflowRepository


class WorkflowEngine:
    """
    Orquestador de aplicación sin estado (stateless) que coordina los modelos de dominio,
    los analizadores formales y `WorkflowRepository`.
    """

    def __init__(
        self,
        db_conn: Any | None = None,
        *,
        repository: WorkflowRepository | None = None,
    ) -> None:
        self._db_conn = db_conn
        self._repository = repository

    @contextmanager
    def _repo_scope(self) -> Iterator[WorkflowRepository]:
        """Provee un `WorkflowRepository` abriendo y cerrando la conexión MySQL automáticamente."""
        if self._repository is not None:
            yield self._repository
            return
        if self._db_conn is not None:
            yield WorkflowRepository(self._db_conn)
            return

        conn = get_db_connection()
        try:
            yield WorkflowRepository(conn)
        finally:
            conn.close()

    # =========================================================================
    # FASE 1: REGISTRO DE CONOCIMIENTO Y ADUANA DEPLOY-TIME
    # =========================================================================

    def register_knowledge(self, yaml_path: str | Path) -> dict[str, Any]:
        """
        Parsea y valida una especificación YAML, ejecuta la aduana de Soundness para
        Redes de Petri (abortando antes de cualquier escritura SQL ante `SoundnessError`),
        calcula el Lead Time nominal (CPM) y persiste la definición normalizada en MySQL.
        """
        model, val_report = YamlWorkflowParser.parse_file_with_report(yaml_path)
        return self._verify_and_persist_model(model, warnings=val_report.warnings)

    def register_knowledge_from_string(
        self,
        yaml_content: str,
        source_name: str = "workflow_model",
    ) -> dict[str, Any]:
        """Registra y certifica una especificación YAML directamente desde texto en memoria."""
        from unified_engine.analysis.validator import WorkflowValidator

        val_report = WorkflowValidator.validate_yaml(yaml_content, source_name=source_name)
        model = YamlWorkflowParser._instantiate(val_report)
        return self._verify_and_persist_model(model, warnings=val_report.warnings)

    def _verify_and_persist_model(
        self,
        model: WorkflowModel,
        *,
        warnings: list[str] | None = None,
    ) -> dict[str, Any]:
        soundness_rep: SoundnessReport | None = None
        cpm_rep: CriticalPathReport | None = None

        if isinstance(model, PetriNet):
            # Aduana obligatoria: lanza SoundnessError de inmediato si es no Sound; MySQL permanece intacto
            soundness_rep = SoundnessAnalyzer.analyze(model, raise_on_error=True)
            cpm_rep = PetriDiagnostics.compute_critical_path(model)

        with self._repo_scope() as repo:
            process_id = repo.save_process_definition(
                model,
                verify_soundness=True,
                soundness_report=soundness_rep,
                cpm_report=cpm_rep,
            )

        formalism_type = (
            "SCT_PETRI"
            if isinstance(model, SupervisedPetriNet)
            else model.model_type
        )
        return {
            "process_id": process_id,
            "model_id": model.id,
            "name": model.name,
            "formalism_type": formalism_type,
            "version": model.version,
            "warnings": list(warnings or ()),
            "is_sound": soundness_rep.is_sound if soundness_rep is not None else True,
            "nominal_lead_time": cpm_rep.lead_time if cpm_rep is not None else None,
            "soundness": soundness_rep.to_dict() if soundness_rep is not None else None,
            "critical_path": cpm_rep.to_dict() if cpm_rep is not None else None,
        }

    # =========================================================================
    # FASE 2: INSTANCIACIÓN DE ÓRDENES (SIN RE-VERIFICAR SOUNDNESS)
    # =========================================================================

    def create_order(
        self,
        process_id: int,
        parent_order_id: int | None = None,
    ) -> Order:
        """
        Carga un `WorkflowModel` ya certificado desde MySQL sin re-ejecutar el BFS de
        `SoundnessAnalyzer`, inicializa una `Order` con su configuración inicial dispersa
        (M0 > 0, q0 o q0 + [Z0]) y la persiste en `orders`.
        """
        with self._repo_scope() as repo:
            model = repo.load_process_definition(process_id)
            return repo.create_order(
                process_id=process_id,
                model=model,
                parent_order_id=parent_order_id,
            )

    # =========================================================================
    # FASE 3: EVOLUCIÓN EN VIVO POR EVENTOS DISCRETOS Y ENCADENAMIENTO
    # =========================================================================

    def evolve_order(
        self,
        order_id: int,
        event_or_trigger: str,
        *,
        sender: str | None = None,
        receiver: str | None = None,
        timestamp: datetime | None = None,
        auto_chain: bool = True,
    ) -> dict[str, Any]:
        """
        Carga `Order` y su `WorkflowModel` desde MySQL, evalúa `event_or_trigger` mediante
        reglas dispersas, persiste atómicamente solo el `HistoryDelta` y la configuración
        activa, y ejecuta encadenamiento padre-hijo si `target_process_trigger` está definido.
        """
        with self._repo_scope() as repo:
            order = repo.load_order(order_id)
            process_id = int(order.process_model_id)
            model = repo.load_process_definition(process_id)

            previous_config = dict(order.current_config)
            eval_res = order.apply_event(
                model,
                event_or_trigger,
                sender=sender,
                receiver=receiver,
                timestamp=timestamp,
            )

            delta_entry = order.history[-1]
            delta_id = repo.record_event_delta_and_update_order(
                order=order,
                delta_entry=delta_entry,
                trigger_symbol=eval_res.trigger,
                transition_key=eval_res.symbol if isinstance(model, PetriNet) else None,
            )

            spawned_child_order_id: int | None = None
            propagated_parent_order_id: int | None = None
            if auto_chain and eval_res.target_process_trigger:
                spawned_child_order_id, propagated_parent_order_id = self._handle_process_chaining(
                    repo=repo,
                    source_order=order,
                    target_spec=eval_res.target_process_trigger,
                    timestamp=timestamp,
                )

            is_accepted = model.is_accepted(order.current_config)
            is_deadlock = (
                model.is_deadlock(order.current_config)
                if isinstance(model, PetriNet)
                else False
            )
            enabled_actions = (
                model.get_enabled_actions(order.current_config)
                if order.status == OrderStatus.ACTIVE
                else []
            )

            return {
                "order_id": int(order.id),
                "process_id": process_id,
                "parent_order_id": order.parent_order_id,
                "formalism_type": (
                    "SCT_PETRI"
                    if isinstance(model, SupervisedPetriNet)
                    else model.model_type
                ),
                "input_action": event_or_trigger,
                "fired_symbol": eval_res.symbol,
                "trigger": eval_res.trigger,
                "previous_config": previous_config,
                "current_config": dict(order.current_config),
                "delta": dict(eval_res.delta),
                "delta_id": delta_id,
                "sender_resource": delta_entry.sender,
                "receiver_resource": delta_entry.receiver,
                "nominal_duration": eval_res.nominal_duration,
                "status": str(order.status),
                "is_accepted": is_accepted,
                "is_deadlock": is_deadlock,
                "enabled_actions": enabled_actions,
                "target_process_trigger": eval_res.target_process_trigger,
                "spawned_child_order_id": spawned_child_order_id,
                "propagated_parent_order_id": propagated_parent_order_id,
            }

    def _handle_process_chaining(
        self,
        *,
        repo: WorkflowRepository,
        source_order: Order,
        target_spec: str,
        timestamp: datetime | None = None,
    ) -> tuple[int | None, int | None]:
        """
        Resuelve `target_process_trigger` para orquestación holónica entre órdenes:
          1. `"ProcesoDestino[:TRIGGER_INICIAL]"` o `"ProcesoDestino[.TRIGGER_INICIAL]"`:
             instancia una orden hijo vinculada (`parent_order_id=source_order.id`) y,
             si se indicó trigger inicial habilitado, lo dispara automáticamente.
          2. Señal de retorno hacia `source_order.parent_order_id`: propaga el evento
             hacia la orden padre activa cuando el subproceso concluye.
        """
        sep = ":" if ":" in target_spec else ("." if "." in target_spec else None)
        if sep is not None:
            proc_name, initial_trigger = [part.strip() for part in target_spec.split(sep, 1)]
        else:
            proc_name, initial_trigger = target_spec.strip(), None

        definitions = repo.list_process_definitions()
        matched_def = next(
            (d for d in definitions if d["name"] == proc_name),
            None,
        )
        if matched_def is not None:
            target_proc_id = int(matched_def["id"])
            target_model = repo.load_process_definition(target_proc_id)
            child_order = repo.create_order(
                process_id=target_proc_id,
                model=target_model,
                parent_order_id=int(source_order.id),
            )
            child_id = int(child_order.id)
            if initial_trigger and initial_trigger in target_model.get_enabled_actions(
                child_order.current_config
            ):
                child_res = child_order.apply_event(
                    target_model, initial_trigger, timestamp=timestamp
                )
                repo.record_event_delta_and_update_order(
                    order=child_order,
                    delta_entry=child_order.history[-1],
                    trigger_symbol=child_res.trigger,
                    transition_key=(
                        child_res.symbol if isinstance(target_model, PetriNet) else None
                    ),
                )
            return child_id, None

        # Retorno ascendente: verifica si `target_spec` corresponde a una señal habilitada en la orden padre activa
        if source_order.parent_order_id is not None:
            parent_id = int(source_order.parent_order_id)
            parent_order = repo.load_order(parent_id)
            if parent_order.status == OrderStatus.ACTIVE:
                parent_model = repo.load_process_definition(int(parent_order.process_model_id))
                if target_spec in parent_model.get_enabled_actions(parent_order.current_config):
                    parent_res = parent_order.apply_event(
                        parent_model, target_spec, timestamp=timestamp
                    )
                    repo.record_event_delta_and_update_order(
                        order=parent_order,
                        delta_entry=parent_order.history[-1],
                        trigger_symbol=parent_res.trigger,
                        transition_key=(
                            parent_res.symbol if isinstance(parent_model, PetriNet) else None
                        ),
                    )
                    return None, parent_id

        return None, None

    # =========================================================================
    # EJECUCIÓN POR LOTES, CIERRE DE ÓRDENES Y DIAGNÓSTICO OPERATIVO
    # =========================================================================

    def run_batch_pattern(
        self,
        order_id: int,
        events: Sequence[str],
        *,
        raise_on_error: bool = False,
    ) -> dict[str, Any]:
        """
        Despacha secuencialmente una lista de eventos/triggers sobre `order_id`,
        persistiendo cada paso válido y retornando el veredicto consolidado de la traza.
        """
        clean_events = [ev.strip() for ev in events if ev and ev.strip()]
        steps: list[dict[str, Any]] = []
        failed_step: int | None = None
        error_message: str | None = None

        for idx, ev in enumerate(clean_events, start=1):
            try:
                step_report = self.evolve_order(order_id, ev)
                steps.append(step_report)
            except WorkflowDomainError as exc:
                if raise_on_error:
                    raise
                failed_step = idx
                error_message = str(exc)
                break

        with self._repo_scope() as repo:
            final_order = repo.load_order(order_id)
            model = repo.load_process_definition(int(final_order.process_model_id))

        is_accepted = model.is_accepted(final_order.current_config)
        is_deadlock = (
            model.is_deadlock(final_order.current_config)
            if isinstance(model, PetriNet)
            else False
        )
        return {
            "order_id": int(final_order.id),
            "process_id": int(final_order.process_model_id),
            "total_requested": len(clean_events),
            "completed_steps": len(steps),
            "all_succeeded": failed_step is None,
            "failed_step": failed_step,
            "error": error_message,
            "status": str(final_order.status),
            "is_accepted": is_accepted,
            "is_deadlock": is_deadlock,
            "current_config": dict(final_order.current_config),
            "steps": steps,
        }

    def diagnose_order(
        self,
        order_id: int,
        *,
        current_time: datetime | None = None,
        place_slas: Mapping[str, float] | None = None,
        tolerance_factor: float = 1.25,
    ) -> dict[str, Any]:
        """
        Delega en `PetriDiagnostics` el cálculo de Fase 1 (CPM Lead Time) y la
        reconstrucción de Fases 2/3 (Watchdogs y diagnóstico causal) exclusivamente
        a partir de los registros `HistoryDelta` almacenados en MySQL.
        """
        with self._repo_scope() as repo:
            order = repo.load_order(order_id)
            timestamps = repo.get_order_timestamps(order_id)
            process_id = int(order.process_model_id)
            model = repo.load_process_definition(process_id)

        is_accepted = model.is_accepted(order.current_config)
        if isinstance(model, PetriNet):
            cpm = PetriDiagnostics.compute_critical_path(model)
            diag = PetriDiagnostics.diagnose(
                model,
                order.history,
                place_slas=place_slas,
                tolerance_factor=tolerance_factor,
                order_created_at=timestamps["created_at"],
                current_time=current_time,
            )
            return {
                "order_id": int(order.id),
                "process_id": process_id,
                "formalism_type": (
                    "SCT_PETRI"
                    if isinstance(model, SupervisedPetriNet)
                    else model.model_type
                ),
                "status": str(order.status),
                "is_accepted": is_accepted,
                "is_deadlock": model.is_deadlock(order.current_config),
                "current_config": dict(order.current_config),
                "critical_path": cpm.to_dict(),
                "diagnostics": diag.to_dict(),
            }

        # Resumen temporal para autómatas (DFA / PDA) a partir de la traza persistida
        created_at = timestamps["created_at"]
        end_ts = order.history[-1].timestamp if order.history else (current_time or created_at)
        elapsed_s = max(0.0, (end_ts - created_at).total_seconds())
        return {
            "order_id": int(order.id),
            "process_id": process_id,
            "formalism_type": model.model_type,
            "status": str(order.status),
            "is_accepted": is_accepted,
            "is_deadlock": False,
            "current_config": dict(order.current_config),
            "total_steps": len(order.history),
            "total_elapsed_seconds": round(elapsed_s, 3),
        }

    def close_order(
        self,
        order_id: int,
        *,
        status: OrderStatus | str = OrderStatus.COMPLETED,
    ) -> bool:
        """Cierra una orden activa si satisface aceptación formal (o fuerza cancelación)."""
        with self._repo_scope() as repo:
            order = repo.load_order(order_id)
            model = repo.load_process_definition(int(order.process_model_id))
            return repo.close_order(order_id, model=model, status=status)

    # =========================================================================
    # FACHADA DE CONSULTA (MANTIENE LAS INTERFACES LIBRES DE SQL)
    # =========================================================================

    def list_process_definitions(self) -> list[dict[str, Any]]:
        """Lista todas las definiciones de proceso certificadas persistidas en MySQL."""
        with self._repo_scope() as repo:
            return repo.list_process_definitions()

    def load_process_definition(self, process_id: int) -> WorkflowModel:
        """Carga y reconstruye un `WorkflowModel` OOP por su `process_definitions.id`."""
        with self._repo_scope() as repo:
            return repo.load_process_definition(process_id)

    def list_orders(
        self,
        *,
        process_id: int | None = None,
        status: OrderStatus | str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Lista las órdenes persistidas junto con los metadatos de su proceso."""
        with self._repo_scope() as repo:
            return repo.list_orders(process_id=process_id, status=status, limit=limit)

    def load_order(self, order_id: int) -> Order:
        """Carga una `Order` persistida junto con su historial cronológico de `HistoryDelta`."""
        with self._repo_scope() as repo:
            return repo.load_order(order_id)
