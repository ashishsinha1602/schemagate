# schemagate (hosted) for Claude Code

Ask questions about your own SQL database in plain English. For each question,
schemagate gives Claude only the few tables that question needs, with their
joins and descriptions, instead of the whole schema. Claude writes one SELECT,
and schemagate runs it read-only, as you.

This plugin connects Claude Code to the hosted server at
`https://schemagate.app/mcp`. Nothing is installed or run on your computer.

## Setup

```
/plugin install schemagate-cloud --marketplace ashishsinha1602/schemagate
```

1. After installing, run `/mcp` in Claude Code and choose **schemagate** to sign in.
2. Sign in to schemagate.app with Google or email and press **Allow**.
3. Connect a database (PostgreSQL, MySQL/MariaDB, SQL Server, Oracle) or upload
   Excel/CSV files at schemagate.app, or start with the built-in sample
   business data.

One person with one database is free.

## Tools

All tools only read. Anything that writes or deletes is refused.

- `list_data_sources`: the databases and files you can query.
- `list_tables`: table names in one data source.
- `select_schema`: the tables one question needs, as CREATE TABLE statements.
- `run_query`: one read-only SELECT, up to 100 rows.
- `describe_object`: the full definition of one table.
- `explain_query`: the database's plan for a query.
- `compare_queries`: do two SELECTs return the same rows, and which is faster.
- `optimize_query`: a faster SELECT proven to return the same rows.

## Who writes the answers

The Claude you are using writes the SQL and the answers. schemagate only selects
tables and runs the query. The one exception is `optimize_query`: another AI model
writes the candidate rewrites. That model is Anthropic's Claude, run by schemagate
(Xdott, Inc.) on its own Anthropic account, or the provider your workspace chose
with its own API key (Anthropic, OpenAI or Google Gemini). The query and the
definitions of the tables it reads are sent to that model.

## Privacy and support

- Privacy policy: https://schemagate.app/privacy
- Support: support@schemagate.app
- Each person sees only the tables and columns they may read. Every query is audited.

Want to run schemagate on your own machine instead? Use the `schemagate`
plugin in this repository (`plugins/schemagate`), which starts the open-source
MCP server locally.
