# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""UniQL Oracle misses: how many return the wrong number of columns, and can that be seen without gold?

Suggested on r/LLMDevs: before chasing "right shape, wrong values", check the misses whose result has
the wrong number of columns, because that check needs no model call.

This reads a saved run (predictions + the evaluator's verdicts) and counts select-list items in the
predicted and the gold SQL with sqlglot. Nothing is executed and no model is called, so `SELECT *` and
anything sqlglot cannot parse is reported as "unknown" and left out of the split.

For a miss with too many columns it then asks what a check *without the gold query* could see:

  sort key    an extra column that is also the ORDER BY expression ("which X has the highest Y"
              answered with X and Y)
  aggregate   the question asks for one thing ("how many", "what is the average ...") and the
              query returns an aggregate plus other columns

For a miss with too few columns:

  joined name the query glues columns together with `||` (a full name) where gold returns them
              as separate columns

    python benchmarks/uniql_oracle_column_shape.py \
        benchmarks/results/uniql_oracle/gemini-3.8-flash_oracle_20261112.json \
        [<UniQL>/data/queries/oracle.json]      # question text, needed for the "one value" rule
"""
from __future__ import annotations

import collections
import json
import pathlib
import re
import sys

import sqlglot
from sqlglot import exp


def outer_select(sql: str):
    """The outermost SELECT of a statement, or None when it cannot be parsed."""
    try:
        tree = sqlglot.parse_one(sql.strip().rstrip(";"), read="oracle")
    except Exception:
        return None
    while isinstance(tree, (exp.Subquery, exp.Paren)):
        tree = tree.this
    if isinstance(tree, exp.SetOperation):  # UNION / INTERSECT / EXCEPT: the left arm sets the shape
        tree = tree.left
        while isinstance(tree, (exp.Subquery, exp.Paren)):
            tree = tree.this
    return tree if isinstance(tree, exp.Select) else None


def n_columns(select):
    """Number of select-list items, or None when a star makes it unknowable without the schema."""
    if select is None:
        return None
    if any(isinstance(e, exp.Star) or (isinstance(e, exp.Column) and isinstance(e.this, exp.Star))
           for e in select.expressions):
        return None
    return len(select.expressions)


def bare(e):
    """An expression without its alias, as normalised SQL text."""
    return (e.this if isinstance(e, exp.Alias) else e).sql(dialect="oracle").lower()


def sort_key_columns(select):
    """Select items that are also an ORDER BY key (by expression, alias, or position)."""
    order = select.args.get("order")
    if not order:
        return 0
    keys = set()
    for o in order.expressions:
        k = o.this
        if isinstance(k, exp.Literal) and k.is_int:
            idx = int(k.this) - 1
            if 0 <= idx < len(select.expressions):
                keys.add(bare(select.expressions[idx]))
        else:
            keys.add(k.sql(dialect="oracle").lower())
    n = 0
    for e in select.expressions:
        alias = e.alias.lower() if isinstance(e, exp.Alias) and e.alias else None
        if bare(e) in keys or (alias and (alias in keys or f'"{alias}"' in keys)):
            n += 1
    return n


ONE_THING = re.compile(r"^\s*(how many|what is the (average|total|number|percentage|ratio|sum|highest|lowest|"
                       r"maximum|minimum)|what percentage|calculate the|what's the (average|total|percentage))",
                       re.I)


def main(pred_path: str, queries_path: str | None = None):
    pred_path = pathlib.Path(pred_path)
    preds = json.loads(pred_path.read_text(encoding="utf-8"))
    verdicts = json.loads(pred_path.with_suffix(".verdicts.json").read_text(encoding="utf-8"))["verdicts"]
    res = {v["question_id"]: v["res"] for v in verdicts}
    questions = {}
    if queries_path:
        for q in json.loads(pathlib.Path(queries_path).read_text(encoding="utf-8")):
            questions[q["question_id"]] = q["question"]

    tally = collections.Counter()
    more_detail = collections.Counter()
    fewer_detail = collections.Counter()
    for p in preds:
        qid = p["question_id"]
        ok = res.get(qid) == 1
        ps, gs = outer_select(p["pred_sqls"][-1]), outer_select(p["ground_truth_sql"])
        pn, gn = n_columns(ps), n_columns(gs)
        group = "correct" if ok else "miss"
        if pn is None or gn is None:
            tally[group, "unknown"] += 1
            continue
        shape = "same" if pn == gn else ("more" if pn > gn else "fewer")
        tally[group, shape] += 1
        if ok or shape == "same":
            continue
        if shape == "fewer":
            joined = sum(1 for e in ps.expressions
                         if isinstance(e.this if isinstance(e, exp.Alias) else e, (exp.DPipe, exp.Concat)))
            fewer_detail["query joins columns with || where gold keeps them separate" if joined
                         else "not visible from the SQL and question alone"] += 1
            continue
        extra = pn - gn
        sk = sort_key_columns(ps)
        has_agg = any((e.this if isinstance(e, exp.Alias) else e).find(exp.AggFunc) for e in ps.expressions)
        one = bool(ONE_THING.search(questions.get(qid, "")))
        if sk and extra <= sk:
            more_detail["extra columns are the sort key"] += 1
        elif one and has_agg and pn > 1:
            more_detail["question asks for one value, query returns an aggregate plus other columns"] += 1
        else:
            more_detail["not visible from the SQL and question alone"] += 1

    def row(group):
        total = sum(n for (g, _), n in tally.items() if g == group)
        return total, {s: tally[group, s] for s in ("same", "more", "fewer", "unknown")}

    for group in ("miss", "correct"):
        total, parts = row(group)
        print(f"{group:8s} {total:5d}  " + "  ".join(f"{k}={v}" for k, v in parts.items()))
    print("\nmisses with MORE columns than gold, by what a gold-free check can see:")
    for k, v in more_detail.most_common():
        print(f"  {v:4d}  {k}")
    print("\nmisses with FEWER columns than gold:")
    for k, v in fewer_detail.most_common():
        print(f"  {v:4d}  {k}")
    if not questions:
        print("\n(no question file given: the 'one value' rule could not be applied)")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
