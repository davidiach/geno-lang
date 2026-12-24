# Proposal 0031: A Run Checks Every Example Of The Project

- Status: Accepted
- Accepted: 2026-12-24 by David Iach (project lead)
- Authors: Claude Code (drafted and implemented at the project lead's request)
- Created: 2026-12-23
- Discussion: https://github.com/davidiach/geno-lang/pull/329
- Supersedes: None
- Review: No independent human technical review took place. The project lead
  accepted under the sole-maintainer provision in `GOVERNANCE.md`. Review
  received: the authoring tool's own automated review-and-fix rounds, local
  validation, and GitHub CI, Release Gate and External Apps on the
  implementation branch. These are not independent approval.
- Target: the next minor release

## Acceptance Decision

On 2026-12-23 the project lead, David Iach, chose this direction from a summary
of the question. On 2026-12-24 they were asked in the Claude Code session that
implemented the change: "Do you accept proposals 0031 (a run checks the
examples of all the project's own modules) and 0032 (a later release asks for
`entrypoint` when it isn't clear which module to start)?" The project lead
answered "Accept both proposals". This records acceptance of the change as
implemented on #329. Merging it and choosing the release remain the project
lead's own steps.

The proposal opened on 2026-12-23. The usual seven-day review period in
`docs/proposals/README.md` would have ended on 2026-12-30; the acceptance is
recorded here as an exception to it.

## Summary

Before `main`, `geno run` and the embedding API check the examples of the
program and of every module of the project that it loads, however the module is
imported. They no longer check the examples of installed packages or of the
standard library. `geno test` does not change.

## Motivation

0.7.0 checked the examples of whichever functions an import happened to bind.
With a false example on `bad` in `Lib.geno`, next to a correct `good`:

| The program | 0.7.0 |
|---|---|
| `import Lib` | stops |
| `import Lib as L` | runs |
| `import Lib (good)` | runs |
| `import Lib (bad)` | stops |
| `import Lib`, with `bad` not exported | runs |
| imports a module that has `import Lib` | stops |

An alias should not decide whether an error is reported, and the specification
does not say that it does. The same accident made a program check functions it
has no control over: `import Url` runs the examples of the standard `Url`
module on every start, about 7,000 interpreter steps.

## Guide-Level Design

A false example in any module of your project stops the run and names the
function:

```text
Runtime Error: Example verification failed for Lib.bad: expected 99, got 1
```

`geno run --no-check-examples` and `check_examples=False` skip all of them, as
before. `geno test` on a project still runs the examples of every module,
including those of packages and of modules that the program does not import.

## Reference Design

- Checked: the examples of every function, exported or not, and of every
  `impl` method, in the entry module and in each module reached from it through
  imports. A module that nothing imports, such as a test module, is not loaded
  and so not checked.
- Not checked: modules of installed packages and of the standard library.
  Modules a host passes in `RunConfig.modules` are the host's own, so they are
  checked, also when they replace one of a package.
- Imported modules come first, in dependency order, then the entry module. In
  each module, functions come before `impl` methods. The first failure stops
  the run.
- A failure in an imported module names the function `Module.name`. An `impl`
  method keeps the name `geno test` gives it, `Type.Trait.method`.
- Examples run with the run's grant, deadline and output limit, as spec 9.11.1
  says.

## Backend And Target Parity

The default lane, `--unsafe` and `--json` check the same examples. They run on
the interpreter in all three. Compiled Python and JavaScript evaluate no
examples.

## Compatibility And Migration

**Breaking.** A program that ran can now stop before `main`:

- with E409, when an example in one of its modules is false and the import form
  hid it. Correct the example or the function:

  ```geno
  // before: Lib.geno, reached only by `import Lib as L`
  func half(n: Int) -> Int
      example 4 -> 3
      return n / 2
  end func
  // after
  func half(n: Int) -> Int
      example 4 -> 2
      return n / 2
  end func
  ```

- with E412, when such an example needs a capability the run does not grant.
  Grant it with `--cap`, or move the example to a pure helper;
- with a time or output limit, when the added examples use up what is left of
  it. Raise the limit, or check examples in `geno test` and run with
  `--no-check-examples`.

`geno test --verbose .` names the false examples of a project before an
upgrade, in 0.7.0 as well.

A false example in an installed package no longer stops a program that uses it.
A program that imports standard modules starts a little sooner.

None of the repository's programs changes: in the eight that import modules,
the same examples are checked before and after, and all hold.

## Security And Resource Limits

Examples get no new authority: they run with the grant and limits that `main`
gets. Code of an installed package now runs only when the program calls it, not
through its examples.

## Testing And Validation

`geno/tests/test_imported_examples.py` runs each import form, private
functions, `impl` methods, packages, the standard library, skipped examples and
a denied capability in every `geno run` lane, and checks the embedding API.

Checking more modules in one run exposed an older defect: when two modules had
types of the same name, a generic function of a third could use the wrong
`impl`, on every backend. It is fixed with this change, because a correct
example would otherwise have failed.

## Rollout And Observability

No flag. The changelog and the compatibility policy carry the migration.

## Alternatives

- **Check the entry module only.** Quicker, but false examples that stop
  programs today would go unnoticed.
- **Check only what the program imports by name.** Close to 0.7.0, but it keeps
  the surprise that an alias hides an error, and says nothing about functions
  the imported ones call.
- **Check dependencies too.** Their users cannot correct them, and their own
  tests and `geno test` cover them.
- **Warn first.** The examples a program loses sight of are claims its author
  wrote. A false one is an error in the project whichever way it is imported.

## Unresolved Questions

None.
