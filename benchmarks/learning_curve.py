# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Does the server get better at picking tables as queries are run against it?

BIRD dev, all 11 databases pooled into one 75-table catalog, no hint which database a question is about.
Each database's questions are split in two by position (even: history, odd: test). The history half stands in
for queries that have already run: each is remembered as (question, the tables its reference SQL reads), which
is what `run_query` stores after a query written from a selection succeeds. The test half is then selected
with and without that memory.

A remembered table is added to the selection on top of ``top_k``, so the memory run returns more tables. The
honest comparison is therefore also made against a plain selection with a larger ``top_k`` whose average size
is at least as big. The last block is the old behaviour (a remembered table takes one of the ``top_k`` slots),
kept so the reason it was changed stays measurable. No model is called; the embedder is the default hashed one unless the environment says
otherwise (the JSON records which).

    BIRD_DIR=... python benchmarks/learning_curve.py [out.json]
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bird import DEV, TABLES, build_docs, gold_tables  # noqa: E402

from schemagate import Catalog  # noqa: E402
from schemagate.learn import Memory  # noqa: E402

TOP_K = 5
FRACTIONS = (0.0, 0.1, 0.25, 0.5, 1.0)


def main():
    specs = {s["db_id"]: s for s in json.loads(TABLES.read_text("utf-8"))}
    docs = {db: build_docs(s) for db, s in specs.items()}
    known = {db: {d.name.lower() for d in ds} for db, ds in docs.items()}
    cat = Catalog()
    for ds in docs.values():
        for d in ds:
            cat.add(d)
    cat.index()

    by_db = {}
    for r in json.loads(DEV.read_text("utf-8")):
        g = gold_tables(r["SQL"], known[r["db_id"]])
        if g:
            by_db.setdefault(r["db_id"], []).append((r["question"], sorted(g)))
    history = [c for cs in by_db.values() for c in cs[0::2]]
    test = [c for cs in by_db.values() for c in cs[1::2]]

    def run(k, memory=None, as_pin=False):
        hit = size = pinned = 0
        for q, gold in test:
            pin = (memory.pins_for(q) if as_pin else memory.tables_for(q)) if memory else []
            sel = cat.select(q, top_k=k, pin=pin) if as_pin else cat.select(q, top_k=k, remembered=pin)
            got = {x.split(".")[-1].lower() for x in sel.table_names}
            hit += set(gold) <= got
            size += len(got)
            pinned += bool(pin)
        n = len(test)
        return {"all_needed_tables_pct": round(100.0 * hit / n, 1), "avg_tables_returned": round(size / n, 2),
                "questions_with_a_remembered_match_pct": round(100.0 * pinned / n, 1)}

    out = {"benchmark": "BIRD dev, pooled 75 tables", "embedder": type(cat.embedder).__name__,
           "history_questions": len(history), "test_questions": len(test), "top_k": TOP_K, "plain": {}, "learned": [],
           "old_behaviour_remembered_tables_take_a_slot": []}
    for k in (TOP_K, TOP_K + 1, TOP_K + 2, TOP_K + 3):
        out["plain"]["top_k=%d" % k] = run(k)
        print("plain  top_k=%d" % k, out["plain"]["top_k=%d" % k], flush=True)
    for f in FRACTIONS[1:]:
        m = Memory(cat.embedder)
        step = max(1, round(1 / f))
        used = history[::step]
        t = time.time()
        for q, gold in used:
            m.remember(q, "SELECT 1 FROM " + ", ".join('"%s"' % g for g in gold), tables=gold, source="bench")
        row = dict(remembered_queries=len(used), **run(TOP_K, m))
        out["learned"].append(row)
        print("learned", row, "(%.0fs)" % (time.time() - t), flush=True)
        old = dict(remembered_queries=len(used), **run(TOP_K, m, as_pin=True))
        out["old_behaviour_remembered_tables_take_a_slot"].append(old)
        print("old    ", old, flush=True)
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1)


if __name__ == "__main__":
    main()
