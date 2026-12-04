# AGENTS.md

Geno is a statically typed language that compiles to Python and JavaScript.
The implementation is Python, in `geno/`.

- Setup: `python3 -m pip install -e ".[dev]"`
- Validate: `python3 scripts/local_ci.py changed` lints and type-checks your
  diff and runs the tests and validators of every subsystem it touches. Fix
  what it reports. In your handoff, say what you ran and what you skipped.
- `python3 -m geno check <file>` is the reference for Geno syntax. Its
  diagnostics name the fix.
