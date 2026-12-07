"""
Normalized MySQL 8.0 persistence layer for the Unified Formal Workflow Engine.

Uses pure `mysql-connector-python` with zero ORM dependencies.
"""

from unified_engine.persistence.database import SCHEMA_DDL, get_db_connection, init_db
from unified_engine.persistence.repository import WorkflowRepository

__all__ = [
    "SCHEMA_DDL",
    "WorkflowRepository",
    "get_db_connection",
    "init_db",
]
