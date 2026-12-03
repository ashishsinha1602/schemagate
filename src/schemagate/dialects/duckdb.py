# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""DuckDB (duckdb-engine).

duckdb-engine lists schemas with their catalog, ``<database>.main``, plus the engine's own ``system`` and
``temp`` catalogs. And on SQLAlchemy 2.1 it inherits PostgreSQL's column query, which joins
``pg_catalog.pg_collation`` -- a table DuckDB does not have -- so every column read fails and a reflected
DuckDB database came back empty. The standard ``information_schema`` views answer instead (see
``schemagate.dialects.ansi_columns``), keyed by catalog and schema.
"""
from __future__ import annotations

from . import INTERNAL_SCHEMA

#: the engine's own catalogs: functions and settings, never the user's tables
_ENGINE_CATALOGS = {"system", "temp"}
_ENGINE_SCHEMAS = {"information_schema", "pg_catalog"}


def split(schema: str):
    """``("db", "main")`` for ``"db.main"``; ``(None, schema)`` for a bare name."""
    if schema and "." in schema:
        catalog, _, name = schema.partition(".")
        return catalog, name
    return None, schema


def looks_internal(schema: str) -> bool:
    catalog, name = split(schema)
    return (catalog or "").lower() in _ENGINE_CATALOGS or (name or "").lower() in _ENGINE_SCHEMAS


INTERNAL_SCHEMA["duckdb"] = looks_internal
