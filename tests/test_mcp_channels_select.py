"""Every way we ship the MCP server installs the compiled selection add-on (`schemagate[select]`).

The one-command package, the Gemini extension, the Docker image and the OCI one-click stack each install
schemagate their own way; one of them dropping `select` would quietly serve a weaker selection there."""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
tomllib = pytest.importorskip("tomllib", reason="tomllib is 3.11+")


def _extras(spec):
    m = re.match(r"\s*schemagate\[([a-z0-9_,\s-]+)\]", spec)
    return {e.strip() for e in m.group(1).split(",")} if m else set()


def test_the_one_command_package_installs_the_add_on():
    deps = tomllib.loads((ROOT / "packages/schemagate-mcp/pyproject.toml").read_text("utf-8"))["project"]["dependencies"]
    core = [d for d in deps if d.startswith("schemagate[")]
    assert len(core) == 1 and {"all", "select"} <= _extras(core[0]), core


def test_the_gemini_extension_installs_the_add_on():
    ext = json.loads((ROOT / "gemini-extension.json").read_text("utf-8"))
    args = [a for server in ext["mcpServers"].values() for a in server.get("args", [])]
    spec = next(a for a in args if a.startswith("schemagate["))
    assert "select" in _extras(spec), spec
    doc = (ROOT / "GEMINI.md").read_text("utf-8")
    assert f'--from "{spec}"' in doc, "GEMINI.md shows a different install command than the extension runs"


def test_the_docker_image_installs_the_add_on():
    lock = (ROOT / "docker/requirements.txt").read_text("utf-8")
    assert re.search(r"^schemagate-select==", lock, re.M)
    assert not re.search(r"^schemagate==", lock, re.M), "the image builds schemagate itself from this checkout"


def test_the_oci_stack_installs_the_add_on():
    init = (ROOT / "oci/stack/cloud-init.yaml").read_text("utf-8")
    picks = re.findall(r'extras="\$extras,([a-z,]+)"', init)
    assert picks and all("select" in p.split(",") for p in picks), picks
