"""The MCP server installs the Snowflake, Databricks, BigQuery and DuckDB drivers on first use (drivers.py).

No network here: the installer is stubbed. What is pinned down: nothing happens for any other database or
when the driver is already there; nothing is installed unless switched on; uv is preferred and found the way
uvx announces it; only wheels are accepted; the installer's output never reaches stdout (the MCP protocol);
failures say what to install by hand; and the list matches `schemagate-mcp`'s extras."""
import sys
from pathlib import Path

import pytest

from schemagate import drivers

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def calls(monkeypatch):
    """Stub the loader and the installer: `state["installed"]` flips what loads."""
    state = {"installed": set(), "runs": [], "code": 0, "out": ""}

    def loadable(d):
        return d in state["installed"]

    def run(argv):
        state["runs"].append(list(argv))
        if state["code"] == 0:
            state["installed"].add(state.get("makes", ""))
        return state["code"], state["out"]

    monkeypatch.setattr(drivers, "_loadable", loadable)
    monkeypatch.setattr(drivers, "_run", run)
    monkeypatch.setattr(drivers, "_refresh_imports", lambda: None)
    return state


ON = {drivers.SWITCH_ENV: "1"}


@pytest.mark.parametrize("url", ["postgresql+psycopg://u@h/db", "mysql+pymysql://u@h/db", "sqlite:///x.db",
                                 "oracle+oracledb://u@h/?service_name=x", "mssql+pymssql://u@h/db", "demo", ""])
def test_other_databases_are_left_alone(calls, url):
    drivers.ensure_for_url(url, env=ON)
    assert calls["runs"] == []


def test_a_driver_already_there_is_not_installed_again(calls):
    calls["installed"].add("duckdb")
    drivers.ensure_for_url("duckdb:///x.duckdb", env=ON)
    assert calls["runs"] == []


def test_nothing_is_installed_unless_switched_on(calls):
    with pytest.raises(ModuleNotFoundError) as e:
        drivers.ensure_for_url("snowflake://u@acct/db", env={})
    assert calls["runs"] == []
    assert 'schemagate-mcp[snowflake]' in str(e.value)


def test_uv_from_uvx_is_used_and_only_wheels(calls, tmp_path):
    uv = tmp_path / "uv.exe"
    uv.write_text("")
    calls["makes"] = "snowflake"
    drivers.ensure_for_url("snowflake://u@acct/db", env={**ON, "UV": str(uv)})
    (argv,) = calls["runs"]
    assert argv[:3] == [str(uv), "pip", "install"]
    assert argv[argv.index("--python") + 1] == sys.executable      # into the running environment
    assert "--no-build" in argv                                      # never compiles
    assert argv[-1] == "snowflake-sqlalchemy>=1.7"


def test_pip_when_there_is_no_uv(calls, monkeypatch):
    monkeypatch.setattr(drivers.shutil, "which", lambda name: None)
    calls["makes"] = "bigquery"
    drivers.ensure_for_url("bigquery://project/dataset", env=ON)
    (argv,) = calls["runs"]
    assert argv[:4] == [sys.executable, "-m", "pip", "install"]
    assert argv[argv.index("--only-binary") + 1] == ":all:"


def test_no_installer_says_what_to_install(calls, monkeypatch):
    monkeypatch.setattr(drivers.shutil, "which", lambda name: None)
    monkeypatch.setattr(drivers.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(drivers.DriverInstallError) as e:
        drivers.ensure_for_url("duckdb:///x.duckdb", env=ON)
    assert 'schemagate-mcp[duckdb]' in str(e.value)


def test_a_failed_install_says_why_and_what_to_do(calls, tmp_path):
    uv = tmp_path / "uv"
    uv.write_text("")
    calls["code"], calls["out"] = 1, "resolving...\nerror: no wheels for lz4"
    with pytest.raises(drivers.DriverInstallError) as e:
        drivers.ensure_for_url("databricks://token:x@host", env={**ON, "UV": str(uv)})
    msg = str(e.value)
    assert "no wheels for lz4" in msg and 'schemagate-mcp[databricks]' in msg


def test_installed_but_not_loadable_asks_for_a_restart(calls, tmp_path):
    uv = tmp_path / "uv"
    uv.write_text("")
    calls["makes"] = "something-else"
    with pytest.raises(drivers.DriverInstallError, match="restart"):
        drivers.ensure_for_url("duckdb:///x.duckdb", env={**ON, "UV": str(uv)})


def test_installer_output_never_reaches_stdout(monkeypatch):
    seen = {}

    class P:
        returncode, stdout = 0, "lots of progress"

    def fake_run(argv, **kw):
        seen.update(kw)
        return P()

    monkeypatch.setattr(drivers.subprocess, "run", fake_run)
    drivers._run(["x"])
    assert seen["stdout"] == drivers.subprocess.PIPE and seen["stdin"] == drivers.subprocess.DEVNULL


def test_databricks_on_python_315_says_why(calls, monkeypatch):
    monkeypatch.setattr(drivers.sys, "version_info", (3, 15, 1))
    with pytest.raises(drivers.DriverInstallError, match="3.15"):
        drivers.ensure_for_url("databricks://token:x@host", env=ON)
    assert calls["runs"] == []


def test_the_mcp_server_switches_it_on_and_the_library_does_not(monkeypatch):
    src = (ROOT / "src/schemagate/mcp_server.py").read_text("utf-8")
    assert 'os.environ.setdefault("SCHEMAGATE_INSTALL_DRIVERS", "1")' in src
    for name in ("cli.py", "studio.py", "__init__.py", "introspect.py", "catalog.py"):
        assert "SCHEMAGATE_INSTALL_DRIVERS" not in (ROOT / "src/schemagate" / name).read_text("utf-8"), name


def test_the_list_matches_the_server_packages_extras():
    tomllib = pytest.importorskip("tomllib", reason="tomllib is 3.11+")
    extras = tomllib.loads((ROOT / "packages/schemagate-mcp/pyproject.toml").read_text("utf-8"))[
        "project"]["optional-dependencies"]
    for dialect, (_, reqs) in drivers.ON_DEMAND.items():
        got = [r.split(";")[0].strip() for r in extras[dialect]]
        assert got == reqs, dialect
    assert sorted(r.split(";")[0].strip() for r in extras["drivers"]) == sorted(
        r for _, reqs in drivers.ON_DEMAND.values() for r in reqs)
