# Runtime Semantics

This page defines the portable behavior shared by the tree-walking interpreter,
the compiled Python backend, and the compiled JavaScript backend. The
cross-backend parity suites execute the same programs through all three engines.
A target may impose a tighter resource limit, but it must not silently compute a
different result.

## Numbers

`Int` and `Float` are distinct static types, but equality between numeric values
is numeric: `2 == 2.0` is `true`. Structural equality applies that rule
recursively inside tuples, lists, maps, and constructor values.

Integer `/` truncates toward zero. Float `/` and `divide` with Float operands
preserve the fractional result, so `divide(7.0, 2.0)` is `3.5`.

`**` with a Float operand, or with a negative exponent, gives the same digits on
every backend. JavaScript engines differ from Python in the last digit of about
one power in sixteen, so compiled JavaScript computes powers itself and returns
the Float nearest to the exact result. Python uses the C library's `pow`, which
returns the same Float except in about one power in 1,500, where its last digit
can be one off.

JavaScript represents Geno integers with JavaScript `number`. Therefore the
portable `Int` range for programs that target JavaScript is:

```text
-(2^53 - 1) through 2^53 - 1
```

The JavaScript runtime rejects an integer result outside that range instead of
silently rounding it. Interpreter and compiled Python execution can represent
larger integers and enforce the separately configurable `max_integer_bits`
limit (33,219 bits by default). Keep values inside the portable range when the
same program must run on every backend.

Ordered comparisons with a `nan` Float operand (`<`, `<=`, `>`, and `>=`)
are always `false`, including comparisons between two NaN values. `nan` equals
nothing, itself included, and neither does a collection, tuple or constructor
value that contains one: `xs == xs` is `false` for `[nan]`, and `contains`,
`list_index_of` and `in` on a list do not find it.

`sort`, `sort_by`, `list_max`, `list_min` and the display order of a `Set` place
`nan` after every other number.

`math_min(a, b)` and `math_max(a, b)` return `a` unless `b` is strictly smaller
or larger, so with a `nan` operand they return `a`. `min(a, b)` and `max(a, b)`
return `b` in that case. `clamp` and `math_clamp` turn a `nan` value into the
upper bound. `math_sin` and `math_cos` of an infinity are runtime errors.

As a `Set` element or `Map` key, `0.0` and `-0.0` are equal, and `inf`, `-inf`
and `nan` are three distinct values. Two exceptions depend on the backend, so
do not rely on them: whether a lookup finds a `nan` element or key, and the
sign of a `-0.0` Map key, which JavaScript stores as `0.0`.

## Strings and UTF-8

A `String` is a sequence of Unicode code points. `from_char_code` and a JSON
escape such as `\ud800` can put an unpaired surrogate in one, which UTF-8
cannot encode. `print` of such a String and `bytes_from_utf8` are runtime
errors that name the code point, and `fs_write_text` returns `Err` and leaves
the file unchanged. Inside a quoted String, as in `print([s])` or JSON text,
it is written as an escape. A high surrogate followed by a low one becomes a
single character in JavaScript only, so build characters above U+FFFF with one
`from_char_code` call.

## Values and copies

Primitive values, immutable collections, and user-defined constructor values
have value semantics. Rebinding an existing constructor value creates a
snapshot: later field assignment through a mutable binding does not modify the
previous binding. This applies to declarations, later assignments,
destructuring bindings and function arguments, including records nested inside
immutable collections.
A `with` expression also creates an independent value, and its result may be
bound with `var` and mutated.

The parts of an expression are snapshots too. An element of a literal, an
argument, a value of a `with` update and an operand of `+`, `==`, `in`, an
index, a slice or an f-string each keep what they read when they were
evaluated, even if a later part of the same expression, or a loop or `match`
over it, writes the record: in `p == P(next())` the comparison uses the `p`
from before the call. On every backend, two positions still show later field
writes through a `var`: a pattern variable that names the whole record
(`match p with | q ->`), and a `for` loop over a list that a `var` holds, which
reads each element when it reaches it. Bind the value with `let` first to keep
it as it is.

A field write such as `s.items[i].count = take(s)` evaluates the indices on its
path and checks that they exist, then evaluates the value, and then writes what
the variable holds at that point. Code that the value or an index runs can
write the same record, and neither write is lost.

These are rules about what a program can see. The backends share a value until
a write, and then copy only the parts on the path of the write, so binding,
passing or storing a large value costs the same as a small one. One form is
slower: a program that writes a field through the result of a call, as in
`xs.head().x = 1`, changes the element inside the list, and every binding in
that program copies its value deeply. Write `xs[0].x = 1` with a `var xs`, or
`v.set(0, v.get(0) with (x: 1))` for a `Vec`.

Adding to a list or a map makes a new one, which costs its length. Compiled
Python and JavaScript add to it in place instead where nothing else can hold
it, so the usual loop costs the same at each step:

```geno
var words: List[String] = []
var counts: Map[String, Int] = {}
for word in text.split(" ") do
    words += [word]
    counts = counts.insert(word, counts.get(word).unwrap_or(0) + 1)
end for
```

This holds for `append`, `concat` and `+` on a list and for `insert` on a map,
when the function declares the `var` once, with a list or map literal, and only
adds to it and reads it. Binding it to another name, passing it to a function of
the program, storing it, naming it in a lambda or iterating over it with `for`
keeps its value, so from there on each addition copies.

`Array`, `Vec`, `Set`, and `MutableMap` are explicit mutable reference types.
Assignments of these collections share their underlying storage. Construct a
new collection when independent mutable storage is required.

## Bindings and closures

A declaration that reuses a name in the same lexical scope updates the existing
binding. Its type and effect contract must remain unchanged so previously
checked closures stay valid; a captured binding observes later same-type
rebindings. The latest declaration determines mutability: `var x = 1` followed
by `let x = 2` makes subsequent assignment to `x` invalid. If an existing closure
writes that binding, the immutable redeclaration is rejected because it would
invalidate the closure's checked assignment.

A declaration in a nested block creates a separate binding; a closure created
earlier in that block keeps the outer variable it refers to. Module constants
may be shadowed by function parameters and local bindings; initializers and
parameter defaults resolve names in their enclosing scope before introducing
the new binding.

Declaring a local callable after a closure has already resolved that name to a
global callable is rejected: parameter names, defaults, and builtin dispatch
must keep the identity used when the closure was checked. Declare the local
callable before the closure to capture it instead.

Each lambda has its own return, loop, and asynchronous context. Propagation
with `?` returns from that lambda and requires its inferred return type to be
the corresponding `Option` or `Result`; it cannot borrow the enclosing
function's return contract or escape to an enclosing loop.

## Effects and local state

*0.7 (accepted
[proposal 0019](../proposals/0019-local-mutation-is-not-an-effect.md); the
contract is [spec v0.7 section 3.5](../spec/v0.7.md#35-function-effects)).*
Effects are a static property. No backend reads them, so the rule below
changes how no program runs; it relies on the copy rules above. A write that
only the writing function or lambda can observe is not a `mutation`:

- Assigning one of its own variables. Each call has its own variables, and
  only closures created during the call share them. A closure that assigns
  such a variable is charged `mutation` itself, because its later calls see
  the change.
- Writing a field or element of a value its own variable holds. Binding,
  assigning, destructuring, storing and passing a constructor value take a
  snapshot, so no other variable or collection shares that record storage.
- Writing the elements of an `Array`, `Vec` or `MutableMap` held by an
  *owned* variable: one initialized and reassigned only from allocating
  builtins (`array_new`, `vec_new`, `mutable_map_new`, `array_copy` and the
  others spec 3.5 lists), whose collection is never stored, passed to a
  function that is not a borrowing builtin, copied into another variable or
  mentioned in a lambda. Returning it hands the caller a new object.

A write below a reference-typed element is still charged, owned root or not:
`array_new(h, array_new(w, 0))` puts the same row array in every slot, so
`g[i][j] = v` changes every row on every backend.

The test suite checks these cases on all three backends:

- **Argument passing snapshots value types.** A closure over a constructor
  parameter does not see later field writes to the caller's original value:

  ```geno
  type P = P(x: Int)

  @untested("returns a closure")
  func keep(q: P) -> () -> Int
      return fn() -> q.x
  end func

  func main() -> Unit with io
      var s = P(x: 1)
      let peek = keep(s)
      s.x = 7
      print(peek())
  end func
  ```

  This prints `1` on every backend. An element or field read passed as an
  argument (`keep(a[0])`, `keep(ys[0])`, `keep(b.p)`, then `a[0].x = 5`)
  does not alias on any backend either. If a record contains an explicit
  reference collection, the snapshot shares that collection's identity.

- **A `for` loop over an `Array` iterates a snapshot.** A write the loop
  body makes to a later slot (`a[2] = 99`) or to a field of an element
  (`a[1].x = n`) does not show up in the same loop, on any backend. Compiled
  JavaScript iterated the live array before this was fixed.
- **Mutating builtins on a reachable collection are a `mutation`.**
  `vec_push`, `vec_set`, `vec_pop`, `array_set`, `array_fill`, `set_add`,
  `set_remove`, `mutable_map_set` and `mutable_map_delete` are charged like an
  index write (spec 3.5): not at all on a collection the function allocated
  and kept to itself, and as `mutation` on a parameter's collection, a
  captured one, or one stored in a record or another collection. Geno 0.7.0
  did not charge them.

A function that declares no effects carries its inferred ones into the modules
that import it.

## Maps

Maps retain insertion order for `map_entries` and other ordered traversal.
Updating an existing key with `map_insert` changes its value without moving the
key; inserting a new key appends it.

Indexing is intentionally partial: `m[key]` returns the value or raises a Geno
runtime error when the key is absent. Use `map_get(m, key) -> Option[V]` when a
missing key is expected and should be handled explicitly.

## Text output

`to_string` returns the canonical Geno representation of a value. `print`
emits that representation followed by a newline, except that a top-level
`String` is written without surrounding quotes. For example,
`print("hello")` writes `hello`, while strings nested in a constructor or
collection retain the canonical quoted representation.

Non-finite `Float` values use `inf`, `-inf`, and `nan` in text output and
`to_string`, including when nested in collections. These display strings do not
change the separate JSON serialization rules for non-finite numbers.

A function value is written `<function>`, and an `Async` value `<async>`, before
and after it is awaited.

A value may be nested to any depth, as a linked list of a hundred thousand
nodes is: writing, comparing and sorting it, using it as a `Map` key or in a
`Set`, and turning it into JSON need no recursion. The limits on the size of
the text still apply, as does the nesting limit of `json_encode`.

`json_to_string` writes a `Map` key that is not a `String`, `Bool`, `Int` or
`Float` as the text `to_string` returns for it: `{(1, "a"): 2}` becomes
`{"(1, \"a\")":2}`.

## Entrypoint results and imports

In the Geno 0.5 series `main()`'s return value is the process status at an
executable boundary. A successful `main() -> Int` exits with that value
normalized modulo 256 -- mathematically, so `-1` becomes 255 and `258` becomes
2 -- and is not displayed. `geno run`, standalone compiled Python, the standalone
Node script and directly executed Node ESM all agree. `main() -> Unit` succeeds
with status 0 and displays nothing, and every other declared return type keeps
its displayed result and status 0. Output emitted before a returned result is
preserved, and a normal nonzero status carries no traceback and no diagnostic. A
genuine uncaught runtime error instead exits nonzero and emits a diagnostic: in
the 0.6 releases, a host traceback for a standalone generated artifact, and in
Geno 0.7 the runtime failure report below on every boundary.

Browser-targeted ESM has no process boundary, so it keeps displaying an `Int`
result. That choice is made from the compile target's profile, not by looking for
a `process` global at runtime, so a bundler's polyfill cannot change it.

Classification reads the entrypoint's *resolved* return type, so a type alias for
`Int`, an `async main() -> Int` and a synchronous `main` that awaits all report a
status. A synchronous `main` declared `Async[Int]` that returns without awaiting
keeps that declared type: it is displayed and exits 0 rather than being awaited on
the program's behalf.

Only `main` declared in the selected entry program is invoked. `geno run --entry
NAME` (after 0.7.0) invokes that function of the entry program instead, and what
this section says about `main` is then true of it. Embedding APIs
such as `geno.api.run()` return the value in `RunResult` and never terminate the
host process. Importing generated Python or Node ESM defines and exports the
program without invoking `main` or exiting the importer. For a program of
several modules, that is the functions and constructors of the entry module,
with those it re-exports.

The self-hosted CLI in `selfhost/Main.geno` applies the same normalization at its
own boundary: an inner program's `Int` result becomes the status that CLI returns,
and every other result kind is success with the value left unprinted.

## Runtime failure reports

*0.7 (accepted
[proposal 0018](../proposals/0018-runtime-failure-diagnostics.md); the
contract is [spec v0.7 section 6.9.1](../spec/v0.7.md#691-runtime-failure-reports)).*
A runtime failure is a panic, a runtime error (index, key, division,
overflow and similar), a failed `requires` or `ensures`, a capability or
host-policy denial, or a resource limit. Every one reports where it happened
and the Geno calls that led there, in the same shape on the interpreter, in
compiled Python and in compiled JavaScript:

```text
Stack trace (most recent call last):
  demo.geno:21:21 in main
  demo.geno:15:14 in safe_div
      requires b != 0
               ^
Runtime Error: Precondition failed: safe_div(a: 8, b: 0) requires b != 0
```

- Frames are named Geno functions (`f`, `Type.method`, `Module.f`), outermost
  first, after a `<example>` or `<test>` origin when an example or a `test`
  block made the failing call. Each is positioned inside its own function: at the call it was
  making, or, for the last frame, at the failure. Lambdas, builtins and the
  host are never frames. A stack of more than 20 frames keeps its first 10
  and last 10 and says how many it left out.
- The source line and caret appear where the host can read the program's
  source: the `geno run` lanes. Standalone compiled artifacts carry no source
  and print the frames and the message only.
- The `Runtime Error: <message>` line is always last. The message never
  contains the location or the stack, so no file name, position or frame name
  from the report can satisfy a `panics "substring"` example or a property
  check. Contract failure messages themselves changed in this line (see the
  [compatibility policy](../operations/compatibility-policy.md#07-runtime-failures-report-a-geno-stack-and-contract-failures-name-their-arguments)):
  a substring only the 0.6 wording had (`"Precondition failed for"`,
  `"requires clause"`, `"evaluated to false"`) no longer matches, and an
  argument value or the clause text (`"b != 0"`) can now match.
- A contract failure names the function, the call's argument values (strings
  quoted, each cut to 64 code points) and the clause as written; an `ensures`
  failure adds the result, and the value a rebound parameter had when the
  clause was checked when that differs from the argument.
- `geno run --json`, `geno.api.run()` and `geno serve` report the same facts
  as `location`, `stack`, `stack_omitted` and, for a contract failure,
  `contract`; `geno test --json` violations carry `location`, `stack` and
  `stack_omitted`. These keys are additive. A `geno test` violation's
  message no longer starts with the location (0.6 put
  `<file:line:col>: ` before a located failure's `Runtime Error:`).
- An `Err` returned from `main` is a result, not a failure: it stays
  `Error: <value>` with no location or stack.

Compiled Python and JavaScript map host frames back to Geno source through a
compact table that the compiler embeds in every program with a `main`. It is
read only when a failure escapes `main`, so successful calls do no extra work
and the generated file still needs no Geno install. The mapping is
statement-precise where the interpreter is expression-precise in one case: a
statement in which two operations could have made the failing call reports
its start rather than guess. That is two operations of the same kind
(`xs[i] + ys[j]`, or two calls through function values), or a call of a
function or builtin by name next to a call through a function value that
could hold it (`check(1) + f(9)`). A parameter or local that shadows a
function or builtin name, such as a callback parameter called `format`,
counts as a function value. A host stack overflow's
depth and innermost frame are the host's, and its message is `Maximum
recursion depth exceeded. Check for infinite recursion.`: that frame is where
the host ran out of stack, at the recursive call or inside the callee's first
operation, and every other kept frame is the same on every backend. Compiled index and division messages keep their shorter 0.6
wording. A Node entry build exits with status 1 as soon as the report is
printed, for an async `main` too, so pending async work does not run after
it; its stdout and stderr are blocking, as compiled Python's are, so no
output printed before the failure is lost to a full pipe. JavaScript starts an async function at its call, so
an `Async` created in one statement and awaited in another can position its
caller at the creation call; write `await f(...)` as one expression where the
position matters. Browser builds and programs without `main` are unchanged.

A function's call to itself in tail position replaces the running call
(accepted [proposal 0022](../proposals/0022-self-tail-calls.md),
[spec v0.7 section 4.1.4](../spec/v0.7.md#414-self-tail-calls)), so the calls
it replaced leave no frames: a failure in the 40th step of a tail-recursive
loop shows the function once, and no count of the replaced calls. Such calls
do not count toward the recursion depth limit; the step limit and the timeout
still stop a tail loop that never ends.

A failure in an `http_route` handler does not end the program: the client gets
`500 Internal Server Error` without details, and the same report is logged on
stderr after `Unhandled error in serve handler for <METHOD> <path>`.

Set `GENO_TRACEBACK=host` to also print the host's own traceback after the
report: the interpreter's or the worker's Python traceback on `geno run`, the
generated code's traceback in standalone Python, and the V8 stack in Node.
It is for debugging Geno itself; envelopes, the embedding API and the hosted
server ignore it.

## Runtime implementations

The interpreter and the Python and JavaScript runtime preludes are three
hand-maintained, target-specific implementations. The prelude files are not
generated. Differential and regression parity tests are the executable contract
that keeps numeric operations, equality, copies, maps, formatting, errors, and
builtins aligned across them.

## Timeouts and untrusted execution

`geno.api.run()` executes in the caller's Python process. Its step and deadline
checks are cooperative: a long-running builtin or trusted host callback cannot
be forcibly interrupted while it holds control. The API is appropriate when
the host controls the code or owns an outer process boundary.

Do not use the in-process API as the only isolation boundary for untrusted
code. Use `geno serve`, the normal process-isolated CLI path, or a
caller-managed worker process with a killable wall-clock timeout and resource
limits. Generated JavaScript is likewise intended for a trusted JavaScript
runtime or an isolation boundary supplied by the caller.
