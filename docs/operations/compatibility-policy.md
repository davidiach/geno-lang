# Compatibility Policy

This policy defines the source and behavior compatibility promised by Geno's
pre-1.0 releases. It is intentionally narrower than a 1.0 stability guarantee:
Geno may still improve its language design, but accepted programs must not break
casually or without migration evidence.

## Compatibility Surfaces

Geno tracks compatibility separately for:

- source syntax and static semantics
- observable interpreter, Python backend, and JavaScript backend behavior
- stable diagnostic codes (diagnostic wording is not stable)
- the documented Python embedding API
- standard-library names and signatures
- project manifests, lockfiles, and generated artifact formats

A component marked experimental or research in the maturity matrix is outside
the compatibility promise unless a frozen conformance case explicitly covers
it. Security boundaries may fail closed even when that rejects a program that
previously ran.

## Release Rules

Patch releases must preserve documented source behavior and frozen conformance
cases. A patch may tighten a security boundary without deprecation when the old
behavior permits a capability bypass, sandbox escape, unsafe host access, or
resource-limit evasion. The release notes must identify that exception.

Before 1.0, a minor release may make an intentional breaking change only when:

1. an accepted language or public-API proposal explains the motivation and
   alternatives;
2. the compatibility impact is called out explicitly;
3. the changelog includes a migration example;
4. affected frozen cases are retained under their original version, and new
   expectations are added under the new version; and
5. the release owner records the change in release evidence.

Once a surface is documented as stable, removal normally requires a deprecation
in at least one preceding minor release. Longer periods may be chosen for widely
used APIs. Deprecation warnings must name the replacement and intended removal
version when known.

## Recorded Breaking Changes

### 0.5: `main()`'s result is the process exit status

A successful `main() -> Int` no longer prints a `=> N` line. Its result becomes
the host's exit status, normalized modulo 256, at every executable boundary. This
breaks anything that read `=> N` from stdout, or that expected status 0 from a
program whose `main` returns a nonzero `Int`. It meets the five conditions above:

1. accepted proposal
   `docs/proposals/0001-executable-entrypoint-exit-semantics.md` records the
   motivation and the alternatives considered;
2. the impact is stated in `docs/spec/v0.5.md` section 4.1.1,
   `docs/deploy/cli.md` and `docs/reference/runtime-semantics.md`;
3. `CHANGELOG.md` carries the migration example;
4. `conformance/v0.4` is retained unchanged and the new expectations live in
   `conformance/v0.5`, whose schema 2 states an exit status, the stderr channel
   and the `geno run --json` envelope's raw value; and
5. the release owner records it in release evidence per
   `docs/operations/release-runbook.md`.

Nothing that is not a process boundary changed: `geno.api.run()`,
`compile_and_exec()`, the generic sandbox and the hosted server return the raw
result and never terminate their caller, and importing a generated Python or
Node ESM artifact stays inert. Browser-targeted JavaScript keeps displaying an
`Int` result, because it has no process to give a status to.

### 0.6: imports are not transitive

0.5 accepted a call to a function exported by module `A` from a program that
imported only a module `B` which imports `A`. The interpreter ran it, but
compiled Python and JavaScript failed with a name error, so the accepted
program was not portable. From 0.6, `geno check` rejects the call and suggests
`import A`; the migration is to add that import. The rule is stated in
`docs/spec/v0.6.md` section 6.10 and recorded in `CHANGELOG.md`. It was a
defect fix, so it has no proposal of its own, and the conformance corpus runs
single-file programs, so the rule is covered by
`geno/tests/test_qualified_imports.py` instead.

### 0.6: one error model

[Proposal 0009](../proposals/0009-result-only-errors.md) removes `throw`,
`try`/`catch` and the `throw` effect, and changes `fs_read_text`,
`fs_write_text`, `http_fetch` and `http_post` to return `Result`. Programs that
used them fail to check with E205 or a type error naming the `Result` type;
none changes meaning silently. `CHANGELOG.md` carries the migration steps,
`conformance/v0.5` keeps the 0.5 behavior, and `conformance/v0.6` adds the
`error-model` and `diagnostic-removed-*` cases. Embedding hosts that supply
`host_callbacks` for the four builtins need no change.

### 0.6: a coherent standard library

[Proposal 0010](../proposals/0010-coherent-standard-library.md) removes eight
duplicate or one-line builtins and makes `string_index_of` return
`Option[Int]`. Affected programs fail to check with a message naming the
replacement, and `geno migrate` rewrites them. The import and free-call rules
of the same proposal change no accepted program. `conformance/v0.6` adds the
`coherent-stdlib` and `diagnostic-removed-builtin` cases.

### 0.6: `end` and its keyword share a line

A block closer written across two lines, `end` and then `if` on the next
line, was accepted as `end if`. Because the same text is also a bare `end`
followed by a new `if` statement, it is now rejected with E201, reported at
the `end`, with a fix that writes `end if`. `geno fmt` never produced the
two-line form. `conformance/v0.6` adds the `diagnostic-bare-end` case.

### 0.7: an example's expected value cannot be a `panic(...)` call

0.6 accepted
`example 1, 0 -> panic("division")`: `panic` returns `Never`, which every type
accepts, so the program passed `geno check` and compiled and ran with
`geno compile`, `geno build` and `geno run --no-check-examples`, none of which
evaluate examples. The example itself could never pass, because its expected
value panics before the call is made. 0.7 adds panic examples
(`example 1, 0 panics "division"`), and from then on every way of writing a
panic as an expected value (`-> panic(...)`, `-> panic`, `-> panics`,
`-> panics "m"`) is rejected with E330 and a fix that writes the new form. It
meets the five conditions above:

1. [proposal 0017](../proposals/0017-panic-examples-and-property-checks.md)
   (Accepted) records the motivation
   and the alternatives, including a warning instead of an error, which it
   rejects;
2. the impact is stated in `docs/spec/v0.7.md` section 5.3.1 and its "Changes
   from 0.6" list;
3. The 0.7 release-candidate entry in `CHANGELOG.md` carries the migration example:

   ```geno
   // before
   example 1, 0 -> panic("division")
   // after
   example 1, 0 panics "division"
   ```

   `geno check --fix` performs it. `-> panic(e)` with a message that is not a
   string literal has no automatic fix: write the message text literally, or
   drop it (`example 1, 0 panics`);
4. no frozen case uses the form, so `conformance/v0.5` and `conformance/v0.6`
   are unchanged, and the new expectation is the 0.7 corpus's
   `diagnostic-panic-example-arrow-form` checker case; and
5. the release owner records it in release evidence when 0.7 is released.

### 0.7: examples share the isolated run's grant and budgets

In 0.6 the default
process-isolated `geno run` lane checked examples in an interpreter of their
own, always with `clock`, `print` and `random`, and with an output allowance
of their own the size of `--max-output-length`, separate from `main`'s. 0.7
lets that lane grant capabilities with `--cap` and gives examples exactly the
run's grant, host restrictions and cumulative budgets:

- **Output.** Output printed by examples is still never shown, but it now
  counts against the one `--max-output-length` budget that `main` then
  shares. A program whose examples print close to the limit can stop with the
  output limit before or during `main`, even without `--cap`.
- **Deadline.** Examples run in the time left of `--timeout` rather than a
  fresh allowance. The hard kill was already measured from the worker's
  launch, so only the cooperative limit is earlier; timeout messages still
  name `--timeout`.
- **Grant.** With `--cap`, examples get exactly the list: `--cap env` denies
  `print` in examples too. Without `--cap` they get the defaults, as before,
  and an example may now call `sleep_ms` (E413 in 0.6).
- **Process limits.** `--max-file-size-bytes` and the new
  `--max-total-write-bytes` default by grant, and `--unsafe` and `--json`
  refuse either flag when it is given at all, so an explicit
  `--max-file-size-bytes 0` there, which 0.6 accepted and ignored, now exits
  1.

It meets the five conditions above:

1. accepted [proposal 0013](../proposals/0013-isolated-run-capabilities.md)
   records the motivation and the alternatives, and names this enforcement
   change in its compatibility section;
2. the impact is stated in `docs/spec/v0.7.md` sections 5.3.1 and 9.11.1 and
   its "Changes from 0.6" list;
3. The 0.7 release-candidate entry in `CHANGELOG.md` carries the migration: skip examples in an
   operational run, or raise the limit,

   ```bash
   geno run --no-check-examples --cap env,print main.geno -- hello
   geno run --max-output-length 200000 main.geno
   ```

   and keep effectful work in thin wrappers whose pure helpers carry the
   examples;
4. no frozen case depends on example output or example timing, so
   `conformance/v0.5` and `conformance/v0.6` are unchanged, and the
   0.7 corpus adds the `isolated-grant-regex` and
   `isolated-grant-env-cli-args` cases, which the `cli-process` lane runs
   with the case's declared `--cap` and the compiled Python and JavaScript
   lanes run with the same grant; and
5. the release owner records it in release evidence when 0.7 is released.

### 0.7: runtime failures report a Geno stack, and contract failures name their arguments

Every runtime failure now
reports its Geno location and call stack on every lane and backend, and a
failed contract names the function, the call's arguments and the clause.
Diagnostic wording and stderr layout are not compatibility surfaces, and exit
statuses, codes and every existing JSON key are unchanged. Four changes are
recorded anyway, because tests and scripts can observe them:

- **What `panics "substring"` matches.** A panics example (section 5.3.1 of
  `docs/spec/v0.7.md`) matches a substring of the failure's message, and the
  contract message changes from
  `Precondition failed for safe_div: requires clause evaluated to false` to
  `Precondition failed: safe_div(a: 8, b: 0) requires b != 0`. Matching
  changes in both directions:
  - *Stops matching.* `panics "Precondition failed"` and
    `panics "Postcondition failed"` still match. Substrings of the old wording
    that the new one drops no longer match a contract failure:
    `"Precondition failed for"`, `"Postcondition failed for"`, any
    `"for <name>:"`, `"requires clause"`, `"ensures clause"` and
    `"evaluated to false"`. No corpus in the repository uses one.
  - *Starts matching.* The message now holds the argument values and the
    clause text, so a substring such as `"b != 0"`, `"0)"`, a function name
    followed by `(`, or a value that a panic's message also contains can
    match a contract failure it did not match before. A panics example that
    expected a different panic but now hits such a contract failure passes
    where it failed. To mean one panic and not a contract failure, include
    that panic's own words.

  The location and the stack never enter the message, so no file name,
  position or frame name can match.
- **Standalone artifacts and the default lane print a Geno report.** A
  standalone compiled Python or Node program prints the frames, mapped back
  to Geno source, and the `Runtime Error:` line instead of a host traceback.
  The first line of a failure's stderr is now `Stack trace (most recent call
  last):` whenever a stack exists, so a script that read the first line as the
  message should read the `Runtime Error:` line, which is always last before
  any hint. `GENO_TRACEBACK=host` restores the host traceback, after the
  report.
- **`geno test` messages lose their location prefix.** A violation's message
  for a located runtime failure in a `test` block (an index, key, division
  or contract failure), or in a file that fails while loading, was
  `<file:line:col>: Runtime Error: <message>` in 0.6, with the file's host
  path. It is now `Runtime Error: <message>`, the form unlocated failures
  such as panics already had, in text output and in `--json`'s `message`;
  the position is the violation's new `location` and `stack`. This is the
  one existing JSON value that changes.
- **Node exits at once.** A Node entry build ends with status 1 as soon as it
  has printed the report, for an async `main` too: 0.6 let pending async work
  continue after an async `main` rejected. A rejection of an `Async` nothing
  awaits is reported the same way instead of with Node's raw stack, with the
  same status 1. The entry path makes stdout and stderr blocking first, as
  they are in compiled Python, so the immediate exit loses none of the
  output printed before the failure, even through a full or slow pipe. Only a
  build
  that runs as the entry point owns the process: a CommonJS build that a
  host `require()`s keeps 0.6's behaviour, letting a failure of its `main`
  propagate to the requirer, and changes no process-wide setting.

It meets the five conditions above:

1. [proposal 0018](../proposals/0018-runtime-failure-diagnostics.md)
   (Accepted) records the
   motivation and the alternatives, including keeping the 0.6 frame
   convention and putting the message first, which it rejects;
2. the impact is stated in `docs/spec/v0.7.md` sections 4.1.1, 5.1, 5.2 and
   6.9.1 and its "Changes from 0.6" list;
3. The 0.7 release-candidate entry in `CHANGELOG.md` carries the migration: match a contract
   failure by its new prefix or by the structured fields,

   ```geno
   // before
   example 1, 0 panics "Precondition failed for safe_div"
   // after
   example 1, 0 panics "Precondition failed: safe_div("
   ```

   read `geno run --json`'s `stack` and `contract` instead of scraping frame
   lines, and set `GENO_TRACEBACK=host` where a host traceback is wanted;
4. no frozen case depends on contract wording, frame lines or host
   tracebacks, so `conformance/v0.5` and `conformance/v0.6` pass unchanged on
   every target, and the 0.7 corpus adds six `runtime-*` cases that
   pin the frames on `cli-process`, `cli-direct`, `python`, `js` and `js-esm`
   and the JSON `stack` with `expected_diagnostic` on `cli-json`; and
5. the release owner records it in release evidence when 0.7 is released.

### 0.7: local mutation is not an effect

0.6 charged `mutation` for
every `var` declaration and every assignment, so a function that summed into a
local `var` had the type `(List[Int]) -> Int with mutation` and could not be
passed where `(List[Int]) -> Int` was expected. 0.7 charges only writes that a
caller can observe (section 3.5 of `docs/spec/v0.7.md`). That accepts programs
0.6 rejected:

- a function or lambda that mutates only its own state, passed where a pure
  function type is expected (E300 in 0.6);
- a declared effect set without `mutation` on a function that declares or
  assigns its own `var`s, writes fields of its own records, or writes
  elements of collections it allocated (E310 in 0.6), such as
  `main() -> Unit with io` with a local counter.

Effect inference alone does not change runtime behavior. Effects are static
and no backend reads them, and `geno test --properties`
("no effects but mutation") selects the same functions. Section 3.5 states
that a mutating builtin applied to a reachable collection is a `mutation`,
which restates the 0.6 text; the 0.7.0 checker does not enforce it, so that
sentence rejects nothing in 0.7.0 (a later checker does, see
[below](#after-070-mutating-builtins-are-charged-mutation)). Programs that stay
rejected keep their diagnostic codes. Only messages that print an inferred
function type change, by leaving out a `mutation` that is now masked, and so
do the local-binding hover, function hover (which now names the inferred
effects of a function that declares none) and the REPL's `:type`.

Separately, 0.7 fixes the argument snapshot deviation in issue #243. In 0.6,
a closure over a record parameter could see later field writes to the
caller's `var`. It now keeps the value passed to the call on all three
backends. Explicit reference collections, including fields of a record,
continue to share identity.

One class of function loses `mutation` although its caller can observe its
writes. A function that changes its caller's collection only through
mutating builtins, such as `array_set(array: grid, ...)` on a parameter
`grid`, was charged in 0.6 only because it also declares or assigns a local
`var`, typically a loop counter. 0.7.0 masks the counter and does not charge
the builtin, so it infers the function to be pure and accepts it where a pure
function type is expected. It runs exactly
as before; only its type is weaker. Declaring `with mutation` on it restores
the 0.6 type. Three repository functions had this shape, `lock_piece` and
`clear_lines` in `examples/apps/tetris.geno` and `update` in
`examples/apps/notetaker.geno`, and now declare `with mutation` (which also
gives tetris `update`, their caller, `mutation` again).

One class of program 0.6 accepted is rejected. Geno requires equal function
types where a `var` is assigned, where a name is redeclared in the same block,
where an `Option` or list of functions is reassigned through a `var`, and
where a generic type parameter is bound by an earlier argument. In those
places a function whose inferred type lost `mutation` no longer matches one
that kept it. In 0.6 both had `mutation`, so the two matched by accident:

```geno
func local_sum(n: Int) -> Int
    example 2 -> 3
    var y = n
    y = y + 1
    return y
end func

func shared_bump(n: Int) -> Int
    example 1 -> 1
    var cells = array_new(1, n)
    var alias = cells
    alias[0] = n
    return cells[0]
end func

func main() -> Unit with io, mutation
    var f = local_sum
    f = shared_bump
    print(f(1))
end func
```

`local_sum` is now `(Int) -> Int`, while `shared_bump` keeps `mutation`,
because `var alias = cells` copies the reference and the write through
`alias` changes `cells`. `f = shared_bump` is therefore E300 "Type mismatch
in assignment: expected (Int) -> Int, got (Int) -> Int with mutation".
If-expressions, match expressions and list and map literals already join the
effects of their branches and elements, so they are unaffected.

It meets the five conditions above:

1. [proposal 0019](../proposals/0019-local-mutation-is-not-an-effect.md)
   (Accepted, including the known mutating-builtin limitation tracked in
   [#244](https://github.com/davidiach/geno-lang/issues/244))
   records the motivation, the soundness argument and the alternatives,
   including charging mutating builtins on non-owned receivers now, which it
   defers;
2. the impact is stated in `docs/spec/v0.7.md` sections 3.5, 6.2, 6.3 and
   7.6 and its "Changes from 0.6" list;
3. The 0.7 release-candidate entry in `CHANGELOG.md` carries the migration: restore the 0.6 type
   with an annotation, on the function

   ```geno
   func local_sum(n: Int) -> Int with mutation
       example 2 -> 3
       var y = n
       y = y + 1
       return y
   end func
   ```

   or on the binding, `var f: (Int) -> Int with mutation = local_sum`. No
   automatic fix is offered, because either site is a valid choice. When the
   rule was implemented, none of the 283 repository `.geno` files, the 93
   benchmark canonical solutions or the 483 documentation snippets changed
   status, and no diagnostic message changed;
4. no frozen case depends on inferred effects, so `conformance/v0.5` and
   `conformance/v0.6` pass unchanged on every target. The 0.7 corpus
   adds `local-mutation-is-pure`, a program 0.6 rejected, which runs on all
   seven runtime lanes, and two checker cases that stay E300:
   `diagnostic-mutation-parameter-alias` (a write through a copy of a
   parameter's array) and `diagnostic-mutation-captured-var` (a closure that
   assigns a captured variable, returned as `() -> Int`); and
5. the release owner records it in release evidence when 0.7 is released.

### 0.7: a self tail call does not nest

A function's call to itself
in tail position replaces the running call (section 4.1.4 of
`docs/spec/v0.7.md`). No program that ran to completion in 0.6 changes its
result or its output. Two observable things change:

- **A tail recursion that never ends.** In 0.6 it failed with "maximum
  recursion depth exceeded" (E502) after about 10,000 calls. In 0.7 it is a
  loop: the step limit (E503) or the timeout stops it, as they stop
  `while true`, and a compiled program run on its own runs until it is
  stopped. A recursion whose result is still used (`return 1 + f(n - 1)`)
  reaches the recursion limit as before.
- **Runtime failure reports.** A failure inside a tail-recursive function
  shows one frame for the function where 0.6 would have shown one per call.

A tail-recursive program that reached the recursion limit on a large input now
runs to completion.

### After 0.7.0: mutating builtins are charged `mutation`

Spec 3.5 says that changing a collection reachable from outside the function is
a `mutation`, by index assignment or by a mutating builtin. The 0.7.0 checker
enforced the first half only, so a function that pushed onto its caller's `Vec`
was inferred pure. The checker now charges `vec_push`, `vec_set`, `vec_pop`,
`array_set`, `array_fill`, `set_add`, `set_remove`, `mutable_map_set` and
`mutable_map_delete` unless they write a collection the function owns. A program
that relied on the gap is rejected with E310 or E300.

1. [Proposal 0030](../proposals/0030-charge-mutating-builtins.md) (Accepted
   2026-12-23) describes the rule and the alternatives. The change needs a minor
   release;
2. the impact is stated in `docs/spec/v0.7.md` section 3.5 and
   `docs/reference/runtime-semantics.md`;
3. `CHANGELOG.md` carries the migration, which `geno check --fix` applies to a
   declared effect list:

   ```geno
   // before
   func main() -> Unit with io
   // after
   func main() -> Unit with io, mutation
   ```

4. one frozen case was internally inconsistent with section 3.5:
   `self-tail-calls` in `conformance/v0.7` passed `main`'s `Vec` to a function
   that pushes onto it, and declared only `io`. It now declares `io, mutation`.
   Its expected output is unchanged and 0.7.0 accepts the corrected source; and
5. the release owner records it in release evidence.

### After 0.7.0: `geno run` checks the examples of `impl` methods

Spec 5.3.1 says that `geno run`, the embedding API with `check_examples` and
the hosted server check a program's examples. 0.7.0 checked those of functions
only there, so a false example of an `impl` method was reported by `geno test`
alone. It now stops the run with E409, as a function's does. This is a defect
fix, so it has no proposal of its own. Correct the example or the method;
`geno run --no-check-examples` still runs the program without checking any.

### After 0.7.0: a run checks the examples of every project module

`geno run`, the embedding API and `geno serve` check the examples of every
function and `impl` method in the program and in each module of the project it
loads. 0.7.0 checked those of the functions that an import bound, so a module
imported by an alias, a function that a selective import does not name and a
function that is not exported were skipped. Conversely, the examples of
installed packages and of the standard library no longer run with a program.

A program with a false example in such a place now stops with E409 before
`main` runs. One whose example needs a capability the run does not grant stops
with E412, and one whose examples use up the time or output limit stops with
that limit's error.

1. [Proposal 0031](../proposals/0031-examples-of-imported-modules.md) (Accepted
   2026-12-24) describes the rule and the alternatives. The change needs a minor
   release;
2. the impact is stated in `docs/spec/v0.7.md` section 5.3.1;
3. `CHANGELOG.md` carries the migration: correct the example or the function.
   `geno test --verbose .` names each false example, in 0.7.0 as well.
   `geno run --no-check-examples` still runs the program without checking any;
4. no frozen case is affected, because none imports a module; and
5. the release owner records it in release evidence.

### After 0.7.0: the result of `main` has a limit under `--unsafe`

`geno run --unsafe` stops with "Output limit exceeded" when the value that
`main` returns takes more than `--max-output-length` characters (100,000) to
display. The default lane has always refused it. 0.7.0 displayed it, which for a
value that holds itself many times could take far longer than `--timeout`. Print
the parts that matter, or raise the limit. For the same reason `geno.run()` and
`geno run --json` refuse a result that repeats its parts more than 1,000,000
times. This is a defect fix, so it has no proposal of its own.

### After 0.7.0: `geno run --max-output-length 0` is a usage error

0.7.0 accepted 0 and ran a program that printed nothing; any output ended the
run, in the default lane with only "Execution failed". The option now takes a
positive integer. Leave it out for a program without output.

### After 0.7.0: a test filter that selects nothing fails

`geno test --filter` with a pattern that matches no example, test block or, with
`--properties`, property check now exits 1 and says so. 0.7.0 printed
`0 passed, 0 failed` and exited 0, so a typo or a renamed function turned a CI
step into one that tests nothing. With `--json` the report has `"success":
false` and an `error` key. A project whose files do not load reports that
instead, as before. This is a defect fix, so it has no proposal of its own.
Correct the pattern, or remove the step; a job that runs one pattern over many
projects has to skip the projects that do not use it.

### After 0.7.0: command-line options are read as written

A mistyped option could be dropped or taken for another one, so a command ran
with other limits, or outside the sandbox, without a word. These command lines
now end with a usage error (exit status 2):

- an option written in part: `geno run --unsaf`, `geno test --filt x`. Write
  the whole name;
- an option of `geno run` that Geno does not have, before the file or between
  the file and `--`. Put the program's own arguments after `--`; and
- `geno compile --esm` or `--source-map` without `--target js`, which did
  nothing. Remove the option or add the target.

An option that Geno does not have after the file, in a command without `--`,
still goes to the program. When it looks like one of Geno's own, `geno run` also
prints a warning. With `geno run -- app.geno`, all that follows the file belongs
to the program, a second `--` included. `--entry` is now one of Geno's own
options, so a program that reads its own `--entry` needs the `--` before it. The
other changes are defect fixes, so they have no proposal of their own.

### After 0.7.0: an unclear entry module is deprecated

A later release will start the only module of a project that can start, or
`Main` if several can, and otherwise stop and ask for `entrypoint`. A module can
start if it is a browser app or has a `main` without parameters.
[Proposal 0032](../proposals/0032-choosing-the-entry-module.md) (Accepted
2026-12-24) describes the rule. Until then a command given a project without
`entrypoint` warns when it picks another module than that rule would. To choose,
set `entrypoint` in `geno.toml` or pass the file.

### After 0.7.0: compiled programs check their `--cap` names

A compiled Python or Node program stops with status 2 before `main` runs when
`--cap` names something that is no capability (`--cap pritn`) or names nothing
(`--cap` at the end, or before `--`). 0.7.0 ignored the name, so the program ran
until a builtin needed the grant that was misspelled. `geno run` has always
refused such a name. This is a defect fix, so it has no proposal of its own.
Correct the name, or leave it out: it granted nothing.

### After 0.7.0: an unknown key of a dependency is an error

0.7.0 ignored every key of a `[dependencies.NAME]` table in `geno.toml` except
`git`, `branch` and `tag`. A commit pin such as `rev = "f19cda0"` therefore
installed the newest commit of `main`, without a message. Every command that
reads the project now stops and names the key. This is a defect fix: the project
did not get the code it asked for. Remove the key, or replace a commit pin with
`tag = "..."`; `geno.lock` records the commit that was installed, so keep it in
version control. Unknown keys and sections elsewhere in `geno.toml` are still
ignored, now with a warning on standard error.

### After 0.7.0: the dependencies of a package are installed

0.7.0 installed only what the project's own `geno.toml` declares, and a package
with dependencies worked only if the project declared those as well. `geno
install`, `geno add` and `geno update` now install the whole tree. `geno.lock`
keeps its format; 0.7.0 reads a lock with the additional entries, and its `geno
install` removes them. A project that installed on 0.7.0 is refused when

- it declares a package itself with another URL, branch or tag than one of its
  packages does: 0.7.0 silently gave that package the project's choice. Ask for
  the same one in both;
- a package declares a dependency that cannot be fetched, which 0.7.0 never
  tried. Its `geno.toml` has to be corrected.

### After 0.7.0: programs the 0.7 specification already excluded

0.7.0 accepted some programs that its own specification does not allow. The
checker or the runtime now reports them. Most of them failed at run time or gave
different results on different backends; `CHANGELOG.md` lists every rule. The
ones below could still run to completion on 0.7.0, so a working program may need
an edit:

| 0.7.0 accepted | Write instead |
| --- | --- |
| a type or constructor of a module that only an imported module imports | import that module too, as 0.6 already requires for functions |
| two imports that give one constructor name to different types; the last won | import one of them under an alias: `import B (Shared as Other)` |
| a function that a module re-exports from two modules; the last won | import it from the module you mean |
| a name that `import A` and `import A (f as h)` bind to two functions | choose another alias |
| two statements on one line of a multi-line test block | one statement per line |
| a numeric builtin as a function value on other types: `xs.fold("", add)` | a lambda: `xs.fold("", fn(a: String, b: String) -> a + b)` |
| a regular expression with `a{2}+`, on Python 3.11 and later only | `(?:a{2})+` |
| a module name as a value: `print(Math)`, `let m = Math` | name a function of the module: `Math.sqrt` |
| an imported generic function called with a type that lacks the trait its bound names | implement the trait, with the method types of the function's module |
| a returned generic function called at once with a type outside its bound: `big()([1], [2])` with `T: Ord` | an argument whose type meets the bound |
| an installed package that imports a module only the application has | a module of the package itself or of one of its dependencies |
| a function that hides the effects of a function it gets from a pipeline stage and calls in the next one | declare the effects |
| a pipeline stage that puts a list in a `Set` or uses one as a `MutableMap` key, in compiled JavaScript only | a tuple or another hashable value |
| a function that hides the effects of a trait method that an imported generic function runs for its type | declare the effects; `geno check --fix` adds them |
| `main` with parameters in the module that a project without `entrypoint` runs; `geno check`, `test`, `compile` and `build` accepted it, and it could not be run | another name for the function |
| a project module with both a function named like a builtin and one with `_g` added, such as `max` and `max_g`, as single files already refuse | another name for one of them |
| a type with more than 1,000 parts or 200 levels when written out, such as a pair doubled nine times | a user-defined type for a part of it |
| a name bound twice in one pattern, where the last part won: `(a, a)` in a match arm, `let (a, a) = ...`, `for (a, a) in ...` | a name for each part; `(a, b) when a == b` to compare them |
| a type parameter named twice: `type P[T, T] = (T, T)` | a name for each parameter |
| branches that hold a mutable value of `Int` and one of `Float`, such as an `Array[Int]` and an `Array[Float]`; the result could store a `Float` in the first | one element type for both |
| an `impl` method that the trait does not declare, which no call could run | declare it in the trait, or write a function outside the `impl` |
| a default value of an `impl` parameter that the trait does not give it, or of a trait method's `self`; no call could use either | the default value in the trait |
| a call with a `Float` of `if c then f else g end if`, where `f` takes an `Int` | functions that both take a `Float` |

An empty `GENO_PROCESS_EXECUTABLES` now allows no program. 0.7.0 treated it as
unset, which the documentation did not say. Unset the variable to run without an
allowlist.

A project without `entrypoint` in `geno.toml` runs its only module with a
`main`, or with the `init`, `update` and `render` of a browser app unless its
targets leave out `browser`. When several modules have one, it runs `Main` if
that is one of them. When none has, it runs `Main` if it exists. A `main` with
parameters does not count in a module that another module of the project
imports. If a module other than a test module (one with `test` blocks and no
`export`) imports the only module that counts, the project is a library and
that module does not run, unless it is `Main`. In every other case the
project's own module that comes last in dependency order runs. 0.7.0 always ran
the last module, which could belong to an installed package. Set `entrypoint`
to choose another one.

Scripts and hosts may notice these results:

- the `timeout` of `RunConfig`, `POST /run` and `geno run --unsafe` covers
  parsing and checking the program, not the run alone;
- `geno serve`, `geno watch`, `geno dev` and `geno test --watch` end with the
  status of an interrupt (130 in a shell) on Ctrl+C, not 0. SIGTERM still ends
  `geno serve` with 0. Code that calls `geno.server.serve_forever` sees
  `KeyboardInterrupt` after the server has stopped;
- `geno bundle` exits 1 for an import of a module that does not exist;
- a compiled Node program that cannot write its output, or whose `main` can no
  longer finish, ends with status 1, not 0;
- `geno check --fix` on a directory edits the project's files, and `geno fmt`
  and `geno migrate` on a directory skip `geno_modules`;
- an HTTP response with an invalid or contradictory `Content-Length`, a
  malformed header line, a control character in a header line or a head that is
  cut off is `Err` in the interpreter and in compiled Python;
- an `Async` value is written `<async>` on every backend;
- the last digit of a Float power (`**`) in compiled JavaScript can differ from
  before: it is now the one Python prints, save in about one power in 1,500;
- the message of a failed `assert` goes on after `Assertion failed` with the
  condition and the two values of a comparison;
- `m.length()` on a map calls the program's own function `length` when that
  accepts the map, as the specification says; the same holds for other methods;
- in a project without `entrypoint`, `geno.check_path`, `geno.run_path` and the
  MCP tool `geno_check` refuse a `modules` entry for the module that the project
  runs, now also when a test module comes after it in dependency order; and
- in the embedding API, a host callback must return the kind of value that the
  [embedding reference](../reference/embedding-api.md) lists, although any
  Python number is accepted for `Int` and `Float`, and the function
  that `fs_each_line`, `fs_each_chunk`, `stdin_each_line` and `http_route` pass
  to a host callback is a Python callable. Its Geno value is in its `value`
  attribute.

These are defect fixes: the specification does not change its rules, so they
have no proposal. They still ship in a minor release, and the release owner
records them in release evidence.

## Frozen Conformance Corpus

`conformance/v0.4/manifest.toml` is the first frozen compatibility baseline. It
contains valid programs with exact stdout contracts and invalid programs with
stable diagnostic-code contracts. The runner checks positive cases before
executing them and compares behavior across every declared backend. From the
v0.5 corpus on it compares stdout, stderr and the exit status across every
declared executable boundary, which includes the three `geno run` lanes and
directly executed Node ESM, and it refuses a run whose target selection matches
no case rather than reporting an empty pass.

Run it from the repository root:

```bash
python scripts/run_conformance.py --all-retained --target all --require-node
```

Node.js is optional for local single-backend work. Release and scheduled
evidence must use `--require-node`; silently omitting a declared production
backend is not a passing all-target run.

The current corpus is [v0.7](../../conformance/v0.7/manifest.toml), frozen for
0.7.0-rc.1. It carries forward the [v0.6 cases](../../conformance/v0.6/manifest.toml).
Release qualification runs both the current and immediately preceding minor
corpora. The v0.5 and v0.4 corpora also remain available. Corrections to a
frozen case require an internally inconsistent fixture, a proposal, and a
changelog entry.

### Development Corpus

While a future minor is being developed, its new conformance cases may live
in one additional corpus marked `status = "development"`. Its language
version must be newer than `spec.json`'s `language_series`.
`scripts/run_conformance.py --all-retained` runs it after the two frozen
corpora. Its cases may change during development. At promotion, the proposal
carries forward the preceding corpus's cases, removes the development marker,
and identifies the frozen corpus and normative specification.

A schema 2 case may state a failing `geno run --json` envelope with an
`expected_diagnostic` table (proposal
[0018](../proposals/0018-runtime-failure-diagnostics.md)): the diagnostic's
`code`, optional `message_contains` fragments, its `location` and its `stack`
as `file:line:col` and `file:line:col in name` suffixes of the reported path,
and `stack_omitted`. On the `cli-json` lane it takes the place of
`expected_json_value` and of the stderr fragments, which describe the text
report of the lanes that own a stderr. A retained corpus that does not use
the field loads and runs unchanged.

## What Users Can Rely On

Within a compatible release line, a conforming program should continue to:

- parse and type-check with the same success or stable diagnostic category;
- produce the same observable value/output on its declared target;
- require no additional capabilities for the same operation; and
- preserve documented project and embedding behavior.

Performance, exact diagnostic prose, generated source formatting, and internal
implementation details are not compatibility surfaces unless a separate
published contract says otherwise.

## Reporting A Regression

Compatibility regressions are bugs. Reports should include the last working
Geno version, first failing version, target, minimal source, and observed
diagnostic or output. A confirmed regression should gain a frozen test before
the issue is closed.

### After 0.7.0: an expression keeps the record it read

Spec 3.2.1 says that binding, passing or storing a constructor value takes a
snapshot. 0.7.0 made one exception that it documented: a part of a literal, of a
constructor call or of a `with` update that was read from a `var` showed the
field writes that happened before the whole was bound. An operand of a
comparison, `in`, an index, a slice or a comprehension did too if a later
operand wrote the record. Each such part is now a snapshot, taken when it is
evaluated:

```geno
var p = P(1)
let bump = fn() do
    p.x = p.x + 1
    return 0
end fn
let xs = [p, P(bump())]   // [P(1), P(0)]; 0.7.0 gave [P(2), P(0)]
for q in [p] do
    p.x = 9
    print(q.x)            // 2; 0.7.0 printed 9
end for
let same = p == P(10 + bump())   // false; 0.7.0 gave true
```

A field write also takes effect when its value or an index runs code that writes
the same record or assigns the variable; 0.7.0 lost it. Both are defect fixes
without a proposal of their own, and both apply to every backend. To see the
later write, read the `var` after it: `let xs = [P(bump())]`, then `[p] + xs`.
