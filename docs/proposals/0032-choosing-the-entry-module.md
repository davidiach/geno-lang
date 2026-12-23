# Proposal 0032: Ask When The Entry Module Is Unclear

- Status: Draft
- Authors: Claude Code (drafted at the project lead's request)
- Created: 2026-12-23
- Discussion: the pull request that adds this file
- Supersedes: None
- Review: No independent human technical review took place
- Target: the warning in the next minor release, the rule in a later one

On 2026-12-23 the project lead chose this direction from a summary of the
question. Accepting the text of this proposal is a separate step that has not
happened yet.

## Summary

A command given a project whose manifest has no `entrypoint` starts the module
`Main`, or the only module that can be started. When there is neither, it stops
and asks for `entrypoint` instead of picking the last module. The next minor
release only warns the projects this will affect.

## Motivation

Today's rule covers every project, so it has many cases: whether the project is
a library, whether a test module does the importing, and, when nothing else
decides, which module comes last in dependency order. A project with a `main`
in both `App.geno` and `Zed.geno` runs `Zed`, until a new import changes the
order. The author has no way to see that a choice was made.

`entrypoint = "App"` in `geno.toml` says it in one line, and `geno init` starts
a project with `Main.geno`, which needs none.

## Guide-Level Design

In the next minor release, such a project runs as before and warns:

```text
Warning: No `entrypoint` is set, so Geno picked Zed; a later release will stop
and ask for one. To keep Zed, add `entrypoint = "Zed"` to geno.toml or pass
Zed.geno.
```

In the later release it stops:

```text
Error: This project does not say which module to start: App and Zed both have
a `main`. Add `entrypoint = "App"` or `entrypoint = "Zed"` to geno.toml, or
pass the file.
```

## Reference Design

The rule for a project path without `entrypoint`:

1. The candidates are the project's own modules with a `main`, or with the
   `init`, `update` and `render` of an app if the project may target the
   browser. If no module has either, they are all its own modules except test
   modules, which have `test` blocks and export nothing.
2. A `main` or `init` with parameters does not count in a module that another
   module of the project imports. It is an ordinary function there.
3. `Main` is started if it is a candidate, else the only candidate.
4. Otherwise the command stops with a project error that names the candidates.

It applies to the commands that start or compile a module: `geno run`,
`compile`, `build`, `bundle` and `dev`, and `geno.run_path()`. `geno check`,
`geno test`, `geno.check_path()` and the editor keep working on a project
without a clear entry module.

Two things go: the last module in dependency order is never picked, and a
module that another one imports can be the entry module when it is the only one
with a `main`.

Until then those commands, except `bundle`, which already stops, print one line
on standard error when the later rule gives another result. `geno run` prints
it before the program's output; in the default lane, only when the program
succeeds. `geno run --json` leaves its JSON unchanged. `geno.run_path()` issues
a Python `DeprecationWarning`.

## Backend And Target Parity

The module is chosen before a backend is involved. All use the same choice.

## Compatibility And Migration

The warning changes no result and no exit status. A script that treats any text
on standard error as a failure sees it.

The later rule is **breaking** for a project that gets the warning. Add the
line it names:

```toml
# geno.toml
name = "my-app"
entrypoint = "Zed"
```

A project with `entrypoint`, with a `Main` that has the `main`, or with one
module that can be started is not affected, unless another module of the
project imports that one. None of the repository's projects is.

## Security And Resource Limits

None.

## Testing And Validation

`geno/tests/test_start_notice.py` covers which projects get the warning, its
text, that following the advice ends it, and that each command prints it. The
later release turns the same cases into errors.

## Rollout And Observability

The warning ships in one minor release at least before the rule changes, as the
compatibility policy asks.

## Alternatives

- **Keep the rule.** Nothing breaks, but the choice stays invisible and the
  rule hard to explain.
- **Stop now.** Simpler to ship, but it skips the notice the compatibility
  policy asks for.
- **Always require `entrypoint`.** The simplest rule, but it breaks the many
  projects with one obvious module to start.
- **Pick the first module by name.** Stable, but still a guess.

## Unresolved Questions

- Which release makes the change.
