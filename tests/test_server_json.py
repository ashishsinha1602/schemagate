"""server.json's version must match the package's.

It pinned 0.1.0 while PyPI was on 0.1.53 -- fifty-three releases -- because
nothing checked it and it is edited by hand, in two places inside one file.
An MCP client installing from the registry got the wrong package.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "server.json"

pytestmark = pytest.mark.skipif(not SERVER.is_file(), reason="no server.json")


def _pyproject_version() -> str:
    m = re.search(r'^version = "([^"]+)"',
                  (ROOT / "pyproject.toml").read_text("utf-8"), re.M)
    assert m, "no version in pyproject.toml"
    return m.group(1)


def test_server_json_version_matches_the_package():
    d = json.loads(SERVER.read_text("utf-8"))
    want = _pyproject_version()
    assert d["version"] == want, "server.json version is %s, package is %s" % (d["version"], want)


def test_every_package_entry_matches_too():
    """Two places in one file; the second is the one that gets forgotten."""
    d = json.loads(SERVER.read_text("utf-8"))
    want = _pyproject_version()
    for pkg in d.get("packages", []):
        assert pkg.get("version") == want, \
            "packages[%r] is %s, package is %s" % (pkg.get("identifier"), pkg.get("version"), want)


def test_it_points_at_the_module_that_exists():
    d = json.loads(SERVER.read_text("utf-8"))
    py = [p for p in d["packages"] if p.get("runtimeHint") == "python"]
    assert py, "the python -m entry is gone"
    args = [a.get("value") for a in py[0].get("packageArguments", [])]
    assert "schemagate.mcp_server" in args, args
    assert (ROOT / "src" / "schemagate" / "mcp_server.py").is_file()


# One-click clients (GitHub's MCP registry, VS Code) build the command as `<runtimeHint> <identifier>==<version>`.
# `python -m schemagate.mcp_server` installs nothing, and `uvx schemagate` runs the CLI, not the server; so the
# first entry is the companion package whose command is the server.
COMPANION = ROOT / "packages" / "schemagate-mcp"


def test_the_first_entry_is_the_one_click_package():
    d = json.loads(SERVER.read_text("utf-8"))
    first = d["packages"][0]
    assert first["identifier"] == "schemagate-mcp" and first["runtimeHint"] == "uvx", first
    assert "packageArguments" not in first and "runtimeArguments" not in first, \
        "uvx runs the package's own command; extra arguments would be passed to the server"
    assert first["transport"]["type"] == "stdio"
    names = {v["name"] for v in first["environmentVariables"]}
    assert "SCHEMAGATE_DATABASE_URL" in names


def _companion() -> str:
    return (COMPANION / "pyproject.toml").read_text("utf-8")


def test_the_companion_package_is_the_same_release_with_the_mcp_extra():
    t = _companion()
    want = _pyproject_version()
    assert re.search(r'^name = "schemagate-mcp"$', t, re.M)
    assert re.search(r'^version = "%s"$' % re.escape(want), t, re.M), "companion version != package version"
    assert '"schemagate[mcp,select,databases]==%s"' % want in t, (
        "companion must pin schemagate[mcp,select,databases] to the same release")


def test_the_companion_package_carries_every_driver_and_the_mcp_extra():
    """A user who installs the server from a registry types no extras: whatever database they point it at must
    have its driver -- installed up front, or (Snowflake, Databricks, BigQuery, DuckDB) named in an extra that the
    server installs on first use (ondemand.py) -- and the MCP extra must be in `all`, or the server cannot start."""
    t = _companion()
    for dep in ("pymssql", "duckdb-engine", "snowflake-sqlalchemy", "databricks-sqlalchemy", "sqlalchemy-bigquery"):
        assert '"%s' % dep in t, "companion is missing %s" % dep
    from schemagate.ondemand import ON_DEMAND
    for dialect, (_, reqs) in ON_DEMAND.items():
        assert all('"%s' % r in t for r in reqs), "companion has no extra for the %s driver" % dialect
    core = (ROOT / "pyproject.toml").read_text("utf-8")
    all_line = re.search(r"^all\s*=\s*\[(.*?)\]\s*$", core, re.M | re.S).group(1)
    for dep in ("mcp>=", "sqlglot>=", "psycopg[binary]", "PyMySQL", "oracledb", "pyodbc",
                "anthropic", "openai", "google-genai"):
        assert dep in all_line, "schemagate[all] no longer includes %s" % dep


def test_the_companion_command_is_the_server_entry_point():
    t = _companion()
    assert re.search(r'^schemagate-mcp = "schemagate\.mcp_server:main"$', t, re.M)
    src = (ROOT / "src" / "schemagate" / "mcp_server.py").read_text("utf-8")
    assert re.search(r"^def main\(", src, re.M), "schemagate.mcp_server has no main()"
    core = (ROOT / "pyproject.toml").read_text("utf-8")
    assert re.search(r'^schemagate-mcp = "schemagate\.mcp_server:main"$', core, re.M), \
        "the core package's own schemagate-mcp script must point at the same function: both wheels " \
        "install a command of that name, and whichever is written last must behave the same"


def test_every_entry_installs_the_package_that_carries_the_mcp_extra():
    """A client may pick either entry. An entry naming plain `schemagate` installs it without the MCP
    extra (pip) or runs its CLI (uvx); both were measured failing from the registry, so neither entry may."""
    d = json.loads(SERVER.read_text("utf-8"))
    assert [p["identifier"] for p in d["packages"]] == ["schemagate-mcp", "schemagate-mcp"]


def _server_main_settings(monkeypatch, argv, sys_argv=None):
    """Run mcp_server.main() up to the point it would serve; return the URL and config it settled on."""
    import schemagate.mcp_server as server

    class _Stop(Exception):
        pass

    def stop(*_a, **_k):
        raise _Stop

    monkeypatch.delenv("SCHEMAGATE_DATABASE_URL", raising=False)
    monkeypatch.delenv("SCHEMAGATE_CATALOG_CONFIG", raising=False)
    monkeypatch.setattr(server, "_server_class", stop)
    if sys_argv is not None:
        monkeypatch.setattr("sys.argv", sys_argv)
    with pytest.raises(_Stop):
        server.main(argv)
    import os
    return os.environ.get("SCHEMAGATE_DATABASE_URL"), os.environ.get("SCHEMAGATE_CATALOG_CONFIG")


@pytest.mark.parametrize("argv, url", [
    ([], None),                                                  # uvx schemagate-mcp
    (["-m", "schemagate.mcp_server"], None),                    # uvx-style client given the python entry
    (["--url", "demo"], "demo"),                                # claude mcp add ... -- schemagate-mcp --url demo
    (["-m", "schemagate.mcp_server", "--url", "demo"], "demo"),
])
def test_the_server_command_skips_the_module_arguments_a_client_appends(monkeypatch, argv, url):
    assert _server_main_settings(monkeypatch, argv) == (url, None)


def test_the_server_command_reads_sys_argv_when_run_as_a_script(monkeypatch):
    got = _server_main_settings(monkeypatch, None, ["schemagate-mcp", "-m", "schemagate.mcp_server", "--url", "demo"])
    assert got == ("demo", None)


def test_other_unknown_arguments_are_still_refused(monkeypatch):
    import schemagate.mcp_server as server
    with pytest.raises(SystemExit):
        server.main(["-m", "something.else"])


def test_the_companion_readme_carries_the_registry_ownership_marker():
    """The registry verifies a PyPI package by this line in the README PyPI serves."""
    assert "mcp-name: io.github.ashishsinha1602/schemagate" in (COMPANION / "README.md").read_text("utf-8")


# The registry renamed every field to camelCase on 2025-09-16 and said so in
# its changelog: "All existing server.json files must be updated." This file
# sat on the 2025-07-09 schema with snake_case keys for five schema versions,
# which means a publish would have failed validation the whole time -- and
# nothing here would have noticed, because the version test above passed.

_SNAKE = ("registry_type", "runtime_hint", "package_arguments",
          "environment_variables", "is_required", "is_secret")


def test_the_schema_is_a_current_dated_version():
    d = json.loads(SERVER.read_text("utf-8"))
    m = re.search(r"/schemas/(\d{4}-\d{2}-\d{2})/server\.schema\.json$",
                  d.get("$schema", ""))
    assert m, f"$schema is not a dated registry schema: {d.get('$schema')!r}"
    assert m.group(1) >= "2025-09-16", (
        f"schema {m.group(1)} predates the camelCase migration")


def test_no_snake_case_field_names_remain():
    text = SERVER.read_text("utf-8")
    stale = [k for k in _SNAKE if f'"{k}"' in text]
    assert not stale, f"pre-2025-09-16 field names still present: {stale}"


def test_every_package_declares_a_transport():
    """Every current example in the registry's own docs carries one, and a
    local stdio server without it is not something a client can launch."""
    d = json.loads(SERVER.read_text("utf-8"))
    for pkg in d.get("packages", []):
        assert pkg.get("transport", {}).get("type"), \
            f"packages[{pkg.get('identifier')!r}] has no transport"


SCHEMA_FIXTURE = ROOT / "tests" / "fixtures" / "mcp-server.schema.2025-12-11.json"


def test_it_validates_against_the_registry_schema_it_names():
    """The whole file, against the actual schema, offline.

    The key-name checks above catch the migration that was missed; this
    catches everything else the registry would reject -- the description
    cap of 100 characters was found this way, not by reading the docs. The
    schema is vendored so CI needs no network, and pinned to the version the
    document claims, so the copy cannot quietly drift from the claim.
    """
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(SCHEMA_FIXTURE.read_text("utf-8"))
    doc = json.loads(SERVER.read_text("utf-8"))
    assert schema.get("$id") == doc.get("$schema"), (
        "vendored schema %s is not the one server.json claims, %s"
        % (schema.get("$id"), doc.get("$schema")))
    # Chosen from the schema's own $schema (it declares draft-07), not
    # hard-coded: a validator of the wrong draft resolves keywords
    # differently and can pass a document the registry would reject.
    validator_cls = jsonschema.validators.validator_for(schema)
    validator_cls.check_schema(schema)
    validator = validator_cls(schema)
    errors = ["%s: %s" % ("/".join(map(str, e.path)) or "<root>", e.message[:120])
              for e in validator.iter_errors(doc)]
    assert not errors, "server.json would be rejected by the registry:\n  " + "\n  ".join(errors)
