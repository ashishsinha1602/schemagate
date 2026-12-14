# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Oracle: what the Inspector cannot tell us, found live on 26ai.

* An Autonomous Database exposes ~1,500 objects to ADMIN, of which the
  user's own are a few dozen; the rest belong to APEX, ORDS, the OCI service
  layer and Oracle itself. 12c+ marks those users ORACLE_MAINTAINED.
* SQLAlchemy reports XMLTYPE, JSON, SDO_GEOMETRY, object types and VECTOR
  as NULL with a warning. The prompt needs the real name.
"""
from __future__ import annotations

from typing import Any, Dict, List, MutableMapping, Optional, Set
from weakref import WeakKeyDictionary

from . import FILL_UNKNOWN_TYPES, INTERNAL_SCHEMA, MAINTAINED_OBJECTS, MAINTAINED_SCHEMAS, POPULATED_SCHEMAS


def maintained_schemas(engine) -> Set[str]:
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT username FROM all_users WHERE oracle_maintained = 'Y'"
        ).fetchall()
    # In the spelling SQLAlchemy reports schemas in, which is what this set is
    # compared against. The dictionary says `SH`; get_schema_names() says `sh`.
    # Compared raw, nothing ever matched, so every Autonomous Database caller
    # got Oracle's SH and SSB sample schemas reflected next to their own -- and
    # "how many active customers" picked sh.customers over the user's table.
    normalize = getattr(engine.dialect, "normalize_name", None)
    if normalize is None:                     # SQLAlchemy's rule: ALL-CAPS -> lower
        def normalize(n): return n.lower() if n.isupper() else n
    return {normalize(r[0]) for r in rows}


def populated_schemas(engine) -> Set[str]:
    """Owners of at least one table, view or materialized view this login can see.

    ``get_schema_names()`` is every user in the database, and on Oracle most users own nothing the login can
    read. Each one still cost three listing queries: 71 schemas on an Autonomous Database, one of them with
    tables, took 67 s to start from another region, and an MCP client that waits 30 s gave up first.

    The three views are the ones SQLAlchemy lists tables, views and materialized views from, so a schema
    missing here is one its own calls would have returned nothing for.
    """
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT owner FROM all_tables UNION SELECT owner FROM all_views "
            "UNION SELECT owner FROM all_mviews").fetchall()
    normalize = getattr(engine.dialect, "normalize_name", None)
    if normalize is None:                     # SQLAlchemy's rule: ALL-CAPS -> lower
        def normalize(n): return n.lower() if n.isupper() else n
    return {normalize(r[0]) for r in rows}


#: engine -> owner -> {(table, column): rendered type}. One query per SCHEMA,
#: not per table and not per database.
#:
#: The middle option is the point, and getting it wrong cost a boot. Per table
#: is a round trip each time to a cloud database for an answer that does not
#: change. But the whole-database version that replaced it dropped the
#: `owner = :o` predicate, and that predicate is the one the data dictionary
#: can actually use: without it `all_tab_columns` is a scan across every
#: schema the caller can see. On a local Oracle with 219 objects that is
#: invisible. On an Autonomous Database exposing ~1,500 objects it is not, and
#: it runs during reflection at boot, so the endpoint simply never opens.
#:
#: Per owner keeps both properties: bounded and indexed like the per-table
#: query, and asked once for a whole schema like the per-database one. A
#: reflection over 219 objects in one schema issues one query, the same as
#: before; a reflection over ten schemas issues ten, not two thousand.
#:
#: Keyed on the engine object, weakly. The obvious `id(engine)` is wrong in a
#: way that is quiet and awful: CPython reuses the id of a collected object,
#: so an engine opened after an earlier one was garbage collected can land on
#: the same key and be handed the *previous database's* column types without
#: issuing a single query. Reproduced in a loop -- a fresh engine got
#: `geometry(Point,4326)` for a column that was `integer`. A weak key cannot
#: collide, because the entry cannot outlive the engine it describes, and it
#: also stops the cache growing forever in a process that opens engines.
_TYPE_CACHE: "MutableMapping[Any, Dict[str, Dict[tuple, str]]]" = WeakKeyDictionary()

#: `owner = :o` is not a detail. It is what makes this an indexed lookup
#: rather than a dictionary-wide scan.
_TYPES_SQL = """
    SELECT table_name, column_name,
           data_type, data_length, data_precision, data_scale
      FROM all_tab_columns
     WHERE owner = :o
"""


def _render(dtype, length, prec, scale) -> str:
    """The name as the user would write it in DDL."""
    t = str(dtype)
    if t in ("VARCHAR2", "NVARCHAR2", "CHAR", "NCHAR", "RAW") and length:
        return f"{t}({length})"
    if t == "NUMBER" and prec:
        return f"NUMBER({prec},{scale or 0})"
    return t                       # VECTOR(512, FLOAT32) comes back whole


def _catalog_types(engine, owner: str) -> "Dict[tuple, str]":
    by_owner = _TYPE_CACHE.setdefault(engine, {})
    cached = by_owner.get(owner)
    if cached is not None:
        return cached
    out: "Dict[tuple, str]" = {}
    by_owner[owner] = out              # a refusal is remembered: no failing round trip per table
    with engine.connect() as conn:
        for table, col, dtype, length, prec, scale in conn.exec_driver_sql(
                _TYPES_SQL, {"o": owner}).fetchall():
            out[(str(table).upper(), str(col).lower())] = _render(
                dtype, length, prec, scale)
    by_owner[owner] = out
    return out


def unknown_types(engine, schema: Optional[str], table: str, columns: List[dict]) -> None:
    """Give XMLTYPE, JSON, SDO_GEOMETRY, object types and VECTOR their names.

    Unlike the PostgreSQL module, this can return without asking the database
    when nothing reads NULL, and the asymmetry is not an oversight. On
    PostgreSQL an enum reflects as ``VARCHAR(5)`` -- a settled-looking type
    that is nonetheless wrong -- so only the catalog can say whether a column
    needs correcting. Oracle has no equivalent: the types SQLAlchemy cannot
    render come back as NULL, and a column that reads anything else is right.
    """
    unknown = [c for c in columns if str(c.get("type")).upper() in ("NULL", "NULLTYPE")]
    if not unknown:
        return
    owner = (schema or engine.dialect.default_schema_name or "").upper()
    known = _catalog_types(engine, owner)
    for c in unknown:
        real = known.get((table.upper(), str(c["name"]).lower()))
        if real:
            c["type"] = real


#: Schema-name shapes that are Oracle platform plumbing: APEX (APEX_230200,
#: FLOWS_FILES), ORDS, common users (C##...), Autonomous Database service
#: schemas, and anything with a $ in it. PUBLIC is Oracle's pseudo-schema --
#: which is exactly why this list must never be applied to another engine.
_INTERNAL_PREFIXES = ("apex_", "flows_", "ords_", "c##", "sys$", "db_", "ggsys",
                      "ojvmsys", "dvsys", "dvf", "lbacsys", "dbsfwuser", "rqsys",
                      "pyqsys", "graph$", "mtssys", "adbsnmp", "oci_admin",
                      "sh$", "ssb$", "remote_scheduler_agent", "audsys",
                      "cloud$", "gsmuser", "gsmcatuser", "gsmrofuser", "xs$null",
                      "dip", "anonymous", "public",
                      "odi_repo", "oadc_", "oml$", "omlmod$", "dcat_", "adp_")


def looks_internal(schema: str) -> bool:
    low = schema.lower()
    return "$" in low or any(low.startswith(p) for p in _INTERNAL_PREFIXES)


#: Objects Oracle creates inside the user's own schema. Found live on 26ai: a schema with an Oracle Text index
#: and an ONNX embedding model listed DR$<index>$I/K/N/R tables and DM$<model> views next to its real tables,
#: and select_schema ranked them first for an ordinary question. Recycle-bin copies (BIN$), materialized-view
#: logs (MLOG$, RUPD$), queue tables (AQ$), vector-index internals (VECTOR$) and identity sequences' and LOB
#: segments' backing objects are the same: the engine's, never the user's.
_MAINTAINED_OBJECT_PATTERN = r"^(DR\$|DR#|DM\$|BIN\$|MLOG\$|RUPD\$|AQ\$|VECTOR\$|SYS_IOT|SYS_LOB|ISEQ\$\$_)"


def maintained_objects(engine) -> Set[tuple]:
    """``{(schema, object)}`` Oracle maintains inside user schemas, in reflection's lower case."""
    with engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "SELECT owner, object_name FROM all_objects "
            "WHERE object_type IN ('TABLE', 'VIEW', 'MATERIALIZED VIEW') "
            "AND REGEXP_LIKE(object_name, '" + _MAINTAINED_OBJECT_PATTERN + "')").fetchall()
    out = set()
    for owner, name in rows:
        # SQLAlchemy reports an all-upper-case Oracle name in lower case; anything else exactly as stored
        out.add((owner.lower() if owner.isupper() else owner, name.lower() if name.isupper() else name))
    return out


MAINTAINED_SCHEMAS["oracle"] = maintained_schemas
POPULATED_SCHEMAS["oracle"] = populated_schemas
MAINTAINED_OBJECTS["oracle"] = maintained_objects
INTERNAL_SCHEMA["oracle"] = looks_internal
FILL_UNKNOWN_TYPES["oracle"] = unknown_types
