# MCP Server (`geno mcp`)

`geno mcp` runs a local [Model Context Protocol (MCP)](https://modelcontextprotocol.io) server over stdio using only the Python standard library. It gives coding agents structured access to Geno's check, fix, test, format, prefix-constraint, and documentation tools without shell-output parsing or extra dependencies.

## Quick Setup

Start the server directly from the CLI:

```bash
geno mcp
geno mcp --root /path/to/project
geno mcp --root /path/to/project --read-only
```

### Codex CLI

Install a Geno build that includes `geno mcp` (it is not in Geno 0.7.0).
From the activated environment where you installed it:

```bash
geno init hello-geno
cd hello-geno
codex mcp add geno -- "$(command -v geno)" mcp --root "$PWD" --read-only
codex mcp list
```

Open Codex in that project and ask it to use `geno_check` on `Main.geno` and
`geno_test` on the project. Read-only mode still allows Codex to propose an
edit; it does not let the Geno server apply file edits.

### Other MCP clients

For clients that use a JSON `mcpServers` configuration, set an absolute
executable and project path:

```json
{
  "mcpServers": {
    "geno": {
      "command": "/absolute/venv/bin/geno",
      "args": ["mcp", "--root", "/absolute/project", "--read-only"]
    }
  }
}
```

The read-only flag prevents MCP formatting and fix requests from changing source files.

## Tools

Every tool returns both human-readable JSON text (`content`) and structured JSON (`structuredContent`). Normal check and test failures return `isError: false` with `ok: false` or `success: false` and structured diagnostics; tool-level errors (invalid arguments, missing files, path escapes, or refused writes) return `isError: true`.

| Tool | Inputs | Behavior |
|---|---|---|
| `geno_check` | `source` or `path`, optional `filename`, `modules`, `target`, `example_policy` | Parses, type-checks, and target-validates without executing code. Returns `ok`, structured `diagnostics` (codes, spans, suggestions, fixes), and phase timings. |
| `geno_fix` | `source` or `path`, optional `filename`, `modules`, `target`, `max_rounds`, `write` | Applies unambiguous compiler fixes iteratively and re-checks. Returns `source`, `applied`, `changed`, `wrote`, and remaining `diagnostics`. Writes disk files only when `write: true`. |
| `geno_test` | `source` or `path`, optional `filter`, `target`, `backend`, `properties`, `trials`, `seed`, `timeout`, `max_steps` | Runs `example` clauses, `test` blocks, and optional property checks under sandboxed limits (`interpreter`, `python`, `js`, or `all`). Returns the `geno test --json` schema. |
| `geno_fmt` | `source` or `path`, optional `check`, `write` | Formats source or workspace `.geno` files canonically and returns unified diffs. Writes disk files only when `write: true` and `check: false`. |
| `geno_constrain` | `prefix` | Returns next-token constraints, prefix validity, and open block endings (`unclosed_blocks`) for guided generation. `allowed_next.unfinished_token` is true when the prefix ends inside a string, block comment, number or `!=`. |
| `geno_doc` | `source` or `path`, optional `filename`, `format` (`json` \| `markdown` \| `html`), `title` | Extracts module signatures, types, traits, contracts, examples, and doc comments. |

With `path`, imports resolve from the files around it, and `modules` adds to
those files or replaces the ones of the same name.

### Expressions in `geno_doc`

Contracts, examples, and default values are shown as written, on one line and
without comments. In JSON, a parameter or field without a default value has
`"default": null`.

### Inferred effects in `geno_doc`

Function signatures and the JSON `effects` field show declared effects.
For a top-level function without a `with` clause, `inferred_effects` lists
the effects the checker inferred. An empty list means the function is pure.
The value is `null` if the function declares effects or the checker could
not infer them. Markdown and HTML show inferred effects below the signature.
Inline source is checked independently of workspace files.

## Built-In Resources

The server exposes packaged Geno metadata via `resources/list` and `resources/read` (available from both source checkouts and installed wheels):

- `geno://targets` (`application/toml`) — supported targets, capabilities, and builtin availability from `geno/targets.toml`.
- `geno://stdlib` (`application/json`) — parsed API index of shipped `geno/std/*.geno` modules.
- `geno://stdlib/<Module>` (`text/plain`) — exact source of a shipped standard-library module (for example `geno://stdlib/Math`).

## Security Boundaries

- **Workspace confinement:** Every `path` argument is resolved against `--root` (default: current working directory). Project discovery stops at that root, including for imports and package locks. Paths that resolve outside the root (including through symlinks) and NUL bytes are rejected.
- **Explicit writes:** `geno_fix` and `geno_fmt` preview changes in memory by default (`write: false`). Passing `--read-only` refuses all disk writes.
- **Sandboxed tests:** `geno_test` runs under Geno's sandboxed test defaults with capped timeouts (`<= 30s`) and step/trial ceilings, and never grants `ffi`.
- **Stream isolation:** Tool execution redirects `sys.stdout` internally so program output cannot corrupt JSON-RPC framing. Both newline-delimited JSON-RPC 2.0 and `Content-Length`-framed stdio streams are supported, capped at 10 MiB per message. A message the server cannot read gets a JSON-RPC error and the server keeps running, except after an oversized message or a broken `Content-Length` header. JSON-RPC batches are accepted.
