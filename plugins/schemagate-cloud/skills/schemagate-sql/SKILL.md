---
name: schemagate-sql
description: 'Answer questions about data in the user''s own SQL database through the hosted schemagate connector, which returns only the tables a question needs and only the ones the user may read. Use when the user asks a question that needs a query against a database they connected at schemagate.app.'
license: Apache-2.0
---

# Querying a database through schemagate

schemagate is a read-only text-to-SQL connector. It knows which tables each
question needs and which tables this person may read, so the schema you get
is small and already scoped.

## Workflow

1. **Find the data source.** Call `list_data_sources` once and pick the source
   the user means. If only the sample data is there, say so: the user can
   connect their own database at schemagate.app.
2. **Select the schema.** Call `select_schema` with the data source id and the
   user's question. It returns CREATE TABLE statements for only the tables that
   question needs, the SQL dialect, the workspace's business definitions and
   rules for a good answer.
3. **Write one SELECT** using only those tables and columns, in that dialect,
   following the rules and definitions it returned.
4. **Run it with `run_query`.** It accepts one read-only SELECT and returns up
   to 100 rows, plus what the answer was built from.
5. **Report refusals as refusals.** If a query is refused because it names a
   table or column the user may not read, say that the data is not available
   to them. Do not report it as "no results" and do not try to work around it.

## Other tools

- `describe_object`: the full definition of one table when the selected
  tables are not enough.
- `list_tables`: table names only, for "what is in this database?".
- `explain_query`, `compare_queries`, `optimize_query`: for slow queries and
  for checking that a rewrite returns the same rows.

## Limits

- Read only: changes to data are always refused.
- If schemagate says it can not reach a data source, the database is offline
  or not reachable from schemagate.app; tell the user, do not retry in a loop.
