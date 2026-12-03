"""Column-level grants (PostgreSQL): a role granted only some columns of a table sees the table and only those
columns; a column granted to no one stays with the owner. Found with a LangGraph agent on a live warehouse where
payroll held every column of hr.employees except ssn and could not see the table at all."""
from types import SimpleNamespace

import pytest

from schemagate import Catalog, Column, ObjectDoc, Principal
from schemagate import grants as G


@pytest.fixture
def fake(monkeypatch):
    table = {("hr", "employees"): {"wh_owner"}, ("hr", "salaries"): {"wh_owner", "payroll"},
             ("sales", "orders"): {"wh_owner", "analyst"}, ("ref", "codes"): {"PUBLIC"},
             ("hr", "badge"): {"wh_owner"}}
    cols = {("hr", "employees"): {c: {"payroll"} for c in ("id", "name", "department_id")},
            ("hr", "badge"): {"code": {"PUBLIC"}}}
    graph = {"analyst": {"payroll"}}                      # payroll inherits analyst
    monkeypatch.setitem(G.GRANT_READERS, "fakepg", lambda e: table)
    monkeypatch.setitem(G.ROLE_GRAPH_READERS, "fakepg", lambda e: graph)
    monkeypatch.setitem(G.COLUMN_GRANT_READERS, "fakepg", lambda e: cols)
    return SimpleNamespace(dialect=SimpleNamespace(name="fakepg"))


def _cat():
    c = Catalog(name="t")

    def t(s, n, cs):
        return ObjectDoc(name=n, schema=s, kind="TABLE", columns=[Column(x, "TEXT") for x in cs])

    c.add_all([t("hr", "employees", ["id", "name", "department_id", "ssn"]), t("hr", "salaries", ["id", "amount"]),
               t("sales", "orders", ["id", "total"]), t("ref", "codes", ["code"]), t("hr", "badge", ["code", "pin"])])
    c.index()
    return c


PAT = Principal("demo:pat", roles=frozenset({"payroll"}))
ANA = Principal("demo:ana", roles=frozenset({"analyst"}))


def test_a_role_with_column_grants_sees_the_table_and_only_those_columns(fake):
    cat = _cat()
    rep = G.restrict_from_grants(cat, fake, report=True)
    emp = cat._docs["hr.employees"]
    assert cat._visible(emp, PAT)
    assert [c.name for c in emp.visible_columns(PAT)] == ["id", "name", "department_id"]
    # hr.employees (to payroll) and hr.badge (one column to PUBLIC)
    assert rep.objects_opened_by_column_grants == 2 and rep.columns_restricted == 2


def test_a_column_granted_to_no_one_stays_with_the_owner(fake):
    cat = _cat()
    G.restrict_from_grants(cat, fake)
    ssn = next(c for c in cat._docs["hr.employees"].columns if c.name == "ssn")
    assert ssn.roles == ["wh_owner"]


def test_roles_without_any_grant_still_see_nothing(fake):
    cat = _cat()
    G.restrict_from_grants(cat, fake)
    assert not cat._visible(cat._docs["hr.employees"], ANA)
    assert not cat._visible(cat._docs["hr.salaries"], ANA)
    assert cat._visible(cat._docs["sales.orders"], PAT)         # inherited through analyst


def test_a_column_granted_to_public_opens_the_table_but_not_the_other_columns(fake):
    cat = _cat()
    G.restrict_from_grants(cat, fake)
    badge = cat._docs["hr.badge"]
    assert badge.roles is None                                 # anyone may read code
    assert [c.name for c in badge.visible_columns(ANA)] == ["code"]
    pin = next(c for c in badge.columns if c.name == "pin")
    assert pin.roles == ["wh_owner"]


def test_tables_without_column_grants_are_unchanged(fake):
    cat = _cat()
    G.restrict_from_grants(cat, fake)
    assert cat._docs["ref.codes"].roles is None
    assert all(c.roles is None for c in cat._docs["sales.orders"].columns)


def test_an_unreadable_column_grant_map_warns_and_keeps_the_table_restriction(monkeypatch, fake):
    def boom(e):
        raise PermissionError("pg_attribute")
    monkeypatch.setitem(G.COLUMN_GRANT_READERS, "fakepg", boom)
    cat = _cat()
    rep = G.restrict_from_grants(cat, fake, report=True)
    assert not cat._visible(cat._docs["hr.employees"], PAT)    # fails closed
    assert any("column grants" in w for w in rep.warnings)
