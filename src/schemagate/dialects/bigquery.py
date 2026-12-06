# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""BigQuery: which listed objects are materialized views.

The BigQuery dialect returns a materialized view from ``get_view_names`` and returns nothing from
``get_materialized_view_names``, so the model was shown ``VIEW orders_per_minute``. The dataset's
``INFORMATION_SCHEMA.TABLES`` records the kind (``MATERIALIZED VIEW``); one query per dataset reads it.
Measured on a dataset with a table, a view, a materialized view and an external table over a public
CSV: the materialized view is relabelled and nothing is added or dropped. External tables stay ``TABLE``
(they are queried the same way), as Iceberg tables do on Databricks and Snowflake.
"""
from __future__ import annotations

import re
from typing import Dict, Optional

from . import OBJECT_KINDS

_KINDS = {"MATERIALIZED VIEW": "MATERIALIZED VIEW"}
_NAME = re.compile(r"^[A-Za-z0-9_\-.]+$")


def _object_kinds(engine, schema: Optional[str]) -> Dict[str, str]:
    from sqlalchemy import text

    project = engine.url.host
    dataset = schema or engine.url.database
    if not dataset:
        return {}
    if "." in dataset:                                  # "project.dataset"
        project, dataset = dataset.rsplit(".", 1)
    if not (_NAME.match(dataset) and (project is None or _NAME.match(project))):
        return {}
    where = f"`{project}.{dataset}`" if project else f"`{dataset}`"
    with engine.connect() as conn:
        rows = conn.execute(text(
            f"SELECT table_name, table_type FROM {where}.INFORMATION_SCHEMA.TABLES "
            "WHERE table_type = 'MATERIALIZED VIEW'")).fetchall()
    out: Dict[str, str] = {}
    for name, kind in rows:
        if kind in _KINDS:
            # The dialect names a table bare when the URL fixes the dataset, "dataset.table" otherwise.
            out[name] = out[f"{dataset}.{name}"] = _KINDS[kind]
    return out


OBJECT_KINDS["bigquery"] = _object_kinds
