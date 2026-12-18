# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Both systems, same questions, one file to film. Run it on the machine that
can reach the database.

    python benchmarks/head_to_head.py \
        --store ocid1.generativeaisemanticstore.oc1... --region us-chicago-1 \
        --wallet "E:/Downloads/Wallet_X" --alias mydb_high --user appuser \
        --schema APPUSER --out review.sql

What it does, per question:

  schemagate   reflect once, select the tables, ask the configured model for one
               Oracle query -- the shipped pipeline, nothing special for this.
  OCI NL2SQL   GenerateSqlFromNl against your semantic store. It returns SQL and
               does not run it, so neither system has executed anything yet.

Out comes `review.sql`: one block per question holding the question, both
queries, and nothing else. Open it in PL/SQL Developer, put the cursor in a
query, press F8. Three grids, one question, side by side. That is the video.

It also prints the two things a reviewer asks for -- how long each system took,
and how many tokens schemagate's prompt was. NL2SQL does not expose its prompt,
so that column stays blank rather than estimated.

--questions takes a file of one question per line; the built-in ten are the ones
worth filming on an invoice-and-orders schema. Keep the list short for a video:
ten questions is ninety seconds of screen and makes the point.

Nothing here needs an API key in a file. schemagate uses whatever provider you
have configured; NL2SQL uses your own OCI profile.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

DEMO_QUESTIONS = [
    "which customers owe us money",
    "revenue by month",
    "unpaid invoices over 90 days old",
    "how much did we pay each supplier",
    "products below their reorder point",
    "late shipments by carrier",
    "which customers ordered the most last year",
    "credit notes raised and why",
    "open purchase orders by supplier country",
    "what does each person get paid",
]

_WS = re.compile(r"\s+")
_SELECT = re.compile(r"\b(SELECT|WITH)\b", re.I)


def one_line(sql):
    return _WS.sub(" ", (sql or "").strip().rstrip(";").strip())


def wrap(sql, width=92):
    s = one_line(sql)
    if len(s) <= width:
        return s
    out, line = [], ""
    for w in s.split(" "):
        if line and len(line) + 1 + len(w) > width:
            out.append(line); line = w
        else:
            line = f"{line} {w}".strip()
    if line:
        out.append(line)
    return "\n  ".join(out)


def strip_fences(text):
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.strip("`")
        i = s.lower().find("select"); j = s.lower().find("with")
        s = s[min([x for x in (i, j) if x >= 0] or [0]):]
    return s.strip().rstrip(";").strip()


def ask_nl2sql(session, signer, base, store, question, model, timeout):
    body = {"inputNaturalLanguageQuery": question}
    if model:
        body["modelId"] = model
    url = f"{base}/20231130/semanticStores/{store}/actions/generateSqlFromNl"
    r = session.post(url, json=body, auth=signer, timeout=timeout)
    r.raise_for_status()
    payload = r.json() if r.content else {}
    import importlib.util
    spec = importlib.util.spec_from_file_location("oci_nl2sql", HERE / "oci_nl2sql.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    sql, _ = m.extract_sql(payload)
    return strip_fences(sql) if sql else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--store", required=True, help="semantic store OCID")
    ap.add_argument("--region", required=True)
    ap.add_argument("--profile")
    ap.add_argument("--model", default="claude-sonnet-4-5",
                    help="used by BOTH sides. NL2SQL takes any on-demand model in "
                         "the region; schemagate takes whichever provider key is in "
                         "the environment. A different model on each side measures "
                         "the models, not the systems.")
    ap.add_argument("--nl-model", help="override the model for NL2SQL only, when the "
                                       "region does not carry the one schemagate uses")
    ap.add_argument("--wallet", help="Oracle wallet directory or zip, for schemagate")
    ap.add_argument("--alias", help="TNS alias, e.g. mydb_high")
    ap.add_argument("--wallet-password")
    ap.add_argument("--user")
    ap.add_argument("--password", help="omit and it is read from SCHEMAGATE_DB_PASSWORD")
    ap.add_argument("--url", help="a plain SQLAlchemy URL instead of the wallet fields")
    ap.add_argument("--schema", help="restrict reflection to this schema")
    ap.add_argument("--questions", help="a file, one question per line")
    ap.add_argument("--out", default="review.sql")
    ap.add_argument("--timeout", type=float, default=300.0)
    a = ap.parse_args()

    qs = DEMO_QUESTIONS
    if a.questions:
        qs = [q.strip() for q in pathlib.Path(a.questions).read_text("utf-8").splitlines()
              if q.strip() and not q.startswith("#")]

    # Everything that can be wrong is checked before the slow part. Reflecting a
    # large schema and then failing on a missing SDK wastes the one run someone
    # is standing over.
    try:
        import oci                                              # noqa: F401
        import requests                                         # noqa: F401
    except ImportError as ex:
        raise SystemExit(f"pip install oci requests  ({ex.name} is missing)") from None

    # ---- schemagate: reflect once, then select per question -----------------
    from sqlalchemy import create_engine

    from schemagate import Catalog
    from schemagate.answer import generate_sql
    from schemagate.connect import resolve, with_timeout

    if a.url:
        spec = a.url
    elif a.wallet:
        pw = a.password or os.environ.get("SCHEMAGATE_DB_PASSWORD")
        spec = {"kind": "wallet", "wallet": a.wallet, "alias": a.alias,
                "user": a.user, "password": pw, "wallet_password": a.wallet_password}
    else:
        raise SystemExit("give --url, or --wallet with --alias and --user")

    url, args = resolve(spec)
    print("reflecting...", flush=True)
    t0 = time.time()
    engine = create_engine(url, connect_args=with_timeout(url, args))
    cat = Catalog(name="demo").bootstrap(
        engine, schemas=[a.schema] if a.schema else None)
    print(f"  {len(cat._docs)} objects in {time.time()-t0:.1f}s")

    # ---- NL2SQL: one call per question --------------------------------------
    import requests

    import oci
    try:
        cfg = oci.config.from_file(
            profile_name=a.profile or os.environ.get("OCI_CLI_PROFILE", "DEFAULT"))
    except Exception as ex:                                     # noqa: BLE001
        raise SystemExit(f"no usable OCI profile ({type(ex).__name__}: {ex}).\n"
                         "Run `oci setup config`, or pass --profile.") from None
    signer = oci.signer.Signer(
        tenancy=cfg["tenancy"], user=cfg["user"], fingerprint=cfg["fingerprint"],
        private_key_file_location=cfg["key_file"], pass_phrase=cfg.get("pass_phrase"))
    base = f"https://generativeai.{a.region}.oci.oraclecloud.com"
    session = requests.Session()

    from schemagate.ai import providers as _p
    try:
        provider = _p.auto_provider(a.model)
    except Exception as ex:                                     # noqa: BLE001
        raise SystemExit(
            f"no model for schemagate's side ({type(ex).__name__}: {ex}).\n"
            "Set the API key for your provider in the environment, e.g.\n"
            "  ANTHROPIC_API_KEY=... (or OPENAI_API_KEY, GEMINI_API_KEY)") from None

    rows = []
    for q in qs:
        print(f"  {q[:54]:<56}", end="", flush=True)
        t = time.time()
        sel = cat.select(q, top_k=6)
        frag = sel.prompt_fragment()
        try:
            sg = strip_fences(generate_sql(provider, q, frag, "oracle"))
        except Exception as ex:                                 # noqa: BLE001
            sg = None
            print(f" [schemagate: {type(ex).__name__}]", end="")
        sg_s = time.time() - t

        t = time.time()
        try:
            nl = ask_nl2sql(session, signer, base, a.store, q,
                            a.nl_model or a.model, a.timeout)
        except Exception as ex:                                 # noqa: BLE001
            nl = None
            print(f" [nl2sql: {type(ex).__name__}: {str(ex)[:60]}]", end="")
        nl_s = time.time() - t
        print(f"  sg {sg_s:5.1f}s / nl {nl_s:5.1f}s")
        rows.append({"q": q, "sg": sg, "nl": nl, "sg_s": sg_s, "nl_s": nl_s,
                     "tables": list(sel.table_names), "frag_chars": len(frag)})

    out = pathlib.Path(a.out)
    with out.open("w", encoding="utf-8") as f:
        f.write("-- schemagate vs OCI NL2SQL. Open in PL/SQL Developer; F8 runs the\n"
                "-- statement at the cursor. Two queries per question, same database.\n\n")
        for i, r in enumerate(rows, 1):
            f.write("/" + "*" * 76 + "\n")
            f.write(f" {i}.  {r['q']}\n")
            f.write(f"     schemagate chose {len(r['tables'])} of {len(cat._docs)} objects"
                    f" in {r['sg_s']:.1f}s;  NL2SQL answered in {r['nl_s']:.1f}s\n")
            f.write(" " + "*" * 76 + "/\n\n")
            f.write(f"-- schemagate\n  {wrap(r['sg']) if r['sg'] else '-- (no query)'}\n;\n\n")
            f.write(f"-- OCI NL2SQL\n  {wrap(r['nl']) if r['nl'] else '-- (no query)'}\n;\n\n")

    both = [r for r in rows if r["sg"] and r["nl"]]
    print(f"\n{len(both)} of {len(rows)} questions answered by both")
    if both:
        print(f"median time   schemagate {sorted(r['sg_s'] for r in both)[len(both)//2]:.1f}s"
              f"   NL2SQL {sorted(r['nl_s'] for r in both)[len(both)//2]:.1f}s")
    print(f"\nfilm this: {out}")
    pathlib.Path(str(out) + ".json").write_text(json.dumps(rows, indent=1), "utf-8")


if __name__ == "__main__":
    main()
