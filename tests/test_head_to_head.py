# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""The one-command head-to-head.

Someone runs this once, standing over it, to get a file they will film. These
tests cover what makes that one run survive: it fails on anything missing
before the slow reflection rather than after, and the file it writes is one
PL/SQL Developer can execute statement by statement.
"""
import importlib.util
import pathlib
import subprocess
import sys

HARNESS = pathlib.Path(__file__).resolve().parents[1] / "benchmarks" / "head_to_head.py"
_spec = importlib.util.spec_from_file_location("head_to_head", HARNESS)
hh = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hh)


def test_a_missing_sdk_is_reported_before_the_database_is_read():
    """Reflecting a thousand-object schema and then failing on an import wastes
    the run. The check comes first and names the package to install."""
    r = subprocess.run([sys.executable, str(HARNESS), "--store", "ocid1.fake",
                        "--region", "us-chicago-1", "--url", "sqlite:///nope.db"],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode != 0
    out = r.stdout + r.stderr
    assert "pip install oci" in out
    assert "reflecting" not in out.lower()      # never got as far as the database


def test_the_connection_arguments_are_required_together():
    """Asserted on the source, not by running it: where the oci SDK is absent
    the prerequisite check fires first and never reaches this one, which is the
    ordering the test above pins."""
    src = HARNESS.read_text()
    assert 'raise SystemExit("give --url, or --wallet with --alias and --user")' in src


def test_a_bad_oci_profile_says_which_command_fixes_it():
    src = HARNESS.read_text()
    assert "oci setup config" in src


def test_long_queries_wrap_without_losing_a_token():
    """A reviewer has to be able to run exactly what each system wrote."""
    sql = "SELECT " + ", ".join(f"c{i}" for i in range(60)) + " FROM t WHERE x = 1"
    out = hh.wrap(sql)
    assert "\n" in out
    assert out.replace("\n  ", " ").split() == sql.split()


def test_one_line_ignores_formatting_but_not_content():
    assert hh.one_line("SELECT  a\n FROM t ;") == "SELECT a FROM t"
    assert hh.one_line("SELECT a FROM t") != hh.one_line("SELECT b FROM t")


def test_fences_come_off_either_system():
    assert hh.strip_fences("```sql\nSELECT 1 FROM DUAL;\n```") == "SELECT 1 FROM DUAL"
    assert hh.strip_fences("SELECT 1 FROM DUAL") == "SELECT 1 FROM DUAL"


def test_the_demo_questions_include_the_access_control_one():
    """The payroll question is the one worth filming: it is where the two
    systems differ by design rather than by accuracy."""
    assert "what does each person get paid" in hh.DEMO_QUESTIONS
    assert len(hh.DEMO_QUESTIONS) <= 12       # a video, not a benchmark run
