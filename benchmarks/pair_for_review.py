# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Pair two prediction files into one script a person can run in PL/SQL Developer.

`uniql_oracle.py` (schemagate) and `oci_nl2sql.py` (OCI NL2SQL) both write the same
record shape, so UniQL's evaluator can score either. That gives a number. This gives
the other thing a reviewer wants: the two queries for one question, side by side, in
a file you open in PL/SQL Developer and run.

Each question becomes a block with the question, both queries, and the gold query
last, so you can run all three and compare rows yourself. Blocks are separated so
PL/SQL Developer's "execute at cursor" (F8) runs exactly one statement.

    python benchmarks/pair_for_review.py --a oracle_flash.json --b oci_nl2sql.json \
        --label-a schemagate --label-b "OCI NL2SQL" \
        --out review.sql [--csv review.csv] [--only-differing] [--limit 50]

--only-differing keeps just the questions where the two systems wrote different SQL,
which is where a reviewer's time is worth spending; identical queries need no eyeball.
The CSV is the same pairing as a sheet, for anyone who would rather not read SQL.
"""
from __future__ import annotations

import argparse
import csv
import json
import pathlib
import re

#: Enough to tell "the same query" from "the same answer written differently".
#: Whitespace, case and a trailing semicolon are noise; anything else is a real edit.
_WS = re.compile(r"\s+")


def normalise(sql):
    return _WS.sub(" ", (sql or "").strip().rstrip(";").strip()).lower()


def first_sql(rec):
    preds = rec.get("pred_sqls") or []
    return preds[0] if preds else ""


def load(path):
    rows = json.loads(pathlib.Path(path).read_text("utf-8"))
    return {r["question_id"]: r for r in rows}


def wrap(sql, width=96):
    """PL/SQL Developer shows long single-line queries badly; break on clause words."""
    s = _WS.sub(" ", (sql or "").strip())
    if len(s) <= width:
        return s
    out, line = [], ""
    for word in s.split(" "):
        if line and len(line) + 1 + len(word) > width:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    if line:
        out.append(line)
    return "\n  ".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--a", required=True, help="first prediction file (e.g. schemagate)")
    ap.add_argument("--b", required=True, help="second prediction file (e.g. OCI NL2SQL)")
    ap.add_argument("--questions", help="UniQL oracle.json, to show the question text")
    ap.add_argument("--label-a", default="A")
    ap.add_argument("--label-b", default="B")
    ap.add_argument("--out", required=True, help="the .sql file to open in PL/SQL Developer")
    ap.add_argument("--csv", help="the same pairing as a sheet")
    ap.add_argument("--only-differing", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()

    A, B = load(a.a), load(a.b)
    text = {}
    if a.questions:
        for q in json.loads(pathlib.Path(a.questions).read_text("utf-8")):
            text[q["question_id"]] = q.get("question", "")

    ids = [i for i in sorted(set(A) | set(B))]
    rows, same = [], 0
    for qid in ids:
        ra, rb = A.get(qid), B.get(qid)
        sa, sb = first_sql(ra) if ra else "", first_sql(rb) if rb else ""
        differs = normalise(sa) != normalise(sb)
        if not differs:
            same += 1
            if a.only_differing:
                continue
        rows.append({"question_id": qid,
                     "db_id": (ra or rb or {}).get("db_id", ""),
                     "question": text.get(qid, ""),
                     "differs": "yes" if differs else "no",
                     a.label_a: sa, a.label_b: sb,
                     "gold": (ra or rb or {}).get("ground_truth_sql", "")})
        if a.limit and len(rows) >= a.limit:
            break

    out = pathlib.Path(a.out)
    with out.open("w", encoding="utf-8") as f:
        f.write(f"-- {a.label_a} vs {a.label_b}: {len(rows)} question(s) for review\n")
        f.write("-- Open in PL/SQL Developer. Put the cursor in a query and press F8.\n")
        f.write(f"-- Identical on {same} of {len(ids)} question(s)"
                f"{' (hidden)' if a.only_differing else ''}.\n")
        f.write("-- The gold query is the benchmark's own answer, shown last.\n\n")
        for r in rows:
            f.write("/" + "*" * 78 + "\n")
            f.write(f" Q{r['question_id']}   db: {r['db_id']}   different SQL: {r['differs']}\n")
            if r["question"]:
                f.write(f" {wrap(r['question'], 74)}\n")
            f.write(" " + "*" * 78 + "/\n\n")
            for label in (a.label_a, a.label_b, "gold"):
                f.write(f"-- {label}\n  {wrap(r[label]) or '-- (no query)'}\n;\n\n")

    print(f"{len(rows)} question(s) written to {out}")
    print(f"identical SQL on {same} of {len(ids)}; "
          f"{len(ids) - same} differ and are worth reading")

    if a.csv:
        with pathlib.Path(a.csv).open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["question_id", "db_id", "question", "differs",
                                              a.label_a, a.label_b, "gold"])
            w.writeheader()
            for r in rows:
                w.writerow(r)
        print(f"sheet: {a.csv}")


if __name__ == "__main__":
    main()
