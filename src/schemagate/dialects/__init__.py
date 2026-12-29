# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Per-dialect refinements to reflection.

``schemagate.introspect`` is deliberately free of vendor SQL: the Inspector
does the work and anything SQLAlchemy supports is supported. A handful of
things the Inspector cannot know are worth a dictionary query on specific
engines -- which schemas the vendor itself installs, the real name of a
column type SQLAlchemy has no class for. Those live here, one module per
dialect, and are looked up by ``engine.dialect.name``. No hook, no query.
"""
from __future__ import annotations

from typing import Callable, Dict, List, Optional, Set

#: dialect name -> callable(engine) -> schema names to leave out
MAINTAINED_SCHEMAS: Dict[str, Callable] = {}
#: dialect name -> callable(engine, schema, table, columns) -> None (in place)
FILL_UNKNOWN_TYPES: Dict[str, Callable] = {}
#: dialect name -> callable(schema name) -> bool
INTERNAL_SCHEMA: Dict[str, Callable] = {}
#: dialect name -> callable(engine) -> {(schema, object name)} to leave out
MAINTAINED_OBJECTS: Dict[str, Callable] = {}
#: dialect name -> callable(engine) -> {(schema, partition): [(schema, table) it is part of and the login can
#: read]}. Only for engines that list each partition as a table of its own. Oracle, MySQL, SQL Server and the
#: warehouses keep partitions out of their table lists, so they need no hook.
PARTITIONS: Dict[str, Callable] = {}
#: Dialects whose column types are shown as the dialect itself spells them, not as SQLAlchemy's generic
#: name. The Databricks dialect reflects TIMESTAMP and STRING into classes whose plain ``str()`` is
#: ``DATETIME`` and ``VARCHAR`` -- neither is a Databricks type, so a model shown them could write a
#: cast the warehouse rejects. Compiled against the dialect they come out as ``TIMESTAMP`` and ``STRING``.
#: BigQuery likewise: ``VARCHAR`` becomes ``STRING`` (and ``INT64``, ``FLOAT64``, ``BOOL``, ``BYTES``).
#: Opt-in per dialect because compiling changes the text for every column, and so the description cache.
NATIVE_TYPE_NAMES: Set[str] = {"databricks", "bigquery"}
#: dialect name -> callable(engine, schema) -> {object name: kind} for objects the table and view lists
#: cannot tell apart, such as a Databricks streaming table (listed as a plain table). Only relabels:
#: an object the lists did not return is never added here.
OBJECT_KINDS: Dict[str, Callable] = {}
#: dialect name -> callable(engine) -> the schemas holding at least one table or view the login can see.
#: Lets reflection skip the empty ones without asking each in turn.
POPULATED_SCHEMAS: Dict[str, Callable] = {}
#: Dialects reflected over one connection instead of one checkout per query. A checkout from a pooled engine
#: adds a ping and a rollback, so every dictionary query cost three round trips. Opt-in per dialect: on
#: PostgreSQL a refused query aborts the transaction, and everything after it on that connection fails too.
ONE_CONNECTION: Set[str] = {"oracle"}


def object_kinds(engine, schema: Optional[str]) -> Dict[str, str]:
    """``{name: kind}`` from the dialect's hook, or ``{}`` -- never raises."""
    hook = OBJECT_KINDS.get(engine.dialect.name)
    if hook is None:
        return {}
    try:
        return dict(hook(engine, schema) or {})
    except Exception:                                    # noqa: BLE001 -- a label is an enrichment
        return {}


def is_internal_schema(engine, schema: Optional[str]) -> bool:
    """Is this schema the platform's rather than the user's?

    Strictly per-dialect. A shared list is a trap: ``PUBLIC`` is a pseudo-schema
    on Oracle and the default user schema on PostgreSQL, so one engine's tidy-up
    is another's empty catalog.
    """
    if not schema:
        return False
    hook = INTERNAL_SCHEMA.get(engine.dialect.name)
    if hook is None:
        return False
    try:
        return bool(hook(schema))
    except Exception:
        return False


def vendor_maintained(engine) -> Set[str]:
    hook = MAINTAINED_SCHEMAS.get(engine.dialect.name)
    if hook is None:
        return set()
    try:
        return set(hook(engine))
    except Exception:
        # over-inclusive beats a silently missing table
        return set()


def populated_schemas(engine) -> Optional[Set[str]]:
    """Schemas with something to reflect, or ``None`` when that is not known.

    ``None`` and an empty set are different answers: no hook, or a query the login may not run, must leave
    every schema in. A slow start beats a silently missing table.
    """
    hook = POPULATED_SCHEMAS.get(engine.dialect.name)
    if hook is None:
        return None
    try:
        return set(hook(engine))
    except Exception:                                    # noqa: BLE001 -- only ever a shortcut
        return None


def vendor_maintained_objects(engine) -> Set[tuple]:
    """Individual objects an extension owns, inside an otherwise user schema.

    Excluding whole schemas is not enough: PostGIS puts `spatial_ref_sys` --
    8,500 rows of map projections -- straight into `public`, next to the
    user's own tables.
    """
    hook = MAINTAINED_OBJECTS.get(engine.dialect.name)
    if hook is None:
        return set()
    try:
        return set(hook(engine))
    except Exception:
        return set()


def partitions(engine) -> Dict[tuple, List[tuple]]:
    """``{(schema, partition): [(schema, table), ...]}``, or ``{}`` -- never raises.

    A failure leaves the partitions listed: a long list beats a silently missing table.
    """
    hook = PARTITIONS.get(engine.dialect.name)
    if hook is None:
        return {}
    try:
        return dict(hook(engine) or {})
    except Exception:                                    # noqa: BLE001 -- tidying, not a requirement
        return {}


def fill_unknown_types(engine, schema: Optional[str], table: str, columns: List[dict]) -> None:
    hook = FILL_UNKNOWN_TYPES.get(engine.dialect.name)
    if hook is None:
        return
    try:
        hook(engine, schema, table, columns)
    except Exception:
        pass


#: Dialects whose ``information_schema.columns`` is the ANSI view, used when
#: SQLAlchemy's own column query is refused.
_INFO_SCHEMA_DIALECTS = {"postgresql", "mysql", "mariadb", "mssql", "snowflake", "duckdb"}


def _info_schema_filter(dialect, schema, default):
    """The WHERE clause and parameters selecting one schema in an information_schema view. DuckDB names a
    schema with its catalog (``mydb.main``), which the views keep in two columns."""
    if dialect == "duckdb" and schema and "." in schema:
        catalog, _, name = schema.partition(".")
        return "table_catalog = :c AND table_schema = :s", {"c": catalog, "s": name}
    if schema:
        return "table_schema = :s", {"s": schema}
    return "table_schema = " + default, {}


def ansi_columns(bind, schema):
    """``{table: [column dict]}`` for one schema from the ANSI view, or ``{}``.

    Measured on EBI's public RNAcentral PostgreSQL (316 tables, a role that
    may not read pg_collation): SQLAlchemy reflection returned no tables at
    all after 235 s; this returns every column in one query.
    """
    dialect = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect not in _INFO_SCHEMA_DIALECTS:
        return {}
    from sqlalchemy import text

    default = {"mysql": "DATABASE()", "mariadb": "DATABASE()", "mssql": "SCHEMA_NAME()"}.get(dialect, "current_schema()")
    where, params = _info_schema_filter(dialect, schema, default)
    sql = text("SELECT table_name, column_name, data_type, is_nullable, character_maximum_length, "
               "numeric_precision, numeric_scale FROM information_schema.columns WHERE " + where +
               " ORDER BY table_name, ordinal_position")
    out = {}
    try:
        conn_cm = bind.connect() if hasattr(bind, "connect") else None
        with (conn_cm if conn_cm is not None else _NullContext(bind)) as conn:
            rows = conn.execute(sql, params).fetchall()
    except Exception:
        return {}
    for table, col, dtype, nullable, length, precision, scale in rows:
        kind = str(dtype or "").upper()
        if length and length > 0 and "CHAR" in kind:
            kind = f"{kind}({length})"
        elif kind in ("NUMERIC", "DECIMAL") and precision:
            kind = f"{kind}({precision},{scale or 0})"
        out.setdefault(table, []).append({"name": col, "type": kind, "nullable": str(nullable).upper() != "NO",
                                          "comment": None})
    return out


def hides_typed_columns(bind) -> bool:
    """SQL Server leaves out of sys.types -- and so out of SQLAlchemy's column query -- a user-defined type the
    login has no permission on, and the columns of that type with it."""
    return getattr(getattr(bind, "dialect", None), "name", None) == "mssql"


def ansi_view_definitions(bind, schema):
    """``{view: definition}`` for one schema in one query, or ``{}``.

    One query per view before: 20 of AdventureWorks' 89 on SQL Server. A view
    missing here (PostgreSQL leaves the column NULL unless you own the view)
    is still read on its own by the caller. SQL Server's standard view cuts
    definitions at 4,000 characters, so it is read from sys.sql_modules.
    """
    dialect = getattr(getattr(bind, "dialect", None), "name", None)
    if dialect not in _INFO_SCHEMA_DIALECTS:
        return {}
    from sqlalchemy import text

    params = {"s": schema} if schema else {}
    if dialect == "mssql":
        sql = ("SELECT v.name, m.definition FROM sys.views v JOIN sys.sql_modules m ON m.object_id = v.object_id "
               "JOIN sys.schemas s ON s.schema_id = v.schema_id WHERE s.name = " +
               (":s" if schema else "SCHEMA_NAME()"))
    else:
        cur = {"mysql": "DATABASE()", "mariadb": "DATABASE()"}.get(dialect, "current_schema()")
        where, params = _info_schema_filter(dialect, schema, cur)
        sql = "SELECT table_name, view_definition FROM information_schema.views WHERE " + where
    try:
        conn_cm = bind.connect() if hasattr(bind, "connect") else None
        with (conn_cm if conn_cm is not None else _NullContext(bind)) as conn:
            rows = conn.execute(text(sql), params).fetchall()
    except Exception:
        return {}
    return {name: d for name, d in rows if d}


class _NullContext:
    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *exc):
        return False



from . import oracle as _oracle  # noqa: E402,F401  (registers its hooks)
from . import postgresql as _postgresql  # noqa: E402,F401  (same)
from . import mssql as _mssql  # noqa: E402,F401  (same)
from . import duckdb as _duckdb  # noqa: E402,F401  (same)
from . import databricks as _databricks  # noqa: E402,F401  (same)
from . import bigquery as _bigquery  # noqa: E402,F401  (same)
from . import snowflake as _snowflake  # noqa: E402,F401  (same)
