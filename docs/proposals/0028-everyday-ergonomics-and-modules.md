# Proposal 0028: Everyday Ergonomics and Module Polish

- Status: Accepted
- Accepted: 2026-11-25 by David Iach (project lead)
- Authors: Antigravity (drafted and implemented at the project lead's request)
- Created: 2026-11-25
- Discussion: Geno 0.7 general-purpose readiness roadmap
- Supersedes: None
- Review: No independent human technical review took place. The project lead
  accepted under the sole-maintainer provision in `GOVERNANCE.md`. Review
  received: local validation, automated PR review, and GitHub CI. These are
  not independent approval.
- Target: the 0.7 development line (`docs/spec/v0.7.md`, Draft)

## Acceptance Decision

On 2026-11-25 the project lead, David Iach, approved executing the Geno 0.7
general-purpose readiness roadmap including everyday ergonomics and module
polish (numeric literals, record field shorthand, irrefutable single-constructor
`let`/`var` record destructuring, selective imports and `export import`
re-exports, and configurable `example` policy with `@no_example`). This records
acceptance for the 0.7 development line.

## Summary

Adds four additive ergonomics improvements across the lexer, parser, formatter,
typechecker, LSP, interpreter, compiled Python, and compiled JavaScript
backends:

1. **Numeric literals**: digit separators (`1_000_000`, `3.141_592`), radix
   integers (`0xFF_FF`, `0b1010_0101`, `0o755`), and scientific notation floats
   (`1e-6`, `1.5e20`, `1E+10`), preserved verbatim by `geno fmt`.
2. **Record shorthand & irrefutable destructuring**: `name:` shorthand for
   `name: name` in constructor calls, function calls, `with` updates, and named
   constructor patterns; irrefutable single-constructor `let`/`var` record
   destructuring (`let Config(host, port) = cfg`, `let Config(host:, ..) = cfg`)
   with full value-copy semantics while rejecting multi-variant sum types and
   refutable patterns.
3. **Selective imports & re-exports**: `import Mod (a, b as c, Point as Pt)`
   binds only listed exported items without exposing the module namespace;
   `export import Mod` and `export import Mod (a, b as c)` re-export imported
   items across modules (including chained re-exports and constructor aliases).
4. **Configurable `example` policy & `@no_example`**: `[checks] examples = "all" | "exported" | "off"` in `geno.toml` (default `"all"`) plus per-function
   `@no_example` annotation to opt helper functions out of required `example`
   clauses without weakening the default check policy.

## Compatibility

Purely additive: every form was previously rejected at lex/parse time or
defaults to existing behavior (`[checks] examples = "all"`).
