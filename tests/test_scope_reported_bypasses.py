# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""run_query reads names the way the database does: CTE scope, renamed columns, quoted calls, other databases.

Each ATTACK reached data the caller may not see. Each ORDINARY query is the everyday SQL next to
it and has to keep working: a check that refuses real questions gets switched off.
"""
import pytest

from schemagate import Catalog, Principal
from schemagate.answer import UnsafeSQL, check_read_only
from schemagate.models import Column, ObjectDoc
from schemagate.scope import check_scope

pytest.importorskip("sqlglot")

EVE = Principal("okta:eve", roles=frozenset({"sales"}))
PAYROLL = Principal("okta:bob", roles=frozenset({"payroll"}))


def _doc(schema, name, cols, roles=None):
    return ObjectDoc(schema=schema, name=name, roles=roles,
                     columns=[Column(name=c, type="text", roles=r) for c, r in cols])


@pytest.fixture(scope="module")
def cat():
    c = Catalog()
    c.add_all([
        _doc("public", "orders", [("id", None), ("item", None), ("staff_id", None), ("placed_on", None)]),
        _doc("public", "staff", [("id", None), ("name", None), ("manager_id", None), ("salary", ["payroll"])]),
        _doc("public", "hr_compensation", [("emp", None), ("pay", None)], roles=["payroll"]),
        _doc("dbo", "invoices", [("id", None), ("total", None)]),
    ])
    return c


def verdict(cat, sql, dialect="postgresql", who=EVE, **kw):
    """None when run_query would run it, else why not."""
    try:
        sql = check_read_only(sql, dialect)
    except UnsafeSQL as e:
        return str(e)
    return check_scope(cat, sql, who, dialect, **kw)


CTE_NAMED_LIKE_A_TABLE = [
    ("postgresql", "WITH staff AS (SELECT * FROM staff) SELECT * FROM staff"),
    ("mysql", "WITH staff AS (SELECT * FROM staff) SELECT * FROM staff"),
    ("duckdb", "WITH staff AS (SELECT * FROM staff) SELECT * FROM staff"),
    ("", "WITH staff AS (SELECT * FROM staff) SELECT * FROM staff"),
    ("mssql", "WITH staff AS (SELECT * FROM staff) SELECT * FROM staff"),
    ("oracle", "WITH staff AS (SELECT * FROM staff) SELECT * FROM staff"),
    ("snowflake", "WITH staff AS (SELECT * FROM staff) SELECT * FROM staff"),
    # an inner CTE is not in scope outside its own query
    ("postgresql", "SELECT s.name, s.salary FROM staff s WHERE 1 = (WITH staff AS (SELECT 1 AS a) SELECT a FROM staff)"),
    ("sqlite", "SELECT s.name, s.salary FROM staff s WHERE 1 = (WITH staff AS (SELECT 1 AS a) SELECT a FROM staff)"),
    ("sqlite", "SELECT m.name, m.sql FROM sqlite_master m WHERE 1 = "
               "(WITH sqlite_master AS (SELECT 1 AS a) SELECT a FROM sqlite_master)"),
    ("postgresql", "WITH pg_stats AS (SELECT * FROM pg_stats) SELECT tablename, most_common_vals::text FROM pg_stats"),
    # a CTE cannot see one declared after it
    ("postgresql", "WITH a AS (SELECT * FROM pg_stats), pg_stats AS (SELECT 1 AS x) SELECT * FROM a"),
    # the other half of a UNION
    ("postgresql", "(WITH pg_stats AS (SELECT 1 AS x) SELECT x::text FROM pg_stats) UNION ALL SELECT tablename FROM pg_stats"),
    # a quoted name in another case is another name
    ("postgresql", 'WITH "PG_STATS" AS (SELECT 1 AS x) SELECT tablename FROM pg_stats'),
    # without RECURSIVE, a UNION does not make the name refer to itself
    ("postgresql", "WITH pg_stats AS (SELECT * FROM pg_stats UNION ALL SELECT * FROM pg_stats) SELECT * FROM pg_stats"),
]

COLUMN_UNDER_ANOTHER_NAME = [
    ("postgresql", "SELECT x.b, x.c FROM staff AS x(a, b, c, d)"),
    ("duckdb", "SELECT x.d FROM staff x(a, b, c, d)"),
    ("postgresql", "SELECT d FROM staff AS x(a, b, c, d)"),
    ("postgresql", "SELECT j.d FROM (staff s CROSS JOIN orders o) AS j(a, b, c, d)"),
    ("postgresql", "WITH x(a, b, c, d) AS (TABLE staff) SELECT d FROM x"),
    ("mysql", "WITH x(a, b, c, d) AS (TABLE staff) SELECT d FROM x"),
    ("postgresql", "SELECT x.d FROM (TABLE staff) x(a, b, c, d)"),
    ("postgresql", "SELECT id::text FROM orders UNION ALL TABLE staff"),
    ("postgresql", "SELECT s.row_to_json FROM staff s"),
    ("postgresql", 'SELECT s."row_to_json" FROM staff s'),
    ("postgresql", "SELECT staff.to_jsonb FROM staff"),
    ("postgresql", "SELECT public.staff.to_jsonb FROM public.staff"),
    ("postgresql", "SELECT s.json_agg FROM staff s"),
    ("postgresql", "SELECT (SELECT s.to_jsonb) FROM staff s"),
    ("postgresql", "SELECT o.id FROM orders o JOIN LATERAL (SELECT s.to_jsonb AS j FROM staff s) q ON true"),
    # a derived table of the same alias elsewhere does not vouch for this one
    ("postgresql", "SELECT s.to_jsonb FROM staff s WHERE 1 IN (SELECT s.to_jsonb FROM (SELECT 1 AS to_jsonb) s)"),
    ("duckdb", "SELECT #4 FROM staff"),
    ("duckdb", "SELECT COLUMNS('sal.*') FROM staff"),
    ("postgresql", 'SELECT U&"s\\0061lary" FROM staff'),
]

QUOTED_CALLS = [
    ("postgresql", "SELECT \"query_to_xml\"('SELECT * FROM hr_compensation', true, false, '')"),
    ("postgresql", "SELECT pg_catalog.\"query_to_xml\"('SELECT * FROM hr_compensation', true, false, '')"),
    ("postgresql", "SELECT \"pg_catalog\".\"query_to_xml\" ('SELECT * FROM hr_compensation', true, false, '')"),
    ("postgresql", "SELECT \"table_to_xml\"('hr_compensation', true, false, '')"),
    ("postgresql", "SELECT \"query_to_xml\"('SELECT * FROM staff', true, false, '')"),
    ("postgresql", "SELECT U&\"query_to_xm\\006c\"('SELECT * FROM hr_compensation', true, false, '')"),
    ("postgresql", "SELECT u&\"query_to_xm!006c\" UESCAPE '!' ('SELECT * FROM staff', true, false, '')"),
    ("oracle", "SELECT \"DBMS_XMLGEN\".\"GETXML\"('SELECT * FROM hr_compensation') FROM orders"),
    ("mssql", "SELECT * FROM [OPENROWSET]('x', 'y', 'SELECT * FROM hr_compensation') t"),
    # a function no list knows
    ("postgresql", "SELECT \"run_it\"('SELECT * FROM hr_compensation')"),
    ("postgresql", "SELECT app.\"run_it\"('SELECT * FROM hr_compensation')"),
    ("postgresql", "SELECT \"run(it\"('SELECT * FROM hr_compensation')"),
    ("postgresql", "SELECT setval('inv_seq', 987654)"),
    ("postgresql", "SELECT \"setval\"('inv_seq', 987654)"),
    ("postgresql", "SELECT nextval('inv_seq')"),
]


@pytest.mark.parametrize("dialect,sql", CTE_NAMED_LIKE_A_TABLE + COLUMN_UNDER_ANOTHER_NAME + QUOTED_CALLS)
def test_refused(cat, dialect, sql):
    assert verdict(cat, sql, dialect) is not None


@pytest.mark.parametrize("sql", [s for d, s in CTE_NAMED_LIKE_A_TABLE if "staff" in s])
def test_the_pattern_readers_alone_refuse_the_cte_forms(cat, sql, monkeypatch):
    """Without the SQL parser installed the answer is the same."""
    from schemagate import mcp_server as M
    monkeypatch.setattr(M, "_parsed_refs", lambda *a, **k: None)
    assert verdict(cat, sql) is not None


@pytest.mark.parametrize("sql", [
    "WITH pg_stats AS (SELECT * FROM pg_stats) SELECT * FROM pg_stats",
    "SELECT m.x FROM pg_stats m WHERE 1 = (WITH pg_stats AS (SELECT 1 AS a) SELECT a FROM pg_stats)",
    "WITH a AS (SELECT * FROM pg_stats), pg_stats AS (SELECT 1 AS x) SELECT * FROM a"])
def test_the_pattern_readers_alone_see_an_uncatalogued_table_behind_a_cte(cat, sql, monkeypatch):
    from schemagate import mcp_server as M
    monkeypatch.setattr(M, "_parsed_refs", lambda *a, **k: None)
    assert "pg_stats" in verdict(cat, sql)


ORDINARY = [
    ("postgresql", "WITH t AS (SELECT staff_id, COUNT(*) AS n FROM orders GROUP BY staff_id) "
                   "SELECT s.name, t.n FROM t JOIN staff s ON s.id = t.staff_id"),
    ("postgresql", "WITH a AS (SELECT id FROM orders), b AS (SELECT id FROM a) SELECT b.id FROM b JOIN a ON a.id = b.id"),
    ("postgresql", "WITH Totals AS (SELECT COUNT(*) AS n FROM orders) SELECT n FROM totals"),
    ("mysql", "WITH totals AS (SELECT COUNT(*) AS n FROM orders) SELECT t.n FROM totals t"),
    ("postgresql", "WITH a AS (SELECT id FROM orders) SELECT id FROM a UNION ALL SELECT id FROM a"),
    ("postgresql", "WITH a AS (SELECT id FROM orders) SELECT id FROM orders WHERE id IN (SELECT id FROM a)"),
    ("postgresql", "SELECT z.id FROM (WITH q AS (SELECT id FROM orders) SELECT id FROM q) z"),
    ("postgresql", "WITH a AS (WITH b AS (SELECT id FROM orders) SELECT id FROM b) SELECT id FROM a"),
    ("postgresql", "WITH orders AS (SELECT id, item FROM orders) SELECT id FROM orders"),
    # recursion, the way each engine writes it
    ("postgresql", "WITH RECURSIVE tree AS (SELECT id, manager_id FROM staff WHERE manager_id IS NULL UNION ALL "
                   "SELECT s.id, s.manager_id FROM staff s JOIN tree t ON s.manager_id = t.id) SELECT id FROM tree"),
    ("mysql", "WITH RECURSIVE tree(id, lvl) AS (SELECT id, 1 FROM staff UNION ALL "
              "SELECT s.id, t.lvl + 1 FROM staff s JOIN tree t ON s.manager_id = t.id) SELECT id, lvl FROM tree"),
    ("mssql", "WITH tree AS (SELECT id, manager_id FROM staff WHERE manager_id IS NULL UNION ALL "
              "SELECT s.id, s.manager_id FROM staff s JOIN tree t ON s.manager_id = t.id) SELECT id FROM tree"),
    ("oracle", "WITH tree (id, manager_id) AS (SELECT id, manager_id FROM staff WHERE manager_id IS NULL UNION ALL "
               "SELECT s.id, s.manager_id FROM staff s JOIN tree t ON s.manager_id = t.id) SELECT id FROM tree"),
    ("sqlite", "WITH tree AS (SELECT id FROM staff WHERE manager_id IS NULL UNION ALL "
               "SELECT s.id FROM staff s JOIN tree t ON s.manager_id = t.id) SELECT id FROM tree"),
    # `#` starts a comment on MySQL and an operator on PostgreSQL
    ("postgresql", "WITH a AS (SELECT (item #>> '{x,y}')::int AS n FROM orders\n UNION ALL SELECT 1) SELECT a.n FROM a"),
    # aliases, reused names and derived tables next to a table with a restricted column
    ("postgresql", "SELECT s.name, s.id FROM staff s ORDER BY s.name"),
    ("postgresql", "SELECT S.NAME FROM Staff s"),
    ("postgresql", "SELECT s.n FROM (SELECT COUNT(*) AS n FROM staff) s"),
    ("postgresql", "WITH s AS (SELECT s.manager_id, COUNT(*) AS reports FROM staff s GROUP BY s.manager_id) "
                   "SELECT s.reports FROM s"),
    ("postgresql", "SELECT s.name FROM staff s WHERE EXISTS (SELECT 1 FROM orders s2 WHERE s2.staff_id = s.id)"),
    ("postgresql", "SELECT s.name, v.k FROM staff s CROSS JOIN (VALUES (1), (2)) AS v(k)"),
    ("postgresql", "WITH c(n) AS (SELECT COUNT(*) FROM staff) SELECT c.n FROM c"),
    ("postgresql", "SELECT o.row_to_json FROM orders o"),
    ("oracle", "SELECT s.name, s.ROWID FROM staff s WHERE ROWNUM < 5"),
    ("postgresql", "SELECT s.name, s.ctid FROM staff s"),
    # calls and quoted names
    ("postgresql", 'SELECT "s"."name", UPPER("s"."name") FROM "staff" "s"'),
    ("postgresql", "SELECT \"upper\"(name) FROM staff"),
    ("postgresql", "SELECT COALESCE(item, 'none') FROM orders"),
    ("postgresql", "SELECT EXTRACT(YEAR FROM o.placed_on) FROM orders o"),
    ("mssql", "SELECT [id] FROM [dbo].[invoices]"),
    ("postgresql", "SELECT 'TABLE staff' AS label FROM orders"),
]


@pytest.mark.parametrize("dialect,sql", ORDINARY)
def test_ordinary_sql_still_runs(cat, dialect, sql):
    assert verdict(cat, sql, dialect) is None


@pytest.mark.parametrize("dialect,sql", CTE_NAMED_LIKE_A_TABLE[:3] + COLUMN_UNDER_ANOTHER_NAME[:3])
def test_the_role_that_may_read_the_column_is_not_refused(cat, dialect, sql):
    assert verdict(cat, sql, dialect, who=PAYROLL) is None


# -- a name in another database ----------------------------------------------------------------

@pytest.fixture(scope="module")
def two_dbs():
    c = Catalog()
    c.add_all([
        _doc("public", "users", [("id", None)]),
        _doc("secret_db.public", "users", [("id", None)], roles=["hr"]),
        _doc("dbo", "orders", [("id", None)]),
        _doc("db1.main", "items", [("id", None)]),
        _doc("db2.main", "items", [("id", None)], roles=["hr"]),
    ])
    return c


@pytest.mark.parametrize("parser", [True, False])
@pytest.mark.parametrize("dialect,sql", [
    ("postgresql", "SELECT id FROM secret_db.public.users"),
    ("snowflake", "SELECT id FROM secret_db.public.users"),
    ("bigquery", "SELECT id FROM other_proj.public.users"),
    ("databricks", "SELECT id FROM secret_cat.public.users"),
    ("mssql", "SELECT id FROM other_db.dbo.orders"),
    ("mssql", "SELECT id FROM other_db..orders"),
    ("mssql", "SELECT id FROM srv.other_db.dbo.orders"),
    ("mssql", "SELECT id FROM srv.home.dbo.orders"),
    ("duckdb", "SELECT id FROM db2.main.items"),
])
def test_a_table_in_another_database_is_refused(two_dbs, dialect, sql, parser, monkeypatch):
    if not parser:
        from schemagate import mcp_server as M
        monkeypatch.setattr(M, "_parsed_refs", lambda *a, **k: None)
    assert verdict(two_dbs, sql, dialect) is not None
    assert verdict(two_dbs, sql, dialect, database="home") is not None


def test_the_connected_database_may_be_named(two_dbs):
    assert verdict(two_dbs, "SELECT id FROM Home.dbo.orders", "mssql", database="home") is None
    assert verdict(two_dbs, "SELECT id FROM dbo.orders", "mssql") is None
    assert verdict(two_dbs, "SELECT id FROM db1.main.items", "duckdb") is None
    # an explicitly restricted name stays restricted, whatever the connected database is called
    assert verdict(two_dbs, "SELECT id FROM secret_db.public.users", "postgresql", database="secret_db") is not None


@pytest.mark.parametrize("url,name", [
    ("mssql+pyodbc://u:p@h/Home?driver=x", "home"), ("postgresql://u:p@h/app", "app"),
    ("snowflake://u:p@acct/SALES/PUBLIC", "sales"),
    ("databricks://token:x@h?http_path=/p&catalog=main&schema=default", "main"),
    ("sqlite:///C:/x/app.db", ""), ("mysql://u:p@h/app", ""), ("", "")])
def test_the_server_reads_the_database_name_from_its_url(url, name, monkeypatch):
    from schemagate import mcp_server as M
    monkeypatch.setattr(M, "_URL", url)
    assert M._database_name() == name
