# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Database connections the user already saved in VS Code and Oracle's tools, by name.

Someone with three databases open in VS Code should not have to type any of them
again. The database extensions keep their connection lists in places another
program can read:

* SQL Server (`ms-mssql.mssql`): `mssql.connections` in VS Code's settings.json
* PostgreSQL (`ms-ossdata.vscode-pgsql`): `pgsql.connections` in settings.json
* SQLTools (`mtxr.sqltools`): `sqltools.connections` in settings.json
* Oracle SQL Developer for VS Code and SQLcl: `~/.dbtools` (see `connect.saved_connections`)

What they do not share is the password. The extensions keep it in VS Code's
secret storage (or an Oracle wallet), which only code running inside VS Code can
open -- by design, and nothing here tries to get around that. So a password comes
from, in order: one the user saved in plain text in the settings (SQLTools'
"Save as plaintext"), the OS credential store under this connection's name (put
there once with `schemagate-mcp login NAME`, which asks in the terminal, never
in chat). Never from `SCHEMAGATE_DB_PASSWORD`, which belongs to the database
typed into the form, not to another host. Nothing here ever returns a password
to a caller: `public()` is what a tool shows.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sys
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .connect import ConnectError, from_fields, saved_connections as _dbtools_connections

__all__ = ["discover", "public", "find", "resolve", "settings_files", "KEYRING_SERVICE",
           "store_password", "stored_password"]

#: The OS credential store service name passwords are kept under, one entry per connection name.
KEYRING_SERVICE = "schemagate"


# --------------------------------------------------------------------------
# reading VS Code's settings.json (JSON with comments and trailing commas)
# --------------------------------------------------------------------------

def _jsonc(text: str) -> Any:
    """Parse VS Code's settings.json: JSON plus // and /* */ comments and trailing commas."""
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
            i += 1
            continue
        if c == '"':
            in_str = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(c)
            i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    return json.loads(cleaned or "{}")


def _app_roots(env: Mapping[str, str]) -> List[str]:
    """Where VS Code-family editors keep their User folder on this platform."""
    home = env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~")
    if sys.platform.startswith("win"):
        base = env.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support")
    else:
        base = env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return [os.path.join(base, app) for app in ("Code", "Code - Insiders", "VSCodium", "Cursor")]


def settings_files(environ: Optional[Mapping[str, str]] = None) -> List[str]:
    """Every settings.json that may hold saved connections: user, profiles, and this folder's workspace.

    ``SCHEMAGATE_VSCODE_SETTINGS`` (paths separated by the OS path separator) replaces the search.
    """
    env = os.environ if environ is None else environ
    if env.get("SCHEMAGATE_VSCODE_SETTINGS"):
        return [p for p in env["SCHEMAGATE_VSCODE_SETTINGS"].split(os.pathsep) if p]
    out = []
    for root in _app_roots(env):
        out.append(os.path.join(root, "User", "settings.json"))
        out += sorted(glob.glob(os.path.join(root, "User", "profiles", "*", "settings.json")))
    out.append(os.path.join(os.getcwd(), ".vscode", "settings.json"))
    return [p for p in dict.fromkeys(out) if os.path.isfile(p)]


# --------------------------------------------------------------------------
# each extension's format -> one shape
# --------------------------------------------------------------------------

def _split_server(server: str, port: Any) -> Tuple[str, Optional[str]]:
    """SQL Server writes `host,1433` or `host\\instance`; others write host and port apart."""
    server = (server or "").strip()
    if "," in server:
        server, _, p = server.partition(",")
        port = port or p.strip()
    if server.lower().startswith("tcp:"):
        server = server[4:]
    return server, (str(port) if port not in (None, "", 0) else None)


def _from_mssql(c: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    host, port = _split_server(str(c.get("server") or ""), c.get("port"))
    cs = str(c.get("connectionString") or "")
    if cs and not host:
        kv = {k.strip().lower(): v.strip() for k, _, v in
              (p.partition("=") for p in cs.split(";") if "=" in p)}
        host, port = _split_server(kv.get("server") or kv.get("data source") or "", None)
        c = {**c, "database": c.get("database") or kv.get("database") or kv.get("initial catalog"),
             "user": c.get("user") or kv.get("user id") or kv.get("uid")}
    if not host:
        return None
    auth = str(c.get("authenticationType") or "SqlLogin")
    name = c.get("profileName") or f"{host}/{c.get('database') or 'default'}"
    return {"name": str(name), "source": "VS Code SQL Server extension", "type": "mssql", "host": host,
            "port": port, "database": c.get("database") or None, "user": c.get("user") or None,
            "auth": auth, "_unsupported": None if auth.lower() in ("sqllogin", "") else
            f"uses {auth} sign-in, which this cannot do; save a SQL login for it, or fill in the fields"}


def _from_pgsql(c: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    host = str(c.get("server") or c.get("host") or "").strip()
    if not host:
        return None
    name = c.get("profileName") or c.get("name") or f"{host}/{c.get('database') or 'postgres'}"
    auth = str(c.get("authenticationType") or "SqlLogin")
    return {"name": str(name), "source": "VS Code PostgreSQL extension", "type": "postgresql", "host": host,
            "port": str(c["port"]) if c.get("port") else None, "database": c.get("database") or None,
            "user": c.get("user") or c.get("username") or None, "auth": auth,
            "_password": c.get("password") or None,
            "_unsupported": f"uses {auth} sign-in, which this cannot do; fill in the fields"
            if auth.lower() not in ("sqllogin", "password", "") else None}


_SQLTOOLS_DRIVERS = {"postgresql": "postgresql", "pg": "postgresql", "mysql": "mysql", "mariadb": "mysql",
                     "mssql": "mssql", "sqlite": "sqlite", "oracle": "oracle", "oracledb": "oracle",
                     "snowflake": "snowflake", "duckdb": "duckdb"}


def _from_sqltools(c: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    kind = _SQLTOOLS_DRIVERS.get(str(c.get("driver") or "").lower().replace(" ", ""))
    name = c.get("name")
    if not name:
        return None
    entry: Dict[str, Any] = {"name": str(name), "source": "VS Code SQLTools", "type": kind,
                             "host": c.get("server") or None,
                             "port": str(c["port"]) if c.get("port") else None,
                             "database": c.get("database") or None, "user": c.get("username") or None,
                             "auth": "password",
                             # SQLTools' "Save as plaintext in settings": the user chose to keep it here
                             "_password": c.get("password") if isinstance(c.get("password"), str) else None,
                             "_url": c.get("connectString") or None,
                             "_unsupported": None if kind else f"driver {c.get('driver')!r} is not supported"}
    if kind == "oracle" and entry["database"] and entry["host"]:
        entry["_dsn"] = f"{entry['host']}:{entry['port'] or 1521}/{entry['database']}"
    return entry


def _from_dbtools(name: str, props: Mapping[str, str]) -> Dict[str, Any]:
    return {"name": name, "source": "Oracle SQL Developer / SQLcl", "type": "oracle",
            "host": props.get("host") or None, "port": props.get("port") or None,
            "database": props.get("serviceName") or props.get("sid") or None,
            "user": props.get("userName") or None, "auth": "password", "_oracle_saved": name}


def discover(environ: Optional[Mapping[str, str]] = None) -> List[Dict[str, Any]]:
    """Every saved connection found, in a stable order. Unreadable files are skipped, not fatal."""
    env = os.environ if environ is None else environ
    found: List[Dict[str, Any]] = []
    for path in settings_files(env):
        try:
            data = _jsonc(open(path, encoding="utf-8-sig").read())
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for key, parse in (("mssql.connections", _from_mssql), ("pgsql.connections", _from_pgsql),
                           ("sqltools.connections", _from_sqltools)):
            for c in data.get(key) or []:
                if isinstance(c, dict):
                    e = parse(c)
                    if e:
                        found.append(e)
    try:
        for name, props in _dbtools_connections(env).items():
            found.append(_from_dbtools(name, props))
    except Exception:                                    # noqa: BLE001 -- a bad store must not hide the rest
        pass
    seen, out = set(), []
    for e in found:                                      # the same profile in user + workspace settings
        key = (e["name"], e["source"])
        if key not in seen:
            seen.add(key)
            out.append(e)
    return out


def public(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """What a tool may show: no password, no connect string."""
    out = {k: v for k, v in entry.items() if not k.startswith("_") and v is not None}
    if entry.get("_unsupported"):
        out["usable"] = False
        out["why_not"] = entry["_unsupported"]
    return out


def find(name: str, environ: Optional[Mapping[str, str]] = None) -> Dict[str, Any]:
    """One saved connection by name (exact, then case-insensitive). The error lists what exists."""
    conns = discover(environ)
    hits = [c for c in conns if c["name"] == name] or [c for c in conns if c["name"].lower() == name.lower()]
    if len(hits) > 1:
        raise ConnectError(f"{len(hits)} saved connections are named {name!r} (in "
                           f"{', '.join(c['source'] for c in hits)}); rename one")
    if not hits:
        names = ", ".join(sorted(c["name"] for c in conns)) or "none found"
        raise ConnectError(f"no saved connection named {name!r}; saved: {names}")
    return hits[0]


# --------------------------------------------------------------------------
# passwords: the OS credential store, never chat
# --------------------------------------------------------------------------

def _keyring():
    try:
        import keyring
        return keyring
    except Exception:                                    # noqa: BLE001 -- not installed, or no backend
        return None


def stored_password(name: str) -> Optional[str]:
    kr = _keyring()
    if kr is None:
        return None
    try:
        return kr.get_password(KEYRING_SERVICE, name)
    except Exception:                                    # noqa: BLE001 -- a locked or absent backend
        return None


def store_password(name: str, password: str) -> None:
    kr = _keyring()
    if kr is None:
        raise ConnectError("no credential store available (pip install keyring)")
    kr.set_password(KEYRING_SERVICE, name, password)


def resolve(entry: Mapping[str, Any], environ: Optional[Mapping[str, str]] = None) -> str:
    """The SQLAlchemy URL for a saved connection, with its password found the safe way.

    Raises ConnectError saying exactly what to do when no password can be found.
    """
    env = os.environ if environ is None else environ
    if entry.get("_unsupported"):
        raise ConnectError(f"{entry['name']!r} {entry['_unsupported']}")
    kind = entry["type"]
    needs_password = kind not in ("sqlite", "duckdb") and bool(entry.get("user") or kind == "oracle")
    # Never SCHEMAGATE_DB_PASSWORD here: that is the password of the database typed into the form, and
    # sending it to another saved connection's host would hand one server's password to another.
    password = entry.get("_password") or stored_password(entry["name"]) or None
    if needs_password and not password:
        raise ConnectError(
            f"found {entry['name']!r} ({entry['source']}), but not its password: VS Code keeps saved passwords "
            f"where no other program can read them. Run this once in a terminal, then try again: "
            f"uvx schemagate-mcp login \"{entry['name']}\" (it asks for the password and keeps it in the "
            f"system's credential store).")
    if entry.get("_url"):
        from sqlalchemy.engine import make_url
        u = make_url(entry["_url"])
        if password and not u.password:
            u = u.set(password=password)
        return u.render_as_string(hide_password=False)
    fields: Dict[str, Any] = {"type": kind, "host": entry.get("host"), "port": entry.get("port"),
                              "user": entry.get("user"), "password": password,
                              "database": entry.get("database")}
    if entry.get("_oracle_saved"):
        fields = {"type": "oracle", "connection": entry["_oracle_saved"], "user": None, "password": password,
                  "_environ": env}
    elif entry.get("_dsn"):
        fields = {"type": "oracle", "user": entry.get("user"), "password": password, "database": entry["_dsn"]}
    url, _args = from_fields(fields)
    return url
