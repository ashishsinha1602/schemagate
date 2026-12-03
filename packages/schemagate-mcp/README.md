# schemagate-mcp

The [schemagate](https://github.com/ashishsinha1602/schemagate) MCP server in one command, with everything it
needs: the MCP server, every database driver and the model SDKs. This package has no code of its own: it
installs `schemagate[all]` at the same version plus the drivers the core package has no extra for, and provides
the `schemagate-mcp` command.

```bash
uvx schemagate-mcp --url demo                              # the bundled sample schema, no database needed
uvx schemagate-mcp --url postgresql://user@host:5432/db    # or your own database
pip install schemagate-mcp                                 # or install it
```

Keep a password out of the command line: put the URL in `SCHEMAGATE_DATABASE_URL` instead.

| Database | URL starts with | Driver included |
|---|---|---|
| PostgreSQL | `postgresql://` | psycopg |
| MySQL / MariaDB | `mysql+pymysql://` | PyMySQL |
| SQL Server | `mssql+pymssql://` (no ODBC needed) or `mssql+pyodbc://` | pymssql, pyodbc |
| Oracle | `oracle+oracledb://` | oracledb |
| SQLite | `sqlite:///path/to/file.db` | built in |
| DuckDB | `duckdb:///path/to/file.duckdb` | duckdb-engine |
| Snowflake | `snowflake://` | snowflake-sqlalchemy |
| Databricks | `databricks://` | databricks-sqlalchemy |
| BigQuery | `bigquery://project` | sqlalchemy-bigquery |

Model SDKs for the server's answer tools (bring your own key): Anthropic, OpenAI, Google Gemini.

schemagate hands a text-to-SQL model only the tables a question needs, and only the ones the caller may read.
Documentation, benchmarks and source: https://github.com/ashishsinha1602/schemagate

mcp-name: io.github.ashishsinha1602/schemagate
