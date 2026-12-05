# schemagate

Ask questions about a SQL database without pasting the schema. The
[schemagate](https://github.com/ashishsinha1602/schemagate) MCP server picks
only the tables each question needs (a median of 91.1% fewer schema tokens on
databases with 50+ tables), and only from the tables the caller may read.
74.34 execution accuracy on BIRD's hidden test set.

## Before you install

Needs [uv](https://docs.astral.sh/uv/) on your PATH (the server runs with `uvx`).
Nothing else: no account, no API key. Selection runs on your machine.

## Setup

The plugin asks for one value, **Database URL**:

- `demo` opens a bundled 42-table sample schema. Ask: "which customers owe us money?"
- or a SQLAlchemy URL, for example `postgresql+psycopg://readonly@db.internal/app`.
  MySQL (`mysql+pymysql://`), Oracle (`oracle+oracledb://`), SQL Server
  (`mssql+pyodbc://`), Snowflake, BigQuery, DuckDB and SQLite (`sqlite:///path.db`)
  are supported. Use a read-only database user.

## What's inside

- `mcp_config.json`: the schemagate MCP server (`select_schema`, `run_query`,
  `describe_object`, `list_objects`, and more), pinned to this release.
- `skills/schemagate-sql`: select the schema first, write one SELECT against
  that DDL only, run it through the read-only `run_query`, and report refusals
  as refusals.

## Privacy

The server runs locally and talks only to the database you point it at. Table
names and descriptions reach the agent; rows do only when a query returns them.
`run_query` is read-only.

Apache-2.0. Source and issues: https://github.com/ashishsinha1602/schemagate
