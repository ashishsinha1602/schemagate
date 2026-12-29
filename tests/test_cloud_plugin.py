"""The hosted Claude Code plugin (plugins/schemagate-cloud) only points at https://schemagate.app/mcp.

Claude's plugin directory accepts MCP servers that run on the user's computer, scripts, lock files and package
manager files only from Verified organizations, so this folder must hold none of them (the local plugin stays in
plugins/schemagate)."""
from __future__ import annotations

import json
from pathlib import Path

PLUG = Path(__file__).resolve().parent.parent / "plugins" / "schemagate-cloud"
ALLOWED = {".claude-plugin/plugin.json", ".claude-plugin/icon.png", ".mcp.json", "README.md",
           "skills/schemagate-sql/SKILL.md"}


def test_only_the_remote_server_is_configured():
    servers = json.loads((PLUG / ".mcp.json").read_text("utf-8"))["mcpServers"]
    assert servers == {"schemagate": {"type": "http", "url": "https://schemagate.app/mcp"}}


def test_no_local_programs_lock_files_or_package_files():
    files = {p.relative_to(PLUG).as_posix() for p in PLUG.rglob("*") if p.is_file()}
    assert files == ALLOWED, files
    assert sum((PLUG / f).stat().st_size for f in files if not f.endswith(".png")) < 500 * 1024


def test_manifest_is_valid_and_distinct_from_the_local_plugin():
    doc = json.loads((PLUG / ".claude-plugin" / "plugin.json").read_text("utf-8"))
    assert doc["name"] == "schemagate-cloud" and doc["version"] and len(doc["description"]) <= 300
