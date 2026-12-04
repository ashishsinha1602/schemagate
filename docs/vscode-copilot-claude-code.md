# schemagate in VS Code: GitHub Copilot and Claude Code

Ask your own database in plain English from VS Code. schemagate gives the assistant
only the tables a question needs, so each question costs fewer tokens, and each person
sees only the tables their database permissions allow.

[![Watch the 66-second demo: GitHub Copilot and Claude Code asking a live Oracle database](media/schemagate-vscode-oracle-demo.png)](media/schemagate-vscode-oracle-demo.mp4)

## GitHub Copilot

1. Open **Extensions** (Ctrl+Shift+X), search `@mcp schemagate`, click **Install**.
2. **Start** the server and answer the prompts: the database type (`oracle`, `postgresql`,
   `mysql`, `mssql`, `snowflake`, `databricks`, `bigquery`, ...), then host, port, user,
   password and database or service name. Or paste one connection URL instead; it is
   stored as a secret and never shown.
3. Open **Copilot Chat** and ask, for example
   *"Use schemagate: which 5 countries have the highest total sales?"*
   Follow-up questions keep the context: *"Break the top country down by sales channel."*

If Copilot says the schemagate tools aren't available, pick the **Local** harness in the
chat's harness picker (bottom of the chat box): it uses the MCP servers installed in
VS Code.

## Claude Code

One command, from any terminal:

```
claude mcp add schemagate -s user -e SCHEMAGATE_DATABASE_URL="<your url>" -- uvx schemagate-mcp
```

Then open Claude Code and ask the same way.

## What the video shows

A live Oracle Autonomous Database with 35 tables and views from Oracle's own sample
schemas (Sales History with 918,843 sales, HR, Customer Orders, Star Schema Benchmark).
The whole schema is about 5,240 prompt tokens. For each question schemagate sent:

| Question | Tables sent | Schema tokens | Fewer tokens |
|---|---|---|---|
| Top 5 countries by sales | 14 of 35 | ~2,080 | 60% |
| US sales by channel (follow-up) | 7 of 35 | ~860 | 84% |
| Store with the most orders | 9 of 35 | ~1,430 | 73% |
| Department with the highest average salary | 13 of 35 | ~2,650 | 50% |

Tokens are characters / 4 of the DDL that `select_schema` returns, measured on this
database. Bigger schemas save more: see [BENCHMARKS.md](../BENCHMARKS.md).

Use a read-only database user.
