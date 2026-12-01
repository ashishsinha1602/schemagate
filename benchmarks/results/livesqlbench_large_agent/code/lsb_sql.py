"""SQL tool for the Claude Code agent run (lsb_cc.py).

    python E:/livesqlbench/work/lsb_sql.py <instance_id> <<'SQL'
    SELECT ...
    SQL

Runs on the task's database inside a transaction that is always rolled back (the task's preprocess_sql first,
as the scorer does) and prints the columns, row count and up to 20 rows of the last statement, or the error.
Same behaviour as run_sql in lsb_agent.py, kept standalone so each call starts fast.

When LSB_CALL_LOG names a directory (lsb_cc.py sets it to <out>/calls), every call is appended to
<dir>/<instance_id>.jsonl: the SQL, whether it errored, the row count and how long it took. The run
that scored 40.21% kept only the final SQL, so it could not say how often the first query failed or
how many executions a task needed. lsb_calls_summary.py reads these files.
"""
import json
import os
import sys
import time
from pathlib import Path

import psycopg2


def run_sql(dbname, pre, sql, port=5435):
    conn = psycopg2.connect(host="localhost", port=port, user="root", password="123123", dbname=dbname)
    try:
        cur = conn.cursor()
        cur.execute("SET statement_timeout = '30s'")
        for p in pre or []:
            if p and p.strip():
                cur.execute(p)
        cur.execute(sql)
        if cur.description is None:
            return f"OK (no result set; rowcount {cur.rowcount})"
        cols = [d[0] for d in cur.description]
        rows = cur.fetchmany(5001)
        n = len(rows)
        shown = [[(str(v)[:120] if v is not None else None) for v in r] for r in rows[:20]]
        return json.dumps({"columns": cols, "row_count": n if n <= 5000 else ">5000", "rows": shown}, default=str)[:6000]
    except Exception as e:                                   # noqa: BLE001
        return "ERROR: " + str(e).strip().splitlines()[0][:500]
    finally:
        conn.rollback()
        conn.close()


def call_record(sql, out, secs):
    """One log line for a tool call. `status` is error / no_result_set / rows; never the row data."""
    rec = {"t": round(time.time(), 3), "secs": round(secs, 3), "sql": sql}
    if out.startswith("ERROR: "):
        rec.update(status="error", error=out[7:300])
    elif out.startswith("OK (no result set"):
        rec.update(status="no_result_set")
    else:
        try:
            rec.update(status="rows", row_count=json.loads(out)["row_count"])
        except Exception:                                    # noqa: BLE001  output cut at 6000 chars
            rec.update(status="rows", row_count=None)
    return rec


def log_call(iid, sql, out, secs):
    d = os.environ.get("LSB_CALL_LOG")
    if not d:
        return
    try:
        Path(d).mkdir(parents=True, exist_ok=True)
        with open(Path(d) / f"{iid}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(call_record(sql, out, secs), ensure_ascii=False) + "\n")
    except OSError:                                          # logging must never change what the agent sees
        pass


if __name__ == "__main__":
    iid = sys.argv[1]
    sql = sys.stdin.read()
    if iid.startswith("db="):                    # kb_build.py: a database, no task
        print(run_sql(iid[3:] + "_template", [], sql))
        sys.exit()
    for line in open(Path(__file__).parent / "full.jsonl", encoding="utf-8"):
        r = json.loads(line)
        if r["instance_id"] == iid:
            t0 = time.time()
            out = run_sql(r["selected_database"] + "_template", r.get("preprocess_sql") or [], sql)
            log_call(iid, sql, out, time.time() - t0)
            print(out)
            break
    else:
        print(f"ERROR: unknown task {iid}")
