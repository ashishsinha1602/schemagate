# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""The OCI NL2SQL comparison harness.

The comparison is only worth making if both sides are scored by the same
evaluator from the same file shape, and if the SQL is really the service's
answer rather than something the harness guessed at. Both are tested here;
neither needs an OCI account.
"""
import importlib.util
import json
import pathlib
import subprocess
import sys

HARNESS = pathlib.Path(__file__).resolve().parents[1] / "benchmarks" / "oci_nl2sql.py"

_spec = importlib.util.spec_from_file_location("oci_nl2sql", HARNESS)
nl = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(nl)


def test_the_documented_background_field_is_read():
    """`jobOutput` is the one field name Oracle's quick start actually gives."""
    sql, where = nl.extract_sql({"lifecycleState": "SUCCEEDED",
                                 "jobOutput": "SELECT name FROM schools"})
    assert sql == "SELECT name FROM schools" and where == "jobOutput"


def test_an_undocumented_field_name_still_yields_the_sql():
    """The synchronous response's SQL field is not documented, so a run must not
    depend on having guessed its name."""
    sql, where = nl.extract_sql({"somethingNew": "SELECT 3 FROM DUAL"})
    assert sql == "SELECT 3 FROM DUAL"
    assert where == "somethingNew"          # recorded, so the run can be audited


def test_sql_nested_at_any_depth_is_found():
    sql, _ = nl.extract_sql({"data": {"output": {"sql": "SELECT 2 FROM DUAL"}}})
    assert sql == "SELECT 2 FROM DUAL"


def test_a_failed_job_yields_nothing_rather_than_a_guess():
    """A harness that invents SQL on failure scores the harness, not the service."""
    sql, _ = nl.extract_sql({"lifecycleState": "FAILED", "message": "enrichment incomplete"})
    assert sql is None


def test_fences_come_off():
    assert nl.strip_fences("```sql\nSELECT 5 FROM DUAL;\n```") == "SELECT 5 FROM DUAL"


def test_the_record_shape_is_the_one_uniql_scores(tmp_path):
    """Both files go to UniQL's `evaluate.py --dialect oracle` unchanged, so the
    keys have to match what `uniql_oracle.py` writes, exactly."""
    qs = [{"question_id": i, "db_id": "california_schools", "question": f"q{i}",
           "evidence": "hint" if i % 2 else "", "difficulty": "simple",
           "SQL-Oracle": f"SELECT {i} FROM DUAL"} for i in range(4)]
    (tmp_path / "q.json").write_text(json.dumps(qs))
    (tmp_path / "s.json").write_text(json.dumps({"california_schools": "ocid1.fake"}))
    out = tmp_path / "preds.json"

    r = subprocess.run([sys.executable, str(HARNESS), "--queries", str(tmp_path / "q.json"),
                        "--stores", str(tmp_path / "s.json"), "--out", str(out), "--dry-run"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr

    recs = json.loads(out.read_text())
    assert len(recs) == 4
    assert sorted(recs[0]) == ["annotation_source", "db_id", "difficulty",
                               "ground_truth_sql", "pred_sqls", "question_id"]
    assert recs[0]["pred_sqls"] == ["SELECT 0 FROM DUAL"]


def test_a_dry_run_needs_no_oci_account(tmp_path):
    """So the file shapes and the evaluator can be checked for free, before any
    semantic store exists."""
    (tmp_path / "q.json").write_text(json.dumps(
        [{"question_id": 1, "db_id": "x", "question": "q", "SQL-Oracle": "SELECT 1 FROM DUAL"}]))
    (tmp_path / "s.json").write_text("{}")          # no stores at all
    r = subprocess.run([sys.executable, str(HARNESS), "--queries", str(tmp_path / "q.json"),
                        "--stores", str(tmp_path / "s.json"),
                        "--out", str(tmp_path / "p.json"), "--dry-run"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr


def test_a_real_run_refuses_a_database_with_no_semantic_store(tmp_path):
    """NL2SQL approves schemas when the store is made, so a missing store is a
    setup error, not a question to answer badly."""
    (tmp_path / "q.json").write_text(json.dumps(
        [{"question_id": 1, "db_id": "missing_db", "question": "q", "SQL-Oracle": "SELECT 1"}]))
    (tmp_path / "s.json").write_text("{}")
    r = subprocess.run([sys.executable, str(HARNESS), "--queries", str(tmp_path / "q.json"),
                        "--stores", str(tmp_path / "s.json"), "--out", str(tmp_path / "p.json")],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode != 0
    assert "missing_db" in (r.stderr + r.stdout)
