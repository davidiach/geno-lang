# Maturity Matrix

What you can rely on today, and what's still evolving.

## Status Definitions

| Status | Meaning |
|---|---|
| **Stable** | Tested, documented, API unlikely to change. Safe for production use. |
| **Beta** | Functional and tested, but API may evolve. Breaking changes will be noted in the changelog. |
| **Experimental** | Works for common cases but has known gaps. Expect rough edges. |
| **Research** | Proof of concept. May not work for your use case. |

## Component Status

| Component | Status | Notes |
|---|---|---|
| Language core (syntax, semantics) | **Beta** | Grammar, type system, and semantics are well covered, but the public pre-1.0 surface can still change. |
| Parser | **Stable** | Full language coverage. Structured diagnostics with source locations. |
| Typechecker | **Stable** | Generics, ADTs, traits, pattern matching, exhaustiveness checking. |
| Python backend (`geno compile`) | **Beta** | Single-file and project-directory compilation flow through project resolution and `DependencyGraph`. Good feature coverage, but the generated runtime surface may still evolve. |
| JS backend (`geno compile --target js`) | **Beta** | Project directories compile through the same pipeline. Source maps, `.d.ts` generation, and ESM output are available. |
| Interpreter (`--unsafe`) | **Beta** | Tree-walking interpreter. Slower than compiled backends but supports all features including capability gating. |
| Browser app mode (`geno build`) | **Beta** | Builds a `dist/` directory by default, with `--single-file` for self-contained HTML. Used by shipped example apps (geno-dash, geno-form). |
| Hosted runtime (`geno serve`) | **Beta** | HTTP server with auth, rate limiting, sandboxed execution, and Prometheus metrics. Not yet battle-tested under production load. |
| Capability system | **Beta** | Capability metadata is derived from the builtin manifest and enforced across interpreter and hosted/runtime entry points. |
| Package manager | **Experimental** | `install`, `add`, `search`, and `update` exist for git-based dependencies with branch/tag pins and lockfile content hashes. Distribution/discovery is still lightweight and repo-centric. |
| LSP server | **Stable** | Diagnostics with quick fixes, hover with the checked type of every local (including inferred lambda and loop variables), go-to-definition (locals, functions, fields, a method call's implementation), completion of a receiver's methods and fields after `.`, signature help in function and method calls, rename (refused with the reason when it cannot keep the program's meaning), references, and formatting. Project-wide analysis uses `ProjectGraph`. Requires the `lsp` extra (`pip install geno-lang[lsp]`). |
| MCP server (`geno mcp`) | **Experimental** | Stdlib-only Model Context Protocol server over stdio exposing `geno_check`, `geno_fix`, `geno_test`, `geno_fmt`, `geno_constrain`, `geno_doc`, and shipped `geno://targets` / `geno://stdlib` resources with `--root` confinement and `--read-only` support. See [MCP Server](reference/mcp.md). |
| Test runner (`geno test`) | **Stable** | Runs every function's examples and `test` blocks, single files and projects, with the same call depth as `geno run`. The opt-in `--properties` mode is tracked separately below. |
| Compiled test backends (`geno test --backend`) | **Experimental** | 0.7 ([proposal 0024](proposals/0024-test-backends.md), Accepted; [spec v0.7](spec/v0.7.md) section 5.5). `--backend python` and `--backend js` run every example and `test` block in compiled code, in a subprocess with the test grant and a hard per-case timeout, mapping runtime failures back through embedded proposal 0018 trace tables to report exact Geno `file:line:col` locations and bounded call stacks in text and `--json` output; `--backend all` also reports each case whose outcome differs between backends. `--max-steps` does not apply, `--properties` is interpreter only, and `js` needs `node`. Report and JSON formats may change. |
| Extern functions (`extern func`) | **Experimental** | 0.7 ([proposal 0025](proposals/0025-extern-functions.md), Accepted; [spec v0.7](spec/v0.7.md) section 9.11.2). Typed sync and `async extern func` host functions with Python and JavaScript bindings on all three backends, supporting fallible `Result[T, String]` returns, `Bytes`, and records/enums/tagged unions across the boundary, gated by the `ffi` capability that the isolated `geno run` lane, `geno run --json` and `geno serve` refuse. No externs on the browser or python-hosted targets. Host code runs with the process's full authority: trusted code only. |
| Property checks (`geno test --properties`) | **Experimental** | 0.7 ([proposal 0017](proposals/0017-panic-examples-and-property-checks.md), Accepted; [spec v0.7](spec/v0.7.md) section 5.4). Calls each function that has no effects but mutation on generated inputs, judges it by its own `requires`, `ensures` and panics examples, and shrinks a failure to a counterexample. Deterministic for a seed, with step-counted budgets. Interpreter only; generation sizes, trial counts and report formats may change; function-typed, `Async` and `MutableMap` parameters are not generated. |
| Docs generator (`geno doc`) | **Stable** | HTML reference for a file or project: signatures (generic parameters and bounds included), examples, types and traits. |
| Self-hosted frontend | **Experimental** | Frontend + interpreter written in Geno. `scripts/check_selfhost_parity.py` currently reports 123/228 builtin coverage (53%), and CLI smoke tests cover demo/check/run/test paths. No code-generation backend or bootstrap path yet. |
| Constrained decoding | **Research** | Novel prefix-validation module for LLM-guided generation. Works but not yet benchmarked against real models. |
| VS Code extension | **Experimental** | Syntax highlighting and LSP integration. Diagnostics depend on an installed Geno CLI and optional LSP dependencies. |
| Formatter (`geno fmt`) | **Stable** | Canonical indentation and spacing; idempotent, never changes what a file parses to, and every Geno program in the repository (examples, standard library, selfhost, conformance and security corpora, benchmark reference solutions) is kept formatted by `test_formatter_corpus.py`. Also serves LSP formatting. |
