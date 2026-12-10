# MCP Server (`geno mcp`)

`geno mcp` runs a local [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server over stdio using only the Python standard library. It gives coding agents structured access to Geno's check, fix, test, format, prefix-constraint, and documentation tools without shell-output parsing or extra dependencies.

## Quick Setup

Start the server directly from the CLI:

```bash
geno mcp
geno mcp --root /path/to/project
geno mcp --root /path/to/project --read-only
```

### MCP Client Configuration

Add Geno to any stdio MCP client configuration (Claude Code, Codex, Cursor, or Antigravity):

```json
{
  "mcpServers": {
    "geno": {
      "command": "geno",
      "args": ["mcp", "--root", "."]
    }
  }
}
```

Pass `"--read-only"` in `args` to guarantee the server never writes files on disk.

## Tools

Every tool returns both human-readable JSON text (`content`) and structured JSON (`structuredContent`). Normal check and test failures return `isError: false` with `ok: false` or `success: false` and structured diagnostics; tool-level errors (invalid arguments, missing files, path escapes, or refused writes) return `isError: true`.

| Tool | Inputs | Behavior |
|---|---|---|
| `geno_check` | `source` or `path`, optional `filename`, `modules`, `target`, `example_policy` | Parses, type-checks, and target-validates without executing code. Returns `ok`, structured `diagnostics` (codes, spans, suggestions, fixes), and phase timings. |
| `geno_fix` | `source` or `path`, optional `filename`, `modules`, `target`, `max_rounds`, `write` | Applies unambiguous compiler fixes iteratively and re-checks. Returns `source`, `applied`, `changed`, `wrote`, and remaining `diagnostics`. Writes disk files only when `write: true`. |
| `geno_test` | `source` or `path`, optional `filter`, `target`, `backend`, `properties`, `trials`, `seed`, `timeout`, `max_steps` | Runs `example` clauses, `test` blocks, and optional property checks under sandboxed limits (`interpreter`, `python`, `js`, or `all`). Returns the `geno test --json` schema. |
| `geno_fmt` | `source` or `path`, optional `check`, `write` | Formats source or workspace `.geno` files canonically and returns unified diffs. Writes disk files only when `write: true` and `check: false`. |
| `geno_constrain` | `prefix` | Returns next-token constraints, prefix validity, and open block endings (`unclosed_blocks`) for guided generation. |
| `geno_doc` | `source` or `path`, optional `filename`, `format` (`json` \| `markdown` \| `html`), `title` | Extracts module signatures, types, traits, contracts, examples, and doc comments. |

## Built-In Resources

The server exposes packaged Geno metadata via `resources/list` and `resources/read` (available from both source checkouts and installed wheels):

- `geno://targets` (`application/toml`) — supported targets, capabilities, and builtin availability from `geno/targets.toml`.
- `geno://stdlib` (`application/json`) — parsed API index of shipped `geno/std/*.geno` modules.
- `geno://stdlib/<Module>` (`text/plain`) — exact source of a shipped standard-library module (for example `geno://stdlib/Math`).

## Security Boundaries

- **Workspace confinement:** Every `path` argument is resolved against `--root` (default: current working directory). Relative traversals (`..`), external absolute paths, symlinks targeting outside `--root`, and NUL bytes are rejected.
- **Explicit writes:** `geno_fix` and `geno_fmt` preview changes in memory by default (`write: false`). Passing `--read-only` refuses all disk writes.
- **Sandboxed tests:** `geno_test` runs under Geno's sandboxed test defaults with capped timeouts (`<= 30s`) and step/trial ceilings, and never grants `ffi`.
- **Stream isolation:** Tool execution redirects `sys.stdout` internally so program output cannot corrupt JSON-RPC framing. Both newline-delimited JSON-RPC 2.0 and `Content-Length`-framed stdio streams are supported, capped at 10 MiB per message.
