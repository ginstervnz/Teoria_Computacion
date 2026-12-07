"""
Repositorio en `mysql-connector-python` puro que aísla el 100% de las consultas SQL.

Garantías arquitectónicas:
  - Cierre determinista de cada cursor mediante `with closing(self.conn.cursor())`.
  - Las Redes de Petri pasan por `SoundnessAnalyzer` antes de persistirse en MySQL.
  - Cero matrices densas: únicamente se insertan arcos `PRE`/`POST` con peso > 0.
  - `orders` guarda solo el marcado activo (> 0) y `order_history_deltas` solo el delta.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timezone
import json
from typing import Any

from unified_engine.analysis.diagnostics import CriticalPathReport, PetriDiagnostics
from unified_engine.analysis.soundness import SoundnessAnalyzer, SoundnessReport
from unified_engine.domain.models import (
    DFA,
    PDA,
    PetriNet,
    Place,
    Resource,
    Transition,
    WorkflowDomainError,
    WorkflowModel,
)
from unified_engine.domain.order import HistoryDelta, Order, OrderStatus
from unified_engine.domain.supervisor import GMECConstraint, SupervisedPetriNet


class WorkflowRepository:
    """Patrón Data Mapper que traduce entidades de dominio hacia/desde las 8 tablas MySQL."""

    def __init__(self, conn: Any) -> None:
        self.conn = conn

    # =========================================================================
    # DEFINICIONES DE PROCESO Y RECURSOS (CAPA DE MODELO)
    # =========================================================================

    def save_resource(self, resource: Resource) -> None:
        """Inserta o actualiza un `Resource` en el catálogo relacional `resources`."""
        with closing(self.conn.cursor()) as cursor:
            self._upsert_resource_cursor(cursor, resource)
        self.conn.commit()

    def list_resources(self) -> list[Resource]:
        """Retorna todos los objetos `Resource` registrados ordenados por ID."""
        with closing(self.conn.cursor(dictionary=True)) as cursor:
            cursor.execute(
                "SELECT id, name, resource_type, capacity FROM resources ORDER BY id ASC"
            )
            rows = cursor.fetchall()
        return [
            Resource(
                id=str(r["id"]),
                name=str(r["name"]),
                resource_type=str(r["resource_type"]),
                capacity=int(r["capacity"]),
            )
            for r in rows
        ]

    def save_process_definition(
        self,
        model: WorkflowModel,
        *,
        verify_soundness: bool = True,
        soundness_report: SoundnessReport | None = None,
        cpm_report: CriticalPathReport | None = None,
    ) -> int:
        """
        Persiste o actualiza un `DFA`, `PDA`, `PetriNet` o `SupervisedPetriNet` en las
        tablas normalizadas (`process_definitions`, `places`, `transitions`, `sparse_arcs`,
        `automata_transitions` y `resources`) dentro de una única transacción atómica.

        En Redes de Petri exige aprobación de `SoundnessAnalyzer` y calcula CPM Lead Time
        salvo que el orquestador suministre los reportes ya precalculados.
        """
        formalism = self._map_formalism_type(model)
        is_sound = True
        nominal_lead_time: float | None = None
        metadata: dict[str, Any] = {"model_id": model.id}

        if isinstance(model, PetriNet):
            soundness_rep = (
                soundness_report
                if soundness_report is not None
                else SoundnessAnalyzer.analyze(model, raise_on_error=verify_soundness)
            )
            if verify_soundness and not soundness_rep.is_sound:
                SoundnessAnalyzer.analyze(model, raise_on_error=True)
            cpm_rep = (
                cpm_report
                if cpm_report is not None
                else PetriDiagnostics.compute_critical_path(model)
            )
            is_sound = soundness_rep.is_sound
            nominal_lead_time = cpm_rep.lead_time
            metadata["final_marking"] = dict(model.final_marking)
            metadata["resource_ids"] = list(model.resources.keys())
            metadata["p_invariants"] = list(soundness_rep.p_invariants)
            metadata["is_safe"] = soundness_rep.is_safe
            if isinstance(model, SupervisedPetriNet):
                metadata["constraints"] = [c.to_dict() for c in model.constraints.values()]
        elif isinstance(model, DFA):
            metadata.update(
                {
                    "states": list(model.states),
                    "alphabet": list(model.alphabet),
                    "initial_state": model.initial_state,
                    "final_states": sorted(model.final_states),
                    "controllable_events": sorted(model.controllable_events),
                }
            )
        elif isinstance(model, PDA):
            metadata.update(
                {
                    "states": list(model.states),
                    "alphabet": list(model.alphabet),
                    "stack_alphabet": list(model.stack_alphabet),
                    "initial_state": model.initial_state,
                    "initial_stack_symbol": model.initial_stack_symbol,
                    "final_states": sorted(model.final_states),
                    "controllable_events": sorted(model.controllable_events),
                }
            )
        else:
            raise WorkflowDomainError(f"Unsupported WorkflowModel subclass: {type(model).__name__}")

        try:
            with closing(self.conn.cursor()) as cursor:
                cursor.execute(
                    """
                    INSERT INTO process_definitions (
                        name, formalism_type, version, description,
                        is_sound, nominal_lead_time, metadata_json
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        formalism_type = VALUES(formalism_type),
                        description = VALUES(description),
                        is_sound = VALUES(is_sound),
                        nominal_lead_time = VALUES(nominal_lead_time),
                        metadata_json = VALUES(metadata_json)
                    """,
                    (
                        model.name,
                        formalism,
                        model.version,
                        model.description,
                        is_sound,
                        nominal_lead_time,
                        json.dumps(metadata),
                    ),
                )

                cursor.execute(
                    "SELECT id FROM process_definitions WHERE name = %s AND version = %s",
                    (model.name, model.version),
                )
                proc_row = cursor.fetchone()
                if not proc_row:
                    raise RuntimeError(
                        f"Failed to retrieve process_definitions.id for '{model.name}' v{model.version}."
                    )
                process_id = int(proc_row[0])

                # Reemplaza las filas estructurales hijas de forma atómica preservando `process_id` para órdenes existentes
                cursor.execute("DELETE FROM sparse_arcs WHERE process_id = %s", (process_id,))
                cursor.execute("DELETE FROM transitions WHERE process_id = %s", (process_id,))
                cursor.execute("DELETE FROM places WHERE process_id = %s", (process_id,))
                cursor.execute("DELETE FROM automata_transitions WHERE process_id = %s", (process_id,))

                if isinstance(model, PetriNet):
                    self._insert_petri_structure(cursor, process_id, model)
                elif isinstance(model, DFA):
                    self._insert_dfa_structure(cursor, process_id, model)
                elif isinstance(model, PDA):
                    self._insert_pda_structure(cursor, process_id, model)

            self.conn.commit()
            return process_id
        except Exception:
            self.conn.rollback()
            raise

    def list_process_definitions(self) -> list[dict[str, Any]]:
        """Lista los resúmenes de todas las definiciones de proceso certificadas en MySQL."""
        with closing(self.conn.cursor(dictionary=True)) as cursor:
            cursor.execute(
                """
                SELECT id, name, formalism_type, version, description,
                       is_sound, nominal_lead_time, created_at
                FROM process_definitions
                ORDER BY id DESC
                """
            )
            rows = cursor.fetchall()

        return [
            {
                "id": int(r["id"]),
                "name": str(r["name"]),
                "formalism_type": str(r["formalism_type"]),
                "version": str(r["version"]),
                "description": str(r["description"] or ""),
                "is_sound": bool(r["is_sound"]),
                "nominal_lead_time": (
                    float(r["nominal_lead_time"]) if r["nominal_lead_time"] is not None else None
                ),
                "created_at": self._normalize_timestamp(r["created_at"]).isoformat(),
            }
            for r in rows
        ]

    def load_process_definition(self, process_id: int) -> WorkflowModel:
        """Reconstruye el objeto OOP completo (`DFA`, `PDA`, `PetriNet` o `SupervisedPetriNet`) desde MySQL."""
        with closing(self.conn.cursor(dictionary=True)) as cursor:
            cursor.execute(
                """
                SELECT id, name, formalism_type, version, description, metadata_json
                FROM process_definitions
                WHERE id = %s
                """,
                (process_id,),
            )
            header = cursor.fetchone()
            if not header:
                raise WorkflowDomainError(
                    f"Process definition ID {process_id} not found in database."
                )

            meta = (
                json.loads(header["metadata_json"])
                if isinstance(header["metadata_json"], str)
                else dict(header["metadata_json"] or {})
            )
            formalism = str(header["formalism_type"])
            model_id = str(meta.get("model_id") or header["name"])
            name = str(header["name"])
            version = str(header["version"])
            description = str(header["description"] or "")

            if formalism in ("DFA", "PDA"):
                cursor.execute(
                    """
                    SELECT from_state, event_symbol, to_state, stack_top,
                           push_symbols_json, is_controllable
                    FROM automata_transitions
                    WHERE process_id = %s
                    ORDER BY id ASC
                    """,
                    (process_id,),
                )
                trans_rows = cursor.fetchall()
                return self._reconstruct_automaton(
                    formalism=formalism,
                    model_id=model_id,
                    name=name,
                    version=version,
                    description=description,
                    meta=meta,
                    trans_rows=trans_rows,
                )

            if formalism in ("PETRI", "SCT_PETRI"):
                return self._reconstruct_petri_net(
                    cursor=cursor,
                    process_id=process_id,
                    formalism=formalism,
                    model_id=model_id,
                    name=name,
                    version=version,
                    description=description,
                    meta=meta,
                )

            raise WorkflowDomainError(f"Unknown formalism_type '{formalism}' in database.")

    # =========================================================================
    # ÓRDENES Y DELTAS INCREMENTALES (CAPAS DE INSTANCIA E HISTORIA)
    # =========================================================================

    def create_order(
        self,
        process_id: int,
        *,
        model: WorkflowModel | None = None,
        parent_order_id: int | None = None,
        initial_config: Mapping[str, Any] | None = None,
    ) -> Order:
        """
        Inserta una nueva orden `ACTIVE` en `orders` guardando únicamente lugares activos (> 0)
        para Redes de Petri (o el estado/pila inicial para DFA/PDA).
        """
        if initial_config is not None:
            raw_cfg = dict(initial_config)
        else:
            resolved_model = model if model is not None else self.load_process_definition(process_id)
            raw_cfg = resolved_model.get_initial_config()

        sanitized_cfg = Order._sanitize_config(raw_cfg)

        try:
            with closing(self.conn.cursor()) as cursor:
                cursor.execute(
                    """
                    INSERT INTO orders (process_id, parent_order_id, current_config_json, status)
                    VALUES (%s, %s, %s, %s)
                    """,
                    (
                        process_id,
                        parent_order_id,
                        json.dumps(sanitized_cfg),
                        str(OrderStatus.ACTIVE),
                    ),
                )
                if cursor.lastrowid is None:
                    raise RuntimeError("Database did not return a primary key for the new Order.")
                order_id = int(cursor.lastrowid)
            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        return Order(
            id=order_id,
            process_model_id=process_id,
            parent_order_id=parent_order_id,
            current_config=sanitized_cfg,
            status=OrderStatus.ACTIVE,
            history=[],
        )

    def load_order(self, order_id: int) -> Order:
        """Reconstruye una `Order` y su lista cronológica de `HistoryDelta` desde MySQL."""
        with closing(self.conn.cursor(dictionary=True)) as cursor:
            cursor.execute(
                """
                SELECT id, process_id, parent_order_id, current_config_json, status
                FROM orders
                WHERE id = %s
                """,
                (order_id,),
            )
            order_row = cursor.fetchone()
            if not order_row:
                raise WorkflowDomainError(f"Order ID {order_id} not found in database.")

            cursor.execute(
                """
                SELECT symbol, transition_key, delta_json,
                       sender_resource, receiver_resource, created_at
                FROM order_history_deltas
                WHERE order_id = %s
                ORDER BY id ASC
                """,
                (order_id,),
            )
            delta_rows = cursor.fetchall()

        raw_cfg = (
            json.loads(order_row["current_config_json"])
            if isinstance(order_row["current_config_json"], str)
            else dict(order_row["current_config_json"] or {})
        )

        history: list[HistoryDelta] = []
        for row in delta_rows:
            delta_dict = (
                json.loads(row["delta_json"])
                if isinstance(row["delta_json"], str)
                else dict(row["delta_json"] or {})
            )
            # Prioriza `transition_key` cuando existe para que `PetriDiagnostics` enlace directamente con `Transition.id`
            effective_symbol = str(row["transition_key"] or row["symbol"])
            history.append(
                HistoryDelta(
                    symbol=effective_symbol,
                    delta=delta_dict,
                    sender=row["sender_resource"],
                    receiver=row["receiver_resource"],
                    timestamp=self._normalize_timestamp(row["created_at"]),
                )
            )

        return Order(
            id=int(order_row["id"]),
            process_model_id=int(order_row["process_id"]),
            parent_order_id=(
                int(order_row["parent_order_id"])
                if order_row["parent_order_id"] is not None
                else None
            ),
            current_config=raw_cfg,
            status=OrderStatus(str(order_row["status"])),
            history=history,
        )

    def get_order_timestamps(self, order_id: int) -> dict[str, datetime]:
        """Retorna las marcas temporales UTC `created_at` y `updated_at` de una `Order`."""
        with closing(self.conn.cursor(dictionary=True)) as cursor:
            cursor.execute(
                "SELECT created_at, updated_at FROM orders WHERE id = %s",
                (order_id,),
            )
            row = cursor.fetchone()
        if not row:
            raise WorkflowDomainError(f"Order ID {order_id} not found in database.")
        return {
            "created_at": self._normalize_timestamp(row["created_at"]),
            "updated_at": self._normalize_timestamp(row["updated_at"]),
        }

    def list_orders(
        self,
        *,
        process_id: int | None = None,
        status: OrderStatus | str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Lista las órdenes persistidas enlazadas con los metadatos de `process_definitions`."""
        clauses: list[str] = []
        params: list[Any] = []
        if process_id is not None:
            clauses.append("o.process_id = %s")
            params.append(int(process_id))
        if status is not None:
            clauses.append("o.status = %s")
            params.append(str(status))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))

        with closing(self.conn.cursor(dictionary=True)) as cursor:
            cursor.execute(
                f"""
                SELECT o.id, o.process_id, pd.name AS process_name,
                       pd.formalism_type, o.parent_order_id,
                       o.current_config_json, o.status, o.created_at, o.updated_at
                FROM orders o
                JOIN process_definitions pd ON pd.id = o.process_id
                {where_sql}
                ORDER BY o.id DESC
                LIMIT %s
                """,
                tuple(params),
            )
            rows = cursor.fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            cfg = (
                json.loads(r["current_config_json"])
                if isinstance(r["current_config_json"], str)
                else dict(r["current_config_json"] or {})
            )
            results.append(
                {
                    "id": int(r["id"]),
                    "process_id": int(r["process_id"]),
                    "process_name": str(r["process_name"]),
                    "formalism_type": str(r["formalism_type"]),
                    "parent_order_id": (
                        int(r["parent_order_id"]) if r["parent_order_id"] is not None else None
                    ),
                    "current_config": cfg,
                    "status": str(r["status"]),
                    "created_at": self._normalize_timestamp(r["created_at"]).isoformat(),
                    "updated_at": self._normalize_timestamp(r["updated_at"]).isoformat(),
                }
            )
        return results

    def record_event_delta_and_update_order(
        self,
        order: Order,
        delta_entry: HistoryDelta | None = None,
        *,
        trigger_symbol: str | None = None,
        transition_key: str | None = None,
    ) -> int:
        """
        Registra atómicamente el `HistoryDelta` incremental en `order_history_deltas` y
        actualiza `orders.current_config_json` (solo lugares activos > 0 en Petri) y `orders.status`.
        """
        entry = delta_entry if delta_entry is not None else (
            order.history[-1] if order.history else None
        )
        if entry is None:
            raise WorkflowDomainError(
                f"Cannot record event delta for Order '{order.id}': no HistoryDelta provided."
            )

        is_automaton_cfg = "state" in order.current_config
        resolved_symbol = trigger_symbol or entry.symbol
        resolved_trans_key = (
            transition_key
            if transition_key is not None
            else (None if is_automaton_cfg else entry.symbol)
        )
        sanitized_cfg = Order._sanitize_config(order.current_config)
        utc_ts = self._normalize_timestamp(entry.timestamp).replace(tzinfo=None)

        try:
            with closing(self.conn.cursor()) as cursor:
                # Garantiza integridad referencial en `resources` si se registró un emisor/receptor ad-hoc
                for res_id in (entry.sender, entry.receiver):
                    if res_id:
                        self._ensure_resource_exists_cursor(cursor, res_id)

                cursor.execute(
                    """
                    INSERT INTO order_history_deltas (
                        order_id, symbol, transition_key, delta_json,
                        sender_resource, receiver_resource, created_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        int(order.id),
                        resolved_symbol,
                        resolved_trans_key,
                        json.dumps(entry.delta),
                        entry.sender,
                        entry.receiver,
                        utc_ts.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                    ),
                )
                delta_id = int(cursor.lastrowid or 0)

                cursor.execute(
                    """
                    UPDATE orders
                    SET current_config_json = %s, status = %s
                    WHERE id = %s
                    """,
                    (
                        json.dumps(sanitized_cfg),
                        str(order.status),
                        int(order.id),
                    ),
                )
            self.conn.commit()
            return delta_id
        except Exception:
            self.conn.rollback()
            raise

    def close_order(
        self,
        order_id: int,
        *,
        model: WorkflowModel | None = None,
        status: OrderStatus | str = OrderStatus.COMPLETED,
    ) -> bool:
        """
        Cambia el estado de una orden `ACTIVE` a `status` (por defecto `COMPLETED`).
        Si se provee `model` y el destino es `COMPLETED`, verifica primero `model.is_accepted`.
        """
        target_status = OrderStatus(str(status))
        order = self.load_order(order_id)
        if order.status != OrderStatus.ACTIVE:
            return False

        if model is not None and target_status == OrderStatus.COMPLETED:
            if not model.is_accepted(order.current_config):
                return False

        try:
            with closing(self.conn.cursor()) as cursor:
                cursor.execute(
                    "UPDATE orders SET status = %s WHERE id = %s",
                    (str(target_status), order_id),
                )
                updated = cursor.rowcount > 0
            self.conn.commit()
            return updated
        except Exception:
            self.conn.rollback()
            raise

    # =========================================================================
    # AUXILIARES INTERNOS DE PERSISTENCIA Y RECONSTRUCCIÓN OOP
    # =========================================================================

    @staticmethod
    def _map_formalism_type(model: WorkflowModel) -> str:
        if isinstance(model, SupervisedPetriNet):
            return "SCT_PETRI"
        if isinstance(model, PetriNet):
            return "PETRI"
        if isinstance(model, PDA):
            return "PDA"
        if isinstance(model, DFA):
            return "DFA"
        raise WorkflowDomainError(f"Unsupported model class: {type(model).__name__}")

    @staticmethod
    def _upsert_resource_cursor(cursor: Any, resource: Resource) -> None:
        cursor.execute(
            """
            INSERT INTO resources (id, name, resource_type, capacity)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                name = VALUES(name),
                resource_type = VALUES(resource_type),
                capacity = VALUES(capacity)
            """,
            (resource.id, resource.name, resource.resource_type, resource.capacity),
        )

    @staticmethod
    def _ensure_resource_exists_cursor(cursor: Any, resource_id: str) -> None:
        cursor.execute(
            """
            INSERT IGNORE INTO resources (id, name, resource_type, capacity)
            VALUES (%s, %s, 'external', 1)
            """,
            (resource_id, resource_id),
        )

    def _insert_petri_structure(
        self,
        cursor: Any,
        process_id: int,
        model: PetriNet,
    ) -> None:
        # 1. Upsert de recursos declarados y garantía de FK para emisor/receptor en transiciones
        for res in model.resources.values():
            self._upsert_resource_cursor(cursor, res)
        for t in model.transitions.values():
            if t.sender_resource and t.sender_resource not in model.resources:
                self._ensure_resource_exists_cursor(cursor, t.sender_resource)
            if t.receiver_resource and t.receiver_resource not in model.resources:
                self._ensure_resource_exists_cursor(cursor, t.receiver_resource)

        # 2. Inserción de lugares normalizados en `places`
        place_db_ids: dict[str, int] = {}
        for p in model.places.values():
            cursor.execute(
                """
                INSERT INTO places (
                    process_id, place_key, name, place_type, initial_tokens, is_final
                )
                VALUES (%s, %s, %s, %s, %s, %s)
                """,
                (process_id, p.id, p.name, p.place_type, p.initial_tokens, p.is_final),
            )
            place_db_ids[p.id] = int(cursor.lastrowid)

        # 3. Inserción de transiciones y arcos estrictamente dispersos (weight > 0) en `sparse_arcs`
        for t in model.transitions.values():
            cursor.execute(
                """
                INSERT INTO transitions (
                    process_id, transition_key, name, trigger_event,
                    sender_resource, receiver_resource, nominal_duration,
                    is_controllable, target_process_trigger
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    process_id,
                    t.id,
                    t.name,
                    t.trigger,
                    t.sender_resource,
                    t.receiver_resource,
                    t.nominal_duration,
                    t.is_controllable,
                    t.target_process_trigger,
                ),
            )
            trans_db_id = int(cursor.lastrowid)

            for p_key, weight in t.pre.items():
                if weight > 0:
                    cursor.execute(
                        """
                        INSERT INTO sparse_arcs (
                            process_id, transition_id, place_id, direction, weight
                        )
                        VALUES (%s, %s, %s, 'PRE', %s)
                        """,
                        (process_id, trans_db_id, place_db_ids[p_key], weight),
                    )

            for p_key, weight in t.post.items():
                if weight > 0:
                    cursor.execute(
                        """
                        INSERT INTO sparse_arcs (
                            process_id, transition_id, place_id, direction, weight
                        )
                        VALUES (%s, %s, %s, 'POST', %s)
                        """,
                        (process_id, trans_db_id, place_db_ids[p_key], weight),
                    )

    @staticmethod
    def _insert_dfa_structure(cursor: Any, process_id: int, model: DFA) -> None:
        for (src, ev), dst in model.transitions.items():
            is_ctrl = ev in model.controllable_events
            cursor.execute(
                """
                INSERT INTO automata_transitions (
                    process_id, from_state, event_symbol, to_state,
                    stack_top, push_symbols_json, is_controllable
                )
                VALUES (%s, %s, %s, %s, NULL, NULL, %s)
                """,
                (process_id, src, ev, dst, is_ctrl),
            )

    @staticmethod
    def _insert_pda_structure(cursor: Any, process_id: int, model: PDA) -> None:
        for (src, ev, top), (dst, push_seq) in model.transitions.items():
            is_ctrl = ev in model.controllable_events
            cursor.execute(
                """
                INSERT INTO automata_transitions (
                    process_id, from_state, event_symbol, to_state,
                    stack_top, push_symbols_json, is_controllable
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                (process_id, src, ev, dst, top, json.dumps(list(push_seq)), is_ctrl),
            )

    @staticmethod
    def _reconstruct_automaton(
        *,
        formalism: str,
        model_id: str,
        name: str,
        version: str,
        description: str,
        meta: Mapping[str, Any],
        trans_rows: list[dict[str, Any]],
    ) -> DFA | PDA:
        states = list(meta.get("states", []))
        alphabet = list(meta.get("alphabet", []))
        initial_state = str(meta["initial_state"])
        final_states = list(meta.get("final_states", []))
        ctrl_events = meta.get("controllable_events")

        if formalism == "DFA":
            dfa_rules = [
                {
                    "from": str(r["from_state"]),
                    "event": str(r["event_symbol"]),
                    "to": str(r["to_state"]),
                }
                for r in trans_rows
            ]
            return DFA(
                id=model_id,
                name=name,
                states=states,
                alphabet=alphabet,
                transitions=dfa_rules,
                initial_state=initial_state,
                final_states=final_states,
                controllable_events=ctrl_events,
                version=version,
                description=description,
            )

        pda_rules: list[dict[str, Any]] = []
        for r in trans_rows:
            raw_push = r["push_symbols_json"]
            push_list = (
                json.loads(raw_push)
                if isinstance(raw_push, str)
                else list(raw_push or [])
            )
            pda_rules.append(
                {
                    "from": str(r["from_state"]),
                    "event": str(r["event_symbol"]),
                    "stack_top": str(r["stack_top"]),
                    "to": str(r["to_state"]),
                    "push": push_list,
                }
            )
        return PDA(
            id=model_id,
            name=name,
            states=states,
            alphabet=alphabet,
            stack_alphabet=list(meta.get("stack_alphabet", [])),
            transitions=pda_rules,
            initial_state=initial_state,
            initial_stack_symbol=str(meta["initial_stack_symbol"]),
            final_states=final_states,
            controllable_events=ctrl_events,
            version=version,
            description=description,
        )

    @staticmethod
    def _reconstruct_petri_net(
        *,
        cursor: Any,
        process_id: int,
        formalism: str,
        model_id: str,
        name: str,
        version: str,
        description: str,
        meta: Mapping[str, Any],
    ) -> PetriNet:
        cursor.execute(
            """
            SELECT id, place_key, name, place_type, initial_tokens, is_final
            FROM places
            WHERE process_id = %s
            ORDER BY id ASC
            """,
            (process_id,),
        )
        place_rows = cursor.fetchall()

        cursor.execute(
            """
            SELECT id, transition_key, name, trigger_event, sender_resource,
                   receiver_resource, nominal_duration, is_controllable,
                   target_process_trigger
            FROM transitions
            WHERE process_id = %s
            ORDER BY id ASC
            """,
            (process_id,),
        )
        trans_rows = cursor.fetchall()

        cursor.execute(
            """
            SELECT transition_id, place_id, direction, weight
            FROM sparse_arcs
            WHERE process_id = %s
            ORDER BY id ASC
            """,
            (process_id,),
        )
        arc_rows = cursor.fetchall()

        place_id_to_key = {int(r["id"]): str(r["place_key"]) for r in place_rows}
        pre_by_tid: dict[int, dict[str, int]] = {int(r["id"]): {} for r in trans_rows}
        post_by_tid: dict[int, dict[str, int]] = {int(r["id"]): {} for r in trans_rows}

        for arc in arc_rows:
            t_db_id = int(arc["transition_id"])
            p_key = place_id_to_key[int(arc["place_id"])]
            w = int(arc["weight"])
            if arc["direction"] == "PRE":
                pre_by_tid[t_db_id][p_key] = w
            else:
                post_by_tid[t_db_id][p_key] = w

        # Reconstruye los objetos `Resource` referenciados por la red o sus transiciones
        ref_res_ids: set[str] = set(meta.get("resource_ids", []))
        for tr in trans_rows:
            if tr["sender_resource"]:
                ref_res_ids.add(str(tr["sender_resource"]))
            if tr["receiver_resource"]:
                ref_res_ids.add(str(tr["receiver_resource"]))

        resources: list[Resource] = []
        if ref_res_ids:
            placeholders = ", ".join(["%s"] * len(ref_res_ids))
            cursor.execute(
                f"SELECT id, name, resource_type, capacity FROM resources WHERE id IN ({placeholders})",
                tuple(sorted(ref_res_ids)),
            )
            for rr in cursor.fetchall():
                resources.append(
                    Resource(
                        id=str(rr["id"]),
                        name=str(rr["name"]),
                        resource_type=str(rr["resource_type"]),
                        capacity=int(rr["capacity"]),
                    )
                )

        constraints = [
            GMECConstraint.from_dict(c) for c in meta.get("constraints", [])
        ]
        synthesized_monitor_ids = {c.id for c in constraints} if formalism == "SCT_PETRI" else set()

        places: list[Place] = []
        for pr in place_rows:
            p_key = str(pr["place_key"])
            if p_key in synthesized_monitor_ids:
                continue
            places.append(
                Place(
                    id=p_key,
                    name=str(pr["name"]),
                    place_type=pr["place_type"],
                    initial_tokens=int(pr["initial_tokens"]),
                    is_final=bool(pr["is_final"]),
                )
            )

        transitions: list[Transition] = []
        for tr in trans_rows:
            t_db_id = int(tr["id"])
            pre_map = {
                k: v for k, v in pre_by_tid[t_db_id].items() if k not in synthesized_monitor_ids
            }
            post_map = {
                k: v for k, v in post_by_tid[t_db_id].items() if k not in synthesized_monitor_ids
            }
            transitions.append(
                Transition(
                    id=str(tr["transition_key"]),
                    name=str(tr["name"]),
                    trigger=str(tr["trigger_event"]),
                    pre=pre_map,
                    post=post_map,
                    sender_resource=tr["sender_resource"],
                    receiver_resource=tr["receiver_resource"],
                    nominal_duration=float(tr["nominal_duration"]),
                    is_controllable=bool(tr["is_controllable"]),
                    target_process_trigger=tr["target_process_trigger"],
                )
            )

        final_marking = meta.get("final_marking") or None

        if formalism == "SCT_PETRI":
            return SupervisedPetriNet(
                id=model_id,
                name=name,
                places=places,
                transitions=transitions,
                constraints=constraints,
                resources=resources,
                final_marking=final_marking,
                version=version,
                description=description,
            )

        return PetriNet(
            id=model_id,
            name=name,
            places=places,
            transitions=transitions,
            resources=resources,
            final_marking=final_marking,
            version=version,
            description=description,
        )

    @staticmethod
    def _normalize_timestamp(ts: Any) -> datetime:
        if isinstance(ts, datetime):
            return ts if ts.tzinfo is not None else ts.replace(tzinfo=timezone.utc)
        if isinstance(ts, str) and ts:
            parsed = datetime.fromisoformat(ts)
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc)
