"""
Runtime workflow instance (`Order`) and immutable trace step (`HistoryDelta`).

Implements the Instance and History ontological layers in pure Python:
  - `Order` holds live execution state (`current_config`), hierarchical parent
    linkage (`parent_order_id`), lifecycle `status`, and an ordered delta log.
  - For Petri Nets, `current_config` is strictly sparse: it stores ONLY active
    places with token count > 0.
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
    """Lifecycle states of a workflow execution order."""

    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    BLOCKED = "BLOCKED"
    CANCELLED = "CANCELLED"


class OrderClosedError(WorkflowDomainError):
    """Raised when attempting to dispatch an event on a non-active Order."""


@dataclass(frozen=True)
class HistoryDelta:
    """
    Immutable discrete trace record capturing the incremental state delta,
    participating sender/receiver resources, and execution timestamp.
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
    Runtime execution instance (Holonic Product/Process Order) bound to a `WorkflowModel`.

    Invariant: For Petri Net configurations (integer-valued place maps),
    `current_config` stores ONLY active places with tokens > 0.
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
        Preserves DFA/PDA configurations (`state` / `stack`) while enforcing
        strict sparsity (`tokens > 0`) on Petri Net marking dictionaries.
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
        """Spawns a fresh `ACTIVE` Order initialized at `model.get_initial_config()`."""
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
        Evaluates `action` against `model`, updates `current_config` sparsely,
        appends a `HistoryDelta`, updates `status`, and returns `EvaluationResult`.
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
        """Marks an active Order as COMPLETED if its current configuration is accepted."""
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
