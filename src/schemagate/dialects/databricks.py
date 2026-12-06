# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Databricks: which listed objects are streaming tables and materialized views.

``SHOW TABLES`` returns a streaming table as a plain table, so the model was shown ``TABLE orders_live``
with nothing to say its rows arrive continuously. Unity Catalog's ``information_schema.tables`` records
the kind (``STREAMING_TABLE``, ``MATERIALIZED_VIEW``); one query per schema reads it. Measured on a Free
Edition workspace: a streaming table, a materialized view, a view, a Delta table and a managed Iceberg
table in one schema. The pipeline's own backing tables (``__materialization_*``, ``event_log_*``) are in
``information_schema`` but not in ``SHOW TABLES``, so they were never in the catalog and are not added.
"""
from __future__ import annotations

from typing import Dict, Optional

from . import OBJECT_KINDS

_KINDS = {"STREAMING_TABLE": "STREAMING TABLE", "MATERIALIZED_VIEW": "MATERIALIZED VIEW"}


def _object_kinds(engine, schema: Optional[str]) -> Dict[str, str]:
    from sqlalchemy import text

    with engine.connect() as conn:
        if schema is None:
            schema = conn.exec_driver_sql("SELECT current_schema()").scalar()
        rows = conn.execute(text(
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_schema = :s AND table_type IN ('STREAMING_TABLE', 'MATERIALIZED_VIEW')"),
            {"s": schema}).fetchall()
    return {name: _KINDS[kind] for name, kind in rows if kind in _KINDS}


OBJECT_KINDS["databricks"] = _object_kinds
