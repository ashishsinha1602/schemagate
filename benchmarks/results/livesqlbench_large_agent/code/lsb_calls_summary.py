"""What the agent did on the way to its answer, from the per-task call logs lsb_sql.py writes.

    python lsb_calls_summary.py <out dir> [--report <evaluator report.txt>]

Reads <out>/calls/<instance_id>.jsonl, <out>/trace.jsonl and <out>/predictions.jsonl and prints, per run:

  - SQL executions per task (median, mean, max) and how many errored
  - what the first execution did: errored, returned rows, or changed something
  - whether the final answer was ever executed before it was given, and what that execution returned
  - seconds, agent turns and list-price cost per task from trace.jsonl

With --report it splits the same numbers by whether the evaluator passed the task (every test case
of its `Question_<id>: (n/n) test cases passed` line).

The first execution is usually a look at the data (SELECT DISTINCT ...), not an attempt at the answer,
so "first execution errored" is not "first answer was wrong". The agent is not asked to label its
attempts, because changing the prompt would change the system being measured.
"""
import argparse
import json
import re
import statistics
from pathlib import Path


def norm(sql):
    return re.sub(r"\s+", " ", sql or "").strip().rstrip(";").strip().lower()


def passed_ids(report_path):
    """Tasks whose report line reads `Question_<id>: (n/n) test cases passed, failed test cases: None`."""
    ok = set()
    for line in Path(report_path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"Question_(\S+): \((\d+)/(\d+)\) test cases passed", line)
        if m and m.group(2) == m.group(3) and int(m.group(3)) > 0:
            ok.add(m.group(1))
    return ok


def summarise(out_dir, report=None):
    out_dir = Path(out_dir)
    preds = {}
    for line in open(out_dir / "predictions.jsonl", encoding="utf-8"):
        r = json.loads(line)
        preds[r["instance_id"]] = (r.get("pred_sqls") or [""])[0]
    trace = {}
    tp = out_dir / "trace.jsonl"
    if tp.exists():
        for line in open(tp, encoding="utf-8"):
            r = json.loads(line)
            trace[r["id"]] = r
    rows = []
    for iid, final in preds.items():
        cp = out_dir / "calls" / f"{iid}.jsonl"
        calls = [json.loads(line) for line in open(cp, encoding="utf-8")] if cp.exists() else []
        final_runs = [c for c in calls if norm(c["sql"]) == norm(final)] if final else []
        rows.append({
            "id": iid, "calls": len(calls), "errors": sum(c["status"] == "error" for c in calls),
            "first": calls[0]["status"] if calls else "none",
            "final_tested": bool(final_runs),
            "final_status": final_runs[-1]["status"] if final_runs else None,
            "final_rows": final_runs[-1].get("row_count") if final_runs else None,
            "secs": (trace.get(iid) or {}).get("secs"), "turns": (trace.get(iid) or {}).get("turns"),
            "cost": (trace.get(iid) or {}).get("list_cost_usd"),
        })
    groups = {"all": rows}
    if report:
        ok = passed_ids(report)
        groups["passed"] = [r for r in rows if r["id"] in ok]
        groups["failed"] = [r for r in rows if r["id"] not in ok]
    return groups


def show(name, rows):
    if not rows:
        print(f"\n{name}: no tasks")
        return
    n = len(rows)
    calls = [r["calls"] for r in rows]

    def med(key):
        v = [r[key] for r in rows if r[key] is not None]
        return f"{statistics.median(v):.1f}" if v else "n/a"

    print(f"\n{name}: {n} tasks")
    print(f"  SQL executions per task: median {statistics.median(calls):.0f}, mean {sum(calls) / n:.1f}, max {max(calls)}")
    print(f"  tasks with at least one errored execution: {sum(r['errors'] > 0 for r in rows)} ({100 * sum(r['errors'] > 0 for r in rows) / n:.1f}%)")
    for k in ("error", "rows", "no_result_set", "none"):
        c = sum(r["first"] == k for r in rows)
        print(f"  first execution = {k:14s} {c:4d} ({100 * c / n:.1f}%)")
    tested = sum(r["final_tested"] for r in rows)
    print(f"  final answer was executed before answering: {tested} ({100 * tested / n:.1f}%)")
    print(f"    of those, returned 0 rows: {sum(r['final_rows'] == 0 for r in rows)}, errored: {sum(r['final_status'] == 'error' for r in rows)}")
    print(f"  median seconds {med('secs')}, median turns {med('turns')}, median list cost ${med('cost')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--report")
    a = ap.parse_args()
    for name, rows in summarise(a.out, a.report).items():
        show(name, rows)
