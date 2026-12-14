"""`uvx schemagate-mcp` must never have to compile a driver.

uvx picks the newest Python on the machine. When a driver has no wheel for that Python or platform, uv
builds it from source, which fails on any machine without a C compiler, and the MCP client only reports
that the server could not start. 1.26.3 hit this on Python 3.15 (Databricks needs lz4 and thrift) and on
Windows ARM64 (psycopg-binary, Snowflake, BigQuery and pyarrow have no wheels there). Those drivers are
left out where their wheels are missing; these tests pin that down."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
tomllib = pytest.importorskip("tomllib", reason="tomllib is 3.11+")
packaging = pytest.importorskip("packaging.requirements")
from packaging.requirements import Requirement  # noqa: E402


def _env(python, system, machine):
    full = {"3.10": "3.10.16", "3.13": "3.13.2", "3.14": "3.14.9", "3.15": "3.15.1"}[python]
    return {"python_version": python, "python_full_version": full, "sys_platform": system,
            "platform_system": {"win32": "Windows", "linux": "Linux", "darwin": "Darwin"}[system],
            "platform_machine": machine, "os_name": "nt" if system == "win32" else "posix",
            "implementation_name": "cpython", "platform_python_implementation": "CPython", "extra": ""}


def _installed(reqs, env):
    out = set()
    for r in map(Requirement, reqs):
        if r.marker is None or r.marker.evaluate(env):
            out.add(re.sub(r"[-_.]+", "-", r.name.lower()))
    return out


def _companion(extra=None):
    """What `schemagate-mcp` installs; with `extra`, what `schemagate-mcp[extra]` installs."""
    project = tomllib.loads((ROOT / "packages/schemagate-mcp/pyproject.toml").read_text("utf-8"))["project"]
    return project["dependencies"] + (project["optional-dependencies"][extra] if extra else [])


def _core_extra(name):
    return tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]["optional-dependencies"][name]


WIN_ARM = ("win32", "ARM64")
COMMON = [("win32", "AMD64"), ("linux", "x86_64"), ("linux", "aarch64"), ("darwin", "arm64")]


@pytest.mark.parametrize("system,machine", COMMON)
def test_python_3_15_does_not_pull_the_databricks_driver(system, machine):
    got = _installed(_companion("all"), _env("3.15", system, machine))
    assert "databricks-sqlalchemy" not in got, "lz4 and thrift have no 3.15 wheels: uvx would have to compile them"
    assert {"pymssql", "duckdb-engine", "snowflake-sqlalchemy", "sqlalchemy-bigquery"} <= got


@pytest.mark.parametrize("python", ["3.10", "3.13", "3.14"])
@pytest.mark.parametrize("system,machine", COMMON)
def test_every_driver_stays_where_its_wheels_exist(python, system, machine):
    got = _installed(_companion("all"), _env(python, system, machine))
    assert {"pymssql", "duckdb-engine", "snowflake-sqlalchemy", "databricks-sqlalchemy",
            "sqlalchemy-bigquery", "keyring"} <= got
    for extra in ("all", "databases"):
        assert "psycopg" in _installed(_core_extra(extra), _env(python, system, machine)), extra


@pytest.mark.parametrize("python", ["3.13", "3.15"])
def test_windows_arm_leaves_out_the_drivers_with_no_arm_wheels(python):
    env = _env(python, *WIN_ARM)
    got = _installed(_companion("all"), env)
    assert not {"snowflake-sqlalchemy", "databricks-sqlalchemy", "sqlalchemy-bigquery"} & got
    assert {"pymssql", "duckdb-engine", "keyring"} <= got
    for extra in ("all", "databases"):
        core = _installed(_core_extra(extra), env)
        assert "psycopg" not in core, f"psycopg-binary has no Windows ARM64 wheel ({extra})"
        assert {"oracledb", "pyodbc", "pymysql"} <= core


def test_the_postgres_extra_still_asks_for_the_driver_everywhere():
    # someone who names [postgres] wants it, and gets a clear build error rather than a silent no-driver install
    assert _core_extra("postgres") == ["psycopg[binary]>=3.1"]


@pytest.mark.parametrize("python", ["3.10", "3.13", "3.15"])
@pytest.mark.parametrize("system,machine", COMMON + [WIN_ARM])
def test_the_default_install_leaves_the_big_drivers_and_sdks_to_first_use(python, system, machine):
    # 1.26.5: these were 13,800 of the 15,800 files `uvx schemagate-mcp` unpacked before it could answer
    got = _installed(_companion(), _env(python, system, machine))
    assert not {"duckdb-engine", "snowflake-sqlalchemy", "databricks-sqlalchemy", "sqlalchemy-bigquery",
                "anthropic", "openai", "google-genai"} & got
    assert {"schemagate", "pymssql", "keyring"} <= got
    core = [r for r in _companion() if r.startswith("schemagate[")]
    assert len(core) == 1 and {"mcp", "select", "databases"} <= set(core[0].split("[")[1].split("]")[0].split(","))
