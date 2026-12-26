"""`schemagate-mcp --chat` hands over to the compiled engine, and never on its own."""
import json
import os

import pytest

from schemagate import mcp_server


@pytest.fixture
def handed(monkeypatch, tmp_path):
    got = []

    class Entry:
        def load(self):
            return lambda argv: got.append((argv, os.environ.get("SCHEMAGATE_HOME"))) or 0
    monkeypatch.setattr("importlib.metadata.entry_points", lambda **k: (Entry(),))
    monkeypatch.setattr(mcp_server.importlib.util, "find_spec", lambda n: object())
    monkeypatch.setenv("SCHEMAGATE_HOME", str(tmp_path))
    for k in ("SCHEMAGATE_DATABASE_URL", "SCHEMAGATE_CATALOG_CONFIG", "SCHEMAGATE_MCP_TRANSPORT", "SCHEMAGATE_DB_PASSWORD"):
        monkeypatch.setenv(k, "")                     # so that monkeypatch puts back what main() sets
        os.environ.pop(k)
    return got


def test_the_password_is_never_written_down(handed, tmp_path):
    with pytest.raises(SystemExit) as e:
        mcp_server.main(["--chat", "--url", "postgresql+psycopg://me:s3cret@h/db"])
    assert not e.value.code
    (argv, home), = handed
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and b"s3cret" in p.read_bytes()]
    text = open(os.path.join(home, "agent.json"), encoding="utf-8").read()
    assert argv == ["mcp", "--chat"] and json.loads(text)["url"] == "postgresql+psycopg://me@h/db"
    assert "s3cret" not in text and os.environ["SCHEMAGATE_DB_PASSWORD"] == "s3cret"


@pytest.mark.parametrize("env", [{"SCHEMAGATE_CATALOG_CONFIG": "roles.json"}, {"SCHEMAGATE_MCP_TRANSPORT": "streamable-http"},
                                 {"SCHEMAGATE_DATABASE_URL": "demo"}])
def test_it_stops_where_it_would_drop_a_restriction(handed, monkeypatch, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(SystemExit) as e:
        mcp_server.main(["--chat"])
    assert e.value.code == 1 and not handed
