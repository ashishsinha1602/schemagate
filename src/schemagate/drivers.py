# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""The large database drivers, installed by the MCP server the first time they are needed.

`schemagate-mcp` used to install every driver up front. The Snowflake, Databricks, BigQuery and DuckDB
drivers are most of that download (pyarrow, pandas and numpy come with Databricks alone), and unpacking
them made a first start on Windows take 30-60 s: long enough for an MCP client to give up on the server
before it answered, for people who never use any of those databases.

So they are no longer installed up front. When the server is asked to open one of these databases and its
driver is missing, it installs it into the environment it is running in, once, with the same tool that
installed the server: uv when uvx started it (uv tells its children where it is, in ``UV``), otherwise
pip. Only wheels are accepted -- nothing is compiled. Later starts find the driver already there.

Only the MCP server turns this on (``SCHEMAGATE_INSTALL_DRIVERS=1``, its default); the library never
installs anything by itself. ``SCHEMAGATE_INSTALL_DRIVERS=0`` turns it off, and the error then says what
to install. ``pip install "schemagate-mcp[snowflake]"`` (or ``databricks``, ``bigquery``, ``duckdb``,
``drivers`` for all four) installs a driver up front instead.
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import platform
import shutil
import site
import subprocess
import sys
import sysconfig
import threading
import time
from typing import List, Optional, Sequence, Tuple

__all__ = ["ON_DEMAND", "SWITCH_ENV", "DriverInstallError", "ensure_for_url", "installer", "dialect_of"]

SWITCH_ENV = "SCHEMAGATE_INSTALL_DRIVERS"
_ON = ("1", "true", "yes", "on")

#: SQLAlchemy dialect -> (what people call it, the requirements that provide it). The specifiers are the
#: ones `schemagate-mcp`'s extras use; a test keeps the two the same.
ON_DEMAND = {
    "snowflake": ("Snowflake", ["snowflake-sqlalchemy>=1.7"]),
    "databricks": ("Databricks", ["databricks-sqlalchemy>=2.0"]),
    "bigquery": ("BigQuery", ["sqlalchemy-bigquery>=1.11"]),
    "duckdb": ("DuckDB", ["duckdb-engine>=0.13"]),
}

#: The longest an install may take before it is abandoned.
TIMEOUT = 600.0

_log = logging.getLogger("schemagate.drivers")
_LOCK = threading.Lock()


class DriverInstallError(ModuleNotFoundError):
    """A driver that is missing and was not (or could not be) installed. A ModuleNotFoundError, so code
    that already handles a missing driver handles this one too."""


def dialect_of(url: str) -> str:
    """The dialect a URL names, without loading anything: ``snowflake://...`` -> ``snowflake``."""
    if not isinstance(url, str) or "://" not in url:
        return ""
    return url.split("://", 1)[0].split("+", 1)[0].strip().lower()


def _loadable(dialect: str) -> bool:
    from sqlalchemy.dialects import registry
    try:
        registry.load(dialect)
        return True
    except Exception:                                    # noqa: BLE001 -- missing plugin or a broken import
        return False


def _unsupported_here(dialect: str) -> Optional[str]:
    """Why this driver cannot be installed on this machine, or None. Mirrors the markers in
    `schemagate-mcp`'s extras: these platforms have no wheels, and nothing is compiled."""
    windows_arm = sys.platform == "win32" and platform.machine().upper() == "ARM64"
    if dialect == "databricks" and sys.version_info >= (3, 15):
        return "the Databricks driver has no wheels for Python 3.15 yet; run the server on Python 3.14 or older"
    if windows_arm and dialect in ("snowflake", "databricks", "bigquery"):
        return f"the {ON_DEMAND[dialect][0]} driver has no wheels for Windows on ARM"
    return None


def installer(env: Optional[dict] = None) -> Optional[Tuple[str, List[str]]]:
    """How to install into the running environment: ("uv", argv-prefix), ("pip", argv-prefix) or None.

    uv first, because uvx-made environments have no pip: uv puts its own path in ``UV`` for every
    process it starts, so that is the uv that made this environment."""
    env = os.environ if env is None else env
    uv = (env.get("UV") or "").strip() or shutil.which("uv")
    if uv and os.path.exists(uv):
        return "uv", [uv, "pip", "install", "--python", sys.executable, "--no-build", "--quiet"]
    if importlib.util.find_spec("pip") is not None:
        return "pip", [sys.executable, "-m", "pip", "install", "--only-binary", ":all:",
                       "--disable-pip-version-check", "--no-input", "--quiet"]
    return None


def _hint(dialect: str) -> str:
    name = ON_DEMAND[dialect][0]
    return (f"pip install \"schemagate-mcp[{dialect}]\", or start the server with "
            f"uvx --from \"schemagate-mcp[{dialect}]\" schemagate-mcp. ({name} driver)")


def _run(argv: Sequence[str]) -> Tuple[int, str]:
    # stdout belongs to the MCP protocol: the installer's output is captured, never passed through.
    p = subprocess.run(list(argv), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT)
    return p.returncode, p.stdout or ""


def _refresh_imports() -> None:
    """Make a package installed a moment ago importable in this process, entry points included (the
    SQLAlchemy dialects register through them), and run any .pth file it added."""
    importlib.invalidate_caches()
    purelib = sysconfig.get_paths().get("purelib")
    if purelib and os.path.isdir(purelib):
        site.addsitedir(purelib)


def ensure_for_url(url: str, env: Optional[dict] = None) -> None:
    """Install the driver for ``url`` when it is one of :data:`ON_DEMAND`, missing, and installing is on.

    Returns quietly when there is nothing to do. Raises :class:`DriverInstallError`, with what to install
    by hand, when the driver is missing and cannot be installed here."""
    env = os.environ if env is None else env
    dialect = dialect_of(url)
    if dialect not in ON_DEMAND or _loadable(dialect):
        return
    name, reqs = ON_DEMAND[dialect]
    if (env.get(SWITCH_ENV) or "").strip().lower() not in _ON:
        raise DriverInstallError(f"the {name} driver is not installed -- {_hint(dialect)}", name=dialect)
    why = _unsupported_here(dialect)
    if why:
        raise DriverInstallError(f"the {name} driver is not installed: {why}", name=dialect)
    with _LOCK:
        if _loadable(dialect):                           # another thread installed it meanwhile
            return
        how = installer(env)
        if how is None:
            raise DriverInstallError(
                f"the {name} driver is not installed, and neither uv nor pip is available to install it -- "
                f"{_hint(dialect)}", name=dialect)
        tool, argv = how
        _log.info("installing the %s driver with %s (first use only)...", name, tool)
        t0 = time.monotonic()
        try:
            code, out = _run(argv + list(reqs))
        except (OSError, subprocess.SubprocessError) as e:
            code, out = -1, str(e)
        if code != 0:
            last = " ".join(out.strip().splitlines()[-3:])[-400:]
            raise DriverInstallError(
                f"the {name} driver is not installed and installing it with {tool} failed ({last}) -- "
                f"{_hint(dialect)}", name=dialect)
        _refresh_imports()
        if not _loadable(dialect):
            raise DriverInstallError(
                f"the {name} driver was installed with {tool} but does not load in this process; "
                f"restart the server", name=dialect)
        _log.info("the %s driver is installed (%.0f s)", name, time.monotonic() - t0)
