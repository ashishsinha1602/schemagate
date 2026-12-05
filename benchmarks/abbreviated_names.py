# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Abbreviated identifiers: does selection still find the tables when the schema says CUST_ACCT and TXN_AMT?

Suggested on r/microsaas: text-to-SQL is crowded, and what separates tools is "handling messy real-world
schemas rather than the SQL generation itself". One common kind of mess is names shortened the way DBAs
shorten them: `customer` becomes `cust`, `transaction` `txn`, `quantity` `qty`, `description` `desc`.
The question still says the long word.

This takes BIRD dev and rewrites every table and column name with the abbreviations in ``DBA`` below (a
word not in the list is left as it is), leaving questions and gold tables untouched. It reports, at the
same top_k, how often the selection holds every gold table: on the original names, and on the abbreviated
ones. No model is called. BIRD has no column comments in ``dev_tables.json``, so names are all there is.

    python benchmarks/abbreviated_names.py            # BIRD dev at benchmarks/dev_20240627 or BIRD_DIR

What this is not: an independent benchmark of messy schemas. The rewrite uses a fixed list of common
abbreviations, and the library's query-side expansion knows common abbreviations too, so this measures
whether that mechanism works end to end on real questions, and that the original names are unaffected.
"""
from __future__ import annotations

import copy
import json
import re
import sys
import time

from bird import DEV, TABLES, build_docs, gold_tables

from schemagate import Catalog

#: word -> the abbreviation used for it in the rewritten schema (one per word)
DBA = {
    "account": "acct", "address": "addr", "amount": "amt", "average": "avg", "balance": "bal",
    "category": "cat", "circuit": "crct", "client": "clnt", "code": "cd", "constructor": "cnstr",
    "consumption": "cnsmp", "count": "cnt", "country": "ctry", "customer": "cust", "date": "dt",
    "department": "dept", "description": "desc", "district": "dist", "driver": "drvr", "employee": "emp",
    "event": "evt", "expense": "exp", "foreign": "frgn", "frequency": "freq", "income": "incm",
    "language": "lang", "league": "lg", "legality": "lgl", "location": "loc", "manager": "mgr",
    "match": "mtch", "member": "mbr", "molecule": "mol", "number": "nbr", "order": "ord",
    "patient": "pat", "payment": "pmt", "player": "plyr", "position": "pos", "price": "prc",
    "product": "prod", "publisher": "pub", "qualifying": "qual", "quantity": "qty", "race": "rc",
    "result": "rslt", "school": "schl", "score": "scr", "season": "ssn", "segment": "seg",
    "standing": "stndg", "station": "stn", "status": "stat", "superhero": "sprhr", "team": "tm",
    "transaction": "txn", "user": "usr", "vote": "vt", "year": "yr", "zone": "zn",
    "attribute": "attr", "badge": "bdg", "comment": "cmt", "history": "hist", "laboratory": "lab",
    "examination": "exam", "budget": "bdgt", "attendance": "attnd", "major": "mjr", "gender": "gndr",
    "alignment": "algn", "power": "pwr", "colour": "clr", "color": "clr", "translation": "xlat",
    "ruling": "rlng", "connected": "conn", "bond": "bnd", "atom": "atm", "loan": "ln", "card": "crd",
    "disposition": "disp", "gasstation": "gasstn", "month": "mth", "lap": "lp", "time": "tm",
    "pit": "pt", "stop": "stp", "sprint": "sprnt", "link": "lnk", "tag": "tg", "post": "pst",
}


def _singular(w: str) -> str:
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def abbreviate(name: str) -> str:
    """`customer_orders` -> `cust_ord`, `superHeroPower` -> `sprhr_pwr`; unknown words are kept."""
    words = re.findall(r"[A-Za-z]+|\d+", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name))
    out = []
    for w in words:
        lw = w.lower()
        out.append(DBA.get(lw) or DBA.get(_singular(lw)) or lw)
    return "_".join(out) or name


def abbreviated(docs):
    """A copy of the docs with every table and column name rewritten; returns (docs, old -> new table)."""
    renamed, taken = {}, set()
    for d in docs:
        new = abbreviate(d.name)
        while new in taken:                      # two tables must not collapse into one name
            new += "_2"
        taken.add(new)
        renamed[d.name] = new
    out = []
    for d in docs:
        c = copy.deepcopy(d)
        c.name = renamed[d.name]
        seen = set()
        for col in c.columns:
            n = abbreviate(col.name)
            while n in seen:
                n += "_2"
            seen.add(n)
            col._old, col.name = col.name, n
        cmap = {col._old: col.name for col in c.columns}
        for fk in c.foreign_keys:
            fk.columns = [cmap.get(x, x) for x in fk.columns]
            fk.ref_table = renamed.get(fk.ref_table, fk.ref_table)
        out.append(c)
    by_table = {d.name: {col._old: col.name for col in c.columns} for d, c in zip(docs, out)}
    for d, c in zip(docs, out):
        for fk0, fk in zip(d.foreign_keys, c.foreign_keys):
            m = by_table.get(fk0.ref_table, {})
            fk.ref_columns = [m.get(x, x) for x in fk0.ref_columns]
        for col in c.columns:
            del col._old
    return out, renamed


def score(cat, cases, k):
    full = tot = 0
    for q, gold in cases:
        if not gold:
            continue
        tot += 1
        picked = {n.split(".")[-1].lower() for n in cat.select(q, top_k=k).table_names}
        full += (gold <= picked)
    return full, tot


def main():
    specs = {s["db_id"]: s for s in json.loads(TABLES.read_text("utf-8"))}
    dev = json.loads(DEV.read_text("utf-8"))
    docs = {db: build_docs(s) for db, s in specs.items()}
    known = {db: {d.name.lower() for d in ds} for db, ds in docs.items()}
    short, names = {}, {}
    for db, ds in docs.items():
        short[db], names[db] = abbreviated(ds)
    changed = sum(1 for db in names for a, b in names[db].items() if a.lower() != b)
    total = sum(len(v) for v in docs.values())
    print(f"BIRD dev: {len(dev)} questions, {len(specs)} databases, {total} tables; "
          f"{changed} table names changed by the rewrite")

    cases = {"original names": {}, "abbreviated names": {}}
    for r in dev:
        db = r["db_id"]
        g = gold_tables(r["SQL"], known.get(db, set()))
        cases["original names"].setdefault(db, []).append((r["question"], g))
        lower = {a.lower(): b.lower() for a, b in names[db].items()}
        cases["abbreviated names"].setdefault(db, []).append((r["question"], {lower[t] for t in g}))

    out = {}
    for label, source in (("original names", docs), ("abbreviated names", short)):
        pooled = Catalog()
        for ds in source.values():
            for d in ds:
                pooled.add(d)
        pooled.index()
        flat = [c for cs in cases[label].values() for c in cs]
        for k in (5, 10):
            F = T = 0
            for db, cs in cases[label].items():
                cat = Catalog()
                for d in source[db]:
                    cat.add(d)
                cat.index()
                f, t = score(cat, cs, k if k == 5 else 3)
                F += f
                T += t
            kk = k if k == 5 else 3
            f, t = score(pooled, flat, k)
            out[f"{label} | per-database top_k={kk}"] = (F, T)
            out[f"{label} | pooled {len(pooled)} tables top_k={k}"] = (f, t)
    for key in sorted(out):
        f, t = out[key]
        print(f"  {key}: every gold table present {f}/{t} ({100 * f / t:.1f}%)")
    return out


if __name__ == "__main__":
    t0 = time.time()
    main()
    print(f"({time.time() - t0:.0f}s)", file=sys.stderr)
