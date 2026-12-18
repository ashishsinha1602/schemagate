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


def test_the_cursor_configs_pin_this_release():
    """Two files, two readers: Cursor itself reads `.cursor/mcp.json`, and
    cursor.directory scans for `.mcp.json` at the repo root. Both drift the
    way the Copilot and Claude ones did."""
    for rel in (".cursor/mcp.json", ".mcp.json"):
        args = _args(ROOT / rel)
        assert "schemagate-mcp==%s" % _version() in args, rel
        assert args[-1] == "schemagate-mcp", rel


def test_the_two_cursor_configs_agree_with_each_other():
    """A listing that installs something different from the button is worse
    than no listing."""
    assert _args(ROOT / ".cursor" / "mcp.json") == _args(ROOT / ".mcp.json")


def test_the_add_to_cursor_link_installs_this_release():
    """The link carries its config as base64, so a stale version inside it is
    invisible to every other check in this file and to a reader of the diff.
    Decode it and look."""
    import base64
    import json as _json
    import re as _re

    readme = (ROOT / "README.md").read_text("utf-8")
    m = _re.search(r"https://cursor\.com/install-mcp\?name=schemagate&config=([A-Za-z0-9+/=]+)",
                   readme)
    assert m, "the Add to Cursor link is gone from README.md"

    cfg = _json.loads(base64.b64decode(m.group(1)))
    assert "schemagate-mcp==%s" % _version() in cfg["args"], cfg["args"]
    assert cfg["args"][-1] == "schemagate-mcp"
    assert cfg["command"] == "uvx"
    # the button has to work for someone with no database: demo, not a placeholder
    assert cfg["env"]["SCHEMAGATE_DATABASE_URL"] == "demo"


def test_the_install_link_is_a_scheme_github_will_render():
    """A `cursor://` link is stripped by GitHub's markdown sanitiser and lands
    as plain text, so the button reads as a button and does nothing. The https
    form redirects to the same deeplink and survives rendering."""
    readme = (ROOT / "README.md").read_text("utf-8")
    assert "https://cursor.com/install-mcp?name=schemagate" in readme
    assert "cursor://" not in readme, "a raw scheme will not render on GitHub"


def test_the_install_link_needs_no_url_escaping():
    """base64 can contain + and /, which change meaning in a query string. If a
    future config produces either, the link must be percent-encoded rather than
    pasted raw."""
    import re as _re

    readme = (ROOT / "README.md").read_text("utf-8")
    b64 = _re.search(r"config=([A-Za-z0-9+/=]+)", readme).group(1)
    assert "+" not in b64 and "/" not in b64, (
        "the encoded config contains a character that needs escaping in a URL")
