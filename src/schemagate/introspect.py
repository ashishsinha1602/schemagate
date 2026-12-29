# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Dialect-agnostic schema reflection via SQLAlchemy.

Works on anything with a SQLAlchemy dialect -- postgres, oracle, mysql,
sqlite, duckdb, snowflake, mssql. No vendor SQL, no assumptions.
"""
from __future__ import annotations

import re

from typing import Iterable, List, Optional, Sequence

from .models import VIEW_KINDS, Column, ForeignKey, ObjectDoc

_SYSTEM_SCHEMAS = {
    "information_schema", "pg_catalog", "pg_toast", "sys", "mysql",
    "performance_schema", "sysaux", "system", "audsys", "ctxsys",
    "mdsys", "olapsys", "ordsys", "xdb", "wmsys", "dbsnmp", "outln",
    "lbacsys", "dvsys", "gsmadmin_internal", "appqossys",
}


def _match(name: str, patterns: Optional[Iterable[str]]) -> bool:
    if not patterns:
        return True
    import fnmatch
    n = name.lower()
    return any(fnmatch.fnmatch(n, p.lower().replace("%", "*")) for p in patterns)



def connect_args_from_env() -> dict:
    """Driver keyword arguments for :func:`sqlalchemy.create_engine`, read from
    the ``SCHEMAGATE_CONNECT_ARGS`` environment variable.

    Some databases cannot be described by a URL alone. Oracle Autonomous
    Database is the usual case: the connection needs a wallet directory and a
    wallet password, which have no place in a URL, so the URL degenerates to
    ``oracle+oracledb://@`` and everything else travels here::

        export SCHEMAGATE_CONNECT_ARGS='{"config_dir": "./wallet",
                                         "wallet_location": "./wallet",
                                         "wallet_password": "...",
                                         "user": "ADMIN", "password": "...",
                                         "dsn": "mydb_high"}'

    Returns an empty dict when the variable is unset. A value that is not
    valid JSON, or is valid JSON but not an object, raises ``ValueError`` --
    silently ignoring a malformed value would surface later as a confusing
    authentication failure.
    """
    import json
    import os

    raw = os.environ.get("SCHEMAGATE_CONNECT_ARGS")
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        raise ValueError(
            "SCHEMAGATE_CONNECT_ARGS is not valid JSON: %s" % exc
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError(
            "SCHEMAGATE_CONNECT_ARGS must be a JSON object, got %s"
            % type(parsed).__name__
        )
    return parsed


def engine_from_url(url: str, **kwargs):
    """``create_engine(url)`` with :func:`connect_args_from_env` merged in.

    Explicit ``connect_args`` passed by the caller win over the environment,
    key by key.
    """
    from sqlalchemy import create_engine

    if isinstance(url, str):
        # `postgres://` (what Heroku, Supabase, Render and Neon hand out), `mysql://`, `mariadb://` and
        # `sqlserver://` failed here with every driver installed: SQLAlchemy has no `postgres` dialect and
        # defaults `mysql` to MySQLdb, which no extra installs. Map the bare schemes onto the drivers the
        # extras do install; a URL that names its driver is left alone.
        from .connect import with_installed_driver
        url = with_installed_driver(url)
        # Snowflake, Databricks, BigQuery and DuckDB: the MCP server installs the driver on first use
        # (ondemand.py). Does nothing for any other database, or when installing is not switched on.
        from .ondemand import ensure_for_url
        ensure_for_url(url)
    env_args = connect_args_from_env()
    if env_args:
        merged = dict(env_args)
        merged.update(kwargs.pop("connect_args", None) or {})
        kwargs["connect_args"] = merged
    try:
        return create_engine(url, **kwargs)
    except ImportError as e:
        from .connect import missing_driver_hint
        hint = missing_driver_hint(e)
        if hint:
            # same class as the original, so a caller catching
            # ModuleNotFoundError still catches it
            raise type(e)(hint, name=e.name) from e
        raise


#: Only short string columns are candidates. A `VARCHAR(30)` that holds four
#: values is a category; a `VARCHAR(4000)` is prose and asking for its
#: distinct values is a table scan that returns nothing useful. The bound is
#: structural rather than a list of names like "status" or "type", because
#: the interesting column on someone else's schema is called something this
#: file has never heard of.
#: A collation or character set may follow the type (SQL Server's `VARCHAR(255) COLLATE
#: "SQL_Latin1_General_CP1_CI_AS"`, MySQL's `CHARACTER SET utf8mb4`): it says nothing about the contents.
_SAMPLEABLE = re.compile(r"^(VARCHAR|VARCHAR2|NVARCHAR|NVARCHAR2|CHAR|NCHAR|TEXT)"
                         r"(\((\d+)[^)]*\))?(\s+(COLLATE|CHARACTER\s+SET|CHARSET)\b.*)?$", re.I)
#: The longest value a category may hold, judged on what comes back.
_MAX_WIDTH = 40
#: The widest *declared* column worth one query. VARCHAR(255) is the default string column of most ORMs and
#: tools (Rails, Django, Laravel, MySQL Workbench): ruling it out by its declaration, as a cap of 40 did, meant
#: `status VARCHAR(255)` holding 'open'/'closed' was never read on a real PostgreSQL, MySQL, SQL Server or
#: Oracle schema. What comes back is still judged by _MAX_WIDTH, the distinct cap and the distinct ratio.
_MAX_DECLARED = 255


#: Column names whose contents are personal by default. Matched on the name
#: as a substring, case-insensitively, so `customer_email` and `EMAILADDR`
#: both match.
#:
#: This is a deny-list, which means it is wrong by construction: it will miss
#: `nachname`, `nino`, `mrn`. It is here because the alternative was no guard
#: at all -- `--values` sent real names and home addresses to whichever model
#: the user had configured, and nothing in the code said otherwise. Treat it
#: as a floor, not a boundary: the guarantees are `restrict_column`, which is
#: exact, and the fact that this is off by default.
_PII_NAMES = ("name", "address", "email", "phone", "ssn", "dob", "birth",
              "passport")

#: A column whose values are nearly unique is an identifier, not a category,
#: whatever it is called. Four distinct values in a four-row table says only
#: that the table is small. Requiring the distinct count to be well under the
#: row count is what stops a two-row table qualifying for anything.
_MAX_DISTINCT_RATIO = 5


def _looks_personal(name: str, deny: "Sequence[str]") -> bool:
    low = name.casefold()
    return any(p in low for p in deny)


def _candidates(raw_cols, pk_names, deny=_PII_NAMES) -> "List[str]":
    """Columns worth one small query each.

    Declared width used to decide this on its own, and unbounded TEXT was
    skipped as "assume prose". That silently disabled the whole feature for
    SQLite, where type affinity declares almost everything TEXT, and for the
    many PostgreSQL schemas that use `text` by convention instead of
    `varchar(n)`. Those users got nothing, with nothing to say why.

    So a declared width still rules a column out when it is wide -- a
    VARCHAR(4000) really is prose and there is no reason to ask -- but no
    declared width no longer rules one out. An unbounded column is asked, and
    then judged on what actually came back, in `_sample_values`. The cost is
    the same one bounded query either way.
    """
    out = []
    for c in raw_cols:
        if c["name"] in pk_names:          # a key is not a category
            continue
        # A column somebody has already restricted must never have its
        # contents read, let alone rendered. Reflection rarely knows about it
        # -- `restrict_column` is usually called afterwards, and clears any
        # values that were already sampled -- but when a caller reflects into
        # an existing catalog it does, and then this is the cheaper stop.
        if c.get("roles"):
            continue
        if _looks_personal(c["name"], deny):
            continue
        m = _SAMPLEABLE.match(str(c["type"]).strip())
        if not m:
            continue
        width = m.group(3)
        if width is not None and int(width) > _MAX_DECLARED:
            continue
        out.append(c["name"])
    return out


def _sample_values(engine, schema, table, raw_cols, kind, max_distinct,
                   deny=_PII_NAMES, conn=None, deadline=None):
    """The distinct values of short string columns, when there are few.

    This exists because of a specific wrong answer, and it is worth stating
    plainly: a model was handed `status VARCHAR(30)` and wrote
    `WHERE status = 'DENIED'`. The rows say `denied`. The query was correct
    in every way a schema can express, and returned nothing -- which reads as
    "there are no denied claims", not as a mistake. Nothing in a catalog can
    tell a model the casing of a value it has never seen.

    Bounded on purpose, because this is the only place the library reads
    rows: short string columns only, one query each, `LIMIT max_distinct + 1`
    so a high-cardinality column costs one small query and is then dropped
    rather than pulled into memory. A column that fails -- no privilege, a
    view that cannot be scanned -- is skipped, not fatal: this is an
    enrichment, and reflection must still finish without it.

    `deadline` is the bound that matters off the developer's laptop. The cost
    here is round trips -- one count per table plus one query per candidate
    column -- and the number of them is set by the schema while their price is
    set by the network. A few hundred columns at laptop latency is nothing; the
    same schema behind an Autonomous Database wallet is minutes, spent behind a
    "Connecting..." with no way to tell a slow link from a hang. Past the
    deadline this returns what it has and reflection continues: values are an
    enrichment, and a catalog missing some of them beats a connect that never
    finishes.

    `conn` is reused across tables, which is tidier but is not that fix --
    SQLAlchemy pools connections, so the per-table `engine.connect()` this
    replaced was already checking the same DBAPI connection back out of the
    pool rather than opening a new one.
    """
    import time as _time
    from contextlib import nullcontext

    from sqlalchemy import Column as SAColumn, MetaData, Table, func, select

    pk_names = {c["name"] for c in raw_cols if c.get("primary_key")}
    names = _candidates(raw_cols, pk_names, deny)
    if not names:
        return None

    if deadline is not None and _time.perf_counter() > deadline:
        return None

    md = MetaData()
    tbl = Table(table, md, *[SAColumn(n, None) for n in names], schema=schema)
    found = {}
    # A borrowed connection is the caller's to close. An owned one goes
    # through the same `with` it always did -- closing it by hand assumes a
    # .close() that a connection-like object need not have.
    with (nullcontext(conn) if conn is not None else engine.connect()) as cn:
        # One count, reused for every column: a distinct count only means
        # "category" relative to how many rows there are.
        try:
            rows_total = cn.execute(
                select(func.count()).select_from(tbl)).scalar() or 0
        except Exception:
            rows_total = 0
        for n in names:
            if deadline is not None and _time.perf_counter() > deadline:
                break
            col = tbl.c[n]
            try:
                rows = cn.execute(
                    select(col).where(col.is_not(None))
                               .distinct().limit(max_distinct + 1)).fetchall()
            except Exception:
                continue
            if not rows or len(rows) > max_distinct:
                continue
            vals = sorted(str(r[0]) for r in rows)
            # Judged on what came back, not on what was declared. An unbounded
            # TEXT column holding four short codes is a category; one holding a
            # paragraph is prose, and the paragraph is what says so.
            if any(len(v) > _MAX_WIDTH for v in vals):
                continue
            # And nearly-unique means identifier, not category. Without this a
            # three-row employee table hands over three full names, because
            # three distinct values is under any fixed cap.
            # Two or three values (Y/N, active/inactive/pending) identify nobody, so a flag on a small lookup
            # table is still read: `actv_flg` holding 'Y'/'N' on a four-row table was skipped as an "identifier".
            if rows_total and len(vals) > 3 and len(vals) * _MAX_DISTINCT_RATIO >= rows_total:
                continue
            found[n] = vals
    return found or None


#: distinguishes "the batch had no comment for this table" from "the batch did
#: not cover this table", which need different things done about them.
_MISSING = object()


def _information_schema_columns(insp, schema):
    """Columns for one schema from the standard view; see
    :func:`schemagate.dialects.ansi_columns`. ``{}`` when unavailable."""
    from .dialects import ansi_columns
    return ansi_columns(getattr(insp, "bind", None), schema)


def _multi_reflect(insp, schema, names, include_views):
    """Columns, primary keys, foreign keys and comments for a whole schema.

    Four queries instead of four per table. SQLAlchemy 2.0's `get_multi_*`
    family does this natively where a dialect supports it and loops internally
    where it does not, so the worst case is what the code did before.

    Each map is keyed by bare table name. Anything missing is left for the
    per-table call at the point of use: a batch that fails entirely returns
    empty maps and reflection carries on exactly as it used to.
    """
    import warnings

    out = {"columns": {}, "pk": {}, "fks": {}, "comments": {}}
    if not names:
        return out          # an empty schema: four queries to learn nothing, 21 times on RNAcentral
    kw = {"schema": schema}
    try:
        from sqlalchemy.engine.reflection import ObjectKind, ObjectScope
    except ImportError:                     # SQLAlchemy 1.4: no batch reflection; the per-table calls run
        ObjectKind = ObjectScope = None
    if ObjectKind is not None:
        # The names are already known. Passing them, with kind and scope ANY, is what lets SQLAlchemy skip
        # re-listing the schema for every batch call -- on SQL Server, 130 of 269 queries for AdventureWorks
        # were that. `kind=None`, used before, is not accepted: it raised, the TypeError fallback below
        # retried with tables only, and every view was then read one at a time.
        kw.update(filter_names=[n for n, _ in names], scope=ObjectScope.ANY,
                  kind=ObjectKind.ANY if include_views else ObjectKind.TABLE)

    def _run(method, **extra):
        fn = getattr(insp, method, None)
        if fn is None:
            return {}
        try:
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Did not recognize type")
                return dict(fn(**{**kw, **extra}))
        except TypeError:
            # an older signature that does not take `kind`
            try:
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", message="Did not recognize type")
                    return dict(fn(schema=schema))
            except Exception:
                return {}
        except Exception:
            return {}

    def _bare(d):
        # keys come back as (schema, name); the loop works in bare names
        return {(k[1] if isinstance(k, tuple) else k): v for k, v in d.items()}

    out["columns"] = _bare(_run("get_multi_columns"))
    if not out["columns"] and names:
        # The batch failed outright. On PostgreSQL that is a read-only role
        # refused one catalog table SQLAlchemy joins (pg_collation): every
        # per-table call fails the same way, one round trip at a time, and the
        # database comes back empty. The standard views are readable by any
        # role that can read the tables, so ask them instead, once.
        out["columns"] = _information_schema_columns(insp, schema)
        out["ansi_columns"] = bool(out["columns"])
    elif out["columns"]:
        from .dialects import ansi_columns, hides_typed_columns
        bind = getattr(insp, "bind", None)
        if hides_typed_columns(bind):
            # SQL Server hides a column whose user-defined type the login has no permission on: AdventureWorks'
            # Name columns (type dbo.Name) vanished for a db_datareader login, so "Department" was an ID and a
            # date, and every answer showed IDs. The standard view lists them; fill in what was hidden.
            for table, cols in ansi_columns(bind, schema).items():
                have = out["columns"].get(table)
                if have is None:
                    continue
                known = {c["name"] for c in have}
                if any(c["name"] not in known for c in cols):
                    by_name = {c["name"]: c for c in have}
                    out["columns"][table] = [by_name.get(c["name"], c) for c in cols]
    out["fks"] = _bare(_run("get_multi_foreign_keys"))
    pk = _bare(_run("get_multi_pk_constraint"))
    out["pk"] = {k: set((v or {}).get("constrained_columns") or []) for k, v in pk.items()}
    com = _bare(_run("get_multi_table_comment"))
    out["comments"] = {k: (v or {}).get("text") for k, v in com.items()}
    return out


def _type_text(sa_type, dialect=None) -> str:
    """The column type as the model is shown it.

    ``str()`` of SQLAlchemy's ``TIMESTAMP(timezone=True)`` is plain ``TIMESTAMP``, so a PostgreSQL
    ``timestamptz`` (the usual type of an event time in a live table) reached the model looking like
    a time with no zone. A question such as "orders in the last 5 minutes" depends on which it is.

    ``dialect`` is passed only for the engines in ``dialects.NATIVE_TYPE_NAMES``: there the type is
    compiled the way that database spells it (Databricks ``TIMESTAMP``, not ``DATETIME``).
    """
    if dialect is not None:
        try:
            return sa_type.compile(dialect=dialect)
        except Exception:                                # noqa: BLE001 -- NullType and friends: fall back
            pass
    text = str(sa_type)
    if "ZONE" in text.upper():
        return text
    if getattr(sa_type, "local_timezone", False):        # Oracle TIMESTAMP WITH LOCAL TIME ZONE
        return text + " WITH LOCAL TIME ZONE"
    if getattr(sa_type, "timezone", False):              # PostgreSQL timestamptz/timetz, Oracle TIMESTAMP WITH TIME ZONE
        return text + " WITH TIME ZONE"
    return text


def _with_materialized_views(insp, schema, names):
    """``names`` plus the schema's materialized views, each marked as one.

    A materialized view is often where the answer already is -- orders per minute, revenue per day,
    and on a streaming database (RisingWave, Materialize) the only queryable form of a stream. Yet
    the table and view lists leave it out: SQLAlchemy's PostgreSQL dialect lists relkind 'm' in
    neither, and its Oracle dialect removes materialized views from the table list on purpose. A
    question about orders per minute was answered from the raw orders table while
    ``orders_per_minute`` sat unused.

    Dialects that already list them (Databricks and BigQuery, among the views) have the existing
    entry relabelled rather than added twice. A dialect without the call, or a catalog query the
    login may not run, leaves the list exactly as it was: this only ever adds.
    """
    fn = getattr(insp, "get_materialized_view_names", None)
    if fn is None:
        return names
    try:
        mv = list(fn(schema=schema))
    except Exception:                                    # noqa: BLE001 -- NotImplementedError, or a refused catalog
        return names
    if not mv:
        return names
    wanted = set(mv)
    out = [(n, "MATERIALIZED VIEW" if n in wanted else k) for n, k in names]
    listed = {n for n, _ in names}
    out += [(n, "MATERIALIZED VIEW") for n in mv if n not in listed]
    return out


def reflect(engine_or_url, include=None, exclude=None,
            schemas: Optional[List[Optional[str]]] = None,
            include_views: bool = True,
            sample_values: bool = False,
            max_distinct: int = 25,
            deny_columns: Optional[Sequence[str]] = None,
            sample_budget: float = 30.0) -> List[ObjectDoc]:
    """Return an ObjectDoc per table/view. ``include``/``exclude`` accept glob
    or SQL-LIKE style patterns ('sales_%', 'v_*').

    ``sample_values`` is the one option here that reads rows rather than the
    catalog, which is why it is off by default. It fills in ``Column.values``
    for short string columns that turn out to hold only a handful of distinct
    values -- a status, a code, a category. See ``_sample_values`` for why
    that is worth a query.

    ``sample_budget`` caps that work in seconds of wall clock, because its
    cost is proportional to columns and to round-trip time -- neither of which
    is visible from here. Reflection keeps whatever was sampled before the
    budget ran out and finishes normally; set it to ``0`` for no limit.
    """
    from sqlalchemy import inspect

    engine = (engine_from_url(engine_or_url)
              if isinstance(engine_or_url, str) else engine_or_url)
    options = dict(include=include, exclude=exclude, schemas=schemas, include_views=include_views,
                   sample_values=sample_values, max_distinct=max_distinct, deny_columns=deny_columns,
                   sample_budget=sample_budget)

    from .dialects import ONE_CONNECTION
    if engine.dialect.name in ONE_CONNECTION and _spare_connections(engine):
        with engine.connect() as conn:
            try:
                docs = _reflect_with(engine, inspect(conn), **options)
            except Exception:
                if not conn.invalidated:
                    raise
            else:
                if not conn.invalidated:
                    return docs
        # The connection dropped part-way. Per-table failures are tolerated below, so what was read may be
        # missing tables: read it again from the pool, which replaces a dead connection.
    return _reflect_with(engine, inspect(engine), **options)


def _spare_connections(engine) -> bool:
    """Can the pool hand out a second connection while one is held? The dialect hooks open their own."""
    pool = getattr(engine, "pool", None)
    if type(pool).__name__ == "NullPool":
        return True
    try:
        overflow = pool._max_overflow
        return overflow < 0 or pool.size() + overflow > 1
    except (AttributeError, TypeError):
        return False


def _reflect_with(engine, insp, include, exclude, schemas, include_views, sample_values, max_distinct,
                  deny_columns, sample_budget) -> List[ObjectDoc]:
    """:func:`reflect`, over the Inspector it was given."""
    import time as _time

    if schemas is None:
        # `None` is a real value here, not a missing one: a dialect with no
        # schema concept reflects everything under it, and the reflection loop
        # passes it straight to get_table_names(schema=None).
        found: List[Optional[str]]
        try:
            found = [s for s in insp.get_schema_names()
                     if s.lower() not in _SYSTEM_SCHEMAS]
        except NotImplementedError:
            found = [None]
        schemas = found
        # Anything beyond that is vendor-specific, and has to be: "PUBLIC" is a
        # pseudo-schema on Oracle and the user's entire database on PostgreSQL,
        # so one shared list of "internal-looking" names empties one engine's
        # catalog in order to tidy up another's.
        from .dialects import is_internal_schema, populated_schemas, vendor_maintained
        maintained = vendor_maintained(engine)
        schemas = [s for s in schemas
                   if s not in maintained and not is_internal_schema(engine, s)]
        populated = populated_schemas(engine)
        if populated is not None:
            schemas = [s for s in schemas if s in populated]
        default = insp.default_schema_name
        if default and default in schemas:
            schemas = [default] + [s for s in schemas if s != default]

    # One connection and one clock for every value sample in this run, set up
    # only if the option is on. The clock is the point: sampling costs a round
    # trip per column, and nothing visible from here says what a round trip
    # costs.
    from contextlib import ExitStack as _ExitStack
    _sample_conn = None
    _sample_stack = None
    _deadline = None
    if sample_values:
        if sample_budget and sample_budget > 0:
            # perf_counter, not monotonic: on Windows monotonic ticks every ~15.6 ms, so a short budget
            # could still look unexpired after the work it was meant to stop.
            _deadline = _time.perf_counter() + sample_budget
        try:
            _sample_stack = _ExitStack()
            _sample_conn = _sample_stack.enter_context(engine.connect())
        except Exception:                                 # noqa: BLE001
            # Sampling is an enrichment. If a second connection cannot be had,
            # fall back to per-table connections rather than failing the whole
            # reflection here.
            _sample_conn = None

    from .dialects import partitions, vendor_maintained_objects
    # Excluding whole schemas is not enough: an extension installed into a
    # user schema leaves its own tables sitting there among the user's. PostGIS
    # puts spatial_ref_sys -- 8,500 rows of map projections -- into public.
    maintained_objects = vendor_maintained_objects(engine)
    # The hook reports the schema the server records, which is never NULL, so
    # a reflection that did not name a schema is matched against the default
    # rather than a literal "public" -- that word means something else on
    # Oracle, and hardcoding it here is what the per-dialect registry exists
    # to avoid. Only asked for when there is something to match: a dialect
    # with no hook returns an empty set without connecting, and this keeps
    # the reflection path for those engines exactly as it was.
    parents = partitions(engine)
    default_schema = insp.default_schema_name if maintained_objects or parents else None
    # A partition is part of its table, not a table. It is left out when the table it belongs to is within what
    # was asked for; asking only for a partition, by schema or by include=, still gets it.
    wanted = {s or default_schema for s in schemas}
    hidden_partitions = {child for child, tables in parents.items()
                         if any(s in wanted and _match(t, include) for s, t in tables)}
    spell = _sql_spelling(engine)
    from .dialects import NATIVE_TYPE_NAMES
    native = engine.dialect if engine.dialect.name in NATIVE_TYPE_NAMES else None
    docs: List[ObjectDoc] = []
    seen = set()
    for schema in schemas:
        names = [(n, "TABLE") for n in insp.get_table_names(schema=schema)]
        if include_views:
            names += [(n, "VIEW") for n in insp.get_view_names(schema=schema)]
            names = _with_materialized_views(insp, schema, names)
        from .dialects import object_kinds
        relabel = object_kinds(engine, schema)
        if relabel:
            names = [(n, relabel.get(n, k)) for n, k in names]

        # One query per kind of metadata for the whole schema, rather than four
        # per table. Against a local database the difference is invisible;
        # against an Autonomous Database across a continent it is the whole
        # cost of connecting -- 43 tables meant 172 round trips to Phoenix,
        # each one a few hundred milliseconds of nothing happening, and the
        # page said "Connecting..." for all of it.
        #
        # SQLAlchemy falls back to per-table internally for any dialect that
        # has not implemented the batched form, so this is never worse, and
        # each lookup below still degrades to the single-table call if a key
        # is missing.
        multi = _multi_reflect(insp, schema, names, include_views)
        # The single-table fallbacks below cost a round trip each. When they
        # fail for every table -- the same refused catalog table every time --
        # a large schema spends minutes proving it, so give up after a few.
        single_failures = 0
        view_defs = None            # filled on the first view in this schema

        for name, kind in names:
            if (schema, name) in seen:
                continue
            seen.add((schema, name))
            if (schema or default_schema, name) in maintained_objects:
                continue
            if (schema or default_schema, name) in hidden_partitions:
                continue
            if not _match(name, include) or (exclude and _match(name, exclude)):
                continue
            raw_cols = multi["columns"].get(name)
            if raw_cols is None and multi.get("ansi_columns"):
                continue                # the standard view answered; this one has no readable columns
            if raw_cols is None and single_failures >= 3:
                continue
            if raw_cols is None:
                try:
                    import warnings
                    with warnings.catch_warnings():
                        warnings.filterwarnings("ignore", message="Did not recognize type")
                        raw_cols = insp.get_columns(name, schema=schema)
                    single_failures = 0
                except Exception:
                    single_failures += 1
                    continue
            if not raw_cols:
                continue
            from .dialects import fill_unknown_types
            fill_unknown_types(engine, schema, name, raw_cols)

            pk = multi["pk"].get(name)
            if pk is None:
                try:
                    pk = set(insp.get_pk_constraint(name, schema=schema
                                                    ).get("constrained_columns") or [])
                except Exception:
                    pk = set()

            raw_fks = multi["fks"].get(name)
            if raw_fks is None:
                try:
                    raw_fks = insp.get_foreign_keys(name, schema=schema)
                except Exception:
                    raw_fks = []

            comment = multi["comments"].get(name, _MISSING)
            if comment is _MISSING:
                try:
                    comment = (insp.get_table_comment(name, schema=schema) or {}).get("text")
                except Exception:
                    comment = None

            definition = None
            if kind in VIEW_KINDS:
                if view_defs is None:
                    # all of this schema's view definitions in one query, where the standard view has them
                    from .dialects import ansi_view_definitions
                    view_defs = ansi_view_definitions(engine, schema)
                definition = view_defs.get(name)
                if definition is None:
                    try:
                        definition = insp.get_view_definition(name, schema=schema)
                    except Exception:
                        definition = None

            values = (_sample_values(engine, schema, name, raw_cols, kind,
                                     max_distinct,
                                     _PII_NAMES if deny_columns is None
                                     else tuple(deny_columns),
                                     conn=_sample_conn, deadline=_deadline)
                      if sample_values else None)
            doc = ObjectDoc(
                name=name,
                schema=schema,
                kind=kind,
                description=comment,
                definition=definition,
                columns=[Column(name=c["name"], type=_type_text(c["type"], native),
                                nullable=bool(c.get("nullable", True)),
                                comment=c.get("comment"), pk=c["name"] in pk,
                                values=(values or {}).get(c["name"]),
                                sql_name=spell(c["name"]))
                         for c in raw_cols],
                foreign_keys=[ForeignKey(columns=list(f.get("constrained_columns") or []),
                                         ref_table=f.get("referred_table") or "",
                                         ref_columns=list(f.get("referred_columns") or []),
                                         ref_sql_name=spell(f.get("referred_table")))
                              for f in raw_fks if f.get("referred_table")
                              # PostgreSQL records a key to a partitioned table once more per partition
                              and (f.get("referred_schema") or schema or default_schema,
                                   f["referred_table"]) not in hidden_partitions],
            )
            for key, value in (("sql_name", spell(name)), ("sql_schema", spell(schema))):
                if value:
                    doc.extra[key] = value
            docs.append(doc)
    if _sample_stack is not None:
        _sample_stack.close()
    return docs


def _sql_spelling(engine):
    """``name -> how SQL must write it``, or None when it is written as shown.

    Only for dialects that fold names (Oracle, Snowflake, DB2). There SQLAlchemy
    reports a table stored as FRPM as ``frpm`` and one stored as ``frpm`` --
    created in quotes -- also as ``frpm``, so the plain name cannot say which.
    A model shown ``frpm`` writes ``FROM frpm``, Oracle looks for FRPM, and the
    query fails: UniQL's Oracle data is loaded with the original quoted names,
    so every table there broke this way. The preparer that SQLAlchemy itself
    quotes with knows; ask it once, at reflection, while the name still carries
    the flag. Other dialects keep the name as shown, as before.
    """
    dialect = engine.dialect
    if not getattr(dialect, "requires_name_normalize", False):
        return lambda name: None
    prep = dialect.identifier_preparer

    def spell(name):
        if not name:
            return None
        try:
            if getattr(name, "quote", None) is True or prep._requires_quotes(str(name)):
                return prep.quote_identifier(str(name))
        except Exception:                      # a preparer without the hook: leave it as shown
            return None
        return None
    return spell
