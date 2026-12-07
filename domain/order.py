"""
Entidad de instancia de ejecución (`Order`) y registro incremental de traza (`HistoryDelta`).

Implementa las capas ontológicas de Instancia e Historia en Python puro:
  - `Order` mantiene la configuración viva (`current_config`), el vínculo jerárquico
    con órdenes padre (`parent_order_id`), el estado del ciclo de vida y el historial de deltas.
  - Para Redes de Petri, `current_config` es estrictamente disperso: conserva únicamente
    los lugares activos con conteo de fichas > 0.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from unified_engine.domain.models import (
    EvaluationResult,
    PetriNet,
    WorkflowDomainError,
    WorkflowModel,
)


class OrderStatus(StrEnum):
    """Estados posibles del ciclo de vida de una orden de ejecución."""

    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


class OrderClosedError(WorkflowDomainError):
    """Se lanza al intentar disparar un evento sobre una orden que ya no está activa."""


@dataclass(frozen=True)
class HistoryDelta:
    """
    Registro inmutable de un paso discreto en la historia de una orden.

    Almacena únicamente el cambio incremental (`delta`), los recursos emisor/receptor
    involucrados y la marca temporal UTC, evitando duplicar el estado completo en cada evento.
    """

    symbol: str
    delta: dict[str, Any]
    sender: str | None = None
    receiver: str | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        if not self.symbol:
            raise WorkflowDomainError("HistoryDelta 'symbol' cannot be empty.")
        object.__setattr__(self, "delta", dict(self.delta))

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "delta": dict(self.delta),
            "sender": self.sender,
            "receiver": self.receiver,
            "timestamp": self.timestamp.isoformat(),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HistoryDelta:
        raw_ts = data.get("timestamp")
        if isinstance(raw_ts, datetime):
            ts = raw_ts
        elif isinstance(raw_ts, str) and raw_ts:
            ts = datetime.fromisoformat(raw_ts)
        else:
            ts = datetime.now(timezone.utc)

        return cls(
            symbol=str(data["symbol"]),
            delta=dict(data.get("delta") or {}),
            sender=data.get("sender"),
            receiver=data.get("receiver"),
            timestamp=ts,
        )


@dataclass
class Order:
    """
    Instancia de ejecución (Orden Holónica) desacoplada de su modelo formal `WorkflowModel`.

    Invariante de dispersión: cuando representa una Red de Petri (mapa lugar -> fichas),
    `current_config` almacena exclusivamente los lugares activos con fichas > 0.
    """

    id: str | int
    process_model_id: str | int
    parent_order_id: str | int | None = None
    current_config: dict[str, Any] = field(default_factory=dict)
    status: OrderStatus | str = OrderStatus.ACTIVE
    history: list[HistoryDelta] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.id is None or str(self.id) == "":
            raise WorkflowDomainError("Order 'id' cannot be empty.")
        if self.process_model_id is None or str(self.process_model_id) == "":
            raise WorkflowDomainError("Order 'process_model_id' cannot be empty.")

        self.status = OrderStatus(str(self.status))
        self.current_config = self._sanitize_config(self.current_config)
        self.history = list(self.history)

    @staticmethod
    def _sanitize_config(config: Mapping[str, Any]) -> dict[str, Any]:
        """
        Preserva configuraciones de DFA/PDA (`state` y `stack`) y aplica el invariante
        de dispersión estricta (`tokens > 0`) sobre marcados de Redes de Petri.
        """
        if not config:
            return {}
        if "state" in config:
            sanitized = {"state": str(config["state"])}
            if "stack" in config and config["stack"] is not None:
                sanitized["stack"] = [str(sym) for sym in config["stack"]]
            return sanitized

        sparse_marking: dict[str, int] = {}
        for p_id, raw_tokens in config.items():
            tokens = int(raw_tokens)
            if tokens < 0:
                raise WorkflowDomainError(
                    f"Order marking cannot hold negative tokens for place '{p_id}' ({tokens})."
                )
            if tokens > 0:
                sparse_marking[str(p_id)] = tokens
        return sparse_marking

    @classmethod
    def spawn(
        cls,
        order_id: str | int,
        model: WorkflowModel,
        parent_order_id: str | int | None = None,
        process_model_id: str | int | None = None,
    ) -> Order:
        """Crea una nueva `Order` en estado `ACTIVE` inicializada con `model.get_initial_config()`."""
        return cls(
            id=order_id,
            process_model_id=process_model_id if process_model_id is not None else model.id,
            parent_order_id=parent_order_id,
            current_config=model.get_initial_config(),
            status=OrderStatus.ACTIVE,
        )

    def apply_event(
        self,
        model: WorkflowModel,
        action: str,
        *,
        sender: str | None = None,
        receiver: str | None = None,
        timestamp: datetime | None = None,
    ) -> EvaluationResult:
        """
        Evalúa `action` mediante `model`, actualiza `current_config` de forma dispersa,
        añade el registro incremental `HistoryDelta`, actualiza `status` (aceptación/deadlock)
        y retorna el `EvaluationResult`.
        """
        if self.status != OrderStatus.ACTIVE:
            raise OrderClosedError(
                f"Cannot apply action '{action}' to Order '{self.id}' with status '{self.status}'."
            )

        result = model.evaluate(self.current_config, action)
        self.current_config = self._sanitize_config(result.next_config)

        delta_record = HistoryDelta(
            symbol=result.symbol,
            delta=result.delta,
            sender=sender if sender is not None else result.sender_resource,
            receiver=receiver if receiver is not None else result.receiver_resource,
            timestamp=timestamp or datetime.now(timezone.utc),
        )
        self.history.append(delta_record)

        accepted = model.is_accepted(self.current_config)
        has_enabled = len(model.get_enabled_actions(self.current_config)) > 0

        if accepted and not has_enabled:
            self.status = OrderStatus.COMPLETED
        elif isinstance(model, PetriNet) and model.is_deadlock(self.current_config):
            self.status = OrderStatus.BLOCKED

        return result

    def complete_if_accepted(self, model: WorkflowModel) -> bool:
        """Marca una orden activa como `COMPLETED` si su configuración actual es aceptada por `model`."""
        if self.status == OrderStatus.ACTIVE and model.is_accepted(self.current_config):
            self.status = OrderStatus.COMPLETED
            return True
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "process_model_id": self.process_model_id,
            "parent_order_id": self.parent_order_id,
            "current_config": dict(self.current_config),
            "status": str(self.status),
            "history": [entry.to_dict() for entry in self.history],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Order:
        return cls(
            id=data["id"],
            process_model_id=data["process_model_id"],
            parent_order_id=data.get("parent_order_id"),
            current_config=dict(data.get("current_config") or {}),
            status=OrderStatus(str(data.get("status", OrderStatus.ACTIVE))),
            history=[HistoryDelta.from_dict(item) for item in data.get("history", [])],
        )
