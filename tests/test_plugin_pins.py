"""The Claude Code and GitHub Copilot plugins launch the server the same way the registries do, at this release.

Both drifted unchecked to 1.15.x while PyPI moved to 1.22 -- plugin users got a gate missing every security fix
since -- and the Copilot one installed `schemagate[mcp]` with no database driver. These pins now follow the
package version like server.json and gemini-extension.json do.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _version() -> str:
    return re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text("utf-8"), re.M).group(1)


def _args(path: Path):
    servers = json.loads(path.read_text("utf-8"))["mcpServers"]
    return servers["schemagate"]["args"]


def test_both_plugins_launch_the_one_command_server_at_this_release():
    want = "schemagate-mcp==%s" % _version()
    for p in (ROOT / "copilot-plugin" / "mcp.json", ROOT / "plugins" / "schemagate" / ".mcp.json"):
        args = _args(p)
        assert want in args and args[-1] == "schemagate-mcp", (p.name, args)


def test_plugin_manifests_carry_this_release():
    want = _version()
    for p in (ROOT / "copilot-plugin" / "plugin.json", ROOT / "plugins" / "schemagate" / ".claude-plugin" / "plugin.json"):
        assert json.loads(p.read_text("utf-8"))["version"] == want, p


def test_the_claude_plugin_pin_file_follows_too():
    t = (ROOT / "plugins" / "schemagate" / "pyproject.toml").read_text("utf-8")
    assert 'version = "%s"' % _version() in t
    assert '"schemagate-mcp==%s"' % _version() in t


def test_the_antigravity_plugin_follows_too():
    """Antigravity reads .antigravity-plugin/plugin.json and mcp_config.json from the same folder (it ignores
    .mcp.json). Same server, same pin; the database URL is asked for in its setup dialog, never baked in."""
    plug = ROOT / "plugins" / "schemagate"
    doc = json.loads((plug / ".antigravity-plugin" / "plugin.json").read_text("utf-8"))
    assert doc["version"] == _version() and doc["name"] == "schemagate"
    assert 120 <= len(doc["description"]) <= 160 and len(doc["suggestedPrompts"]) <= 3
    assert (plug / doc["logo"]).is_file()
    args = _args(plug / "mcp_config.json")
    assert "schemagate-mcp==%s" % _version() in args and args[-1] == "schemagate-mcp"
    server = json.loads((plug / "mcp_config.json").read_text("utf-8"))["mcpServers"]["schemagate"]
    asked = {v["name"] for v in server["variables"]}
    assert server["env"]["SCHEMAGATE_DATABASE_URL"] == "${SCHEMAGATE_DATABASE_URL}" and asked == {"SCHEMAGATE_DATABASE_URL"}
