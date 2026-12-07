"""
Normalized MySQL 8.0 schema and connection management (no ORM).

Inverts the traditional automaton-first schema into a business-process-centric
relational ontology:
  - `resources`            : Reusable plant/organizational resources.
  - `process_definitions`  : Master business process headers and verification metadata.
  - `places`               : Petri Net places (process, resource, or SCT monitor).
  - `transitions`          : Petri Net transitions with holonic resource handoffs.
  - `sparse_arcs`          : Strictly non-zero PRE/POST arcs (never dense matrices).
  - `automata_transitions` : Chomsky Type-3 (DFA) and Type-2 (PDA) transition rules.
  - `orders`               : Live workflow instances storing ONLY active markings (> 0).
  - `order_history_deltas` : Immutable event trace storing ONLY incremental deltas.
"""

from __future__ import annotations

from contextlib import closing
import os
from typing import Any
import mysql.connector


def get_db_connection(
    *,
    host: str | None = None,
    port: int | None = None,
    user: str | None = None,
    password: str | None = None,
    database: str | None = None,
) -> Any:
    """
    Opens a pure `mysql-connector-python` connection synchronized to UTC.

    Reads `WORKFLOW_DB_HOST`, `WORKFLOW_DB_PORT`, `WORKFLOW_DB_USER`,
    `WORKFLOW_DB_PASSWORD`, and `WORKFLOW_DB_NAME` via `os.getenv(...)`.
    Defaults target local host execution (`localhost:3307`), while inside Docker
    Compose the container environment variables (`engine_db:3306`) are strictly honored.
    """
    resolved_host = host or os.getenv("WORKFLOW_DB_HOST", "localhost")
    resolved_port = int(port or os.getenv("WORKFLOW_DB_PORT", "3307"))
    resolved_user = user or os.getenv("WORKFLOW_DB_USER", "engine_user")
    resolved_pass = (
        password
        if password is not None
        else os.getenv("WORKFLOW_DB_PASSWORD", "engine_password")
    )
    resolved_db = database or os.getenv("WORKFLOW_DB_NAME", "workflow_engine")

    conn = mysql.connector.connect(
        host=resolved_host,
        port=resolved_port,
        user=resolved_user,
        password=resolved_pass,
        database=resolved_db,
    )
    with closing(conn.cursor()) as cursor:
        cursor.execute("SET time_zone = '+00:00'")
    return conn


SCHEMA_DDL: tuple[str, ...] = (
    # 1. Holonic Resources catalog
    """
    CREATE TABLE IF NOT EXISTS resources (
        id VARCHAR(100) PRIMARY KEY,
        name VARCHAR(200) NOT NULL,
        resource_type VARCHAR(50) NOT NULL DEFAULT 'equipment',
        capacity INT NOT NULL DEFAULT 1,
        CONSTRAINT chk_resource_capacity CHECK (capacity >= 1)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # 2. Master Business Process Definitions
    """
    CREATE TABLE IF NOT EXISTS process_definitions (
        id INT AUTO_INCREMENT PRIMARY KEY,
        name VARCHAR(150) NOT NULL,
        formalism_type ENUM('DFA', 'PDA', 'PETRI', 'SCT_PETRI') NOT NULL,
        version VARCHAR(32) NOT NULL DEFAULT '1.0',
        description TEXT,
        is_sound BOOLEAN NOT NULL DEFAULT TRUE,
        nominal_lead_time DOUBLE DEFAULT NULL,
        metadata_json JSON DEFAULT NULL,
        created_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
        UNIQUE KEY uq_process_name_version (name, version)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # 3. Petri Net Places (P = P_proc U P_res U P_mon)
    """
    CREATE TABLE IF NOT EXISTS places (
        id INT AUTO_INCREMENT PRIMARY KEY,
        process_id INT NOT NULL,
        place_key VARCHAR(100) NOT NULL,
        name VARCHAR(200) NOT NULL,
        place_type ENUM('process', 'resource', 'monitor') NOT NULL DEFAULT 'process',
        initial_tokens INT NOT NULL DEFAULT 0,
        is_final BOOLEAN NOT NULL DEFAULT FALSE,
        UNIQUE KEY uq_process_place (process_id, place_key),
        CONSTRAINT chk_place_tokens CHECK (initial_tokens >= 0),
        CONSTRAINT fk_places_process
            FOREIGN KEY (process_id) REFERENCES process_definitions(id)
            ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # 4. Petri Net Transitions (T) with Holonic Resource Handoffs & Inter-Process Triggers
    """
    CREATE TABLE IF NOT EXISTS transitions (
        id INT AUTO_INCREMENT PRIMARY KEY,
        process_id INT NOT NULL,
        transition_key VARCHAR(100) NOT NULL,
        name VARCHAR(200) NOT NULL,
        trigger_event VARCHAR(150) NOT NULL,
        sender_resource VARCHAR(100) DEFAULT NULL,
        receiver_resource VARCHAR(100) DEFAULT NULL,
        nominal_duration DOUBLE NOT NULL DEFAULT 0.0,
        is_controllable BOOLEAN NOT NULL DEFAULT TRUE,
        target_process_trigger VARCHAR(150) DEFAULT NULL,
        UNIQUE KEY uq_process_transition (process_id, transition_key),
        CONSTRAINT chk_transition_duration CHECK (nominal_duration >= 0.0),
        CONSTRAINT fk_transitions_process
            FOREIGN KEY (process_id) REFERENCES process_definitions(id)
            ON DELETE CASCADE,
        CONSTRAINT fk_transitions_sender
            FOREIGN KEY (sender_resource) REFERENCES resources(id)
            ON UPDATE CASCADE ON DELETE SET NULL,
        CONSTRAINT fk_transitions_receiver
            FOREIGN KEY (receiver_resource) REFERENCES resources(id)
            ON UPDATE CASCADE ON DELETE SET NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # 5. Strictly Sparse Non-Zero Arcs (PRE = C-, POST = C+; weight > 0)
    """
    CREATE TABLE IF NOT EXISTS sparse_arcs (
        id INT AUTO_INCREMENT PRIMARY KEY,
        process_id INT NOT NULL,
        transition_id INT NOT NULL,
        place_id INT NOT NULL,
        direction ENUM('PRE', 'POST') NOT NULL,
        weight INT NOT NULL,
        UNIQUE KEY uq_sparse_arc (transition_id, place_id, direction),
        CONSTRAINT chk_arc_weight_positive CHECK (weight > 0),
        CONSTRAINT fk_arcs_process
            FOREIGN KEY (process_id) REFERENCES process_definitions(id)
            ON DELETE CASCADE,
        CONSTRAINT fk_arcs_transition
            FOREIGN KEY (transition_id) REFERENCES transitions(id)
            ON DELETE CASCADE,
        CONSTRAINT fk_arcs_place
            FOREIGN KEY (place_id) REFERENCES places(id)
            ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # 6. Chomsky Type-3 (DFA) and Type-2 (PDA) State/Stack Transition Rules
    """
    CREATE TABLE IF NOT EXISTS automata_transitions (
        id INT AUTO_INCREMENT PRIMARY KEY,
        process_id INT NOT NULL,
        from_state VARCHAR(100) NOT NULL,
        event_symbol VARCHAR(150) NOT NULL,
        to_state VARCHAR(100) NOT NULL,
        stack_top VARCHAR(100) DEFAULT NULL,
        push_symbols_json JSON DEFAULT NULL,
        is_controllable BOOLEAN NOT NULL DEFAULT TRUE,
        INDEX idx_automata_trans_process (process_id),
        CONSTRAINT fk_automata_trans_process
            FOREIGN KEY (process_id) REFERENCES process_definitions(id)
            ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # 7. Runtime Process Orders (stores ONLY active places > 0 for Petri Nets)
    """
    CREATE TABLE IF NOT EXISTS orders (
        id INT AUTO_INCREMENT PRIMARY KEY,
        process_id INT NOT NULL,
        parent_order_id INT DEFAULT NULL,
        current_config_json JSON NOT NULL,
        status ENUM('ACTIVE', 'COMPLETED', 'BLOCKED', 'CANCELLED') NOT NULL DEFAULT 'ACTIVE',
        created_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
        updated_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
        INDEX idx_orders_process (process_id),
        INDEX idx_orders_parent (parent_order_id),
        CONSTRAINT fk_orders_process
            FOREIGN KEY (process_id) REFERENCES process_definitions(id)
            ON DELETE RESTRICT,
        CONSTRAINT fk_orders_parent
            FOREIGN KEY (parent_order_id) REFERENCES orders(id)
            ON DELETE SET NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    # 8. Immutable Incremental Event Deltas (stores ONLY what changed per firing)
    """
    CREATE TABLE IF NOT EXISTS order_history_deltas (
        id INT AUTO_INCREMENT PRIMARY KEY,
        order_id INT NOT NULL,
        symbol VARCHAR(150) NOT NULL,
        transition_key VARCHAR(100) DEFAULT NULL,
        delta_json JSON NOT NULL,
        sender_resource VARCHAR(100) DEFAULT NULL,
        receiver_resource VARCHAR(100) DEFAULT NULL,
        created_at TIMESTAMP(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
        INDEX idx_deltas_order (order_id),
        CONSTRAINT fk_deltas_order
            FOREIGN KEY (order_id) REFERENCES orders(id)
            ON DELETE CASCADE,
        CONSTRAINT fk_deltas_sender
            FOREIGN KEY (sender_resource) REFERENCES resources(id)
            ON UPDATE CASCADE ON DELETE SET NULL,
        CONSTRAINT fk_deltas_receiver
            FOREIGN KEY (receiver_resource) REFERENCES resources(id)
            ON UPDATE CASCADE ON DELETE SET NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)


def init_db(conn: Any | None = None) -> None:
    """Creates all normalized relational workflow tables if they do not exist."""
    owns_conn = conn is None
    active_conn = conn if conn is not None else get_db_connection()
    try:
        with closing(active_conn.cursor()) as cursor:
            for ddl in SCHEMA_DDL:
                cursor.execute(ddl)
        active_conn.commit()
    finally:
        if owns_conn:
            active_conn.close()
