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
