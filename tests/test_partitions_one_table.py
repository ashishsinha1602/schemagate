# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""A partitioned table is one table, on every database.

PostgreSQL is the engine that lists partitions as tables. The live tests run against a real server:

    SCHEMAGATE_PG_URL=postgresql+psycopg://postgres:pw@127.0.0.1:5432/app    pytest tests/test_partitions_one_table.py
    SCHEMAGATE_MYSQL_URL=mysql+pymysql://root:pw@127.0.0.1:3306/app          (same)
"""
import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from schemagate import Catalog
from schemagate.dialects import PARTITIONS, partitions
from schemagate.introspect import reflect

PG_URL = os.environ.get("SCHEMAGATE_PG_URL")
MYSQL_URL = os.environ.get("SCHEMAGATE_MYSQL_URL")


def _names(docs):
    return sorted(d.name for d in docs)


def test_a_failing_hook_leaves_every_table_listed(monkeypatch):
    def refuse(engine):
        raise RuntimeError("permission denied for pg_inherits")

    monkeypatch.setitem(PARTITIONS, "sqlite", refuse)
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE sales (id INTEGER PRIMARY KEY)"))
    assert partitions(eng) == {}
    assert _names(reflect(eng)) == ["sales"]


def test_reflection_uses_the_hook_for_any_dialect(monkeypatch):
    monkeypatch.setitem(PARTITIONS, "sqlite", lambda e: {("main", "sales_p1"): [("main", "sales")]})
    eng = create_engine("sqlite://")
    with eng.begin() as c:
        c.execute(text("CREATE TABLE sales (id INTEGER PRIMARY KEY)"))
        c.execute(text("CREATE TABLE sales_p1 (id INTEGER PRIMARY KEY)"))
    assert _names(reflect(eng)) == ["sales"]
    assert _names(reflect(eng, include=["sales_p*"])) == ["sales_p1"]


@pytest.fixture
def pg():
    if not PG_URL:
        pytest.skip("set SCHEMAGATE_PG_URL to run")
    eng, s = create_engine(PG_URL), "part_" + uuid.uuid4().hex[:8]
    with eng.begin() as c:
        c.execute(text(f"CREATE SCHEMA {s}"))
        c.execute(text(f"CREATE SCHEMA {s}_parts"))
        c.execute(text(f"SET search_path TO {s}"))
        for q in (
            "CREATE TABLE contacts (id int, tenant_id int, email text, PRIMARY KEY (id, tenant_id)) "
            "PARTITION BY HASH (tenant_id)",
            *(f'CREATE TABLE "contaCTS_p{i:04d}" PARTITION OF contacts FOR VALUES WITH (MODULUS 40, REMAINDER {i})'
              for i in range(40)),
            "CREATE TABLE deals (id int PRIMARY KEY, contact_id int, tenant_id int, "
            "FOREIGN KEY (contact_id, tenant_id) REFERENCES contacts (id, tenant_id))",
            # two levels, the lower one in another schema, and a DEFAULT partition
            "CREATE TABLE events (id int, y int, region text) PARTITION BY LIST (y)",
            "CREATE TABLE events_2026 PARTITION OF events FOR VALUES IN (2026) PARTITION BY LIST (region)",
            f"CREATE TABLE {s}_parts.events_2026_eu PARTITION OF events_2026 FOR VALUES IN ('eu')",
            "CREATE TABLE events_default PARTITION OF events DEFAULT",
            # the older kind, made with INHERITS
            "CREATE TABLE logs (id int, d date)",
            "CREATE TABLE logs_old (CHECK (d < '2020-01-01')) INHERITS (logs)",
            # inheritance between different things: not a partition
            "CREATE TABLE cities (name text)",
            "CREATE TABLE capitals (country text, CHECK (country <> '')) INHERITS (cities)",
            # looks like a partition by name, and is not one
            "CREATE TABLE deals_p0001 (id int PRIMARY KEY)",
        ):
            c.execute(text(q))
    yield eng, s
    with eng.begin() as c:
        c.execute(text(f"DROP SCHEMA {s}, {s}_parts CASCADE"))


EXPECTED = ["capitals", "cities", "contacts", "deals", "deals_p0001", "events", "logs"]


def test_postgres_lists_each_partitioned_table_once(pg):
    eng, s = pg
    docs = reflect(eng, schemas=[s, f"{s}_parts"])
    assert _names(docs) == EXPECTED
    deals = next(d for d in docs if d.name == "deals")
    assert [k.ref_table for k in deals.foreign_keys] == ["contacts"]


def test_postgres_partitions_reach_nothing_built_on_the_catalog(pg):
    eng, s = pg
    cat = Catalog().bootstrap(eng, schemas=[s, f"{s}_parts"])
    assert _names(cat.objects()) == EXPECTED
    assert "contacts" in cat.select("email of the contacts of a tenant").prompt_fragment()
    assert "contaCTS_p" not in cat.select("contaCTS_p0001").prompt_fragment()


def test_asking_only_for_partitions_still_gets_them(pg):
    eng, s = pg
    assert _names(reflect(eng, schemas=[f"{s}_parts"])) == ["events_2026_eu"]
    assert len(reflect(eng, schemas=[s], include=["contaCTS_p*"])) == 40


def test_a_login_that_can_read_only_a_partition_keeps_it(pg):
    eng, s = pg
    role = s + "_r"
    with eng.begin() as c:
        c.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'pw'"))
        c.execute(text(f"GRANT USAGE ON SCHEMA {s} TO {role}"))
        c.execute(text(f'GRANT SELECT ON {s}."contaCTS_p0003", {s}.events TO {role}'))
    limited = create_engine(eng.url.set(username=role, password="pw"))
    try:
        hidden = partitions(limited)
        assert (s, "contaCTS_p0003") not in hidden
        assert (s, "events_2026") in hidden
    finally:
        limited.dispose()
        with eng.begin() as c:
            c.execute(text(f"DROP OWNED BY {role}"))
            c.execute(text(f"DROP ROLE {role}"))


def test_mysql_lists_a_partitioned_table_once():
    if not MYSQL_URL:
        pytest.skip("set SCHEMAGATE_MYSQL_URL to run")
    eng, t = create_engine(MYSQL_URL), "part_" + uuid.uuid4().hex[:8]
    with eng.begin() as c:
        c.execute(text(f"CREATE TABLE {t} (id int, PRIMARY KEY (id)) PARTITION BY HASH (id) PARTITIONS 16"))
    try:
        assert [n for n in _names(reflect(eng)) if n.startswith(t)] == [t]
    finally:
        with eng.begin() as c:
            c.execute(text(f"DROP TABLE {t}"))
