"""A function standing where a table would is refused unless it only turns a value into rows, bracket or not."""
import pytest

from schemagate import Catalog, Principal
from schemagate.models import Column, ObjectDoc
from schemagate.scope import check_scope

pytest.importorskip("sqlglot")


def _cat():
    cat = Catalog()
    cat.add(ObjectDoc(name="staff", schema="hr", columns=[Column(name="id", type="int"), Column(name="js", type="json")]))
    secret = ObjectDoc(name="secret", schema="hr", columns=[Column(name="word", type="text")])
    secret.roles = ["payroll"]
    cat.add(secret)
    return cat


READS = [("snowflake", "TABLE(QUERY_HISTORY())"), ("snowflake", "TABLE($$HR.SECRET$$)"), ("snowflake", "QUERY_HISTORY()"),
         ("snowflake", 'TABLE("OTHER_FUNCTION"(1))'), ("postgresql", "my_func(1)"), ("postgresql", "hr.my_func(1)"),
         ("mssql", "dbo.f(1)"), ("oracle", "TABLE(f(1))"), ("duckdb", "read_csv('x')"), ("bigquery", "EXTERNAL_QUERY('c', 'x')")]
ROWS = [("postgresql", "generate_series(1, 3)"), ("postgresql", "unnest(ARRAY[1])"), ("snowflake", "TABLE(FLATTEN(PARSE_JSON('[]')))"),
        ("mssql", "STRING_SPLIT('a,b', ',')"), ("mysql", "JSON_TABLE('[]', '$[*]' COLUMNS(a INT PATH '$'))")]
SHAPES = ["SELECT * FROM (%s)", "SELECT * FROM ((%s))", "SELECT s.id FROM hr.staff s, (%s) x", "SELECT * FROM (hr.staff CROSS JOIN %s)",
          "SELECT id FROM hr.staff WHERE 1 IN (SELECT 1 FROM (%s))"]


@pytest.mark.parametrize("dialect,source", READS)
@pytest.mark.parametrize("shape", SHAPES)
def test_a_function_that_may_read_anything_is_refused(dialect, source, shape):
    assert check_scope(_cat(), shape % source, Principal("t:bob", roles={"sales"}), dialect)


@pytest.mark.parametrize("dialect,source", ROWS)
def test_rows_made_from_a_value_still_run(dialect, source):
    assert check_scope(_cat(), "SELECT s.id FROM hr.staff s, (%s) x" % source, Principal("t:bob", roles={"sales"}), dialect) is None


def _xml_cat():
    cat = Catalog()
    pay = Column(name="salary", type="int")
    pay.roles = ["payroll"]
    cat.add(ObjectDoc(name="staff", schema="hr", columns=[
        Column(name="id", type="int"), Column(name="name", type="nvarchar"), Column(name="x", type="XML"), pay]))
    cat.add(ObjectDoc(name="open_staff", schema="hr", columns=[Column(name="id", type="int"), Column(name="x", type="XML")]))
    return cat


BOB = Principal("t:bob", roles={"sales"})


@pytest.mark.parametrize("sql", [
    "SELECT s.id FROM hr.staff s CROSS APPLY s.x.nodes('/a') t(c)",
    "SELECT t.c.value('(b)[1]', 'int') FROM hr.staff AS s OUTER APPLY s.x.nodes('/a') AS t(c)",
    "SELECT staff.id FROM hr.staff CROSS APPLY staff.x.nodes('/a') t(c)",
    "SELECT id FROM hr.staff CROSS APPLY x.nodes('/a') t(c)",
    "SELECT u.d.value('.', 'int') FROM hr.staff s CROSS APPLY s.x.nodes('/a') t(c) CROSS APPLY t.c.nodes('b') u(d)",
    "SELECT s.x.value('(/column)[1]', 'int') FROM hr.staff s",
    "SELECT s.x.value('sql:column(\"s.id\")', 'int') FROM hr.open_staff s"])
def test_sql_server_xml_the_caller_may_see_still_runs(sql):
    assert check_scope(_xml_cat(), sql, BOB, "mssql") is None


@pytest.mark.parametrize("sql", [
    "SELECT s.id FROM hr.staff s CROSS APPLY dbo.nodes('/a') t",
    "SELECT s.id FROM hr.staff s CROSS APPLY dbo.nodes('/a') t(c)",
    "SELECT t.word FROM hr.staff CROSS APPLY x.nodes('/a') t",
    "SELECT t.word FROM hr.staff otherdb CROSS APPLY otherdb.x.nodes('/a') t",
    "SELECT u.word FROM hr.staff s CROSS APPLY s.x.nodes('/a') otherdb(x) CROSS APPLY otherdb.x.nodes('b') u",
    "SELECT s.id FROM hr.staff s CROSS APPLY s.x.nodes('/a') t(c) CROSS APPLY t.dbo.nodes('b') u(d)",
    "SELECT u.c FROM hr.staff s CROSS APPLY dbo.nodes('/a') t(c) CROSS APPLY t.c.nodes('b') u(d)",
    "SELECT otherdb.id FROM hr.staff otherdb CROSS APPLY otherdb.dbo.nodes('/a') t",
    "SELECT s.id FROM hr.staff s CROSS APPLY s.name.nodes('/a') t(c)",
    "SELECT s.id FROM hr.staff s CROSS APPLY s.salary.nodes('/a') t(c)",
    "SELECT s.id FROM hr.staff s CROSS APPLY s.x.nodes(s.name) t(c)",
    "SELECT s.id FROM hr.staff s CROSS APPLY s.x.nodes('/a') t(c) CROSS APPLY s.dbo.nodes('/a') u",
    "SELECT s.id FROM hr.staff s CROSS APPLY s.x.nodes('/a') t(c) WHERE s.id IN (SELECT 1 FROM hr.open_staff s CROSS APPLY s.salary.nodes('/a') u(c))"])
def test_a_function_called_nodes_is_not_an_xml_column(sql):
    assert check_scope(_xml_cat(), sql, BOB, "mssql")


@pytest.mark.parametrize("xq", [
    'sql:column("s.salary")', 'sql:column (: x :) ("s.salary")', '<z>{sql:column("s.salary")}</z>',
    'declare namespace q="urn:schemas-microsoft-com:xml-sql"; q:column("s.salary")'])
def test_a_withheld_column_named_inside_an_xquery_is_refused(xq):
    for shape in ("SELECT s.x.query('%s') FROM hr.staff s", "SELECT s.x.value('%s', 'int') FROM hr.staff s",
                  "SELECT s.id FROM hr.staff s CROSS APPLY s.x.nodes('/a[. = %s]') t(c)"):
        assert check_scope(_xml_cat(), shape % xq, BOB, "mssql")


@pytest.mark.parametrize("sql", [
    "SELECT DBURITYPE('/HR/STAFF').getXML() FROM hr.staff", "SELECT \"DBURITYPE\"('/HR/STAFF').getClob() FROM hr.staff",
    "SELECT SYS.URIFACTORY.GETURI('/oradb/HR/STAFF').getXML() FROM hr.staff"])
def test_oracle_types_that_read_the_table_in_their_text_are_refused(sql):
    from schemagate.answer import UnsafeSQL, check_read_only
    with pytest.raises(UnsafeSQL):
        check_read_only(sql, "oracle")
