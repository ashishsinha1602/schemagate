"""The server learns from the path most clients take: select_schema, the client's own SQL, run_query.

`answer` has always remembered its own question and query. A client that writes the SQL itself (Claude, Cursor,
Copilot, Antigravity) never calls `answer`, so before this nothing it ran was learned. Each test is one thing
that must be remembered, or one thing that must not.
"""
from __future__ import annotations

import pytest

from schemagate import Catalog, mcp_server
from schemagate.demo_schema import create_demo_db

Q = "which customers owe us money"
SQL = "SELECT name, balance_due FROM v_customer_balance WHERE balance_due > 0"


@pytest.fixture
def served(monkeypatch):
    url = create_demo_db()
    cat = Catalog().bootstrap(url)
    cat.restrict("hr_compensation", ["payroll"])
    for var in ("SCHEMAGATE_MEMORY", "SCHEMAGATE_AUDIT_LOG", "SCHEMAGATE_LEARN_FROM_RUNS"):
        monkeypatch.delenv(var, raising=False)
    mcp_server.build_catalog(catalog=cat)
    monkeypatch.setattr(mcp_server, "_URL", url, raising=False)
    monkeypatch.setattr(mcp_server, "_ENGINE", None, raising=False)
    monkeypatch.setattr(mcp_server, "_ASKED", {})
    return mcp_server._memory()


def _cols(table):
    out = mcp_server.run_query(f"SELECT * FROM {table} LIMIT 1")
    assert "error" not in out, out
    return out["columns"]


def test_a_query_written_from_a_selection_is_remembered_as_its_answer(served):
    sel = mcp_server.select_schema(Q, principal="okta:ana")
    table = sel["objects"][0].split(".")[-1]
    out = mcp_server.run_query(f"SELECT * FROM {table} LIMIT 3", principal="okta:ana")
    assert out["row_count"] > 0
    assert served.describe()["entries"] == 1
    assert served.pins_for(Q) == [table]


def test_the_next_similar_question_gets_that_table_pinned(served):
    """The point of it: a table the ranking would not pick is in the selection because a query used it."""
    odd = "core_country"                                  # nothing in the question's words points here
    before = mcp_server.select_schema("customers who owe us money this year", principal="okta:ana", top_k=3)
    assert not any(o.endswith(odd) for o in before["objects"])
    served.forget()
    mcp_server._ASKED.clear()
    wide = mcp_server.select_schema(Q, principal="okta:ana", top_k=40, expand_foreign_keys=True)
    assert any(o.endswith(odd) for o in wide["objects"])
    assert mcp_server.run_query(f"SELECT * FROM {odd} LIMIT 2", principal="okta:ana")["row_count"] > 0
    after = mcp_server.select_schema("customers who owe us money this year", principal="okta:ana", top_k=3)
    assert any(o.endswith(odd) for o in after["objects"])


def test_a_query_over_tables_no_question_was_given_is_not_remembered(served):
    mcp_server.select_schema(Q, principal="okta:ana", top_k=1, expand_foreign_keys=False)
    given = {o.split(".")[-1] for o in mcp_server.select_schema(Q, principal="okta:ana", top_k=1,
                                                                 expand_foreign_keys=False)["objects"]}
    other = "core_country" if "core_country" not in given else "core_address"
    assert mcp_server.run_query(f"SELECT * FROM {other} LIMIT 2", principal="okta:ana")["row_count"] > 0
    assert served.describe()["entries"] == 0


def test_an_empty_result_and_a_refused_query_are_not_remembered(served):
    sel = mcp_server.select_schema(Q, principal="okta:ana")
    table = sel["objects"][0].split(".")[-1]
    assert mcp_server.run_query(f"SELECT * FROM {table} WHERE 1 = 0", principal="okta:ana")["row_count"] == 0
    assert "error" in mcp_server.run_query(f"DELETE FROM {table}", principal="okta:ana")
    assert served.describe()["entries"] == 0


def test_one_callers_question_is_never_paired_with_anothers_query(served):
    sel = mcp_server.select_schema(Q, principal="okta:ana")
    table = sel["objects"][0].split(".")[-1]
    assert mcp_server.run_query(f"SELECT * FROM {table} LIMIT 2", principal="okta:bob")["row_count"] > 0
    assert served.describe()["entries"] == 0


def test_an_old_question_is_not_paired(served, monkeypatch):
    sel = mcp_server.select_schema(Q, principal="okta:ana")
    table = sel["objects"][0].split(".")[-1]
    monkeypatch.setattr(mcp_server, "ASKED_WINDOW", -1.0)
    mcp_server.run_query(f"SELECT * FROM {table} LIMIT 2", principal="okta:ana")
    assert served.describe()["entries"] == 0


def test_the_later_query_for_a_question_replaces_the_earlier_one(served):
    sel = mcp_server.select_schema(Q, principal="okta:ana")
    table = sel["objects"][0].split(".")[-1]
    mcp_server.run_query(f"SELECT * FROM {table} LIMIT 1", principal="okta:ana")
    mcp_server.run_query(f"SELECT * FROM {table} LIMIT 2", principal="okta:ana")
    assert served.describe()["entries"] == 1
    assert served.similar(Q)[0][1]["sql"].endswith("LIMIT 2")


def test_what_payroll_ran_is_never_pinned_for_someone_who_cannot_see_it(served):
    q = "what do we pay people"
    sel = mcp_server.select_schema(q, principal="okta:hr", roles=["payroll"], top_k=10)
    assert any(o.endswith("hr_compensation") for o in sel["objects"])
    assert mcp_server.run_query("SELECT * FROM hr_compensation LIMIT 2", principal="okta:hr",
                                roles=["payroll"])["row_count"] > 0
    assert served.pins_for(q) == ["hr_compensation"]
    other = mcp_server.select_schema(q, principal="okta:ana", roles=["sales"], top_k=10)
    assert not any(o.endswith("hr_compensation") for o in other["objects"])
    assert "hr_compensation" not in other["ddl"]


def test_it_can_be_switched_off(served, monkeypatch):
    monkeypatch.setenv("SCHEMAGATE_LEARN_FROM_RUNS", "0")
    sel = mcp_server.select_schema(Q, principal="okta:ana")
    mcp_server.run_query(f"SELECT * FROM {sel['objects'][0].split('.')[-1]} LIMIT 2", principal="okta:ana")
    assert served.describe()["entries"] == 0 and not mcp_server._ASKED


def test_the_question_list_stays_small(served):
    for i in range(30):
        mcp_server.select_schema(f"{Q} number {i}", principal="okta:ana")
    assert len(mcp_server._ASKED["okta:ana"]) == mcp_server.ASKED_KEEP
