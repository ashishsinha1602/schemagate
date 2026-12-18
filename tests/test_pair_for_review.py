# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Pairing two prediction files for a person to review in PL/SQL Developer.

An evaluator gives a score. A reviewer wants to see the two queries for one
question and run them. These tests cover the part a reviewer depends on: that
the pairing is by question, that "the same query written differently" is not
reported as a difference, and that each query is a statement PL/SQL Developer
can execute on its own.
"""
import csv
import importlib.util
import json
import pathlib
import subprocess
import sys

HARNESS = pathlib.Path(__file__).resolve().parents[1] / "benchmarks" / "pair_for_review.py"
_spec = importlib.util.spec_from_file_location("pair_for_review", HARNESS)
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)


def _preds(path, by_id):
    path.write_text(json.dumps([
        {"question_id": q, "db_id": "demo", "difficulty": "simple",
         "annotation_source": "t", "pred_sqls": [sql], "ground_truth_sql": "SELECT 1 FROM DUAL"}
        for q, sql in by_id.items()], indent=1))


def test_whitespace_and_case_are_not_a_difference():
    """Two systems writing the same query differently is not worth a reviewer's
    time; a different query is."""
    assert pr.normalise("SELECT  a\nFROM t ;") == pr.normalise("select a from t")
    assert pr.normalise("SELECT a FROM t") != pr.normalise("SELECT b FROM t")


def test_long_queries_are_wrapped_not_truncated():
    """PL/SQL Developer shows one long line badly, but a reviewer must still be
    able to run exactly what the system wrote."""
    sql = "SELECT " + ", ".join(f"col_{i}" for i in range(40)) + " FROM t"
    out = pr.wrap(sql)
    assert "\n" in out
    assert out.replace("\n  ", " ").split() == sql.split()      # nothing lost


def test_each_query_is_its_own_statement(tmp_path):
    """F8 in PL/SQL Developer runs the statement at the cursor, so each query
    needs its own terminator and nothing else between them."""
    _preds(tmp_path / "a.json", {1: "SELECT a FROM t", 2: "SELECT b FROM t"})
    _preds(tmp_path / "b.json", {1: "SELECT z FROM t", 2: "SELECT b FROM t"})
    out = tmp_path / "r.sql"
    r = subprocess.run([sys.executable, str(HARNESS), "--a", str(tmp_path / "a.json"),
                        "--b", str(tmp_path / "b.json"), "--out", str(out),
                        "--label-a", "sg", "--label-b", "nl"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    body = out.read_text()
    assert body.count("\n;\n") == 6                 # 2 questions x (sg, nl, gold)
    assert "-- sg" in body and "-- nl" in body and "-- gold" in body


def test_identical_questions_can_be_hidden(tmp_path):
    """On a full run most questions agree; the reviewer's time belongs on the
    ones that do not."""
    _preds(tmp_path / "a.json", {1: "SELECT a FROM t", 2: "SELECT same FROM t"})
    _preds(tmp_path / "b.json", {1: "SELECT z FROM t", 2: "select  SAME from t"})
    out = tmp_path / "r.sql"
    r = subprocess.run([sys.executable, str(HARNESS), "--a", str(tmp_path / "a.json"),
                        "--b", str(tmp_path / "b.json"), "--out", str(out),
                        "--only-differing"], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    body = out.read_text()
    assert "Q1" in body and "Q2" not in body
    assert "identical SQL on 1 of 2" in r.stdout


def test_a_question_only_one_system_answered_still_appears(tmp_path):
    """A system that returned nothing is a result, not a row to drop."""
    _preds(tmp_path / "a.json", {1: "SELECT a FROM t", 2: "SELECT b FROM t"})
    _preds(tmp_path / "b.json", {1: "SELECT z FROM t"})
    out = tmp_path / "r.sql"
    subprocess.run([sys.executable, str(HARNESS), "--a", str(tmp_path / "a.json"),
                    "--b", str(tmp_path / "b.json"), "--out", str(out)],
                   capture_output=True, text=True, timeout=120, check=True)
    assert "Q2" in out.read_text()


def test_the_sheet_carries_the_same_pairing(tmp_path):
    """For a reviewer who would rather not read SQL in an IDE."""
    _preds(tmp_path / "a.json", {1: "SELECT a FROM t"})
    _preds(tmp_path / "b.json", {1: "SELECT z FROM t"})
    (tmp_path / "q.json").write_text(json.dumps(
        [{"question_id": 1, "db_id": "demo", "question": "how many rows"}]))
    sheet = tmp_path / "r.csv"
    subprocess.run([sys.executable, str(HARNESS), "--a", str(tmp_path / "a.json"),
                    "--b", str(tmp_path / "b.json"), "--questions", str(tmp_path / "q.json"),
                    "--out", str(tmp_path / "r.sql"), "--csv", str(sheet),
                    "--label-a", "schemagate", "--label-b", "OCI NL2SQL"],
                   capture_output=True, text=True, timeout=120, check=True)
    rows = list(csv.DictReader(sheet.open()))
    assert len(rows) == 1
    assert rows[0]["question"] == "how many rows"
    assert rows[0]["differs"] == "yes"
    assert rows[0]["schemagate"] == "SELECT a FROM t"
    assert rows[0]["OCI NL2SQL"] == "SELECT z FROM t"
