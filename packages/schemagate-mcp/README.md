# schemagate-mcp

The [schemagate](https://github.com/ashishsinha1602/schemagate) MCP server in one command. This package has no
code of its own: it installs `schemagate[mcp]` at the same version and provides the `schemagate-mcp` command.

```bash
uvx schemagate-mcp            # run it (SCHEMAGATE_DATABASE_URL=demo for the bundled sample schema)
pip install schemagate-mcp    # or install it
```

schemagate hands a text-to-SQL model only the tables a question needs, and only the ones the caller may read.
Documentation, benchmarks and source: https://github.com/ashishsinha1602/schemagate

mcp-name: io.github.ashishsinha1602/schemagate
