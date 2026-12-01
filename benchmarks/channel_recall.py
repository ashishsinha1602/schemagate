# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Recall curves per retrieval channel, on the gold set `schema_retrieval.py` uses.

Suggested on r/LangChain: before tuning rank fusion, score each channel alone on the same gold set
and compare the curves. A channel whose curve has a different shape should be down-weighted or
dropped, which is a different fix from changing the fusion constant.

schemagate fuses five ranked lists. This file ranks the tables of a question's database by each list
on its own, exactly as `Catalog.select` builds it (same index, same abstention rule), and reports
recall@k for several k. The last row is the full selection for comparison. No model is called unless
`--embedder st:...` names a sentence-transformers model.

  vector   cosine distance of the question to the table's text
  body     BM25 over the table name and its column names, summed
  name     BM25 over the table name only
  prose    BM25 over the table's own description and hint (this benchmark supplies none, so the
           channel is silent here; column comments belong to the column channel)
  column   BM25 over single columns (name and comment); a table scores by its best column

`answered` is the share of questions the channel ranked anything for: a lexical channel abstains
when the question shares no useful word with the index, and then it casts no vote in the fusion.
Recall is over all questions, so an abstention counts as zero.

    python benchmarks/channel_recall.py --subset livesqlbench_large_table --embedder st:all-MiniLM-L6-v2
    python benchmarks/channel_recall.py --data <dir holding the five subsets>
"""
from __future__ import annotations

import argparse
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import schema_retrieval as sr  # noqa: E402
from schemagate import Catalog  # noqa: E402
from schemagate import catalog as _c  # noqa: E402

CHANNELS = ("vector", "body", "name", "prose", "column")
KS = (1, 3, 5, 10, 20)


def channel_orders(cat: Catalog, question: str) -> dict:
    """Each channel's own ranking of the catalog's objects, best first. Mirrors `Catalog.select`."""
    order = cat._ordered()
    vocab = cat._bm25.idf if cat._bm25 is not None else None
    base = _c.tokenize(question)
    joins = [t for t in _c.expand_joins(base, vocab=vocab) if t not in base]
    qvec = cat.embedder.embed([question + (" " + " ".join(joins) if joins else "")])[0]
    hits = cat.store.search(cat._ns, qvec, k=len(order) or 1, max_distance=2.0)
    out = {"vector": [h["qname"] for h in sorted(hits, key=lambda h: float(h.get("_distance", 0.0)))]}

    def bm25(index):
        if index is None or _c._abstains(index, question):
            return []
        scored = [(order[i], s) for i, s in enumerate(index.scores(question)) if s > 0]
        return [q for q, _ in sorted(scored, key=lambda x: -x[1])]

    out["body"] = bm25(cat._bm25)
    out["name"] = bm25(cat._bm25_name)
    out["prose"] = bm25(cat._bm25_prose)
    col = getattr(cat, "_bm25_col", None)
    best = {}
    if col is not None and not _c._abstains(col, question):
        for j, s in enumerate(col.scores(question)):
            q = order[cat._col_owner[j]]
            if s > best.get(q, 0.0):
                best[q] = s
    out["column"] = [q for q, _ in sorted(best.items(), key=lambda x: -x[1])]
    return out


def run(subset: str, embedder):
    docs, by_db, queries, qrels = sr.load(sr.DATA / subset)
    cats = {}
    rec = {c: {k: 0.0 for k in KS} for c in CHANNELS + ("fused",)}
    answered = {c: 0 for c in CHANNELS}
    n = 0
    for qid, text in queries.items():
        gold = qrels.get(qid)
        if not gold:
            continue
        db = next(iter(gold)).partition("__")[0]
        if db not in cats:
            cat = Catalog(embedder=embedder, name=db)
            cat.add_all(by_db[db])
            cats[db] = cat.index()
        cat = cats[db]
        gold_q = {f"{db}.{g.partition('__')[2]}" for g in gold}
        known = set(cat._ordered())
        if not gold_q <= known:  # the catalog names objects differently: fail loudly, not silently
            raise SystemExit(f"{subset}: gold {sorted(gold_q - known)[:3]} not in catalog names "
                             f"{sorted(known)[:3]}")
        for c, ranked in channel_orders(cat, text).items():
            answered[c] += bool(ranked)
            for k in KS:
                rec[c][k] += len(gold_q & set(ranked[:k])) / len(gold_q)
        for k in KS:  # one selection per k: `select` fills its last slots by coverage, so top 20 cut to 10 differs
            sel = cat.select(text, top_k=k, expand_fks=False)
            fused = [f"{s.doc.schema}.{s.doc.name}" for s in sel.hits][:k]
            rec["fused"][k] += len(gold_q & set(fused)) / len(gold_q)
        n += 1
    return n, rec, answered


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--subset", action="append", choices=sr.SUBSETS, help="default: all five")
    ap.add_argument("--embedder", default="hashed", help="hashed (default) or st:<model>")
    ap.add_argument("--data", help="directory holding the subsets (default: download into benchmarks/data)")
    args = ap.parse_args()
    if args.data:
        sr.DATA = pathlib.Path(args.data)
    sr.download()
    embedder = sr.make_embedder(args.embedder)
    print(f"embedder={args.embedder}  recall@k, table level, no FK expansion")
    for s in args.subset or sr.SUBSETS:
        t0 = time.time()
        n, rec, answered = run(s, embedder)
        print(f"\n{s}  (n={n}, {time.time() - t0:.0f}s)")
        print(f"  {'channel':8s} {'answered':>9s} " + " ".join(f"{'@' + str(k):>6s}" for k in KS))
        for c in CHANNELS + ("fused",):
            a = f"{100 * answered[c] / n:8.1f}%" if c in answered else f"{'':>9s}"
            print(f"  {c:8s} {a} " + " ".join(f"{100 * rec[c][k] / n:6.1f}" for k in KS), flush=True)


if __name__ == "__main__":
    main()
