# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Snowflake: which listed tables are dynamic tables.

A dynamic table is Snowflake's continuously refreshed table (a query plus a target lag), and the table list
returns it as a plain table, so the model was shown ``TABLE orders_per_minute``. ``information_schema.tables``
flags it (``is_dynamic = 'YES'``); one query per schema reads it. Measured on a Standard-edition account with
a table, a view, a dynamic table, a Snowflake-managed Iceberg table and an external table over a public S3
stage, read by a role with SELECT only: the dynamic table is relabelled; the Iceberg and external tables were
already listed as tables and stay so (they are queried the same way). Materialized views need Enterprise
edition; where they exist the dialect's own materialized-view call covers them.
"""
from __future__ import annotations

from typing import Dict, Optional

from . import OBJECT_KINDS


def _object_kinds(engine, schema: Optional[str]) -> Dict[str, str]:
    from sqlalchemy import text

    dialect = engine.dialect
    with engine.connect() as conn:
        if schema is None:
            schema = conn.exec_driver_sql("SELECT CURRENT_SCHEMA()").scalar()
            if schema is None:
                return {}
        else:
            schema = dialect.denormalize_name(schema.split(".")[-1])
        rows = conn.execute(text(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = :s AND is_dynamic = 'YES'"),
            {"s": schema}).fetchall()
    return {dialect.normalize_name(name): "DYNAMIC TABLE" for (name,) in rows}


OBJECT_KINDS["snowflake"] = _object_kinds
