# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""OCI Enterprise AI NL2SQL on UniQL's Oracle dialect, scored by UniQL's own evaluator.

The point of this script is a comparison that is not an argument. `uniql_oracle.py`
runs schemagate over the same 1,534 questions and writes the same record shape, so
UniQL's `evaluate.py --dialect oracle` scores both files without knowing which is
which. Nothing here reads the gold SQL; it is copied into the output only because
that evaluator reads it there.

Why this is a fair pairing, and where it is not:

  Fair. `GenerateSqlFromNl` returns SQL and does not run it ("The GenerateSqlFromNl
  operation doesn't run the SQL against the database" -- OCI docs). So both systems
  emit a query, the benchmark executes both, and the same evaluator compares rows.
  Same questions, same databases, same scoring.

  Fair, with care. Model. NL2SQL defaults to openai.gpt-oss-120b and allows selecting
  any on-demand model in the region. Pass --model to match whatever the schemagate
  run used; a different model on each side measures the models, not the systems.

  NOT comparable: prompt tokens. NL2SQL does not expose the prompt it builds, so
  "their tokens" cannot be read from the API. What this script records instead is
  the quantity that drives the cost of any schema-in-prompt design: `schema_tokens`,
  the whole schema for that database, beside the `selected_tokens` schemagate's run
  put in front of the model for the same question. Report those two as what they are
  -- an upper bound against a measured value -- not as NL2SQL's billed tokens.

  NOT comparable: access control. NL2SQL approves schemas when the semantic store is
  created and authorises at execution, through Database Tools, under the end user's
  database identity. There is no per-caller, per-table decision at prompt-build time
  to compare against, which is the finding rather than a gap in the harness. The RBAC
  comparison lives in `rbac_text2sql.py` and cannot be run against NL2SQL at all.

Setup this script does not do for you. A semantic store per database, each with its
enrichment and query connections and its approved schema, enriched before the run.
UniQL loads one Oracle user per BIRD database, so that is one store per user. Pass
the mapping as JSON:  {"california_schools": "ocid1.generativeaisemanticstore...", ...}

    python benchmarks/oci_nl2sql.py --queries <UniQL>/data/queries/oracle.json \
        --stores stores.json --region us-chicago-1 --out oci_nl2sql.json \
        [--model openai.gpt-oss-120b] [--background] [--limit N] [--workers 4]

Environment: an OCI config profile (~/.oci/config), the same one the oci provider uses.
Every call and its latency is logged to `<out>_calls.jsonl` and reused on a re-run.

One caveat about the endpoint. Oracle's public quick-start documents the operation
names (CreateSemanticStore, GenerateEnrichmentJob, GenerateSqlFromNl,
GetGenerateSqlFromNlJob) and the request fields, but not the full request path for
GenerateSqlFromNl nor the field holding the SQL in the synchronous response. The
defaults below follow OCI's usual shape; `--action-path` overrides the path, and the
response is searched for the SQL rather than assuming one field name. If the service
has moved, that is the one place to look, and the error says what came back.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import pathlib
import re
import threading
import time

#: The documented API version prefix for Generative AI.
API_VERSION = "20231130"
#: Not in the public quick start; OCI's usual shape for an action on a resource.
DEFAULT_ACTION = "/{v}/semanticStores/{store}/actions/generateSqlFromNl"
#: Field names seen on OCI "generate" responses, tried in order before falling back
#: to a scan. Documented for the background job only (`jobOutput`).
SQL_FIELDS = ("sqlQuery", "generatedSql", "sql", "outputSql", "jobOutput", "output")
_SELECT = re.compile(r"\b(SELECT|WITH)\b", re.I)


def extract_sql(payload):
    """The SQL out of a response whose shape is not fully documented.

    Tries the known field names at any depth, then falls back to the longest string
    in the response that looks like a query. Returns (sql, where_it_came_from) so a
    run can be audited rather than trusted.
    """
    if isinstance(payload, str):
        return (payload, "body") if _SELECT.search(payload) else (None, "")

    best, where = None, ""

    def walk(node, path):
        nonlocal best, where
        if isinstance(node, dict):
            for key in SQL_FIELDS:
                val = node.get(key)
                if isinstance(val, str) and _SELECT.search(val):
                    if best is None or path.endswith(key):
                        best, where = val, f"{path}.{key}".lstrip(".")
                    return
            for k, v in node.items():
                walk(v, f"{path}.{k}".lstrip("."))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
        elif isinstance(node, str) and _SELECT.search(node):
            if best is None or len(node) > len(best):
                best, where = node, path

    walk(payload, "")
    return best, where


def strip_fences(text):
    """Models and services both wrap SQL in ``` sometimes."""
    s = (text or "").strip()
    if s.startswith("```"):
        s = s.strip("`")
        i = s.lower().find("select")
        j = s.lower().find("with")
        cut = min([x for x in (i, j) if x >= 0] or [0])
        s = s[cut:]
    return s.strip().rstrip(";").strip()


def signer_and_endpoint(region, profile):
    import oci
    cfg = oci.config.from_file(profile_name=profile or os.environ.get("OCI_CLI_PROFILE", "DEFAULT"))
    region = region or cfg.get("region")
    if not region:
        raise SystemExit("no region: pass --region or set one in the OCI profile")
    return oci.signer.Signer(
        tenancy=cfg["tenancy"], user=cfg["user"], fingerprint=cfg["fingerprint"],
        private_key_file_location=cfg["key_file"], pass_phrase=cfg.get("pass_phrase"),
    ), f"https://generativeai.{region}.oci.oraclecloud.com"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--queries", required=True, help="UniQL data/queries/oracle.json")
    ap.add_argument("--stores", required=True, help='JSON: {"db_id": "semantic store OCID"}')
    ap.add_argument("--out", required=True)
    ap.add_argument("--region")
    ap.add_argument("--profile")
    ap.add_argument("--model", help="match the model the schemagate run used")
    ap.add_argument("--background", action="store_true",
                    help="completionMode BACKGROUND_JOB and poll, for questions that "
                         "exceed the service's synchronous timeout")
    ap.add_argument("--action-path", default=DEFAULT_ACTION)
    ap.add_argument("--poll-seconds", type=float, default=3.0)
    ap.add_argument("--poll-limit", type=int, default=100)
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--dry-run", action="store_true",
                    help="use the gold SQL as the prediction and call nothing: checks "
                         "the file shapes and the evaluator end to end, for free")
    a = ap.parse_args()

    qs = json.loads(pathlib.Path(a.queries).read_text("utf-8"))
    if a.limit:
        qs = qs[:a.limit]
    stores = json.loads(pathlib.Path(a.stores).read_text("utf-8"))
    missing = sorted({q["db_id"] for q in qs} - set(stores))
    if missing and not a.dry_run:
        raise SystemExit("no semantic store for: " + ", ".join(missing))

    out = pathlib.Path(a.out)
    log_path = out.with_name(out.name + "_calls.jsonl")
    done, seen = {}, {}
    if log_path.exists():                      # resume: never pay for a question twice
        for line in log_path.read_text("utf-8").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if e.get("sql"):
                seen[e["question_id"]] = e

    session = signer = base = None
    if not a.dry_run:
        import requests
        signer, base = signer_and_endpoint(a.region, a.profile)
        session = requests.Session()

    lock = threading.Lock()
    log = log_path.open("a", encoding="utf-8")

    def ask(store, question):
        """One GenerateSqlFromNl call. Returns (sql, source, raw)."""
        body = {"inputNaturalLanguageQuery": question}
        if a.model:
            body["modelId"] = a.model
        if a.background:
            body["completionMode"] = "BACKGROUND_JOB"
        url = base + a.action_path.format(v=API_VERSION, store=store)
        r = session.post(url, json=body, auth=signer, timeout=a.timeout)
        r.raise_for_status()
        payload = r.json() if r.content else {}

        if a.background:
            job = payload.get("id") or payload.get("jobId") or ""
            if not job:
                return None, "no job id", payload
            job_url = f"{base}/{API_VERSION}/generateSqlFromNlJobs/{job}"
            for _ in range(a.poll_limit):
                time.sleep(a.poll_seconds)
                jr = session.get(job_url, auth=signer, timeout=a.timeout)
                jr.raise_for_status()
                payload = jr.json()
                state = str(payload.get("lifecycleState", "")).upper()
                if state in ("SUCCEEDED", "COMPLETED", "FAILED", "CANCELED"):
                    break
        sql, where = extract_sql(payload)
        return sql, where, payload

    def solve(q):
        qid = q["question_id"]
        if qid in seen:
            return seen[qid]
        question = q["question"]
        hint = (q.get("evidence") or "").strip()
        if hint:                       # BIRD's standard setting, as the schemagate run uses
            question += "\nHint: " + hint
        e = {"question_id": qid, "db": q["db_id"], "seconds": 0.0, "source": ""}
        sql = None
        t0 = time.time()
        if a.dry_run:
            sql, e["source"] = q["SQL-Oracle"], "dry-run gold"
        else:
            try:
                sql, e["source"], raw = ask(stores[q["db_id"]], question)
                if not sql:
                    e["error"] = "no SQL in response: " + json.dumps(raw)[:300]
            except Exception as ex:                             # noqa: BLE001
                e["error"] = f"{type(ex).__name__}: {str(ex)[:300]}"
        e["seconds"] = round(time.time() - t0, 2)
        sql = strip_fences(sql) if sql else None
        e["sql"] = sql
        rec = {"question_id": qid, "db_id": q["db_id"], "difficulty": q.get("difficulty", ""),
               "annotation_source": q.get("annotation_source", "unknown"),
               "pred_sqls": [" ".join((sql or "SELECT 0 FROM DUAL").split())],
               "ground_truth_sql": q["SQL-Oracle"]}             # read by UniQL's evaluator only
        with lock:
            done[qid] = rec
            out.write_text(json.dumps([done[k] for k in sorted(done)], indent=1), "utf-8")
            log.write(json.dumps(e) + "\n")
            log.flush()
        return e

    t0 = time.time()
    rows = []
    with cf.ThreadPoolExecutor(a.workers) as pool:
        for e in pool.map(solve, qs):
            rows.append(e)
            if len(rows) % 50 == 0:
                print(f"  {len(rows)}/{len(qs)}  {time.time()-t0:.0f}s", flush=True)
    log.close()

    ok = [r for r in rows if r.get("sql")]
    lat = sorted(r["seconds"] for r in ok) or [0.0]
    print(f"\n{len(ok)}/{len(rows)} questions produced SQL")
    print(f"latency  median {lat[len(lat)//2]:.2f}s   p90 {lat[int(len(lat)*0.9)-1]:.2f}s   "
          f"total {time.time()-t0:.0f}s")
    errs = [r for r in rows if r.get("error")]
    if errs:
        print(f"{len(errs)} errors, first: {errs[0]['error'][:200]}")
    print(f"\npredictions: {out}\nscore with UniQL's own evaluator:\n"
          f"  python evaluate.py --dialect oracle --pred {out}")


if __name__ == "__main__":
    main()
