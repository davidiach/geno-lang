# Proposal 0032: Ask When The Entry Module Is Unclear

- Status: Accepted
- Accepted: 2026-12-24 by David Iach (project lead)
- Authors: Claude Code (drafted at the project lead's request)
- Created: 2026-12-23
- Discussion: https://github.com/davidiach/geno-lang/pull/329
- Supersedes: None
- Review: No independent human technical review took place. The project lead
  accepted under the sole-maintainer provision in `GOVERNANCE.md`. Review
  received: the authoring tool's own automated review-and-fix rounds, local
  validation, and GitHub CI, Release Gate and External Apps on the
  implementation branch. These are not independent approval.
- Target: the warning in the next minor release, the rule in a later one

## Acceptance Decision

On 2026-12-23 the project lead, David Iach, chose this direction from a summary
of the question. On 2026-12-24 they were asked in the Claude Code session that
implemented the change: "Do you accept proposals 0031 (a run checks the
examples of all the project's own modules) and 0032 (a later release asks for
`entrypoint` when it isn't clear which module to start)?" The project lead
answered "Accept both proposals". This records acceptance of the later rule and
of the warning implemented on #329. Merging it and choosing the release of each
remain the project lead's own steps.

The proposal opened on 2026-12-23. The usual seven-day review period in
`docs/proposals/README.md` would have ended on 2026-12-30; the acceptance is
recorded here as an exception to it.

## Summary

A command given a project whose manifest has no `entrypoint` starts the only
module that can be started, or `Main` when several can. When several can and
none is `Main`, it stops and asks for `entrypoint` instead of picking one. The
next minor release only warns the projects this will affect.

## Motivation

A project with a `main` in both `App.geno` and `Zed.geno` runs `Zed`, because
it comes last in dependency order. A new import can change that. The author has
no way to see that a choice was made.

A second case is as quiet. When `Use.geno` imports `Tool.geno`, the only module
with a `main`, the project counts as a library: `geno run .` starts `Use`,
prints nothing and exits 0.

`entrypoint = "App"` in `geno.toml` settles both in one line. `geno init`
starts a project with `Main.geno`, which needs none.

## Guide-Level Design

In the next minor release, such a project runs as before and warns:

```text
Warning: No `entrypoint` is set, so Geno picked Zed, but App and Zed can start;
a later release will stop and ask. Choose one in geno.toml, for example
`entrypoint = "Zed"`.
```

In the later release it stops:

```text
Error: No `entrypoint` is set, but App and Zed can start. Choose one in
geno.toml, for example `entrypoint = "Zed"`, or pass the file.
```

## Reference Design

The rule for a project path without `entrypoint`:

1. A module can start if it is one of the project's own and defines `main`, or
   the `init`, `update` and `render` of an app if the project may target the
   browser. A `main` or `init` with parameters does not count, because no
   command can pass it arguments.
2. If one module can start, it is the entry module.
3. If several can, `Main` is the entry module when it is one of them. Otherwise
   the command stops with a project error that names them.
4. If none can, the project is a library, and nothing changes. `geno run` does
   nothing and exits 0, or reports a `main` with parameters as it does today.

It applies to the commands that start or compile a module: `geno run`,
`compile`, `build`, `bundle` and `dev`, and `geno.run_path()`. `geno check`,
`geno test`, `geno.check_path()` and the editor keep working on a project
without a clear entry module. A command given a file starts that file.

Until then these commands print one line on standard error when they pick a
module that the later rule would not start. `geno bundle` without a `Main`
module stops already, and still does. `geno run` prints it before the program's
output; in the default lane, not when an error or a panic ends the run. `geno
run --json` leaves its JSON unchanged. `geno.run_path()` issues a Python
`DeprecationWarning`.

## Backend And Target Parity

The module is chosen before a backend is involved. All use the same choice.

## Compatibility And Migration

The warning changes no result and no exit status. A script that treats any text
on standard error as a failure sees it.

The later rule is **breaking** for a project that gets the warning. Name the
module:

```toml
# geno.toml
name = "my-app"
entrypoint = "Zed"
```

`entrypoint` takes a PascalCase name, as an import does. For a folder of
scripts with lowercase names, such as `hello.geno`, the messages say to pass
the file.

A project without the warning is not affected. That includes every project with
`entrypoint`, every library, and every project with a single `main`, no browser
app and no module but a test module that imports the one with `main`. No project
of the repository is affected; folders of scripts, such as `examples/`, are.

## Security And Resource Limits

None.

## Testing And Validation

`geno/tests/test_start_notice.py` covers which projects get the warning, its
text, that following the advice ends it and keeps the result, and that each
command prints it. The later release turns the same cases into errors.

## Rollout And Observability

The warning ships in at least one minor release before the rule changes, as the
compatibility policy asks.

## Alternatives

- **Keep the rule.** Nothing breaks, but the choice stays invisible.
- **Stop now.** Simpler to ship, but it skips the notice the compatibility
  policy asks for.
- **Always require `entrypoint`.** The simplest rule, but it breaks the many
  projects with one obvious module to start.
- **Pick the first module by name.** Stable, but still a guess.
- **Stop for a library too.** There is no module that `entrypoint` could name to
  make such a project start, so the advice would not help.

## Unresolved Questions

- Which release makes the change.
