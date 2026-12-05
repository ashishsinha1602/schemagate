# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Turn what people actually have into something SQLAlchemy can open.

The Connect box asks for a SQLAlchemy URL, and most people do not have one.
An Oracle team has a wallet zip and a TNS alias. A SQL Server team has a JDBC
string from a config file. Telling them to hand-translate it is where the tool
stops being usable, and it is the kind of translation that is easy to get
subtly wrong -- a JDBC Oracle URL and a SQLAlchemy one disagree about where
the service name goes, and the failure reads as a login error.

Two things come out of here, always together:

    url, connect_args = resolve(spec)
    engine = create_engine(url, connect_args=connect_args)

`connect_args` matters because some connections cannot be a URL at all. An
Autonomous Database needs a wallet directory and a wallet password, which have
nowhere to live in a URL, so the URL degenerates to `oracle+oracledb://@` and
everything real travels beside it. That is the same shape
`SCHEMAGATE_CONNECT_ARGS` has always used; this builds it rather than making
someone write the JSON.
"""
from __future__ import annotations

import re
from typing import Any, Dict, Mapping, Optional, Tuple
from urllib.parse import parse_qsl, quote_plus, urlsplit

__all__ = ["resolve", "from_jdbc", "oracle_wallet", "recipe", "redact",
           "normalise_scheme", "from_fields", "from_env", "FIELD_TYPES", "FIELD_ENV",
           "saved_connections", "saved_oracle_connection", "dbtools_homes",
           "SUPPORTED", "ConnectError"]

#: What the Studio form offers. Each is a real driver that has to be installed
#: -- the extra is named so the error can say which.
SUPPORTED = {
    "postgresql": ("postgresql+psycopg", "schemagate[postgres]"),
    "oracle": ("oracle+oracledb", "schemagate[oracle]"),
    "mssql": ("mssql+pyodbc", "schemagate[mssql]"),
    "mysql": ("mysql+pymysql", "schemagate[mysql]"),
    "sqlite": ("sqlite", None),
}


class ConnectError(ValueError):
    """A connection spec that cannot be turned into a URL."""


def _q(v: Optional[str]) -> str:
    """Percent-encode a credential for a URL.

    Passwords contain `@`, `/` and `:` often enough that not doing this is a
    guaranteed bug report, and one that reads as "wrong password" rather than
    as a parsing problem.
    """
    return quote_plus(v or "")


def _auth(user: Optional[str], password: Optional[str]) -> str:
    if not user:
        return ""
    return f"{_q(user)}:{_q(password)}@" if password else f"{_q(user)}@"


# --------------------------------------------------------------------------
# JDBC
# --------------------------------------------------------------------------

def from_jdbc(jdbc: str, user: Optional[str] = None,
              password: Optional[str] = None,
              driver: str = "ODBC Driver 18 for SQL Server") -> Tuple[str, Dict[str, Any]]:
    """Translate a JDBC URL into a SQLAlchemy one.

    Credentials in a JDBC string usually ride as `?user=&password=` or, for
    SQL Server, as `;user=;password=`. They are read from there when the
    caller does not pass them explicitly, because copying a string out of a
    config file and having it half-work is worse than it not working.
    """
    raw = jdbc.strip()
    if not raw.lower().startswith("jdbc:"):
        raise ConnectError("not a JDBC URL")
    body = raw[5:]

    # SQL Server uses semicolons for properties, everyone else uses a query
    # string. Normalise both into one dict.
    props: Dict[str, str] = {}
    if ";" in body:
        head, _, tail = body.partition(";")
        for part in tail.split(";"):
            if "=" in part:
                k, _, v = part.partition("=")
                props[k.strip().lower()] = v.strip()
        body = head
    if "?" in body:
        head, _, tail = body.partition("?")
        props.update({k.lower(): v for k, v in parse_qsl(tail)})
        body = head

    user = user or props.get("user") or props.get("username")
    password = password or props.get("password")

    if body.startswith("oracle:thin:"):
        return _jdbc_oracle(body, user, password, props)
    if body.startswith("sqlserver://"):
        host = body[len("sqlserver://"):]
        db = props.get("databasename") or props.get("database") or ""
        return (f"mssql+pyodbc://{_auth(user, password)}{host}/{db}"
                f"?driver={quote_plus(driver)}", {})
    if body.startswith(("postgresql://", "postgres://")):
        host = body.split("://", 1)[1]
        return f"postgresql+psycopg://{_auth(user, password)}{host}", {}
    if body.startswith(("mysql://", "mariadb://")):
        host = body.split("://", 1)[1]
        return f"mysql+pymysql://{_auth(user, password)}{host}", {}
    if body.startswith("sqlite:"):
        return f"sqlite:///{body.split(':', 1)[1]}", {}
    raise ConnectError(f"unsupported JDBC driver in {raw.split(':')[1]!r}")


def _jdbc_oracle(body: str, user, password, props) -> Tuple[str, Dict[str, Any]]:
    """`jdbc:oracle:thin:@...` in the three shapes people paste.

    The service-name form is the one worth care: JDBC writes
    `@//host:port/service` and SQLAlchemy wants `?service_name=`. Treating the
    trailing segment as a SID instead -- which is what the obvious translation
    does -- connects to nothing and reports a login failure.
    """
    at = body.find("@")
    if at < 0:
        raise ConnectError("JDBC Oracle URL has no @")
    target = body[at + 1:]

    # A wallet alias: @dbname_high with TNS_ADMIN pointing at the wallet.
    tns_admin = props.get("tns_admin") or props.get("oracle.net.tns_admin")
    if tns_admin and "/" not in target and ":" not in target:
        return oracle_wallet(tns_admin, target, user, password,
                             props.get("wallet_password") or props.get("oracle.net.wallet_password"))

    if target.startswith("//"):                       # //host:port/service
        hostport, _, service = target[2:].partition("/")
        if not service:
            raise ConnectError("JDBC Oracle URL has no service name")
        return (f"oracle+oracledb://{_auth(user, password)}{hostport}"
                f"/?service_name={quote_plus(service)}", {})

    if ":" in target:                                 # host:port:SID
        bits = target.split(":")
        if len(bits) == 3:
            host, port, sid = bits
            return (f"oracle+oracledb://{_auth(user, password)}{host}:{port}"
                    f"/?service_name={quote_plus(sid)}", {})
    # A bare alias with no TNS_ADMIN: resolvable only if the environment
    # already points at a tnsnames.ora, which is worth saying out loud.
    return (f"oracle+oracledb://{_auth(user, password)}",
            {"dsn": target, **({"user": user} if user else {}),
             **({"password": password} if password else {})})


# --------------------------------------------------------------------------
# Oracle wallet
# --------------------------------------------------------------------------

def oracle_wallet(wallet: str, alias: str, user: Optional[str] = None,
                  password: Optional[str] = None,
                  wallet_password: Optional[str] = None
                  ) -> Tuple[str, Dict[str, Any]]:
    """An Autonomous Database wallet: a directory or the zip as downloaded.

    None of this fits in a URL, so the URL is empty and the connection lives
    entirely in `connect_args` -- which is why `resolve` returns both and why
    callers must pass the second to `create_engine`.

    A zip is extracted next to itself rather than into a temporary directory:
    the driver reads `sqlnet.ora` and the wallet files at connect time and
    every time it reconnects, so a directory that disappears when this
    function returns produces a connection that works once.
    """
    import os
    import zipfile

    path = os.path.abspath(os.path.expanduser(wallet))
    if not os.path.exists(path):
        raise ConnectError(f"no wallet at {wallet!r}")
    if zipfile.is_zipfile(path):
        target = os.path.splitext(path)[0] + "_extracted"
        os.makedirs(target, exist_ok=True)
        with zipfile.ZipFile(path) as z:
            # Refuse a zip that writes outside its directory. A wallet is a
            # file someone downloaded from a console; it is not hostile, but
            # nothing here needs to trust that.
            for name in z.namelist():
                dest = os.path.abspath(os.path.join(target, name))
                if not dest.startswith(target + os.sep) and dest != target:
                    raise ConnectError(f"wallet zip escapes its directory: {name!r}")
            z.extractall(target)
        path = target
        # A wallet downloaded from the OCI console is flat, but a zip someone
        # made themselves usually has one folder inside it. Point at whichever
        # directory actually holds tnsnames.ora, or the driver looks in the
        # wrong place and reports that the alias does not exist.
        if not os.path.isfile(os.path.join(path, "tnsnames.ora")):
            nested = [os.path.join(path, n) for n in os.listdir(path)
                      if os.path.isdir(os.path.join(path, n))
                      and os.path.isfile(os.path.join(path, n, "tnsnames.ora"))]
            if len(nested) == 1:
                path = nested[0]
    if not os.path.isdir(path):
        raise ConnectError(f"wallet must be a directory or a zip: {wallet!r}")
    if not alias:
        known = tns_aliases(path)
        raise ConnectError("a wallet needs a TNS alias, e.g. mydb_high" +
                           (f" -- this one has: {', '.join(known)}" if known else ""))

    # Check the alias against the wallet before handing it to the driver. A
    # name that is not in tnsnames.ora cannot resolve, but the driver does not
    # say so quickly: it reports a connection failure after its own timeout,
    # which is indistinguishable from a slow network and is how a typo in
    # `_high` turns into minutes of watching "Connecting...".
    known = tns_aliases(path)
    if known and alias.lower() not in {k.lower() for k in known}:
        raise ConnectError(f"no TNS alias {alias!r} in this wallet -- "
                           f"it has: {', '.join(known)}")

    check_wallet_password(path, wallet_password)

    args: Dict[str, Any] = {"config_dir": path, "wallet_location": path,
                            "dsn": alias}
    if wallet_password:
        args["wallet_password"] = wallet_password
    if user:
        args["user"] = user
    if password:
        args["password"] = password
    return "oracle+oracledb://@", args


def check_wallet_password(wallet_dir: str, wallet_password: Optional[str]) -> None:
    """Fail now, with the reason, rather than later without it.

    A wallet password that does not match *this* wallet is the single most
    expensive failure on this path, because of how it surfaces. The driver
    reads the wallet, cannot decrypt `ewallet.pem`, and so never presents a
    client certificate. TLS still completes. The database -- which requires
    mutual TLS -- gets no certificate and hangs up. What comes back is
    `DPY-4011: the database or network closed the connection`, which points at
    the network, and the network is fine. Hours go into firewalls and proxies
    and access control lists while the answer is four characters of password.

    Every wallet download is sealed with the password typed into that dialog.
    It is not the database password and it does not carry across downloads, so
    a wallet re-downloaded yesterday will not open with the password from the
    one before it -- and both files are called `Wallet_DBNAME.zip`.

    Silent when it cannot tell, which is rare: `oracledb` itself depends on
    `cryptography`, so anyone in a position to use a wallet has it. A wallet
    with no `ewallet.pem` is one downloaded without a password -- a different
    problem, with its own message further down.
    """
    import os

    pem = os.path.join(wallet_dir, "ewallet.pem")
    if not os.path.isfile(pem):
        return
    try:
        from cryptography.hazmat.primitives.serialization import (
            load_pem_private_key,
        )
    except ImportError:
        return

    try:
        data = open(pem, "rb").read()
    except OSError:
        return

    try:
        load_pem_private_key(data, password=(wallet_password or "").encode() or None)
    except TypeError:
        # encrypted, and no password was given at all
        raise ConnectError(
            "this wallet's ewallet.pem is encrypted and no wallet password was "
            "given. It is the password typed into the OCI download dialog, not "
            "the database password."
        ) from None
    except ValueError:
        raise ConnectError(
            "the wallet password does not open this wallet. Every download is "
            "sealed with the password typed into that dialog -- it is not the "
            "database password, and it does not carry over from an earlier "
            "download of the same wallet. Use the password this wallet was "
            "downloaded with, or download a fresh one and use that password."
        ) from None
    except Exception:                                     # noqa: BLE001
        # Never fail a connection over a precheck that itself went wrong.
        return


def tns_aliases(wallet_dir: str) -> "list[str]":
    """Alias names from a wallet's tnsnames.ora, so a form can offer them
    rather than asking someone to remember `_high` versus `_low`."""
    import os

    p = os.path.join(os.path.abspath(os.path.expanduser(wallet_dir)), "tnsnames.ora")
    if not os.path.isfile(p):
        return []
    text = open(p, encoding="utf-8", errors="replace").read()
    return sorted({m.group(1) for m in
                   re.finditer(r"^\s*([A-Za-z0-9_$.]+)\s*=", text, re.M)})


# --------------------------------------------------------------------------
# the one entry point
# --------------------------------------------------------------------------

#: Scheme aliases that are not SQLAlchemy dialects but are what people are
#: given. `postgres://` is the big one: it is what Heroku, Render, Railway,
#: Supabase and the AWS RDS console all hand out, and what ends up in a
#: `DATABASE_URL`. SQLAlchemy dropped the alias in 1.4, so pasting the URL
#: your platform gave you fails with `Can't load plugin:
#: sqlalchemy.dialects:postgres` -- which names a plugin, and reads like a
#: missing driver rather than one wrong character. Translating it is exactly
#: what this module is for.
_SCHEME_ALIASES = {
    "postgres": "postgresql+psycopg",
    "postgresql": "postgresql+psycopg",
    "mysql": "mysql+pymysql",
    "mariadb": "mysql+pymysql",
    "sqlserver": "mssql+pyodbc",
    "mssql": "mssql+pyodbc",
    "oracle": "oracle+oracledb",
}


def _has_module(name: str) -> bool:
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _mssql_prefix(rest: str = "") -> str:
    """`mssql+pymssql` when pymssql is installed and the URL names no ODBC driver.

    pyodbc needs a system ODBC driver that a fresh machine does not have, and its
    failure ("Data source name not found") reads like a typo in the host. The
    one-command server install ships pymssql for exactly this; a URL that says
    `?driver=` is asking for ODBC and keeps it.
    """
    if "driver=" not in rest.lower() and _has_module("pymssql"):
        return "mssql+pymssql"
    return "mssql+pyodbc"


def normalise_scheme(url: str) -> str:
    """Map a platform's scheme onto a SQLAlchemy one, driver and all.

    Only the bare schemes are touched. Anything that already names a driver
    (`postgresql+asyncpg://`) is the caller being specific, and is left alone.
    """
    head, sep, rest = url.partition("://")
    if not sep or "+" in head:
        return url
    return _SCHEME_ALIASES.get(head.lower(), head) + "://" + rest


#: For a bare scheme: the drivers that can serve it, in order of preference, as
#: (module to look for, SQLAlchemy prefix). The first one installed wins.
_INSTALLED_DRIVERS = {
    "postgresql": (("psycopg", "postgresql+psycopg"), ("psycopg2", "postgresql+psycopg2")),
    "mysql": (("MySQLdb", "mysql+mysqldb"), ("pymysql", "mysql+pymysql")),
    "oracle": (("oracledb", "oracle+oracledb"), ("cx_Oracle", "oracle+cx_oracle")),
}
_BARE = {"postgres": "postgresql", "postgresql": "postgresql", "mysql": "mysql", "mariadb": "mysql",
         "oracle": "oracle", "mssql": "mssql", "sqlserver": "mssql"}


def with_installed_driver(url: str) -> str:
    """A bare scheme (`postgres://`, `mysql://`, `sqlserver://` ...) pointed at a driver that is installed.

    Unlike `normalise_scheme`, which always names the driver the Studio form
    installs, this picks among the drivers actually present, so an environment
    that has only psycopg2 keeps working. A scheme with no installed driver is
    left as it is, and the missing-driver message names the extra to install.
    """
    head, sep, rest = url.partition("://")
    if not sep or "+" in head:
        return url
    kind = _BARE.get(head.lower())
    if kind is None:
        return url
    if kind == "mssql":
        if head.lower() == "mssql" and "driver=" in rest.lower():
            return url
        if _has_module("pymssql") and "driver=" not in rest.lower():
            return "mssql+pymssql://" + rest
        return "mssql+pyodbc://" + rest
    for module, prefix in _INSTALLED_DRIVERS[kind]:
        if _has_module(module):
            return prefix + "://" + rest
    return (kind if head.lower() != "mariadb" else "mariadb") + "://" + rest


# --------------------------------------------------------------------------
# separate fields (the MCP install form)
# --------------------------------------------------------------------------

#: The database types the install form offers, in the order it shows them.
#: `demo` is the bundled sample schema: pressing Enter through the form works.
FIELD_TYPES = ("demo", "postgresql", "mysql", "mssql", "oracle", "sqlite", "duckdb",
               "snowflake", "databricks", "bigquery")

_FIELD_ALIASES = {"postgres": "postgresql", "mariadb": "mysql", "sqlserver": "mssql",
                  "sql server": "mssql", "oracle database": "oracle"}

#: The environment variables the fields are read from.
FIELD_ENV = {"type": "SCHEMAGATE_DB_TYPE", "host": "SCHEMAGATE_DB_HOST", "port": "SCHEMAGATE_DB_PORT",
             "user": "SCHEMAGATE_DB_USER", "password": "SCHEMAGATE_DB_PASSWORD",
             "database": "SCHEMAGATE_DB_NAME", "options": "SCHEMAGATE_DB_OPTIONS",
             "connection": "SCHEMAGATE_DB_CONNECTION"}


# --------------------------------------------------------------------------
# Oracle connections saved in SQL Developer for VS Code / SQLcl
# --------------------------------------------------------------------------

def dbtools_homes(environ: Optional[Mapping[str, str]] = None) -> "list[str]":
    """Where SQL Developer for VS Code and SQLcl keep saved connections, most specific first.

    The extension and SQLcl share one store: `%APPDATA%\\DBTools` on Windows since SQLcl 23.3,
    `~/.dbtools` elsewhere. `SCHEMAGATE_DBTOOLS_HOME` points at another one (SQLcl's `-home`).
    """
    import os
    env = os.environ if environ is None else environ
    out = []
    if env.get("SCHEMAGATE_DBTOOLS_HOME"):
        out.append(env["SCHEMAGATE_DBTOOLS_HOME"])
    if env.get("APPDATA"):
        out.append(os.path.join(env["APPDATA"], "DBTools"))
    home = env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~")
    out += [os.path.join(home, ".dbtools"), os.path.join(home, "DBTools")]
    return list(dict.fromkeys(out))


def _java_properties(text: str) -> Dict[str, str]:
    """A Java `.properties` file: `key=value` or `key:value`, `#`/`!` comments, backslash escapes
    (`\\:` `\\=` `\\uXXXX`) and lines continued with a trailing backslash."""
    out: Dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].lstrip()
        i += 1
        if not line or line[0] in "#!":
            continue
        while (len(line) - len(line.rstrip("\\"))) % 2 == 1 and i < len(lines):
            line = line[:-1] + lines[i].lstrip()
            i += 1
        key, val, j, esc = [], [], 0, False
        target = key
        while j < len(line):
            ch = line[j]
            j += 1
            if esc:
                if ch == "u" and j + 4 <= len(line):
                    target.append(chr(int(line[j:j + 4], 16)))
                    j += 4
                else:
                    target.append({"t": "\t", "n": "\n", "r": "\r", "f": "\f"}.get(ch, ch))
                esc = False
            elif ch == "\\":
                esc = True
            elif target is key and ch in "=: \t":
                rest = line[j:].lstrip(" \t")
                if ch in " \t" and rest[:1] in ("=", ":"):
                    rest = rest[1:].lstrip(" \t")
                line, j, target = rest, 0, val
            else:
                target.append(ch)
        out["".join(key)] = "".join(val)
    return out


def saved_connections(environ: Optional[Mapping[str, str]] = None) -> Dict[str, Dict[str, str]]:
    """``{name: properties}`` of every connection saved by SQL Developer for VS Code or SQLcl."""
    import glob
    import os
    found: Dict[str, Dict[str, str]] = {}
    for home in dbtools_homes(environ):
        for p in sorted(glob.glob(os.path.join(home, "connections", "*", "dbtools.properties"))):
            try:
                props = _java_properties(open(p, encoding="utf-8", errors="replace").read())
            except OSError:
                continue
            if props.get("name"):
                found.setdefault(props["name"], {**props, "_dir": os.path.dirname(p)})
    return found


def saved_oracle_connection(name: str, environ: Optional[Mapping[str, str]] = None) -> Dict[str, Optional[str]]:
    """``{"user", "dsn"}`` for a connection saved in SQL Developer for VS Code or SQLcl, found by name.

    Host, port, service and user come from the saved `dbtools.properties`. The saved password does
    not: it sits in an Oracle auto-login wallet (`credentials.sso`) whose format is not documented,
    and python-oracledb cannot log in from it. It is typed once in the install form instead.
    """
    conns = saved_connections(environ)
    props = conns.get(name)
    if props is None:
        lower = {k.lower(): k for k in conns}
        props = conns.get(lower.get(name.lower(), ""))
    if props is None:
        where = " or ".join(dbtools_homes(environ)[:3])
        names = ", ".join(sorted(conns)) or "none"
        raise ConnectError(f"no saved Oracle connection named {name!r} (looked in {where}; saved: {names})")
    kind = (props.get("type") or "").upper()
    if kind.startswith("OCI") or props.get("proxyUserName"):
        raise ConnectError(f"saved connection {name!r} uses {kind or 'a proxy user'}, which this cannot open; "
                           "fill in the fields instead")
    dsn = None
    if props.get("connectionString"):
        dsn = props["connectionString"].strip()
    elif props.get("url"):
        dsn = re.sub(r"^jdbc:oracle:thin:[^@]*@", "", props["url"].strip(), flags=re.I)
    elif props.get("host"):
        host, port = props["host"], props.get("port") or "1521"
        if props.get("serviceName"):
            dsn = f"{host}:{port}/{props['serviceName']}"
        elif props.get("sid"):
            dsn = (f"(DESCRIPTION=(ADDRESS=(PROTOCOL=TCP)(HOST={host})(PORT={port}))"
                   f"(CONNECT_DATA=(SID={props['sid']})))")
        else:
            dsn = f"{host}:{port}"
    if not dsn:
        raise ConnectError(f"saved connection {name!r} has no connect string this can read")
    if dsn.startswith("//"):                      # Easy Connect's optional leading slashes
        dsn = dsn[2:]
    return {"user": props.get("userName") or props.get("user") or None, "dsn": dsn}


def _options(raw: Optional[str]) -> Dict[str, str]:
    """`warehouse=WH&role=R`, `warehouse=WH;role=R` or one per line, into a dict."""
    out: Dict[str, str] = {}
    for part in re.split(r"[&;\n]", raw or ""):
        if "=" in part:
            k, _, v = part.partition("=")
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def from_fields(fields: Mapping[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """``(url, connect_args)`` from separate fields: type, host, port, user, password, database, options.

    This is what the MCP install form collects, because a URL is where people go
    wrong: a password with `@` or `/` in it has to be percent-encoded, the driver
    has to be named (`mssql+pymssql`), and Oracle wants its service name as a
    query parameter. `sqlalchemy.engine.URL.create` does all the quoting, so the
    password is typed exactly as it is.
    """
    from sqlalchemy.engine import URL

    def val(k: str) -> Optional[str]:
        v = fields.get(k)
        v = None if v is None else str(v).strip()
        return v or None

    kind = (val("type") or "").lower()
    kind = _FIELD_ALIASES.get(kind, kind)
    if val("connection") and kind in ("", "demo"):
        kind = "oracle"          # a saved SQL Developer / SQLcl connection name is an Oracle connection
    if kind not in FIELD_TYPES:
        raise ConnectError(f"unknown database type {kind!r}; use one of: {', '.join(FIELD_TYPES)}")
    if kind == "demo":
        return "demo", {}

    host, user, database = val("host"), val("user"), val("database")
    password = fields.get("password") or None        # never stripped: spaces can be part of it
    query = _options(val("options"))
    port_raw = val("port")
    port: Optional[int] = None
    if port_raw:
        try:
            port = int(port_raw)
        except ValueError:
            raise ConnectError(f"port must be a number, not {port_raw!r}") from None

    def url(driver: str, **kw: Any) -> str:
        u = URL.create(driver, **kw)
        return u.render_as_string(hide_password=False)

    if kind in ("sqlite", "duckdb"):
        if not database:
            raise ConnectError(f"{kind} needs the database file path (or :memory:)")
        return url(kind, database=database, query=query), {}

    if kind == "oracle" and val("connection"):
        saved = saved_oracle_connection(val("connection"), fields.get("_environ"))
        if not password:
            raise ConnectError(f"saved connection {val('connection')!r} found; type its password in the password "
                               "field (the saved one is kept in an Oracle wallet this cannot read)")
        return url("oracle+oracledb", username=user or saved["user"], password=password,
                   query={**query, "dsn": saved["dsn"]}), {}

    if kind == "oracle":
        # A full connect descriptor, an Easy Connect string (host:port/service) or a TNS alias goes to the
        # driver as `dsn`, the only shape an Autonomous Database (TLS) accepts. A plain name is a service
        # name on the host given.
        if database and (database.startswith("(") or "/" in database or not host):
            return url("oracle+oracledb", username=user, password=password, query={**query, "dsn": database}), {}
        if not host:
            raise ConnectError("oracle needs a host and a service name, or a connect string in the database field")
        if database:
            query = {**query, "service_name": database}
        return url("oracle+oracledb", username=user, password=password, host=host, port=port,
                   query=query), {}

    if kind == "snowflake":
        # host = account identifier (xy12345.us-east-1 or orgname-account); database may be db or db/schema
        if not host:
            raise ConnectError("snowflake needs the account identifier in the host field")
        # Snowflake requires multi-factor sign-in from people who use a password, so unattended use is a key
        # pair (or an access token typed as the password). The driver refuses a key file in a URL "for safety
        # reasons", so `private_key_file=` in the options field is handed over as a connect argument instead.
        query = dict(query)
        key_args = {k: query.pop(k) for k in ("private_key_file", "private_key_file_pwd") if k in query}
        return url("snowflake", username=user, password=password, host=host, database=database,
                   query=query), key_args

    if kind == "databricks":
        # host = workspace host; password = personal access token; options carry http_path; the database
        # field is the catalog, or catalog.schema
        if not host:
            raise ConnectError("databricks needs the workspace host (dbc-....cloud.databricks.com)")
        if "http_path" not in query:
            raise ConnectError("databricks needs http_path=/sql/1.0/warehouses/<id> in the options field")
        if database:
            cat, _, sch = database.partition(".")
            query.setdefault("catalog", cat)
            if sch:
                query.setdefault("schema", sch)
        host = re.sub(r"^https?://", "", host).rstrip("/")
        return url("databricks", username=user or "token", password=password, host=host, port=port,
                   query=query), {}

    if kind == "bigquery":
        # host = project id; database = dataset (optional). Credentials come from the usual Google
        # variables (GOOGLE_APPLICATION_CREDENTIALS) or `credentials_path=` in options.
        project, dataset = host, database
        if not project and database and "/" in database:       # project/dataset typed in one field
            project, dataset = database.split("/", 1)
        if not project:
            raise ConnectError("bigquery needs the project id in the host field")
        return url("bigquery", host=project, database=dataset, query=query), {}

    if not host:
        raise ConnectError(f"{kind} needs a host")
    driver = {"postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql",
              "mssql": _mssql_prefix("driver=" if "driver" in query else "")}[kind]
    return url(driver, username=user, password=password, host=host, port=port, database=database,
               query=query), {}


def from_env(environ: Optional[Mapping[str, str]] = None) -> Optional[Tuple[str, Dict[str, Any]]]:
    """``from_fields`` read from ``SCHEMAGATE_DB_*``; None when ``SCHEMAGATE_DB_TYPE`` is not set."""
    import os
    env = os.environ if environ is None else environ
    if not any(str(env.get(FIELD_ENV[k], "") or "").strip() for k in ("type", "connection")):
        return None
    return from_fields({**{k: env.get(v) for k, v in FIELD_ENV.items()}, "_environ": env})


def resolve(spec: "str | Mapping[str, Any]") -> Tuple[str, Dict[str, Any]]:
    """``(url, connect_args)`` from a URL, a JDBC string, or a form."""
    if isinstance(spec, str):
        raw = spec.strip()
        if not raw:
            raise ConnectError("empty connection")
        if raw.lower().startswith("jdbc:"):
            return from_jdbc(raw)
        if "://" not in raw:
            raise ConnectError(
                "not a connection string. Use a SQLAlchemy URL "
                "(postgresql+psycopg://...), a JDBC URL (jdbc:oracle:thin:@...), "
                "or the wallet fields.")
        return normalise_scheme(raw), {}

    kind = str(spec.get("kind") or "url").lower()
    user = spec.get("user") or None
    password = spec.get("password") or None

    if kind == "url":
        return resolve(str(spec.get("url") or ""))
    if kind == "jdbc":
        return from_jdbc(str(spec.get("jdbc") or spec.get("url") or ""),
                         user, password)
    if kind in ("wallet", "oracle-wallet"):
        return oracle_wallet(str(spec.get("wallet") or ""),
                             str(spec.get("alias") or ""), user, password,
                             spec.get("wallet_password") or None)
    if kind in SUPPORTED:
        prefix, _ = SUPPORTED[kind]
        host = str(spec.get("host") or "localhost")
        port = spec.get("port")
        database = str(spec.get("database") or "")
        if kind == "sqlite":
            return f"sqlite:///{database}", {}
        hostport = f"{host}:{port}" if port else host
        if kind == "oracle":
            service = spec.get("service_name") or database
            return (f"{prefix}://{_auth(user, password)}{hostport}"
                    f"/?service_name={quote_plus(str(service))}", {})
        if kind == "mssql":
            driver = str(spec.get("driver") or "ODBC Driver 18 for SQL Server")
            return (f"{prefix}://{_auth(user, password)}{hostport}/{database}"
                    f"?driver={quote_plus(driver)}", {})
        return f"{prefix}://{_auth(user, password)}{hostport}/{database}", {}
    raise ConnectError(f"unknown connection kind {kind!r}")


#: How long to wait for a TCP connection before giving up, in seconds. The
#: drivers' own defaults are long or absent -- oracledb retries, psycopg waits
#: on the OS -- so a host that silently drops packets, which is exactly what a
#: firewall blocking 1522 looks like, produces no error at all. The page then
#: sits on "Connecting..." with nothing to report and no way to tell a slow
#: link from a blocked port. Twenty seconds is longer than any reachable
#: database needs and short enough to be an answer.
CONNECT_TIMEOUT = 20


def _proxy_from_env() -> Tuple[Optional[str], int]:
    """``(host, port)`` of an HTTPS proxy from the usual variables, or
    ``(None, 0)``. Accepts ``host:port`` with or without a scheme."""
    import os
    from urllib.parse import urlparse

    # Only the explicit variable. Auto-adopting the generic HTTPS_PROXY was a
    # mistake: a corporate machine sets it for web traffic, and quietly
    # tunnelling SQL*Net through an HTTP proxy that will not cleanly carry it
    # turns a plain "timed out" into "DPY-4011: connection closed" -- a worse
    # error, further from the truth, that looks like the database's fault. A
    # proxy for Oracle is now something you ask for on purpose.
    raw = os.environ.get("SCHEMAGATE_ORACLE_PROXY", "").strip()
    if not raw:
        return None, 0
    parsed = urlparse(raw if "://" in raw else "http://" + raw)
    if not parsed.hostname:
        return None, 0
    return parsed.hostname, int(parsed.port or 443)


def with_timeout(url: str, args: Dict[str, Any],
                 seconds: int = CONNECT_TIMEOUT) -> Dict[str, Any]:
    """Add this driver's connect-timeout parameter, if it has one and the
    caller has not set it.

    Each driver spells it differently and rejects the others' spelling, so
    this is keyed off the URL rather than passed blindly.
    """
    out = dict(args)
    head = url.split("://", 1)[0].lower()
    if head.startswith("oracle"):
        # oracledb also retries by default; without capping that, a blocked
        # port costs the timeout several times over.
        out.setdefault("tcp_connect_timeout", seconds)
        out.setdefault("retry_count", 0)
        # A network that blocks 1522 outbound very often still allows an
        # HTTPS proxy, and oracledb can tunnel the connection through one.
        # Taken from the environment rather than a form field because that is
        # where a machine's proxy already is, and someone fighting a corporate
        # network has it set.
        host, port = _proxy_from_env()
        if host:
            out.setdefault("https_proxy", host)
            out.setdefault("https_proxy_port", port)
    elif head.startswith(("postgresql", "mysql")):
        out.setdefault("connect_timeout", seconds)
    elif head.startswith("mssql"):
        out.setdefault("timeout", seconds)
    return out


def driver_hint(url: str) -> Optional[str]:
    """The extra to install for this URL, when the driver is missing."""
    scheme = urlsplit(url).scheme.split("+")[0]
    for kind, (prefix, extra) in SUPPORTED.items():
        if prefix.split("+")[0] == scheme:
            return extra
    return None

#: The module SQLAlchemy imports for each extra, read off SUPPORTED, plus the
#: drivers SQLAlchemy picks when a URL names none (`postgresql://` means
#: psycopg2, not psycopg).
_DRIVER_MODULES = {prefix.split("+", 1)[1]: extra
                   for prefix, extra in SUPPORTED.values() if "+" in prefix and extra}
_DRIVER_MODULES.update({"psycopg2": SUPPORTED["postgresql"][1],
                        "cx_Oracle": SUPPORTED["oracle"][1],
                        "MySQLdb": SUPPORTED["mysql"][1]})


def missing_driver_hint(exc: BaseException) -> Optional[str]:
    """What to install, when ``exc`` is a database driver failing to import.

    `driver_hint` answers from a URL, which Studio has in hand. The CLI and
    the MCP server meet the failure deeper down, as an ImportError out of
    SQLAlchemy -- and `pip install schemagate` is SQLAlchemy and nothing else,
    so the first Oracle connect on a fresh install ended in a long traceback
    whose last line was `No module named 'oracledb'`. Same wording as Studio.
    """
    name = getattr(exc, "name", None)
    extra = _DRIVER_MODULES.get(name or "")
    if not isinstance(exc, ImportError) or not extra:
        return None
    return f"driver not installed ({name}) -- pip install '{extra}'"


#: What a password is replaced with when a connection is shown back to the
#: person who made it. Not `***`: the point is a command they can actually
#: run, and an environment variable is both runnable and not a secret written
#: into shell history.
PASSWORD_PLACEHOLDER = "$DB_PASSWORD"


def redact(url: str, placeholder: str = PASSWORD_PLACEHOLDER) -> str:
    """A URL safe to print, with the password swapped for a placeholder.

    Studio shows the command that reproduces a connection, and a command with
    a live password in it ends up in a screenshot, a chat message and shell
    history -- the three places a password is hardest to recall from.
    """
    m = re.match(r"^([^:]+://)([^:/@]+):([^@]*)@(.*)$", url)
    if not m:
        return url
    scheme, user, _, rest = m.groups()
    return f"{scheme}{user}:{placeholder}@{rest}"


def recipe(url: str, connect_args: Optional[Mapping[str, Any]] = None,
           schemas: Optional["list[str]"] = None,
           restrict_from_grants: bool = False,
           sample_values: bool = False) -> Dict[str, str]:
    """The command line and the Python that reproduce this connection.

    Connecting in a page is how someone tries this; a command is how they use
    it. Handing back both at the moment it works is cheaper than asking them
    to reconstruct the URL from memory -- especially for a wallet, where the
    connection is not a URL at all and the shape is easy to get wrong.
    """
    import json as _json

    args = dict(connect_args or {})
    secret = args.pop("password", None)
    wallet_secret = args.pop("wallet_password", None)
    shown = dict(args)
    if secret is not None:
        shown["password"] = PASSWORD_PLACEHOLDER
    if wallet_secret is not None:
        shown["wallet_password"] = "$WALLET_PASSWORD"

    safe_url = redact(url)
    flags = "".join(f" --schema {s}" for s in (schemas or []))
    if restrict_from_grants:
        flags += " --restrict-from-grants"
    if sample_values:
        flags += " --values"

    if shown:
        env = ("export SCHEMAGATE_CONNECT_ARGS='"
               + _json.dumps(shown, sort_keys=True) + "'\n")
        cli = (env + f'schemagate select "which customers owe us money" '
                     f'--url "{safe_url}"{flags} --answer')
        py = ("from sqlalchemy import create_engine\n"
              "from schemagate import Catalog\n"
              "from schemagate.connect import resolve\n\n"
              "url, connect_args = resolve(" + _json.dumps(
                  {"kind": "wallet", **{k: v for k, v in shown.items()
                                        if k in ("config_dir", "dsn", "user")}},
                  sort_keys=True) + ")\n"
              "cat = Catalog().bootstrap(create_engine(url, "
              "connect_args=connect_args))")
    else:
        cli = (f'schemagate select "which customers owe us money" '
               f'--url "{safe_url}"{flags} --answer')
        py = ("from schemagate import Catalog\n\n"
              f'cat = Catalog().bootstrap("{safe_url}"'
              + (f", schemas={schemas!r}" if schemas else "")
              + (", sample_values=True" if sample_values else "") + ")")

    studio = f'schemagate studio --url "{safe_url}"{flags}'
    return {"cli": cli, "python": py, "studio": studio}


#: Error codes worth showing: an Oracle/driver code names the actual failure
#: and contains no credentials. `DPY-6005` is "cannot connect", `ORA-12154` is
#: an unresolved alias, `ORA-01017` is a bad password -- three completely
#: different problems that all reach a user as "OperationalError" otherwise.
#: Below this length a secret is not masked: see safe_error. Four characters
#: is shorter than anything a database will accept as a password.
_MIN_MASKABLE = 4

_CODE_RE = re.compile(r"\b((?:ORA|DPY|DPI|TNS|IAM)-\d{4,5})\b")


def safe_error(exc: BaseException, *secrets: Optional[str]) -> str:
    """A connection error with the driver's code kept and the secrets removed.

    Driver messages quote the connect string they were handed, which carries a
    password, so the whole message was being dropped and only the exception
    class shown. That is unusable: "OperationalError" cannot tell a blocked
    port from a wrong password. The code can, and a code is not a secret.

    The first line only, secrets masked, and the code hoisted to the front so
    it survives truncation.
    """
    text = str(exc).strip()
    for sec in secrets:
        # Short secrets are skipped on purpose. Masking by substring means a
        # one-character password rewrites every occurrence of that letter --
        # "oracledb.exceptions" became "oracledb.exce***tions" -- which
        # destroys the message while protecting nothing: a fragment that short
        # is not recoverable from the text anyway.
        if sec and len(sec) >= _MIN_MASKABLE:
            text = text.replace(sec, "***")
    # SQLAlchemy prefixes the driver's own message with the exception class in
    # parentheses -- "(oracledb.exceptions.OperationalError) DPY-6005: ..." --
    # which pushes the useful half out of a narrow field and makes the code
    # appear twice once it is hoisted.
    text = re.sub(r"^\((?:[A-Za-z_][\w.]*\.)?\w*(?:Error|Exception)\)\s*", "", text)
    # Keep the cause, not only the headline. oracledb puts the reason on the
    # second line -- "DPY-6005: cannot connect to database (...)" then "timed
    # out" or "[Errno 111] Connection refused" -- and those are different
    # problems with different fixes. Taking the first line alone reported both
    # as the same thing, which is the mistake this function was written to
    # stop making one level up.
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    lines = [ln for ln in lines if not ln.lower().startswith(("help:", "https://", "see https"))]
    first = " -- ".join(lines[:3])[:400]
    codes = _CODE_RE.findall(first) or _CODE_RE.findall(text)
    if not first:
        return type(exc).__name__
    if codes and not _CODE_RE.match(first):
        # the code is further down the message; hoist it so it survives the
        # width of a form field
        return f"{', '.join(dict.fromkeys(codes))}: {first}"
    if codes:
        return first
    return f"{type(exc).__name__}: {first}"
