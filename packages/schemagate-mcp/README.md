# schemagate-mcp

The [schemagate](https://github.com/ashishsinha1602/schemagate) MCP server in one command: the MCP server, the
compiled selection add-on and the PostgreSQL, MySQL, SQL Server and Oracle drivers. The Snowflake, Databricks,
BigQuery and DuckDB drivers and the model SDKs are installed by the server the first time it needs one, so a first
start stays quick (`SCHEMAGATE_AUTO_INSTALL=0` turns that off; `schemagate-mcp[all]` installs them all up front).
This package has no code of its own: it installs `schemagate[mcp,select,databases]` at the same version and
provides the `schemagate-mcp` command.

The add-on (`schemagate-select`) finishes the table selection on your machine: it adds the tables that connect the
ones picked and the joins your database does not declare, sends nothing anywhere and needs no key. It only adds
tables the caller may see. `SCHEMAGATE_SELECT=off` turns it off. It is proprietary, unlike schemagate (Apache-2.0):
free for individuals; companies may evaluate it free for 30 days, then need a paid licence: write to
support@schemagate.app. Where it has no wheel, the server runs exactly as before without it.

`schemagate-mcp --chat --url postgresql+psycopg://reader@host/db` lets the chat write the SQL itself from tables
measured on your machine, with no AI key (PostgreSQL, MySQL, SQL Server, Oracle). The chat then sees stored values such
as codes and ranges, and query results.

```bash
uvx schemagate-mcp --url demo                              # the bundled sample schema, no database needed
uvx schemagate-mcp --url postgresql://user@host:5432/db    # or your own database
pip install schemagate-mcp                                 # or install it
uvx schemagate-mcp setup                                   # optional: your own AI model and key help pick the tables
```

Keep a password out of the command line. Either give the connection as separate fields, with the password typed
as it is (no URL encoding):

```bash
SCHEMAGATE_DB_TYPE=postgresql SCHEMAGATE_DB_HOST=db.example.com SCHEMAGATE_DB_USER=app \
SCHEMAGATE_DB_PASSWORD='p@ss/word' SCHEMAGATE_DB_NAME=sales uvx schemagate-mcp
```

(`SCHEMAGATE_DB_TYPE`: demo, postgresql, mysql, mssql, oracle, sqlite, duckdb, snowflake, databricks, bigquery;
also `SCHEMAGATE_DB_PORT` and `SCHEMAGATE_DB_OPTIONS`, e.g. `http_path=...` for Databricks.) Or put a URL in
`SCHEMAGATE_DATABASE_URL`:

| Database | URL starts with | Driver |
|---|---|---|
| PostgreSQL | `postgresql://` or `postgres://` | psycopg |
| MySQL / MariaDB | `mysql://` | PyMySQL |
| SQL Server | `mssql://` or `sqlserver://` (pymssql, no ODBC needed), or `mssql+pyodbc://` | pymssql, pyodbc |
| Oracle | `oracle://` | oracledb |
| SQLite | `sqlite:///path/to/file.db` | built in |
| DuckDB | `duckdb:///path/to/file.duckdb` | duckdb-engine, installed on first use |
| Snowflake | `snowflake://` | snowflake-sqlalchemy, installed on first use |
| Databricks | `databricks://` | databricks-sqlalchemy, installed on first use |
| BigQuery | `bigquery://project` | sqlalchemy-bigquery, installed on first use |

Databases already saved in VS Code (SQL Server, PostgreSQL, SQLTools extensions) or SQL Developer / SQLcl can be
picked in chat: ask "which databases can you connect to?" and the model calls `list_connections`, then
`connect_database`. VS Code's saved passwords are not readable by other programs, so give one once:

```bash
uvx schemagate-mcp connections              # what schemagate can see
uvx schemagate-mcp login "Warehouse PG"     # asks for the password, keeps it in the system keychain
```

Model SDKs for the server's answer tools (bring your own key): Anthropic, OpenAI, Google Gemini, installed the
first time a key is given. Table picking needs no model.

A driver or SDK installed on first use goes into the server's own environment, with uv when `uvx` started the
server and pip otherwise, from wheels only. To have them all from the start, or where the server may not install
anything (a read-only image): `uvx --from "schemagate-mcp[all]" schemagate-mcp`, or `[snowflake]`,
`[databricks]`, `[bigquery]`, `[duckdb]`, `[drivers]` (those four), `[ai]` (the SDKs).

schemagate hands a text-to-SQL model only the tables a question needs, and only the ones the caller may read.
Documentation, benchmarks and source: https://github.com/ashishsinha1602/schemagate

mcp-name: io.github.ashishsinha1602/schemagate
