"""
Capa de persistencia relacional normalizada sobre MySQL 8.0.

Emplea exclusivamente `mysql-connector-python` puro sin ningún ORM.
"""

from unified_engine.persistence.database import SCHEMA_DDL, get_db_connection, init_db
from unified_engine.persistence.repository import WorkflowRepository

__all__ = [
    "SCHEMA_DDL",
    "WorkflowRepository",
    "get_db_connection",
    "init_db",
]
