# Changelog

All notable changes to Geno will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- A builtin that means several functions works as a function value where a
  function type is expected, and the type says which one it is:
  `words.map(length)`, `rows.map(sort)`, `[[1.5, 2.0]].map(sum)`,
  `words.map(reverse)`, `let size: (Map[String, Int]) -> Int = length`. Only the
  one of lists was known, so most of these were a type mismatch.
- The parameters of a trait method can have default values: with
  `func show(self, by: Int = 2)` in the trait, `p.show()`, `show(p)` and
  `p |> show` work for every type that implements it, also through a bound. The
  default was accepted, and a call that left the argument out was refused. An
  impl may leave the default out or repeat it; another one is an error.
- A trait method works as a function value where a function type is expected:
  `shapes.map(area)`, `shapes.sort_by(area)`, `let f: (Square) -> Float = area`.
  It was "expected (Square) -> Float, got (Self) -> Float".
- The expected type reaches the type arguments of constructors and of generic
  functions and builtins: `let a: Array[Float] = array_new(3, 0)`,
  `vec_from_list([1, 2])` as a `Vec[Float]`, `set_from_list`, `Box(1)` as a
  `Box[Float]` and `Link(1, Link(2.5, End))` as a `Chain[Float]` check, in a
  pipeline's last stage too, and hold Floats on every backend. They were
  refused as an `Array[Int]` and so on, and had to be written with `0.0`. A
  variable that holds a `Box[Int]` is still no `Box[Float]`.
- The elements of a list literal, and the keys and values of a map literal, are
  joined part by part, as the branches of an `if` are: `[(0, 0.5), (1.5, 2)]`
  is a `List[(Float, Float)]` and prints `[(0.0, 0.5), (1.5, 2.0)]`. It was a
  "List element type mismatch", with and without an annotation. Options,
  results, nested lists, function types and records that the literal makes
  (`[Box(1), Box(2.5)]`) join too.
- A lambda without parameter types works wherever its type is known. That was
  the case only for the value itself of an annotated `let`, a `return` or a
  call. The expected type now reaches lambdas inside list, map, tuple and
  constructor literals, comprehensions, `if` and `match` branches and other
  lambdas (`let add: (Int) -> (Int) -> Int = fn(a) -> fn(b) -> a + b`), and
  those in assignments, `with` updates, parameter defaults, arguments of trait
  methods and `example` inputs.
- `[]`, `{}`, `None`, `Ok(0)` and nullary constructors work as the start value
  of a `fold` whose result has a known type: in a function that returns
  `List[Int]`, `xs.fold([], fn(acc, x) -> acc + [x])` types `acc`. Every
  generic call takes what its arguments leave open from the type its context
  expects, in a pipeline's last stage too, and checks a lambda after the one
  that decides its parameters. Without a context the error shows what is known
  of the type (`gives only List[_]`) instead of suggesting `Int`, and
  `[0.5].fold(0, fn(acc, x) -> acc + x)` says to write `0.0`.
- Stdlib-only Model Context Protocol server (`geno mcp [--root DIR] [--read-only]`):
  exposes `geno_check`, `geno_fix`, `geno_test`, `geno_fmt`, `geno_constrain`,
  and `geno_doc` tools alongside `geno://targets` and `geno://stdlib` resources
  over stdio JSON-RPC 2.0, with workspace root confinement, opt-in file writes,
  and sandboxed test limits ([MCP reference](docs/reference/mcp.md)).
- `geno remove NAME` takes a dependency out of `geno.toml`, `geno.lock` and
  `geno_modules/`, with the packages that only it needed.
  `geno add NAME URL --tag TAG` pins a tag, which only an edit of `geno.toml`
  could do.
- More habits from other languages get a diagnostic that names Geno's form,
  most with a fix that `geno check --fix` applies: a trailing `;`, `'text'`
  (double quotes), a backtick template (an f-string), `const` (`let`),
  `raise "m"` (`panic("m")`), `def`/`function`/`fun`/`fn` (`func`),
  `struct P { x: Int }` and `enum C { A, B }` (`type`), lowercase type names
  such as `int`, `str` and `bool`, `List<Int>` (`List[Int]`), `0..n`,
  `1..=n` and `0..<n` in a `for` loop (`range`), a lambda written `x -> e`,
  `(a, b) -> e`, `fn x -> e` or `|x| e` (`fn(x) -> e`), `case` match arms
  (`|`), an `end for` that closes a `while`, `func f(): Int` (`->`), a
  parameter written `x Int`, and `import math` (`import Math`). `class`,
  `interface`, `c ? a : b`, a braced function body, `assert` outside a test
  block and `let x: Int` with no value are explained without a fix.
- Two warnings for programs that check but do not say what they look like:
  W301 for a plain string that names a local or parameter as an f-string
  would (`"Hello {name}"`), and W302 for Python's floor division
  `total // count`, which Geno reads as `total` and a comment. Each carries a
  fix (insert `f`, write `/`); the language server offers it as a quick fix.
  Text passed to `replace`, `contains`, `split` and other searches, comments
  in words (`// seconds`, `// 1-based`) and examples do not warn.
- A C-style braced block converts with `geno check --fix`: `if c {` and
  `while c {` take `then`/`do`, a `}` on its own line becomes `end if`,
  `end for` and so on, `} else {` becomes `else`, and a function body's `{`
  is removed. `elsif`/`elseif` (`else if`), `a <> b` (`!=`), `switch`
  (`match`) and `new Point(...)` (`Point(...)`) also carry a fix; a C-style
  `for (i = 0; ...)`, `x as Float` and `this` are explained (`this` is fixed
  to `self` in a method that has one).
- A statement that starts on the line where the previous one ended is an
  error, except inside a block opened on that line
  (`fn(y: Int) do print(y) return y end fn`). `print x` used to check and print nothing (the function value
  `print`, then a second statement `x`), and `return x y` returned `x`. A
  name followed by one value gets the fix `print(x)`, as do constructors
  (`Some x`, `Ok 1`).
- More names from other languages are recognized: `xs.len` and `s.size`
  as fields (`length()`), `String(x)`/`str(x)`/`string(x)` (`to_string`),
  `Int(s)`/`Float(x)` as constructors (as `int(...)` and `float(...)`),
  `math.sqrt` (`Math`, then the import), `padStart`/`padEnd`
  (`pad_left`/`pad_right`), and on an Option `isPresent` (`is_some`), `get`
  (`unwrap`) and `orElse`/`getOrElse` (`unwrap_or`).
- An unknown named argument suggests the parameter it most likely means and
  lists the parameters (`Unknown parameter name: gama. Did you mean 'gamma'?
  The parameters are alpha, beta, gamma`), and its value is checked as that
  parameter's instead of also reporting the parameter as missing.
- W303 warns about a statement after `return`, `break` or `continue` in the
  same block, which never runs. Comparing an Option or a Result with a plain
  value (`o == 5`) suggests `Some(5)` or `Ok(5)`.
- W304 warns about a line that computes a value, does nothing else and drops
  it: `xs.append(4)`, `xs.sort()`, `m.insert(k, v)`, `p with (x: 1)`,
  `n == 2`, or the last line of a `do ... end fn` lambda without `return`. The
  fix assigns the result when the line starts from a `var` (`xs =
  xs.append(4)`), or writes `return`, `assert` or `=`. A call with an effect
  does not warn, and `let _ignored = ...` drops a value on purpose.
- W305 warns about a call whose `Result` nobody looks at, so that an error
  such as a failed `fs_write_text` goes unnoticed. In a function that returns a
  `Result` with the same error type the fix writes `?`. W306 warns about an
  async call that nothing awaits, also when it is bound to a name that nothing
  reads, and its fix writes `await`. `let _ignored = ...` leaves either alone.
- W307 warns about `Int / Int` whose result is then used as a Float, which has
  lost its fraction by then: `return xs.sum() / xs.length()` from a function
  that returns a Float, `let half: Float = 1 / 2`, `(a / b).to_float()` and
  `f"{a / b:.1f}"`. The fix makes one side a Float. Division that stays an Int,
  `floor(a / b)`, `n / 10 * 10` and a quotient that is named first do not warn.
- W308 warns about a `match` arm that never runs because the arms before it
  take every value it matches: an arm after `| _ ->`, `| Some(3) ->` after
  `| Some(n) ->`, and the arms after `| red ->`, where `red` is a new variable
  and not the constructor `Red`. The fix writes the constructors, or
  `| value when value == limit ->` where the name is a constant or a local.
  `if let n = option then`, which is always true, warns too. A last `| _ ->`
  beside arms that name every case does not.
- W309 warns about a regular expression written in the source that the runtime
  always refuses (`"\\d+"`, `"[0-9]+-[0-9]+"`, `"x$"`), with the reason the
  program would stop with, also when a `let` or a constant holds it. W310 warns
  about a typed hole (`?todo: Int`) that is not filled in.
- Other languages' type names name the Geno type. `Integer`, `Long`,
  `Boolean`, `Double`, `Char`, `Str`, `Void`, `Dict`, `HashMap`, `HashSet`,
  `Vector`, `ArrayList` and `Maybe` carry a fix to `Int`, `Bool`, `Float`,
  `String`, `Unit`, `Map`, `Set`, `Vec` or `Option`; `Number`, `Either`,
  `Any` and `Object` explain the choice instead (`Dict` no longer suggests
  `List`).
- An E310 for undeclared effects carries a fix that adds them to the
  function's `with` list (`with io` becomes `with io, fs, http`).
- Type mismatches name the usual cure. A value where an Option or Result is
  expected suggests `Some(value)`, `Ok(value)` or `Err(message)`; an Option
  or Result where its value is expected, including in arithmetic
  (`parse_int(s) + 1`, `m.get(k) + 1`), suggests `unwrap_or(default)` or a
  match; a number where a String is expected suggests `to_string`; and a
  value returned from a function without a result type says to write
  `return` alone or declare one. An `if` or `while` condition that is an
  Option, a number or a collection names the test to write (`is_some()`,
  `if let Some(v) = value`, `!= 0`, `is_empty()`).
- Two more repairs are machine fixes. A call to a function of a module that is
  not imported (`sin(0.5)`, or a function, type or constructor of the project)
  gets `import Math` below the other imports, `cos` in `import Math (sin)`, or
  `M.sin` after `import Math as M`, when one module has the name and the call
  fits it. A `match` with missing cases offers the arms, each with the body
  `panic("todo")`: editors and `geno.check` list that fix, whose `placeholder`
  is true, and `geno check --fix` does not apply it.
- A missing or misplaced `await` is named, with a fix. `let n: Int = f(1)`,
  `f(1) + 1`, `f(1).unwrap_or(0)`, a loop over `f(1)` and the like said that the
  value has type `Async[Int]`; they now say to write `await f(1)` or
  `(await f(1))`. `await f(1)?` and `await f(1).unwrap_or(0)` apply `await` to
  all that follows it and get the parentheses.
- Whole forms of other languages name Geno's, where they gave a general parse
  error, and carry a fix where the rewrite means the same: `| Some(v) if v > 0`
  (`when`), `f(a=1)` (`a: 1`), `p with { x: 3 }` (`p with (x: 3)`),
  `a, b = b, a`, `o ?? 0` (`unwrap_or`), `[0, ...xs]` (`[0] + xs`),
  `{...m, "a": 1}` (`merge`), `{k: 0 for k in xs}` (`map_from_list`),
  `while let`, `o is None` (`is_none()`), a `func` inside another
  (`let name = fn(...) do`), `[0] * n` (`[0 for i in range(n)]`),
  `1 if c else 0` (`if c then 1 else 0 end if`), statements after
  `fn(x) ->` (`do ... end fn`) and `impl Trait for Queue[T]`. `(x) => x + 1`
  becomes `fn(x) -> x + 1`, where the fix left `(x) -> x + 1`; `printf` and
  `sprintf` point to f-strings, and `Map<String, Int>` is answered with
  `Map[String, Int]` rather than `Map[Int]`.
- Names that other languages have for an operation: `to_lowercase`,
  `trim_left`, `ltrim`, `rfind`, `is_alnum`, `pad_start`, `split_lines`,
  `ok_or`, `has_key`, `delete` on a Map and others are renamed by a fix.
  `xs.nth(0)`, `xs.prepend(x)`, `xs.take_last(n)`, `s.slice(0, 2)`,
  `m.update(...)`, `sleep`, `compare`, `mean`, `exit`, `time`, `args`, `rand`,
  `input` and others say what to write; some suggested an unrelated function.
  `", ".join(xs)` and `"-" * 30` carry the fixes `xs.join(", ")` and
  `"-".repeat(30)`, and `sum(x for x in xs)`, `pass`, `none` and a constructor
  in lowercase (`some(1)`) are fixed too.
- `Shapes.Circle(1.0)`, `x: Shapes.Shape` and `Shape.Circle(1.0)` say that a
  type or constructor is written without its module or type, and which
  selective import it needs, with a fix; they were an identifier expected.
  After `import Shapes as S`, an unknown `Circle` says that Shapes has it.
  `Math.PI` is fixed to `Math.pi()`.
- A function that ends with a `match` or `if` of values gets the fix
  `return match ...`, or a `return` before each value where a branch has more
  statements. The error said that the function may not return on all paths.
- A misspelled keyword (`retrun x`, `whlie c do`, `if c thne`, `brek`,
  `fucn f()`, `Return x`) is named, with a fix. `retrun x` was told to write
  `retrun(x)`, with a fix that did.
- A reserved word used as a name (`let type = 1`, `func f(end: Int)`) is an
  error that says so and suggests another name, once: it was an identifier
  expected, with a second error at the same word. `{ type: 1 }` is fixed to
  `{ "type": 1 }`.
- A misspelled constructor in a pattern (`| Cirlce(r)`) and a misspelled field
  in a constructor, a pattern or a `with` (`P(widht: 1)`) get the same "Did you
  mean" and fix as other names. Every unknown field of a call is reported, at
  the field, with the fields that the constructor has.
- A `func`, `type`, `export` or `@untested` below a function that has no
  `end func` asks for that `end`, with a fix, where it was an expression
  expected.
- The error for a function without an example shows one with the function's
  parameters, and names `@untested("reason")` for a function that can have
  none. `@untested` without a reason, `@untested` or `@no_example` inside the
  body, and `@untested` before `export` say where the annotation goes and carry
  a fix.
- A non-exhaustive match names an arm to add (`| Tri(_) -> ...`) or the
  catch-all; a field assignment on a `let` or parameter suggests a `with`
  copy (`p with (x: ...)`); a function that may not return names what to
  add.
- More module and signature habits get a fix: `from Math import sqrt`
  (`import Math (sqrt)`), `import Math.*`, `import Math.sqrt`, `use Math`,
  `pub func` (`export func`), `func f() Int` (`-> Int`), `func first<T>`
  (`first[T]`) and a lambda result type `fn(x: Int): Int -> ...`. An
  unterminated string says how to write a line break or a multi-line
  string.
- `example greet("Ann") -> ...` in `greet` is an error with a fix
  (`example ("Ann") -> ...`). It used to check and run, passing the result of
  `greet("Ann")` to `greet` again, so the example failed with a value nobody
  wrote.
- Type errors from other languages' habits say what to write in Geno: `?` on
  an Option in a function that returns a Result (`to_result(...)?`) and the
  reverse (`to_option()?`), `String + Int` (`to_string` or an f-string), a
  `for` loop over a Map, String, Set, Vec or Int (`entries()`, `to_chars()`,
  `range`), an index assignment on a List (`set_at`, or Array/Vec), an
  assignment to a `let` or parameter, `print("a", x)` (an f-string),
  `int(text)`/`float(text)` (`parse_int`/`parse_float`), `xs.push`,
  `xs.reduce`, `xs.iter()`/`collect()`, `xs.forEach`, `s.append`,
  `xs.join` on a non-String list and `Math.abs(x)` without `import Math`.
  `int(x)` and `float(x)` between numbers (`float_to_int`, `int_to_float`),
  `xs.length` without `()`, the missing `import Math`, and JavaScript and
  Python names such as `substr`, `charAt`, `index`, `flatMap`, `every`,
  `some`, `foldLeft` and `unwrapOr` carry a fix.
- `geno test`, `geno watch` and `geno repl` take `--cap` and `--allow-env`, with
  the meaning they have in `geno run`: the grant is exactly the list, and
  `env_get` reads only the named variables. In `geno test` it holds on every
  `--backend`. Examples of a function that uses `regex`, `fs`, `env` or `http`
  could only be marked `@untested`. Without `--cap` the grant stays `print`,
  `clock` and `random`. `process`, `serve`, `stdin` and `ffi` are refused, as in
  the default `geno run` ([capability
  reference](docs/reference/capabilities.md#tests-and-the-repl-geno-test-geno-watch-geno-repl)).
- `geno check --json` prints the result as JSON for scripts and CI: every error
  and warning with its code, severity, message, location and fixes, in the shape
  that `geno run --json` uses, and one entry for each path. `geno check` and
  `geno fmt` take several paths, and `geno check` without a path checks the
  current directory. An error that several paths reach is shown once, and
  `--fix` goes over the paths until none of them has a fix left. `-` is a
  program on standard input in `geno check -`, `geno run -` and `geno fmt -`
  (which writes to standard output); its imports are resolved from the current
  directory.
- `geno run --entry NAME` runs another function of the entry module instead of
  `main`, for example a `seed` beside the program it prepares data for. The
  function takes no parameters, and its result, exit status and failures are
  handled as those of `main`, also with `--unsafe` and `--json`. A name that
  cannot run lists the functions that can
  ([#80](https://github.com/davidiach/geno-lang/issues/80)).

### Changed

- Compiled Python and JavaScript word an index outside its collection as the
  interpreter does, `Index 5 out of bounds for list of length 2` (and
  `array`, `vec`, `string` or `bytes`), where they said `Index 5 out of
  bounds` and, for an assignment, `out of bounds for assignment`; compiled
  Python's `vec_get` and `vec_set` add the length, as JavaScript's did
  ([#246](https://github.com/davidiach/geno-lang/issues/246), item 3). Each
  message now matches the pattern that classifies a message as
  `RUNTIME_INDEX_OUT_OF_BOUNDS`, which the shorter one did not. Division by
  zero keeps its compiled wording.
- A `let` or `var` whose type cannot be inferred (`var v = vec_new()`,
  `let xs = []`) shows where the annotation goes: `as in var v: Vec[Int] =
  ...`.
- Arity errors count in words: `'length' expects 1 argument, but 2 were
  given`, and a method call counts the arguments after its receiver (`Method
  'count' expects 1 argument after the receiver, but 0 were given`) instead
  of reporting the receiver as one of them.

- `geno test` prints each failure's reason without `-v`: the function, what
  was expected and what came back, or the runtime error and its stack. `-v`
  still adds the `@untested` list. An example that returns the wrong value,
  or a panics example that does not panic, names its `example` clause (`at
  file:line:col`, and `location` in `--json`) on every backend. The summary
  counts a file that could not load (`0 passed, 0 failed, 1 error`), and a
  file that fails to lex is labelled `Lexer Error` rather than `Parse Error`.

- Effect diagnostics name the site that causes the effect
  ([#247](https://github.com/davidiach/geno-lang/issues/247), item 3). An E310
  for undeclared effects names the first site that charges each one, for
  example `First use: 'fs' from calling 'fs_read_text' at 3:13`. A charged
  write names its variable (`assigning captured variable 'n'`, `writing an
  element of 'alias'`), and a call of a closure the function binds with `let`
  also names the write inside that closure. An E300 for a lambda whose effects
  the expected function type lacks, passed as an argument (positional, named,
  pipeline, trait-method or constructor), piped into a stage (`fn ... |>
  apply(1)`), given as a parameter default, bound by an annotated `let` or
  `var`, returned, written as a list element, a map value, a field of a record
  update (`h with (f: ...)`) or an example's input or output, or assigned to
  a variable, a field (`h.f = ...`) or an index (`xs[i] = ...`), names where
  each extra effect comes from, for example `The lambda carries 'mutation'
  from assigning captured variable 'sum' at 5:9`. Codes, locations and the
  existing message text are unchanged; the cause is appended.
- `geno doc` shows the effects the checker inferred for a function that
  declares none, under its signature: `Inferred pure` or `Inferred with io`,
  as editor hover does ([#247](https://github.com/davidiach/geno-lang/issues/247),
  item 2). Signatures still show only declared effects. A project that does not
  type-check, or that nests too deeply for the checker, is documented as
  before, without the inferred line.

### Changed (breaking)

- A builtin that changes a collection the caller can reach is now charged
  `mutation`, as an index write is: `vec_push`, `vec_set`, `vec_pop`,
  `array_set`, `array_fill`, `set_add`, `set_remove`, `mutable_map_set` and
  `mutable_map_delete`, called directly, as methods or as pipeline stages
  ([#244](https://github.com/davidiach/geno-lang/issues/244),
  [proposal 0030](docs/proposals/0030-charge-mutating-builtins.md)). A function
  that pushed onto its caller's `Vec` was inferred pure and accepted as a pure
  callback. Filling a collection the function allocated itself stays pure,
  now also when a `let` holds it and when it is printed, rendered or compared.

  A caller that declares its effects adds the new one, which
  `geno check --fix` does:

  ```geno
  // before
  func main() -> Unit with io
  // after
  func main() -> Unit with io, mutation
  ```

  A callback parameter that should accept such a function says so:
  `f: (Vec[Int]) -> Unit with mutation`.

- `geno run` and the embedding API verify the examples of every module of the
  project that the program loads, however it imports them
  ([proposal 0031](docs/proposals/0031-examples-of-imported-modules.md)).
  0.7.0 skipped those of a module imported by an alias, of functions that a
  selective import does not name and of functions that are not exported. A
  program with a false example there now stops with E409 before `main` runs.
  `geno test --verbose .` names them in 0.7.0 as well. Correct the example or the function, or
  run with `--no-check-examples`:

  ```geno
  // before: in Lib.geno, reached only by `import Lib as L`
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

  The examples of installed packages and of the standard library no longer run
  with your program. They stay part of `geno test` on a project.

The other entries correct the checker and the runtime
where they accepted programs that the specification excludes. The
[compatibility policy](docs/operations/compatibility-policy.md#after-070-programs-the-07-specification-already-excluded)
lists the ones that could still run on 0.7.0 and what to write instead.

- A generic alias whose arguments swap its own parameter names, such as
  `Pair[B, A]` in a function generic in `A` and `B`, resolved to the wrong
  type: the correct annotation was rejected and a wrong one accepted. Its
  arguments are now substituted at once.
- An `impl` method's parameters must have the types its trait declares. An
  `impl` could take `Int` where the trait promised `Float`, and a checked call
  then failed at run time.
- A trait method must take a value of the implementing type first. One without
  a receiver was accepted, but no backend could call it.
- A `match` whose arms all have guards is non-exhaustive for every type. On a
  `Map`, `MutableMap`, `Vec`, `Array`, `Set`, `Unit`, function or type
  parameter it passed the check and could fail at run time.
- Whether a generic type's argument may widen from `Int` to `Float` no longer
  depends on a local type that shares an imported type's name.
- `with` rejects a field named twice. It passed the check and then compiled to
  invalid Python.
- A `Map` key or `Set` element type that holds itself at other arguments, such
  as an `N[A]` holding an `N[List[A]]`, is checked at those arguments too. It
  was accepted and then failed at run time as unhashable.
- A numeric builtin passed as a function value still takes only numbers:
  `ap("a", max)` and `let f: (String, String) -> String = subtract` are
  rejected, as the direct calls are.
- A module's private imports no longer leak their types, constructors and type
  aliases into the programs that import it. Those names are free for the
  program's own types, and using one without importing its module is now an
  unknown type or constructor error that suggests the missing import.
- Two imports that give one constructor name to different types are now
  reported with E309, also when the types share a name or a selective import
  renames a constructor. The last import used to win silently.
- Using a function that a module re-exports from two modules with different
  definitions is now a type error naming both. The last `export import` used to
  win silently.
- A function that replaces an imported one of the same name no longer keeps the
  import's default arguments in the type checker, so a call that omits a
  required argument is rejected instead of failing at run time. A constant that
  replaces an imported generic function can be used without a type argument
  error.
- A statement that starts on the line where the previous one ended is an error
  in a test block, as in a function: `print x` and `assert f(1) == 1 print(2)`
  checked there. A test block written on one line may still hold several
  statements.
- A parse error recorded inside an f-string's interpolation is reported.
  `f"{(fn(x: Int = 1, y: Int) -> x + y)(1, 2)}"` checked, while the same lambda
  outside an f-string was an error.
- The Python backend rejects every record field whose name starts with `__`, at
  compile time. Most such fields passed `geno check` and then failed or printed
  under a changed name.
- A regex with a second quantifier after a counted one, such as `a{2}+`, is
  refused at run time on every backend. It matched under Python 3.11 and later
  and failed in JavaScript and under older Python versions. The checker's
  verdict does not change.
- Testing an empty collection written in place for a value that cannot be a
  key, as in `set_contains(set_from_list([]), [1])`, `[1] in {}` or
  `map_get({}, [1])`, is a type error, as `Set[List[Int]]` already was. Such
  calls failed at run time in Python and answered `false` in JavaScript.
- Using a name that imports bind to two functions of one module is reported as
  ambiguous, as it already was for two modules. For `import A` with `import A
  (f as h)`, where `A` also exports `h`, the check passed and the compiled
  program stopped with a `NameError`.
- An `import` that resolves to nothing is reported as `Unknown module: 'X'`
  when the target is a project directory. `check`, `run`, `compile`, `build`
  and `serve` accepted it when the importing module was the first one checked.
  `geno.check()` and `geno.run()` report it too when called without `modules`;
  standard modules still resolve.
- A function that hides an imported one of the same name no longer takes over
  its default values. `f()` passed `geno check` and failed at run time when
  only the imported `f` had a default.
- `geno run`, the embedding API and `geno serve` now verify the examples of
  `impl` methods, as `geno test` already did. A program with a false one stops
  with E409 before `main` runs.
- An unknown key in a `[dependencies.NAME]` table of `geno.toml` is an error that
  names it and the keys there are: `git`, `branch` and `tag`. Every other key was
  ignored, so a commit pin such as `rev = "f19cda0"` installed the newest commit
  of `main` without a message. Geno cannot pin a commit there: name a tag, and
  commit `geno.lock`, which records the commit that was installed.
- `geno add`, `install` and `update` install the dependencies of each package too
  and record them in `geno.lock`, whose format is unchanged. They were neither
  installed nor mentioned, and the project failed with `Unknown module` in a file
  of the package. Two requests for one package with another URL, branch or tag
  are an error that names both, also when one of them is the project's own.
  `geno update NAME` accepts such a package. An import of a module from a package
  that is not installed, or that only another package declares, says which
  package it is and what to run.
- `geno test --filter` exits 1 when the pattern matches no example, test block
  or property check, and says so, also in `--json` under `error`. It printed
  `0 passed, 0 failed` and exited 0, so a misspelled filter in CI passed without
  running anything. Correct the pattern; to match a part of a name, write
  `'*part*'`.
- `geno run` no longer ignores a mistyped option. One that Geno does not have is
  a usage error before the file, or between the file and `--`. After the file,
  without a `--`, it still goes to the program, and one that looks like an
  option of Geno, such as `--timout 5`, also prints a warning that names it.
  `geno run --timout 5 app.geno` ran `5`, and the other order ran with the
  default time limit.
- Options have to be written in full in every command. An abbreviation was
  accepted, so the typo `geno run --unsaf` ran the program without the sandbox.
- `geno compile` refuses `--esm` and `--source-map` without `--target js`. It
  ignored them.

### Deprecated

- Starting a project whose `geno.toml` has no `entrypoint` when Geno has to
  guess the module. A later release will start the only module that can start,
  or `Main` if several can, and otherwise stop and ask
  ([proposal 0032](docs/proposals/0032-choosing-the-entry-module.md)). A module
  can start if it is a browser app or has a `main` without parameters. Until
  then `geno run`, `compile`, `build`, `bundle` and `dev` warn when they pick
  another module, such as the last one in dependency order, and
  `geno.run_path()` issues a `DeprecationWarning`. Name the module in
  `geno.toml`, as in `entrypoint = "App"`, or pass the file.

### Fixed

- A few lines of nested tuples or generic calls no longer hang the checker.
  `let b = (a, a)`, `let c = (b, b)` and so on double the type each time, so 22
  such lines took more than 20 seconds. Checking now takes time in proportion
  to the program, and a type with more than 1,000 parts or 200 levels when
  written out is an error that says to name a part of it. A message shows at
  most about 40 parts of a type.
- The `timeout` of `RunConfig`, of `POST /run` and of `geno run --unsafe` covers
  parsing and checking the program too, and ends them with E501. It covered
  the run alone, so a program that was slow to check held a server's worker for
  the full 30 seconds.
- Checking a chain of calls takes time in proportion to its length. A chain of
  150 `.insert` calls took 4.7 seconds and one of 100 `.map` calls 2.3; each
  now takes about 0.05. Trait method calls nested as arguments doubled the time
  at each level. Programs with hundreds of undefined names no longer spend
  seconds on spelling suggestions.
- `geno check --fix` no longer merges two variables. An assignment to a name
  that nothing declares (`ns = 0` beside `let n = 10`) was renamed to the
  nearest variable, so the fixed program checked and printed the wrong number;
  it now gets `var ns = 0`. A name that differs from a known one only by a
  digit, an ending, a changed letter or a one- or two-letter word (`items` and
  `item`, `width2` and `width1`, `row_b` and `row_a`, `xx` and `x`) still says
  "Did you mean", without a fix.
- `geno check --fix` no longer turns a call into a call of another operation.
  `sign(-2)` became `sin(-2)`, `log2` became `log`, `rsplit_once` became
  `split_once`, `double(21)` became `int_to_float(21)` and `-> number` became
  `-> Float`, and each fixed program checked and printed a wrong result. A name
  that another language has for an operation Geno lacks gets no suggestion, or
  a hint where there is one. `dedup`, `isupper`, `islower`, `substr` and
  `replaceAll` with a pattern say how Geno's nearest operation differs and lose
  the fix; `m.set(k, v)` as a statement says to keep the result of
  `m.insert(k, v)`. An undefined variable `size` or `lower` is not renamed to a
  function.
- An unknown type, an import that fails, a private type in an exported
  signature and an `impl` that cannot hold no longer stop the check: the rest
  of the file is checked too, and what depends on the mistake is not reported
  as another one. `geno check` on a project, `geno.check_path` and the language
  server report every module with an error, except those that import a broken
  one, and the syntax errors of all files together. Only the first was
  reported. An unknown trait suggests the nearest one.
- A variable whose value has an error, such as the result of an unknown method,
  adds no errors where it is used. Each later binding was told "Cannot infer a
  concrete type ... as in let y: Int = ...", which is no way to correct it.
- The arguments of a call to an unknown function or constructor are checked, so
  a second error in them is reported at once.
- `geno check --fix`, `geno.fix` and MCP's `geno_fix` apply fixes until none is
  left, as spec 10.4 says. They stopped after ten rounds, and the lexer and
  the parser report one error a round, so a file with fifteen `&&` still
  failed afterwards.
- A variable that is assigned and never declared (`total = 0`, as in Python) is
  one error per function instead of one per use. It says to write
  `var total = 0`, with a fix where the declaration reaches every use, and the
  name then has the value's type. The same goes for a variable named as a
  function (`count = 0`), which was told to copy the function into a variable.
- A `var xs = []` whose element type nothing decides is one error, without a
  second one at every `xs = xs.append(1)`.
- A trait method runs the `impl` of the value's own type when two modules of a
  project have types or constructors of the same name. It could run the other
  type's, on every backend, so a program printed the wrong text without an
  error. In JavaScript, two types of one name could also stop the compiled
  program from loading.
- `geno check --fix` applies a lexer error's fix. It printed the fix for
  `&&`, `||`, `!`, `=>` and `#` but never applied it, so the file was left
  unchanged; only the embedding API's `geno.fix` applied them.
- The VS Code command Run Geno File leaves the program's output on screen. It
  made `geno` the terminal's own process, so VS Code closed the terminal as
  soon as a program succeeded. It now runs `geno run` as a task, whose panel
  stays open; VS Code saves unsaved files first, and a new run replaces one
  that is still going.
- Run Geno File starts `geno` without a shell. In a PowerShell or fish
  terminal, a file name with a typographic quote or a backslash could break the
  command or run another one. A path that contains `${` is refused, because VS
  Code would expand it.
- The VS Code grammar ends a block comment at the first `*/`, also after `//`
  or `/*`, and knows `"""` strings. A URL in a block comment, or an odd quote
  in a triple-quoted string, coloured the rest of the file wrongly. The
  website's highlighter has the string fix too.
- The VS Code extension's fallback diagnostics, used when `geno lsp` is not
  available, show an error in an imported file on that file. They showed it on
  the same line of the open file.
- VS Code indents the line after `export func`, `async func`, an annotated
  `func`, `else` and a line that ends in `then`, `do` or `with`, and no longer
  after a one-line `if ... end if`. Folding follows the indentation, so a
  one-line block no longer folds the code below it.
- The `fn` and `impl` snippets of the VS Code extension insert functions that
  pass the default example policy: `fn` with `@no_example`, `impl` with an
  `example` line.
- Two programs on the website's landing page type-check again. They used the
  `Result` of `fs_read_text` and `http_fetch` as a String. The capability demo
  prints the stack trace that `geno run` prints now, and `website/build.py
  --verify` checks the landing page's programs too.
- The playground's compiled JavaScript view shows all code generated for the
  program. It hid type constructors, exported types and annotated functions as
  runtime prelude. Compiled JavaScript now marks where the runtime ends with
  the `Generated Code Follows` comment that compiled Python has.
- The website's docs pages keep `__` inside a word as written instead of making
  it bold, and leave out HTML comments, which were shown to readers and used as
  a page's description.
- A function without a `with` clause now carries its inferred effects into
  other modules, in projects and in the embedding API's `modules`. Before, an
  importing module saw it as pure, so a caller there could print, read files
  or mutate through it without declaring the effect, and an un-annotated
  caller was inferred pure (spec 3.5: calling an effectful function
  propagates its effects). A program that relied on this is now rejected with
  E310; declare the effect on the caller. No program in this repository
  needed a change. The embedding API now checks imported modules
  dependencies first, as `geno check` does.
- The embedding API reports an unknown import in a supplied module that is
  checked before any other, such as the only one supplied. `geno.check` and
  `geno.run` used to accept `modules={"Alpha": "import Missing"}`.

#### Language and type checker

- `if` and `match` branches, and the `return` values of a block lambda, no
  longer take a type that one of them does not have. With `a: Array[Int]` and
  `b: Array[Float]`, `if c then a else b end if` was an `Array[Float]`, through
  which a program stored `9.5` in `a`; it is now a mismatch, as in a list. Two
  functions of an Int and of a Float joined to one that takes a Float, which
  ran the first with a Float and divided differently on each backend; the
  result now takes an Int. Compiled Python widens the Int that such a function
  returns, as the other backends do.
- A method in an `impl` that the trait does not declare is an error that suggests
  the trait's nearest method: `func dispaly(self)` was accepted, and no call
  could run it.
- A name bound twice in one pattern is an error (E309) in every pattern, as it
  was in `let Point(x, x) = p`. In `match`, `if let`, `let (a, a) = ...`,
  `for (a, a) in ...` and comprehensions the last part won, so `| (a, a)`
  looked like a comparison and matched any pair. A type parameter repeated in
  a type or a type alias is an error too (E320); `type P[T, T] = (T, T)` used
  the last argument for both.
- A generic alias can be used inside its own arguments: `Pair[Pair[Int]]` was
  reported as a recursive alias.
- A type parameter named `Num` accepts any type. It was restricted to numbers.
- A generic function can be passed before the argument that fixes its type, as
  in `ap(id, 3)`.
- A block lambda that returns no value can leave early with `return`, and one
  that only panics fits the result type its context expects.
- `panic(...)` can be an operand of `and`, `or`, `not`, arithmetic, comparison
  and `in`, a condition, and an index.
- `geno constrain` no longer reports a mismatched `end` for a `for` loop in or
  after an `impl` block.
- Printing or comparing a value of a type that holds itself at ever larger
  arguments no longer stops JavaScript compilation with a recursion error.
- Checking a `match` on a wide tuple no longer takes exponential time when an
  arm covers every remaining case.
- A local variable named like a function, builtin or trait method no longer
  crashes compiled code that calls that function in the local's own
  initializer, before the local, or in a parameter default, as in `let sum =
  xs.sum()` or `let area = area(3)`. Compiled Python raised `UnboundLocalError`
  or `TypeError`, and JavaScript a `ReferenceError`.
- A method call no longer picks, or is blocked by, a local variable of the
  method's name: `x.size()` calls the function or trait method `size` whatever
  a local `size` holds, as the specification says.
- An `ensures` clause can call a function whose name the function's body also
  gives to a local. The interpreter called the local's value.
- A trait method call runs the implementation of the trait it was checked with.
  When a type implemented two traits with a method of the same name, a call
  through `T: B` could run trait `A`'s method.
- The interpreter calls a parameter or local that has a trait method's name
  instead of the trait method, and reads named arguments of a trait method by
  the parameter names of the trait's signature, not of an implementation.
- Modules of a project can each declare a private trait, type or implementation
  of the same name. Calls could run another module's implementation or fail
  with `Undefined variable`, and the compiled JavaScript did not load.
- A type may share its name with another type's constructor. Compiled Python
  replaced the constructor (`TypeError` when it was called), and trait methods
  implemented for such a type were not found.
- `await` works in the arguments of a pipeline stage, as in `3 |> h(_, await
  g(2))`. Compiled Python and JavaScript did not load.
- Compiled JavaScript accepts `await` in the element or condition of a list
  comprehension, in a `with` update, and in the list or map given to
  `list_group_by` or `map_map_values`. The output was a syntax error.
- An `Int` is widened wherever its type becomes `Float`: comprehension and
  `for` variables declared `Float`, the result of a function used as `(Int) ->
  Float`, the contents of a generic type (`W[Int]` as `W[Float]`), an awaited
  `Async[Float]`, an error returned by `?`, constructor fields, `with` updates,
  tuples, the inputs of an `example`, and an implementation's `Int` result for
  a trait method declared `Float`. The interpreter could divide such values as
  integers, and compiled Python printed `3` for `3.0`.
- Compiled Python passes a `Float` to a function that takes one when the
  function is a callback or a pipeline stage: `[1, 2].map(show)` and `5 |>
  show(_)` printed `1` for `1.0`.
- `clamp` with `Int` and `Float` arguments returns a `Float` in the interpreter
  and compiled Python, as in JavaScript.
- A pipeline stage can call a trait method and leave out arguments that have
  defaults, as the call it stands for can. Both were type errors.
- Compiled Python no longer fails with a name error, or takes the wrong arm,
  when a pattern names a constructor that is not in unqualified scope, such as
  a value from `import Shapes as S` or `import Shapes (mk)`. A pattern's
  constructor is looked up in the type of the matched value on every backend,
  also when an import renamed another constructor to the same name.
- The type checker no longer crashes with a `KeyError` when a re-exported or
  selectively imported constructor belongs to a type whose name a local type
  also uses.
- A program's own type now wins over an imported type alias of the same name.
  The alias used to replace the type in annotations and constructor fields.
- A module's own function or type now wins over a re-exported one of the same
  name wherever the `export import` is written. The interpreter could call the
  re-exported function where compiled programs called the module's own.
- A trait can again be implemented for a generic type whose first method
  parameter names an instance of it, such as `func d(b: Box[Int])` in `impl D
  for Box`.
- `panic(...)` can also be the condition of an `if` expression, the expression
  of an `assert`, and the argument of `length` and `sort`.
- A block lambda that uses `?` and then only panics fits the result type its
  context expects.
- A module name used as a value (`print(Math)`, `let m = Math`, `f"{Math}"`) is
  a type error that names a function to use instead; it passed the checker and
  printed an internal Python object. A constructor with the same name as its
  module now means the constructor on every backend.
- A module that defines its own trait can call an imported generic function
  whose bound is another module's trait of the same name. It was rejected with
  E323.
- A call of an imported generic function with a trait bound is checked against
  that trait: a type without it, or with another trait of the same name whose
  methods have other types, is rejected (E323). Such a call used to pass the
  check and then fail, or return a value of the wrong type.
- An `impl` for a built-in type or a type alias says that it needs a type
  declared with constructors, instead of calling `Int` an unknown type.
- A list or map literal that holds a generic function beside one with a known
  type takes the known type whichever comes first.
  `[same, fn(x: Float) -> x / 2]` needed an annotation, and one used at once
  accepted an argument of any type.
- An installed package now always gets the modules it imports from itself, its
  own dependencies or the standard library. A module of the application with
  the same name, such as `Math.geno`, could replace that import and change the
  package's results. A package that needs a module only the application has is
  now an error.
- In a project without `entrypoint` in `geno.toml`, the `main` that `geno run`
  would start must take no parameters. `geno check` accepted one with
  parameters, and `geno run` then ended with Python's `TypeError`. A `main`
  with parameters is still allowed in a module that another module of the
  project imports.
- A pipeline stage accepts what the call it stands for accepts:
  `[1.5] |> sum()`, `m |> length`, `result |> unwrap_or(0)`, `"abc" |> reverse`
  and `5 |> range` were type errors although `sum([1.5])` and the rest are
  valid. `x |> json_decode` in a lambda takes its type from the context, as the
  call does. As in a call, a stage now rejects a `Set` element or `MutableMap`
  key that cannot be hashed.
- The effects of a function that one pipeline stage returns and the next one
  calls are charged to the function around the pipeline, which could hide `io`
  from its declared effects.
- A `match` on a list is exhaustive when its element patterns cover every case,
  as in `| [] -> ...` and `| [(key, value), ...rest] -> ...`. The checker asked
  for a default arm unless each element was a plain name or `_`.
- A generic function can call the methods of its bound before any type
  implements the trait: `func total[T: Priced](x: T)` in a library without an
  `impl` was rejected with "Undefined function: price_of".
- `http_route` accepts a handler with any effects. A handler that printed, read
  a file or kept state was rejected with "expected ... with http, got ... with
  http, io", although the server ran it. A function other than `main` that
  registers a handler declares the handler's effects, as with `fs_each_line`.
- An error in the value of `let (a, b) = ...` or in a pattern is reported once.
  Each later use of the names was "Undefined variable" as well, and
  `geno check --fix` could rename a correct variable to another one.
- An undefined function or unknown method is reported once. Its result also
  caused errors about a type `Any`, which Geno does not have, such as "If
  condition must be Bool, got Any".
- Type errors, hovers and signatures show `_` for a type that nothing has
  decided yet, as in "got Either[_, Int]". Many showed an internal name such as
  `__fresh_L_3`.
- A mismatch between two types of one name says which module each comes from:
  "expected Item of module 'Eu', got Item of module 'Us'". It said "expected
  Item, got Item".
- Implementing a trait that uses `Self` for a generic type gives one error,
  which shows the generic function to write instead. Two errors contradicted
  each other: one asked for a type argument, the other refused it.
- The error for a name that two imports give advises only what works. For
  `import A (f)` and `import B (f)` it said to write `A.f`, which that import
  does not make available; it now shows `import B (f as other_name)`.
- A call to an imported generic function such as `total[T: Priced]` has the
  effects of the trait methods it runs for the type you pass, and the error
  names the method. A function declared `with clock` could print through such a
  call without any error. Types whose methods are pure are not affected, and
  `geno check --fix` adds the missing effect.
- A function value (a parameter, local, field, call result or lambda) with
  three or more parameters can be called with positional arguments. Such a call
  was rejected both with and without argument names.
- A program's own function or trait method named like a builtin, such as
  `length`, hides that builtin only for the values it accepts, as the
  specification says, so `"abc".length()`, `length("abc")` and
  `"abc" |> length` still call the builtin. All three were rejected.
  `m.length()` on a map calls the program's own `length` if it accepts the map;
  it gave the map's size.
- A call that means a builtin's method can name its arguments, as in
  `take(xs, count: 2)` or `text |> replace(old: "-", new: "+")`, also when the
  program has its own function of that name.
- Matching a `json_decode` without a type, or a `None` bound by `let`, against
  a list, tuple, constructor or literal pattern gives only the error that asks
  for the type. Each pattern added an error of its own.

#### Syntax, fixes and formatter

- `geno check --fix` no longer renames correct `end` lines after a forgotten
  one. When the indentation shows that a block has no `end`, the error names
  the block and its line, and the fix adds the missing `end if`, `end for` and
  so on. There is no fix when the layout leaves two readings.
- The `a..=b` fix keeps the bound's grouping: `0..=mask & 3` becomes `range(0,
  (mask & 3) + 1)` instead of `range(0, mask & 3 + 1)`, which counted to a
  different number. `0..n step 2` gets no fix.
- A variable or function named `case`, `elif`, `elsif` or `elseif` can start a
  statement again (`case += 1`, `case |> print`). `--fix` used to turn such a
  line into a syntax error. The `case` fix also covers tuple patterns and
  Python's `case 1:`, and the `elif` fix covers `elif (c) then`.
- Braced blocks convert when `else` or its `{` is on a line of its own, and
  comments between `}`, `else` and `{` are kept.
- The `raise` fix puts the whole message inside `panic(...)`, so `raise
  "negative: " + to_string(x)` checks. It is offered only for a string or
  strings joined with `+`.
- The fix for a missing `then`, `do` or `with` goes right after the last token.
  It was written inside a block comment or a multi-line string, once per round.
- The `&&`, `||` and `!` fixes read the code around them: `a == !b` becomes `a
  == (not b)`, `a&&b` becomes `a and b` (it became `aandb`), `|| x` where a
  value is expected becomes `fn() -> x`, and `println!(x)` drops the `!`.
- The missing-parentheses fix keeps a signed exponent: `print 1e-5` becomes
  `print(1e-5)`.
- `from Math import sqrt as root` is fixed to `import Math (sqrt as root)`, not
  `import Math (sqrt, as, root)`, and is reported once.
- The `;` fix starts a new line when a statement follows on the same line (`let
  a = 1; let b = 2`). There is no fix before `(`, `[` or `-`, where removing
  the `;` joined the two statements: `x; -1` became `x - 1`.
- Two statements such as `f(x)? f(x)?` in a one-line lambda are accepted again;
  they were reported as a `? :` ternary.
- "Name the arguments" and "Add 'return'" insert before the whole expression.
  When it began with `-`, `~`, `not`, `(` or was an f-string, `geno check
  --fix` wrote inside it (`mk(-x: 1, ...)`, `freturn("n {k}")`) and left a file
  that did not parse. The fixes for `P { name: f"..." }` and `{ p with name =
  f"..." }` no longer drop the `f`.
- `geno check --fix` converts `if s == Done {` followed by an assignment, as it
  does `if x > 0 {`. It read the block as record fields, wrote `Done(count: 1)`
  into the condition and lost the statement. `None {`, `while`, `for` and
  `match` are fixed too.
- The fix for `i++` is `i += 1`. It was `i+`, which took the next line as its
  right operand, so the program could check and never increment. `"a" ++ "b"`
  still becomes `"a" + "b"`; `++` anywhere else is an error without a fix.
- An undefined name such as `path` or `list` is no longer rewritten to a
  standard module (`Path`, plus `import Path`), which made a broken program
  check. The fix is offered only for a function of that module, as in
  `math.sqrt(x)`, and "add 'import String'" only when the name is written
  before a `.`.
- The fix for `f'v {m["a"]}'` and for a backtick template copies the
  expressions it interpolates; it escaped the quotes inside them. A `{` that is
  text in the original stays text: `` `{name} is ${name}` `` becomes
  `f"{"{"}name} is {name}"`. A template that cannot be converted for certain
  has no fix. The fix for a foreign operator or quote inside an f-string's
  interpolation is now offered too.
- A misspelled shorthand argument is fixed after its label: `area(width:)` with
  a local `widths` becomes `area(width: widths)`. It became `area(widths:)`, an
  unknown parameter.
- W302 no longer warns about a comment after a type, an import, a signature, an
  annotation or an example, where its fix gave a syntax error or changed the
  example.
- W301 offers no fix for a triple-quoted string or when another `{` in the
  string may be text, where adding `f` gave a syntax error.
- A W300, W301 or W303 warning in the body of an or-pattern arm (`| A(n) | B(n)
  -> ...`) is reported once instead of once per alternative.
- "'max' is a method: call it with ()" is no longer suggested for a pipeline
  stage or for a receiver whose type is unknown. `5 |> Math.max(9)` without the
  import became `Math.max()(9)`; it now only gains `import Math`.
- `geno fmt` tells code from comments and strings on every line. A `/*` inside
  a `//` comment stripped the indentation of the rest of the file, code after
  an inline `/* */` comment was ignored, a later comment's `*/` could become `*
  /`, and a continuation line holding only a string lost its indentation to the
  line below it. All of these now keep the documented layout.
- `geno fmt` keeps the layout of text inside a block comment. Every line of a
  comment was moved to the comment's own indentation; the lines now move
  together with the first one.
- `geno fmt` keeps the indentation of the variants after one whose fields span
  lines, of variants after an `@json(...)` written on the line of `type`, of a
  match arm whose pattern spans lines, and of the code after a lambda whose
  `do` starts a line. A comment before a variant written `|Name` is laid out in
  one run instead of two, and an f-string interpolation over several lines is
  kept as written.
- `geno fmt` and `geno check --fix` no longer end in a Python traceback on a
  very long operator chain. `fmt` formats the file and `check --fix` reports
  the nesting as `geno check` does.
- `geno fmt`, `geno check --fix`, `geno migrate` and the MCP tools `geno_fmt`
  and `geno_fix` keep a file's CRLF line endings. Any change used to convert
  the whole file to LF. A file that mixes both gets the one most of its lines
  have.
- `geno migrate` puts only the thrown message into `panic(...)`. It wrapped
  everything to the end of the line, so `if x < 0 then throw "neg" end if` and
  a message continued on the next line became syntax errors. A message it
  cannot read is reported for a manual rewrite.
- `geno migrate` rewrites calls inside f-string interpolations, and reports the
  ones it cannot rewrite. It skipped them without a word.
- The interpreter accepts `sort(list: xs)`. It failed with "Cannot call
  non-function: object" when the optional comparator was left out of a call
  with named arguments; compiled programs were right.
- A source file that is not UTF-8 is reported by name in every command, as
  `Error: cannot read File.geno: ...`. `geno check` and `geno run` printed a
  "Manifest Error" that did not say which file was at fault.
- An import whose name is too long for the file system is reported as a module
  that was not found, instead of ending `geno check` and `geno.fix` in an
  `OSError`.
- The `elif` fix also covers `elif let Some(x) = o then` (and `elsif`,
  `elseif`), which becomes `else if let Some(x) = o then`.
- `i--` at the end of a line that causes an error is reported where it is
  written, with the fix `i -= 1` when it is a statement of its own. The error
  was about the next line, such as "Cannot negate type Unit". `a - -b` and
  `a--b` mean what they did.
- `geno check --fix` corrects a misspelled type in `impl Trait for Type` where
  it is written. It used to overwrite the `self` of the first method.
- A function type with effects can stand anywhere in a parameter list, field
  list, tuple type or type argument:
  `Handler(run: (Int) -> Unit with io, name: String)`. The comma after
  `with io` was read as part of the effects, so the next field was a parse
  error. `with io, clock` still names two effects.
- A pipeline stage takes named arguments, as a call does:
  `3 |> scaled(factor: 7)` and `3 |> scaled(factor: 7, x: _)`. They were a
  parse error.
- `assert` works inside a loop, `if` or `match` of a `test` block, on every
  backend. It was refused there with "'assert' is only allowed in a test
  block".
- `geno fmt` keeps the indentation of an `if` expression inside parentheses or
  brackets, and of the lines after it. It moved `end if` to the first column
  and the rest of the block out of place.
- `geno fmt` indents a line that starts with an operator as a continuation of
  the line before it. `return a` followed by `- b` was printed as if `-b` were
  a statement of its own.
- A constructor used as a function value, as in `xs.map(Some)`, is explained,
  with the lambda to write instead. The error was "Unknown constructor: Some.
  Did you mean 'None'?", and `geno check --fix` could replace the correct name.
- `geno check --fix` no longer rewrites `ages |> get("ann")` on a Map to
  `ages |> unwrap("ann")`. The message names the method and the function the
  value has, `ages.get(...)` and `map_get`.
- The error for a type parameter named like a type suggests a name that is
  free. For a type `T` it suggested `T`.
- An f-string with a doubled brace, Python's escape, is told how Geno writes a
  literal one: as the interpolated string `{"{"}`.
- The error for a record field that a backend cannot represent, such as `from`
  in Python or `constructor` in JavaScript, names the file, line, type and
  field, and says to rename the field and keep its JSON name with
  `@json(name: ...)`. It gave only the field's name.
- Every `case` arm of a match expression gets the error that names Geno's form,
  and `geno check --fix` converts them all. Only the first arm was converted,
  and the next was reported as "Expected 'end'".

#### Compilers and runtimes

- The interpreter (`geno test`, examples, the REPL, `--unsafe` and the embedding
  API) no longer walks a whole collection at every call that is given or returns
  one. It checks a value against the collection and integer limits when it is
  made or grown, and walks only what a host or a parsing builtin hands in, so
  `xs.length()`, `k in seen` or `m.get(k)` in a loop no longer cost the
  collection's size. A value over a limit is reported where it is made, which can
  be earlier than the call it was passed to.
- In compiled Python and JavaScript a list or tuple literal, a comprehension, an
  index write and each step of `map` and `fold` check only the size of the new
  value, not again everything it holds. `return (tokens, i + 1)` in a loop, or
  building a list with `fold`, no longer costs the size of the whole value at
  each step. `add`, `subtract` and `multiply` now enforce the integer limit in
  compiled Python wherever they are called; a result was only checked once it
  was put in a list or a tuple. So do `zip`, `m.entries()`, `list_group_by`
  and `split_once` for the pairs they make, on both, under a limit of one.
- One field assignment in a program no longer makes its other bindings, arguments
  and stores copy everything they hold. On every backend a write copies only the
  parts on its path, and the record that a `var` holds is copied, one level deep,
  where something else keeps it. A loop that changes a field of a record and
  appends the record to a list, or a store that is passed on and updated, costs
  the same per step whatever the size of the list. A program that writes through
  a call result (`xs.head().x = 1`) still copies every binding.
- Compiled Python and JavaScript also add in place for `xs = xs + [e]`,
  `xs += [e]`, `xs = concat(xs, ys)` and `m = m.insert(k, v)`, where only
  `append` did, so building a list or a map in a loop no longer copies it at each
  step. Reading the collection on the way no longer stops this: `m.get(k)`,
  `contains(xs, e)`, printing or comparing it, and an early `return xs`.
- The interpreter no longer copies a whole value at each `let`, `var`,
  assignment, destructuring and stored field, as the compiled backends did not.
  Values that an embedding host passes in or is given are still separate from
  the program's.
- A literal, a constructor call or a `with` update keeps the record that a `var`
  held when it was evaluated. `[p, f()]` showed the change if `f` wrote `p.x`,
  and so did a loop, a pattern variable or a function over `[p]` when `p.x` was
  written while it ran. So does an operand: `p == P(f())`, `xs[f()]` and
  `xs[0:f()]` read what the variable held before the call, and on JavaScript
  `xs + [f()]` does too, where it joined the changed list.
- A field write no longer gets lost when evaluating its value or an index writes
  the same record: with a `take` that changes `s.items[0].stock`,
  `s.items[0].count = take()` left `count` as it was on every backend.
- The interpreter compares every record of two lists, maps or tuples. It could
  report values as equal when they differed only in a later record, so `geno
  test` and example verification accepted wrong results.
- In the interpreter, a closure created in a nested block keeps the outer
  variable it uses when the block later declares another variable of that name.
  It read the later one, unlike compiled Python and JavaScript.
- Compiled Python keeps the variables of `match` arms, `if let` expressions and
  tuple comprehensions inside lambdas. A lambda there could read another
  variable of the same name or fail with a `NameError` or a `SyntaxError`.
- Compiled Python runs a comprehension whose variable shadows an outer name
  that a lambda beside it uses. It failed on Python 3.12 and later.
- Compiled Python accepts a call such as `append(...)` as an element of a
  `List[Float]` literal or a `Map` value. It emitted a `SyntaxError`.
- Record fields and imported functions may be named `format`, `format_map`,
  `f_code` and similar. They passed `geno check` and failed at run time in
  compiled Python.
- Compiled Python runs long operator chains such as `a + b + ...`. From about
  70 `Int` terms it failed with "too many nested parentheses".
- In compiled JavaScript, a record appended to a list with `append` was the
  same object as the original, so a later change to one showed in the other. It
  is now a copy, as on the other backends.
- Compiled JavaScript prints, stringifies and writes as JSON every value by its
  static type. A tuple passed through a type parameter printed as a list; a
  whole `Float` lost its `.0` when it was deep inside a recursive type, passed
  to `to_string`, `print` or `json_to_string` used as a value or a pipeline
  stage, or written as JSON from a recursive type.
- `json_to_string` writes a `Map` key that is a tuple, list, record or `()` as
  its Geno text on every backend, for example `{"(1, \"a\")":2}`. The
  interpreter and compiled Python used Python's notation, and compiled
  JavaScript a third one.
- A function value is written `<function>` on every backend. The interpreter
  wrote its name, compiled Python a memory address and compiled JavaScript its
  generated source code.
- Compiled JavaScript accepts `null`, `exports`, `__filename`, `__dirname`,
  `window`, `Infinity` and `XMLHttpRequest` as names of functions, constants,
  parameters or constructors. Some of these made the output fail to load.
- A single-file HTML page can define names that the page itself owns, such as
  `top` and `location`. The browser used to refuse the script.
- The `.d.ts` file that `geno compile --target js` writes now type-checks and
  describes the emitted functions: it declares type parameters and aliases,
  names each type once, marks parameters with a default as optional, and gives
  an async function a `Promise` result.
- `add`, `subtract`, `multiply` and `divide` compute `Float` operands as
  `Float` in compiled JavaScript, whether they are called, piped into or passed
  as functions. Large whole-number Floats such as `add(1.0e16, 1.0)` failed
  with "exceeds JavaScript safe integer range", and `multiply(-3.0, 0.0)` lost
  its sign.
- `x |> divide(y)`, `divide` with named arguments and a generic function that
  passes `divide` to `fold` compile to JavaScript. They were refused with
  "First-class divide requires a concrete Int or Float function type".
- A `Set` in compiled JavaScript keeps `inf`, `-inf` and `nan` as different
  elements, alone or inside another value. It treated them as one, so
  `set_size` and `set_contains` were wrong. Of two equal elements it now keeps
  the first, as the other backends do.
- `fs_read_text` returns `Err` for a file that is not valid UTF-8 in compiled
  JavaScript too. It replaced the invalid bytes with U+FFFD, so a program that
  wrote the text back damaged the file.
- `csv_parse` and `csv_parse_with_headers` take linear time in the length of a
  field in compiled JavaScript. A field of 40,000 characters took over ten
  seconds.
- Compiled JavaScript finds a `Map` or `MutableMap` key without comparing it
  with every other key. Each new or missing key cost a walk over the whole
  map, and `m.insert(k, v)` cost one walk per entry, so a loop that inserted
  2,000 keys took 12 seconds. Tuple, record and constructor keys are found the
  same way; only a key that holds a `nan` is still compared with each one.
- Strings in compiled JavaScript cost what an operation touches, not their
  whole length. `s[i]`, `s.length()`, slices, `substring`, `+`, `+=`, f-strings
  and comparisons each copied the whole text, so a loop over the characters of
  a 30,000-character string took 5 seconds. Positions still count code
  points. An f-string over the collection limit reports its real size, as on
  the other backends.
- `Int` arithmetic in compiled JavaScript no longer converts each operand to a
  `BigInt` and back when the operands and the result are safe integers, and an
  `Int` literal is no longer walked like a collection: `fib(32)` takes 0.1
  seconds instead of 1.1. An overflow is still an error.
- Compiled JavaScript, ES modules and browser builds carry only the runtime
  functions that the program uses. Nearly the whole runtime was kept, so a
  `main` that returns 1 compiled to 268 KB; it is now 31 KB, and 9 KB
  compressed. A page whose program reads no keys no longer stops the browser
  from handling them. Code appended to a compiled file by hand can use a
  runtime function only if the program uses it too.
- `json_stringify` writes a key that occurs twice in a `JsonObject` once in
  compiled JavaScript, with the last value, as the other backends do.
- JSON text escapes U+007F as `\u007f` in compiled JavaScript, as the other
  backends do.
- `regex_find_all` and `regex_replace` find the same matches in compiled
  JavaScript as elsewhere for a lazy pattern that can match empty text, such as
  `a??`. The non-empty matches were missed.
- A regex class such as `[[a]` or `[a&&b]` no longer writes a Python
  `FutureWarning` to stderr.
- `nan` sorts after every other number on every backend. The position used to
  depend on the order of the list, and on the backend.
- `math_min`, `math_max`, `math_clamp` and `clamp` give the same result in
  compiled JavaScript as elsewhere for `nan` and `-0.0`. `math_sin` and
  `math_cos` of an infinity stop with "argument must be finite" on every
  backend; JavaScript returned `nan`.
- `Float ** Float` with an infinite or `nan` operand gives the IEEE result in
  compiled JavaScript. It stopped with an error such as "Exponentiation result
  too large".
- The `Err` text of `json_parse`, and of `json_decode` for text that is not
  JSON, is the same on every backend and Python version. JavaScript used its
  own wording and counted positions in UTF-16 units.
- Runtime errors show a Map key or an `Err` payload as `print` shows it on
  every backend, as in `Key not found: P(x: 3.0)`. JavaScript wrote `[object
  Object]` for a record and `2` for `2.0`, and the interpreter and compiled
  Python wrote `True` for `true`.
- `toml_parse` returns `Err` for TOML dates and times, `nan`, `inf` and very
  deep nesting. Dates stopped the program on the interpreter and in compiled
  Python, and `nan` and `inf` did in compiled Python.
- `csv_parse` and `csv_parse_with_headers` accept a field of any length up to
  the collection limit on the interpreter and in compiled Python, which stopped
  at 131,072 characters, a limit of Python's `csv` module.
- `clock_format` and `datetime_format` give the same date on every backend:
  fractions of a second are dropped, and a timestamp that is not finite or lies
  after the year 9999 is a runtime error. Compiled Python could hang on one and
  JavaScript returned text such as `0NaN`.
- `clock_parse` and `datetime_parse` return `None` for text with a trailing
  newline or non-ASCII digits on every backend. A format that repeats a
  directive (`"%Y %Y"`) is a runtime error naming it; it was a Python regex
  error on the interpreter and in compiled Python, and `None` in JavaScript.
- `float_sum` and `xs.sum()` on a `List[Float]` add from left to right on every
  backend. The Python backends gave a different result from Python 3.12 on,
  `0.6` instead of `0.6000000000000001` for `[0.1, 0.2, 0.3]`.
- `json_to_string(())` is `null` on the interpreter too, which wrote `[]`.
- `datetime_elapsed` is exact for large timestamps on the interpreter and in
  compiled Python; compiled Python rejected results outside JavaScript's
  integer range.
- `cli_args()` under `geno run` returns everything after the first `--`, as the
  compiled targets do. A second `--` in the program's own arguments dropped it
  and everything before it.
- `print` and `bytes_from_utf8` of a String holding an unpaired surrogate are a
  located runtime error naming the code point on every backend. The Python
  backends stopped with a `UnicodeEncodeError`, which `geno run --unsafe`
  called a `Manifest Error`, and JavaScript wrote U+FFFD. A quoted String
  (`print([s])`) shows it as an escape, as JavaScript did, and `http_post`
  returns `Err` for such a body on the Python backends.
- `geno run` reports output its terminal's encoding cannot represent as `Error:
  cannot write the program's output`, not as a `Manifest Error`.
- `fs_write_text` returns `Err` in compiled JavaScript for text that UTF-8
  cannot encode, as on the other backends. It wrote U+FFFD and returned `Ok`.
- `fs_list_dir` returns `Err` and `fs_exists` returns `false` for a path that
  no file can have, such as one with a NUL character. They stopped the program
  on the interpreter and in compiled Python.
- `Url.parse_url` returns `Err` for a host with a character RFC 3986 does not
  allow in one (`http://h:80:90`, `http://::1/`, a space), for an empty
  bracketed host and for a very long port, which stopped the program. An empty
  port (`http://host:`) is accepted as no port. A URL with user information
  (`http://user@host/`) is an `Err` that says so; the name used to become part
  of the host.
- `nan` equals nothing at any depth, on every backend: `[nan] == [nan]`,
  `contains([nan], nan)` and the like are `false`. Compiled Python, `contains`
  on the interpreter and `xs == xs` in JavaScript answered `true` when both
  sides held the same object.
- Comparing, hashing or printing a value nested too deeply for the interpreter
  is a located recursion limit error. `==` reported it as "expression nesting
  is too deep", with no location, and builtins also printed a Python traceback.
- Compiled code binds each imported name to the definition the checker
  resolved. In `geno run` and in Python and JavaScript output, a module's
  private functions and constructors counted as exports, so they could replace
  or drop another module's public name, a re-export or a builtin: a program
  that passed the check called the wrong function or stopped with a
  `NameError`.
- An import alias belongs to the module that declares it. In compiled code
  `import B as C` stayed in force in later modules, so named arguments of a
  call through a real module `C` could be passed in the wrong order.
- A constructor imported both directly and through a module that re-exports it
  works in compiled code, which failed with a `NameError`.
- Compiled JavaScript keeps types with the same name in different modules
  apart. A value could print with the other type's field names, print `1.0` as
  `1`, or crash.
- Compiled JavaScript keeps the `Float` versions of generic functions with the
  same name in different modules apart. The program did not load, or called the
  other module's function.
- `geno compile --target js --esm` works for a project with several modules.
  The output failed to load; it now exports the entry module's definitions and
  re-exports.
- A function imported both directly and through a module that re-exports it is
  no longer reported as ambiguous.
- An `Int` assigned to a `Float` place is stored as a `Float`: `a[0] = i` on an
  `Array[Float]` or `Vec[Float]`, a key or value of a `MutableMap`, and
  `order.total = i`. The interpreter divided such a value as an integer, and
  compiled Python printed `7` for `7.0`.
- In compiled Python, a lambda made in a `match` arm, an `if` branch or another
  block keeps that block's variables. It read a variable of the same name that
  a later block or the rest of the function declared.
- An `Int` too large for a `Float` is a located runtime error wherever it is
  used as a `Float`. On the interpreter, `let x: Float = 10 ** 400` stopped
  `geno run --unsafe` and the embedding API with a Python traceback.
- Comparing two equal records or enum values with `==` is fast again on the
  compiled backends when their type holds no `Float`.
- JavaScript: a generic function called with tuples or Floats that contain
  different other types, such as `(1, "a")` and then `(1, [2])` in one place,
  no longer stops with a `TypeError` or shows a value by the wrong type.
- Compiled JavaScript keeps `Float` values apart from `Int` in a function that
  a generic call returns and that is called at once, as in
  `id(to_string)(4.0)`, or that is taken out of a list, record or tuple, or
  piped into a call. It printed `4` for `4.0`, and a generic `x / 2` divided
  `5.0` as an integer. Such a call now also checks the bounds of the type
  parameters (E323), and a generic function can be piped by name (`show |> f`).
- The `.d.ts` file of a project declares the types that its signatures take
  from other modules, which were `unknown`, and what the entry module
  re-exports, which was missing.
- A long `else if` chain runs in `geno run` and in compiled Python. From about
  99 branches it passed `geno check` and then failed with `too many levels of
  indentation`.
- `fs_write_text` emptied the file when its text could not be encoded as UTF-8
  (an unpaired surrogate), although it returned `Err`. The file now keeps its
  contents on every backend, and a new file is not created.
- The HTTP builtins on the Python backends returned an interim answer such as
  `103 Early Hints` as the response, with an empty body. They now skip `1xx`
  answers other than `101` and return the final response, as Node does. More
  than 100 interim answers to one request is an `Err` on every backend.
- Under Node, `http_request` sends a header value such as `café` as Latin-1
  also when the request has a body, as the other backends do. It was sent as
  UTF-8.
- JavaScript: converting `nan` or an infinity to an `Int` gives the same reason
  as the other backends, and `bytes_from_hex` counts an emoji as one character.
- An `await` in the function of a pipeline stage, as in `x |> (await f())`,
  works in `geno run` and in compiled programs. It passed the check and then
  failed with a `SyntaxError`.
- Python code can import a compiled project and call the functions and
  constructors of its entry module, as it can with a single-file build.
  `kit.root(4.0)` was an `AttributeError` when `kit.py` came from a program
  with imports.
- Stack traces, contract messages, diagnostics and `.d.ts` files show a
  package's private module under its own name (`Deep.need`) instead of an
  internal one such as `GenoDep65_72_72_2D_6B_69_74__44_65_65_70.need`.
- A regular expression that Geno refuses gets the same error on every backend.
  It names the construct and the reason, such as
  `'-' after '[0-9]+' is not supported, because matching could take too long`,
  or the malformed part and how to write the character itself. The message was
  "adjacent repeated atoms are not supported for safety" or the text of the
  Python or JavaScript engine. The accepted patterns are listed in the
  specification and in the
  [capability reference](docs/reference/capabilities.md).
- Compiled JavaScript no longer refuses `\\k<x>` in a regular expression, which
  the other backends accept.
- A compiled program ends quietly when the reader of its output leaves
  (`python3 app.py | head`, `node app.js | head`), and reports output it cannot
  write, for example to a full disk, with one line and status 1. Python printed
  a traceback; Node ran on and ended with status 0.
- A compiled Python program writes its output before it sleeps, sends an HTTP
  request, runs a process, reads stdin or answers a request, and the
  `Listening on` line of `http_listen` appears at once in a log file or pipe.
  All of it could stay in a buffer until the program ended, or be lost when it
  was stopped.
- A compiled Python program no longer prints Python's
  `coroutine ... was never awaited` warning for an `Async` value the program
  does not await, which is legal in Geno.
- An `Async` value that awaits itself is a runtime error,
  `An Async value cannot await itself`. The interpreter ran it until the
  recursion limit and compiled Python hung. On Node, a program whose `main` can
  no longer finish says so and exits 1; it ended with status 0.
- `async extern` functions of one interpreter run share one event loop, as in
  compiled Python: a host task or connection opened in one `await` is still
  there in the next. A host function that raises `asyncio.CancelledError` gives
  `Err` or a panic instead of a Python traceback.
- The HTTP client treats headers alike on every backend. Compiled Node sends
  two `Cookie` or `Host` pairs as given (it joined the first and refused the
  second) and keeps the `?` of an empty query. The interpreter and compiled
  Python trim blanks around header values, decode a body with
  `Transfer-Encoding: gzip, chunked`, accept a `101`, `204` or `304` with
  `Transfer-Encoding: chunked`, and follow a redirect to `?`.
- In `geno run` and compiled Python, an HTTP response with a malformed header
  line, a control character in a header line, a bare carriage return anywhere
  in its head, a head cut off by the end of the connection, or a
  `Content-Length` that is not a number or is given twice with different values
  is `Err`, as on Node. The headers after such a line were lost, and a
  truncated body could be returned as `Ok`.
- An HTTP request that times out on Node returns `Err("timed out")`, as on the
  other backends. The text named Geno's internal child process,
  `spawnSync .../node ETIMEDOUT`.
- A local, parameter or project function named `concat`, `contains` or `length`
  no longer breaks `+` on lists, `in` or Int arithmetic with `length`. Programs
  failed with "'int' object is not callable" in `geno run` and compiled Python
  or "is not a function" in JavaScript.
- An `Async` value that is printed or converted to text is written `<async>` on
  every backend, also inside collections, records and `json_to_string`. It was
  `[object Promise]`, `inf`, `()` or `{}` in compiled JavaScript, a Python
  object with its address in compiled Python and `geno run`, and `<async NAME>`
  with `--unsafe`.
- A typed hole stops compiled JavaScript where it is evaluated, as spec 7.17
  says and the other backends do. `let x: Int = ?todo: Int` was `null` there and
  the program went on. The message is the same on every backend, `Typed hole
  '?todo' has not been filled`, and the report points at the hole.
- An `async` function used by name as a value gives `Async` values that can be
  awaited more than once in `geno run` and compiled Python, as a direct call
  does: `let rs = [1].map(load)` failed at the second `await rs[0]` with "cannot
  reuse already awaited coroutine", and `print(rs)` showed a Python coroutine
  instead of `<async>`. The same holds for a function that is stored, returned,
  imported or re-exported, and for an `Async` passed on inside a pipeline.
- Long `if` and `match` expressions run in `geno run` and compiled Python. Over
  65 `else if` branches or about 195 `match` alternatives passed `geno check`
  and then stopped with Python's "too many nested parentheses". Compiled
  JavaScript no longer fails to load a `match` expression with thousands of
  arms either.
- The number of `else if` branches is no longer limited, in statements and
  expressions: every pass walks the chain in a loop. A chain of 200 statements
  or 125 expressions was "expression nesting is too deep to process".
- **A deeply nested value no longer runs out of stack.** Writing (`print`,
  `to_string`, an f-string), comparing, sorting, hashing (a `Map` key, a
  `Set`), copying and JSON-encoding a linked value recursed once or more per
  node, so a chain of a few thousand nodes failed with the host's recursion
  error, on a different size on each backend. These now work at 100,000 nodes
  on the interpreter, compiled Python and JavaScript, as does returning such
  a value from `main` and `geno run --json`. The limits on collection, text
  and output size and the nesting limit of `json_encode` are unchanged. `==`
  on a collection that contains itself ends, and the interpreter writes a
  `MutableMap` that contains itself as the compiled backends do.
- **Endless recursion has one message in compiled programs.** Compiled Python,
  `geno run` and Node report `Maximum recursion depth exceeded. Check for
  infinite recursion.` where they showed the host's text (`maximum recursion
  depth exceeded`, `RangeError: Maximum call stack size exceeded`); `geno test
  --backend python` and `--backend js` do too.
- **Compiled programs read their command line with more care.** `--cap=print`
  and blanks in a list (`--cap 'clock, print'`) work in compiled Python as in
  `geno run`, and in compiled JavaScript too. An unknown capability name or a
  `--cap` without one stops the program with status 2; it was ignored, and the
  program failed later at the builtin that needed it
  ([compatibility](docs/operations/compatibility-policy.md)). An unknown option,
  or an argument given without the `--` that comes before the program's own, is
  still ignored, but a warning on stderr names it. `--cap -- --cap fs` no longer
  reads a grant from the program's arguments.
- Compiled JavaScript computes `**` on Floats (and on an Int with a negative
  exponent) itself and rounds once, so `10.0 ** -4` prints `0.0001`, as in
  Python, and not `0.00009999999999999999`. The engine's own `**` gave another
  last digit than Python for about one power in sixteen; about one in 1,500 is
  left, where the C library that Python uses does not return the nearest Float.
  Only a program that raises Floats to a power carries the code.
- When a limit on the size of text stops `to_string` in compiled JavaScript, the
  message starts with `to_string: `, as on the other backends.

#### Examples, tests and documentation

- The interpreter awaits the call of an `example` on an `async` function, as
  compiled Python and JavaScript do. `geno test`, `geno run` and the embedding
  API compared the un-awaited value (`expected 2, got <async f>`), so such a
  program could not run.
- Timeout and step-limit messages no longer repeat the source location
  (`Execution timed out after 1.0 seconds at m.geno:4:9`). It is in the
  diagnostic's `location` and `stack`, as for every other runtime error.
- A builtin the target lacks, or an undefined name, is reported once. Calling
  it, piping to it, indexing, looping over or matching its result added a
  second error about the type `Any` (`Cannot call non-function type: Any`).
- "Did you mean" hints no longer change from run to run: of two equally near
  names, the first in the alphabet is suggested.
- A list literal or an assignment accepts a builtin that takes a callback, such
  as `[fs_each_line]`. The checker reported `expected X, got X`.
- `geno test --properties` checks functions whose `requires` excludes the
  smallest inputs, such as `length(l) > 1` or `n > 10`. It gave up on them
  because every replacement for a discarded input was as small as the first;
  now discards make the following inputs larger.
- `geno test --properties` generates every variant of an imported type, also
  when the module does not import the type of a field. It left such variants
  out without saying so and could report `PASS` for a function they break. A
  variant that has no generator is now named in the result's note.
- `geno test` on a project with a syntax error or a malformed `geno.toml`
  prints an `ERROR` row and counts it (`0 passed, 0 failed, 1 error`) on every
  backend. On the interpreter it printed only the error, and `--backend all`
  stopped without a result. A lexer error is labelled `Lexer Error` on the
  compiled backends too.
- Documentation: the commands in `SUPPORTED_TARGETS.md` and `targets.toml`, the
  Array, JSON and `exec` samples of the language tour, the named-argument fix
  in common pitfalls, and the LLM prompts no longer show code or options that
  Geno rejects. Spec v0.7 gives the real parameter names of `substring`,
  `replace` and `regex_replace`.
- The mock server example `geno-snap` answers a body that is not JSON with 400.
- Documentation: commands, sample outputs, limits and the `RunConfig` table in
  the guides and references match what the tools do. The capability guide says
  that `http_listen` serves one connection at a time and that an idle client
  can hold up the others for 30 seconds.
- The `api` template of `geno init` says what it is: request handling that
  prints one response. Its README promised a server.
- **A failed `assert` says what was compared.** It reported only `Assertion
  failed`, in text and in `--json`. It now quotes the condition and, for a
  comparison, the value of each side: `Assertion failed: f(2) == 5 (left was
  4, right was 5)`, in the same words on the interpreter and with `--backend
  python` and `--backend js`. A long condition or value is cut to 200
  characters.

#### Command line, projects and packages

- `geno compile`, `build`, `bundle` and `doc` no longer write their output over
  a source file. An `-o` path that names an existing `.geno` file, `geno.toml`,
  `geno.lock` or the input itself is refused with exit status 1.
- `geno compile --target js` names the declaration file by the end of the
  output path only. An output such as `node.js/app.js` failed, and `app.json`
  got `app.d.tson`; `.mjs` and `.cjs` outputs now get `.d.mts` and `.d.cts`.
- `geno run --json` and `geno.run_path` run a project whose dependency imports
  its own modules with an unusual layout: after a comment on the same line,
  with the module name on the next line, or below a form feed. They reported
  `Unknown module`, while `geno check` and `geno run` accepted the program.
- `geno watch` keeps running while `geno.toml` is invalid, an import is cyclic,
  a module file name is not an identifier or a file is not UTF-8. Each of these
  ended it with a traceback.
- A folder whose name ends in `.geno` is no longer read as a module, and a
  source file that cannot be read is a one-line error in `geno check`, `run`,
  `compile`, `build` and `test` and a diagnostic in `geno run --json`,
  `geno.check_path` and `geno.run_path`. Both used to print a traceback.
- `geno fmt --diff` and `geno migrate --diff` print patches that apply when the
  file has CRLF line endings, no final newline, or a form feed.
- `geno add` changes only the text of the dependency in `geno.toml`. It wrote
  the whole file anew, which dropped every comment, changed the order and
  spacing, and could make a file with a control character in a string
  unreadable. A file whose dependencies are one inline table
  (`dependencies = { ... }`) is left as it is, with an error that says what to
  write.
- `geno init` escapes the folder name in `geno.toml`, so a name with a quote
  gives a project that checks, and rejects an empty name, which wrote the
  template into the current directory.
- `geno test --json` prints a JSON report when it finds no `.geno` files, and
  refuses `--watch`, which used to print the text report instead.
- `geno test` reports an invalid module file name, a cyclic import, an invalid
  manifest and a file that is not UTF-8 in one line, without an internal-error
  traceback.
- `geno dev`, `serve` and `lsp` report a port that is out of range or in use,
  and `geno build` an output directory it cannot create, in one line instead of
  a traceback. `geno dev` and `geno watch` exit with status 1 when the path
  does not exist; they used to wait for it.
- A dependency pinned with `tag` installs that tag. A branch of the same name
  used to win. A `tag` that names no tag is an error; it could install a branch
  before. If geno.lock already recorded the branch's commit, run `geno update`.
- `geno install` no longer lets the caller's `GIT_DIR`, `GIT_INDEX_FILE` and
  similar variables reach git. Run from a git hook, it could corrupt the index
  being committed or lock the wrong commit. Configuration passed in
  `GIT_CONFIG_COUNT` is kept, so URL rewrites supplied that way work.
- `geno install` checks a dependency out with the same bytes whatever the
  user's `core.autocrlf`, `core.eol` and `core.attributesFile` say. A lock
  written on Linux failed with "content does not match geno.lock" on a machine
  with `core.autocrlf=true`. A lock written on such a machine may need one
  `geno update`.
- A module passed to `geno.run()` or `geno.check()` in `modules` can re-export
  a standard module (`export import Math`). It failed with `Unknown module:
  'Math'`.
- `geno install` and `geno update` remove a dependency that `geno.toml` no
  longer declares from `geno.lock` and `geno_modules/`. It stayed installed and
  importable. One whose files changed since it was installed is kept, with a
  warning.
- The README of `geno init --template lib my_lib` shows an import that works
  (`import Lib`). It said `import my_lib`, which does not parse.
- A dependency is checked under the laxer of the project's `[checks] examples`
  policy and its own. A package that turned examples off passed its own check
  but failed in every project that used it.
- `geno install`, `update` and `add` keep working when a package that
  `geno.toml` no longer declares cannot be hashed, for example because it holds
  a dangling link or a hard-linked file. The package is kept, with a warning.
- `geno install` also ignores a git template directory (`init.templateDir`),
  whose `info/attributes` could change the bytes that `geno.lock` hashes.
- A folder named like a module, such as `Math.geno/`, is skipped when a command
  is given a file too. It hid the standard or installed module of that name.
- `geno dev` follows `[checks] examples` in a project with a single module.
- A flag of `std/Args` that is given a value, as in `--verbose=1`, is reported
  as "Flag --verbose does not take a value" instead of "Unknown option".
- Ending `geno test --backend python` or `--backend js` with SIGKILL left the
  compiled program running, without limit for one that loops. It now ends with
  the command on Linux and macOS.
- Ctrl+C ends `geno run`, `geno test`, `geno watch`, `geno dev`, `geno serve`
  and compiled Python programs without a Python traceback and with the status a
  shell shows as 130. It printed up to 86 lines of Geno's own source,
  `geno watch`, `geno dev` and `geno serve` ended with status 0, and a compiled
  program with an `async` main ignored it.
- In a project without `entrypoint` in `geno.toml`, `run`, `compile`, `build`,
  `bundle` and the target checks choose the same entry module: the only one
  with a `main` or a browser app's `init`, `update` and `render`, or `Main`
  when several have one and it is among them. An unrelated file, such as a test
  module, could make `geno run .` print nothing and exit 0, or `geno build`
  write a page that never starts. The `main` of an installed package is never
  run.
- `geno bundle` reports an import of a module that does not exist and exits 1.
  It wrote a bundle without the module and exited 0.
- `geno check --fix` works on a project directory: it applies the fixes to the
  project's own files, never to installed packages. It reported
  `Applied 0 fixes` and advised running the same command again. The advice now
  names the file to fix.
- `geno fmt`, `geno migrate` and the MCP format tool leave installed packages
  in `geno_modules` alone when given a directory.
- A key or section of `geno.toml` that Geno does not know, such as
  `entry = "App"` or `[check]`, gives a warning that names the one you may have
  meant. It was ignored in silence.
- The error for an import that a project does not have says why when the file
  exists: `files` in `geno.toml` does not list it, or its name must be
  `Lib.geno` instead of `lib.geno`.
- A package named in PascalCase is imported under its own name: `import MyLib`.
  It had to be `import Mylib`, which still works.
- A `geno` command whose output cannot be written, for example to a full disk,
  says `Error: cannot write output: No space left on device` and exits 1. It
  printed a Python traceback and could exit 120.
- `geno constrain`, `POST /constrain` and `geno_constrain` allow every token
  that can follow a prefix. After `func main() -> ` and `func f(x: ` they
  allowed only another `->` or `:`, and a type name such as `Some` or `Int` was
  not allowed anywhere in a function body.
- `geno constrain`, `POST /constrain` and `geno_constrain` accept a prefix that
  stops inside a string, number, operator or comment, as streamed text often
  does. They called `print("hel` invalid and gave no guidance. The new field
  `allowed_next.unfinished_token` is true for such a prefix.
- `geno run --json`, the MCP tool `geno_check`, `geno.check_path` and
  `geno.run_path` accept a project in which another module, such as `AppTest`,
  imports the module that `entrypoint` names. They reported
  `Unknown module: 'App'`, although `geno check` and `geno run` accepted the
  project.
- `geno run --json`, `geno.check_path` and `geno.run_path` accept a browser
  project without `entrypoint` whose functions do not follow the app lifecycle,
  as `geno check` does.
- `geno run app.geno >&-` prints the program's own error when `main` returns
  `Err`. It ended with a Python traceback.
- `geno test` and `geno check` on a directory name the `.geno` files of the
  project that they leave out, because `files` in `geno.toml` does not list them
  or because they are in a sub-folder of a project without `files`. A test
  module missing from `files` never ran and nothing said so. The warning goes to
  standard error, `geno test --json` and the MCP tool `geno_test` list the files
  under `skipped_files`, and the exit status does not change. `geno init` no
  longer writes `files`, so a new module next to `geno.toml` is picked up.
- A `.geno` file or a `geno.toml` that starts with a UTF-8 byte order mark, as
  some Windows editors and PowerShell write it, is read as if the mark were not
  there. It was "Unexpected character: '\ufeff'" and "Manifest Error: Invalid
  statement". No location counts the mark, and `geno fmt`, `geno check --fix`
  and `geno migrate` keep it.
- `geno init` writes a `.gitignore` for `geno_modules/` and build output, and the
  CI workflow of its templates runs `geno install` first, so a project with a
  package passes. `geno init .` keeps a `README.md` and a `.gitignore` that the
  folder has already, where it refused the folder.

#### Editors, REPL and MCP server

- The language server shows each problem in the file it is in. Without a
  manifest, an error in an imported module appeared on the open document, at
  the other file's line and column.
- A file that does not parse no longer hides or replaces other problems in the
  editor. The syntax error is shown on that file, and each open document is
  still checked with the modules it imports; before, the open document was
  checked without its modules.
- The language server clears a problem on a file that is not open once the
  problem is fixed, or once no open document's check reports it any more.
  Before, it stayed until the server restarted.
- `[checks] examples` in `geno.toml` applies however the project is named.
  `geno check`, `run`, `test` and `compile` ignored it when given a file
  instead of the directory, and `geno.check_path`, `geno.run_path` and the MCP
  `geno_check` tool ignored it always. `RunConfig.example_policy` now defaults
  to `None`, which means the project's policy for `run_path` and `"all"`
  otherwise.
- Hover, completion and signature help follow changes to an imported module,
  including unsaved edits in another open document. Before, the old types
  stayed until the open document itself was edited.
- Editor positions are right after a form feed, U+2028 or another character
  that Python, but not Geno, treats as a line break. Before, rename, hover,
  definition and symbols were off by a line below it, and a rename could change
  the wrong text.
- Signature help and function hover show the whole signature: function, map and
  tuple types, defaults that contain brackets, type parameters, and effects.
  Signature help also works in calls written over several lines and counts
  arguments past nested brackets.
- The "Add missing end" quick fix closes the block that is open and puts the
  `end` on its own line. Before, it could name a block that was already closed
  or join the `end` to the last line.
- Hover on a chained field or method (`a.b.c`, `xs.map(f).map(g)`) shows that
  member's own type.
- `textDocument/documentHighlight` works in a document that has not been saved
  yet; it raised an error.
- An undefined function that another module exports gets the "Import" quick
  fix, as types and constructors do.
- Renaming in the editor changes every use of the symbol: also in `requires`,
  `ensures` and `example` clauses, after `end func`, in pipeline stages,
  argument and field labels, `with` updates, method-style calls, trait bounds,
  import lists and f-string fields. Before, those kept the old name and the
  program no longer checked. Find-references and go-to-definition find the same
  uses.
- Renaming a field changes that field only. It used to change every word with
  the same spelling, in unrelated functions, in other modules and in the
  installed standard library. A symbol the standard library or a dependency
  defines can no longer be renamed.
- An editor rename is refused, with the reason, when a name would then refer to
  something else or the program would no longer check. Before, renaming a
  variable to the name of a later `let` or of a lambda's parameter silently
  changed the result.
- The editor scopes the variable of a list comprehension to the comprehension.
  Renaming it, or a parameter of the same name, used to change both.
- Renaming a variable of `for (a, b) in pairs` works. The language server used
  to answer with overlapping edits.
- Renaming a type also renames its constructor of the same name, as in `type P
  = P(x: Int)`, and the other way round. Before, one of the two kept the old
  name.
- An editor rename to a name that Geno does not accept for the symbol, such as
  one with non-ASCII letters or an uppercase variable, is refused, and so is a
  rename of a builtin type, constructor, method or effect, or of a contract's
  `result`. Before, the rename was applied and the program no longer parsed or
  checked.
- `geno_fix` with `path` in the MCP server resolves the file's imports again
  after each round. A syntax error used to hide them, and the tool then renamed
  imported functions to similar builtins. It now also reports an import that
  cannot be resolved.
- `modules` given together with `path` in `geno_check` and `geno_fix`, and to
  `check_path()` and `run_path()`, adds to the project's files. A module that
  existed only in `modules` was reported as not found, and `geno_fix` dropped
  the files on disk.
- The MCP server answers a message it cannot decode, an invalid request id and
  an unexpected tool failure with a JSON-RPC error and keeps running. A line
  that was not JSON, a very long integer, deep nesting or a `NaN` id used to
  end it.
- The MCP server accepts JSON-RPC batches, which the 2025-03-26 protocol it
  negotiates requires, and no longer replies to responses.
- "Function closing name doesn't match" points at the wrong name instead of at
  the next definition.
- `geno doc` and `geno_doc` show contracts and examples as written. They
  dropped parentheses, the space after `not` and string escapes, so `requires
  not (x == 7)` read `requires notx == 7`, and printed `...` for method calls,
  f-strings, `if` and other expressions.
- `geno doc` signatures include type-parameter bounds and default values, and
  the MCP server's JSON output gives both.
- `geno doc` keeps a `///` comment written above an annotation or an ordinary
  comment, and shows those on variants, trait methods and impl methods.
- `geno doc` gives same-named functions, types and traits of different modules
  separate HTML ids, so each navigation link opens its own entry.
- `geno repl` reads a definition to its end when an `else` is followed by a
  nested `if`, or when an `if` expression stands inside brackets. It stopped at
  the inner `end if` and reported a syntax error.
- `geno repl` accepts `@json` before a `type`; it waited for a function and
  took in everything typed after it.
- `import` works at the `geno repl` prompt, and `:load` resolves the imports of
  the file it loads. Both failed with a syntax or type error.
- A definition that `geno repl` rejects no longer replaces an earlier one of
  the same name in the type checker, and a function redefined without default
  values no longer keeps the old ones.
- `:type` in `geno repl` reports the error of an ill-typed expression; it
  showed `Any`.
- `geno repl` accepts `extern func` definitions, and `json_encode` and
  `json_decode` in an expression.
- Syntax errors in `geno repl` point at what was typed, not at a hidden
  wrapper.
- The language server keeps a problem on a file that is not open as long as an
  open document imports that file. It went away when another open document
  stopped importing it.
- Go to definition in a large project no longer checks the whole project after
  each edit, unless the cursor is on a field or a method.
- Highlighting a type shows the uses of its constructor of the same name.
- An editor rename is refused, with the reason, when a file beside the project
  imports it and has an unresolved import; that file used to keep the old name.
- REPL: importing a module again after redefining one of its types, or after
  the module changed one, works like a fresh import. It failed with
  "Constructor 'Red' is already defined by type 'Color'" or kept the old type.
- The editor can rename in a project that has a package with a private module.
  Every rename was refused there with "would lose its definition".
- The MCP format tool returns a patch that applies when the file has no final
  newline.
- The version line of the REPL banner fits its box.
- Renaming a function that is named like a builtin leaves calls of the builtin
  alone. The rename was refused, and find-references listed those calls.
- The prompt of `geno repl` takes statements as the body of `main` does: a `let`
  or `var` with any value (only a literal `let` worked), assignments, `for`,
  `while` and `if` statements, and `await`. Names stay bound for later inputs.
- An input of `geno repl` goes on in the next line while a bracket is open or
  the line ends in an operator, `=`, `|` or `,`, and a `type` goes on over the
  lines that start with `|`; an empty line, or the next input, ends it. Such a
  type was defined with its first variant only. An input that the end of the
  input cuts short is reported instead of dropped.

#### Sandbox and servers

- The file callback in `SECURITY.md` cannot be escaped with `..` or a link. The
  sample compared the start of the path's text, so
  `/allowed/../secret` passed. Applications that copied it should take the new
  one. The policy also lists the 0.6 series, and says for each way to start a
  program where its files, network access and imports come from: "never from the
  filesystem" was true of `geno.run()` only.
- `geno run --unsafe --timeout` also ends HTTP requests and file access. A
  server that kept sending a few bytes held the run for as long as it liked
  (21 s with `--timeout 3`), and reading or writing a FIFO that has no other end
  never returned. A FIFO with another end works as before. The limits of
  `geno test --cap` and `geno repl --cap` hold in the same way.
- `print` under `geno run --unsafe` and in the embedding API stops at the output
  limit and at the timeout. It built the whole text first, and a value that
  holds the same part many times has a huge one: 23 steps of `t = N(t, t)` took
  17 s with `--timeout 2`, now 0.3 s. The value that `main` returns is displayed
  and converted to JSON within the same timeout. Under `--unsafe` its text may
  have `--max-output-length` characters, as in the default lane; see the
  [compatibility policy](docs/operations/compatibility-policy.md). `geno repl`
  shows a value of at most 100000 characters.
- A `geno run` that reaches a limit names the flag that raises it: "Hint: the
  limit is 100000 characters; raise it with --max-output-length N.", and
  `--max-memory-bytes N` when the memory ran out. Running out of memory could
  also show as "Sandbox worker was killed by signal 11"; with a memory limit
  that is now reported as a probable memory limit.
- `geno run --max-output-length 0` is a usage error; the default lane answered
  "Execution failed". A limit of a few characters no longer cuts the text of an
  error to those.
- `geno serve` no longer spends an execution slot on a request that is still
  being sent. With `GENO_MAX_CONCURRENT_REQUESTS=3`, three clients that sent
  the first byte of a body and stopped had every other request answered with
  503 for 30 seconds. Connections that are sending a body have a limit of their
  own, half of `GENO_MAX_CONNECTIONS`, at which a new one replaces the oldest.
  A malformed request is now answered with 400 also when all slots are busy.
- `geno serve` stops the worker of a client that has closed its connection. It
  used to run to its end or its timeout and keep the slot.
- Ending `geno run` with SIGTERM, SIGHUP or SIGKILL left its sandbox worker
  running, past `--timeout` and without limit for a program that loops. The
  worker now ends with the command, and by its own timer two seconds after the
  timeout where the system cannot tell it that its parent is gone.
- Reaching `--max-cpu-time` printed only "Execution failed", and `POST /run`
  answered 500 "internal server error". The run now reports `resource_limit:
  CPU time limit exceeded`, and the server answers 400 with an E504 diagnostic.
- The default `geno run` lane failed with "Import of '_pylong' is not allowed"
  when it wrote or divided some Ints of more than 15,000 bits, on Python 3.12
  and later. It now computes the result, as the other lanes do.
- The default `geno run` lane printed `\r` and `\r\n` as `\n`. Output now keeps
  its carriage returns.
- Recursion through a callback of `map`, `sort_by`, `sort` and the like no
  longer turns Python's own recursion limit into an ordinary panic, which made
  `example 0 panics` pass on infinite recursion, and no longer crashes the
  process. It counts against the recursion depth limit (E502) as direct
  recursion does, and running out of memory reports the memory limit (E504).
- A program nested too deeply for the toolchain, such as one with thousands of
  `else if` branches, no longer ends `geno run --json`, `geno.run` and
  `geno.check` with a Python traceback or makes `geno serve` answer 500. Each
  returns a diagnostic that says so.
- `steps_used` reports the steps a failed run took instead of 0.
- `sleep_ms` works wherever `clock` is granted: `geno run --unsafe` without
  `--cap`, `geno repl`, `geno test` and `geno serve` answered "Host callback
  not provided".
- `geno run --unsafe` prints output as the program produces it. It used to hold
  all of it back until the program ended, so a server's output never appeared.
- An error that a host callback reports, such as a negative `sleep_ms` duration
  or a port in use, no longer prints an internal Python traceback. Size errors
  from builtins such as `join` no longer contain a second "Runtime Error:", and
  a time limit reached inside a lambda reports where.
- `**` no longer refuses results that fit the integer limit: `1 ** 100000`, `(0
  - 1) ** 100001` and `2 ** 20000` were rejected by an estimate up to twice too
  high. JavaScript accepts a large exponent when the result is small too.
- A malformed HTTP response, such as a bad status line, too many headers or a
  broken chunk, ended the program on the Python lanes. `http_fetch`,
  `http_fetch_bytes`, `http_post` and `http_request` now return `Err`.
- A response body that ended before its `Content-Length` was returned as `Ok`
  on the Python lanes. It is now `Err`, as on Node.
- `http_request` on the Python lanes kept only the last of several request
  headers with the same name and added a form `Content-Type`. It now sends
  every pair in order and nothing the program did not ask for.
- A redirect to `file:` or another scheme outside HTTP returned the redirect's
  own body as `Ok` on the Python lanes. It is now `Err`.
- HTTP requests behave the same on every backend for unusual input. URLs are
  percent-encoded on Python as on Node; ports above 65535, URLs with
  credentials, malformed methods and header names, and `CONNECT` return `Err`;
  Node keeps a leading byte order mark in the body.
- `geno serve` skipped unreadable `X-Forwarded-For` entries, so behind a proxy
  that appends `ip:port` or `unknown` a client could choose its own rate-limit
  bucket. `ip:port` entries are now read, and if the entry the proxy added is
  not an address, the proxy's IP is used.
- A `/run` request that named no timeout was refused when
  `GENO_MAX_TIMEOUT_SECONDS` was below 5. The default is now never above the
  cap, and setting only `GENO_MAX_STEPS` lowers the default step budget too.
- The `/metrics` text now ends with the line feed that Prometheus requires.
- `geno serve` prints one `Error:` line instead of a Python traceback when a
  setting is invalid or it cannot listen, and it accepts IPv6 hosts such as
  `::1`.
- With `GENO_SKIP_STARTUP_CHECKS=1`, `/readyz` reported the overridden checks
  as failed with HTTP 503. It now reports them as `skipped`, with status
  `degraded` and HTTP 200, as documented.
- `geno serve` accepts the `Bearer` scheme name in any letter case.
- A client that sends a large body to `geno serve` now receives the JSON error
  of a refused request instead of a broken connection.
- A compiled Python program ignored an explicit `GENO_FS_ALLOW_ABSOLUTE=0` for
  paths given as program arguments, and treated an empty `GENO_FS_ROOTS` as
  unset. Both settings are now honored as in `geno run`.
- `http_listen` answered 501 for routes registered with `HEAD` and uncommon
  methods, and on `--unsafe` dropped the connection when a handler hit a limit.
  It now serves every registered method and answers 500.
- `random_int` and `math_random_int` report `lower bound must be <= upper
  bound` on every backend instead of a Python error text.
- `stdin_read_all` and `stdin_each_line` return `Err` when standard input is
  closed, instead of ending the program.
- `geno run --unsafe` ended at the first `print` when its standard output was
  closed (`>&-`). It now runs and drops the output, as the default lane does.
- The `geno-serve` command prints one `Error:` line for an invalid `GENO_*`
  setting, as `geno serve` does.
- `geno run --timeout` accepts a limit longer than a thread can wait for,
  instead of printing a Python traceback.
- `geno build` names a type error once and shows its source line, as `geno
  compile` does.
- A malformed `geno.toml` in a dependency is reported in one line.
- **Security:** an empty `GENO_PROCESS_EXECUTABLES` allowed every program, as
  if it were unset. It now allows none, under `geno run --unsafe` and in
  compiled Python. Unset the variable to run without an allowlist.
- Ending `geno serve` with SIGKILL left the worker of a running request behind
  until its time limit. On Linux it now ends with the server.
- The Docker build context held the test suite and any caches or stray files
  under `geno/`, which `.dockerignore` was meant to keep out. It now holds only
  the files the image is built from.
- A failing `http_route` handler is logged as a Geno error report with its
  location in the program. The log held up to 81 lines of Python traceback; set
  `GENO_TRACEBACK=host` to get that as well. The client still sees only
  `500 Internal Server Error`.
- `http_listen` and `geno dev` answer a request line without an HTTP version
  (`GET /`) with 400, and a client that closes its connection early no longer
  makes `http_listen`, `geno dev` or `geno serve` print a Python traceback.
- `http_listen(0)` and `geno serve --port 0` print the free port they got; they
  printed port 0. A port outside 0 to 65535 gives `http_listen` a clear error
  in place of Python's own text.
- `geno serve` answers `HEAD` wherever it answers `GET`, and ignores a query
  string: `HEAD /readyz` gave a 501 page and `/readyz?x=1` a 404, which could
  fail a load balancer's probe of a healthy server.
- In the embedding API, a host callback for `fs_each_line`, `fs_each_chunk`,
  `stdin_each_line` or `http_route` can call the Geno function it is given. It
  failed with `'Closure' object is not callable`.
- In the embedding API, a host callback that returns the wrong kind of value
  gives an error that names it: "The host callback for 'env_get' must return
  ConstructorValue Some or None, not a Python str". The program used to fail
  later, in a `match` or a builtin. A tuple for a `List` is the list of its
  items. Any Python number is still accepted for `Int` and `Float`. The
  [embedding reference](docs/reference/embedding-api.md) says what each
  callback returns.
- In the embedding API, a `StrEnum` member, `HTTPStatus.OK` or another subclass
  of `str`, `int` or `float` that a host callback returns, or passes to a Geno
  function, is the plain value it holds. It printed as `x` but was not equal to
  `"x"` and did not match it.

#### Benchmark reports

- The LLM benchmark's Claude routes run on the current `anthropic` SDK. No
  Claude request carries `temperature`, which the SDK and current models
  reject. A reply is read by block type, so one that opens with a thinking
  block is an answer instead of a recorded error, and a refusal has no answer
  text.
- Every benchmark generation records its outcome (`ok`, `error`, `refused`,
  `truncated` or `empty`) and, for Claude, its stop reason and token counts.
  `metrics.json` counts outcomes per model and language under
  `generation_outcomes`, and the report lists them. Scoring is unchanged; the
  [methodology](docs/benchmark/llm-correctness-methodology.md) no longer
  publishes a run with `error` or `truncated` generations.
- The benchmark runner scores a Geno answer that does not define the requested
  function as `incomplete`, as it does for Python. Before, it looked the name
  up among the builtins too, so an empty answer passed a problem such as `add`,
  and any other one failed with a different error.
- The Geno-vs-Python experiment runs ordinary Python. A correct Python answer
  that imported `math` or `collections`, defined a class, called `print`, `pow`
  or `"{}".format`, or used a private attribute was scored as a runtime error,
  which favoured Geno. Python answers now run in their separate process with the
  builtins and 30 pure standard modules. The process refuses files, other
  processes and the network, and the limits that remain are stated in the Python
  prompt and in the
  [methodology](docs/benchmark/llm-correctness-methodology.md). Nothing was
  published with the old scoring.
- The experiment resolves Geno's standard modules as `geno.check` does, so an
  answer with `import String` is no longer rejected, and an import of a module
  that does not exist is an error. A Geno answer may recurse as deep as under
  `geno run`; about 250 calls used to end in a runtime error.
- The experiment's significance tests count each problem once. Repeated trials
  of a problem counted as independent problems, so the same 6 problems that
  only Geno solved gave p = 0.041 with one trial and p = 0.0000001 with five;
  both are 0.041 now. A problem passes when more than half of its trials pass.
  The contingency table, the chi-square test, the confidence intervals and
  `n_problems` by difficulty use distinct problems too, as the
  [methodology](docs/benchmark/llm-correctness-methodology.md) describes.
- The chi-square test in benchmark reports covers every error category and
  ignores categories that no answer fell into. Before, timeouts and incomplete
  answers were left out and empty categories counted as degrees of freedom, so
  clear differences were reported as independent.
- Benchmark reports compute confidence intervals from the exact number of
  passes. Before, rounding could drop one: 29 of 100 was treated as 28.
- Benchmark reports give Cohen's g between -0.5 and 0.5. Before, the value was
  twice as large, so small effects were labelled medium. `analysis/analyzer.py`
  now uses the same McNemar formula as the rest, which is 0 for equal
  discordant counts.
- The difficulty table of the Markdown benchmark report has a column for every
  condition and a row for every tier, including `expert`. Before, it showed the
  numbers of the last model only. The reports count the problems in the corpus
  instead of quoting a fixed number.
- `metrics.json` holds `null` for a relative improvement over a baseline of 0,
  and reports print `n/a (baseline is 0%)`. Before, it held `Infinity`, which
  is not valid JSON.
- The experiment metrics report prints the difference of each rate. Before, the
  "Parse Success Rate" row showed the difference of the overall pass rate.
- `experiment/README.md` says that Step 3a makes billed API calls unless
  `--canonical` is given, and lists the real defaults.
- The self-hosted parser reads an `if` that is indented under an `else` as a
  nested statement, as the reference parser does. It also accepts example
  inputs without parentheses (`example a, b -> c`) and tuple `let` and `var`.
  It now accepts `examples/fibonacci.geno` and its own source files, and
  rejects such a nested `if` without its own `end if`.
- The self-hosted type checker gives a pattern variable, a field or a `with`
  update on a generic type the type of the actual type argument. Before, it
  rejected valid matches on `Option` and `Result` and accepted some with the
  wrong type, such as returning the `Int` of an `Option[Int]` as a `String`.
- The `_` placeholder works in self-hosted `|>` stages, and the type of the
  piped value and of each generic stage is checked. `_` is no longer accepted
  as a variable name there, as in the reference parser.
- The self-hosted interpreter agrees with the reference on strings inside
  collections (quoted and escaped), `MutableMap` display, negative indexes,
  string comparison, integer literals beyond 64 bits, `Float` values such as
  `1.50` or `1e+16`, and `sqrt`, `abs`, `max`, `add`, `subtract`, `multiply`
  and `divide` on `Float` arguments. `set_at` with an index out of range is an
  error. `parse_float` is available.
- The self-hosted frontend reports an invalid escape sequence, a line break in
  a plain string, an unexpected character, and syntax errors in imported
  modules. Before, it accepted them or reported a different problem.
- The self-hosted `test` command passes a tuple to a function of one tuple
  parameter, and no argument for `example ()`. Before, those examples failed
  with an argument count error.

## [0.7.0] - 2026-12-08

- The [0.7 specification](docs/spec/v0.7.md) is normative for the 0.7 series.
  The release ships the runtime, dependencies and 82 frozen conformance cases
  qualified in [RC1](https://github.com/davidiach/geno-lang/releases/tag/v0.7.0-rc.1).
- Highlights include typed JSON, immutable `Bytes`, streaming I/O, scoped
  capability grants and cross-backend example testing. Geno remains in Preview.
- When upgrading from 0.6, review the [migration notes](#changed-breaking)
  for panic examples, isolated example budgets, contract diagnostics, mutation
  effects and self tail calls. The [compatibility policy](docs/operations/compatibility-policy.md#recorded-breaking-changes)
  records each change and its rationale.

## [0.7.0-rc.1] - 2026-12-07

The first 0.7 release candidate includes typed JSON, bytes and streaming I/O,
scoped capability grants, cross-backend example testing, and the source and
module changes below. The [0.7 specification](docs/spec/v0.7.md) defines the
candidate contract. The [migration notes](#changed-breaking) cover the changes
that can affect 0.6 programs. Expanded traits are deferred to the 0.8 planning
cycle. [Feature tracker](https://github.com/davidiach/geno-lang/issues/250)

### Added

- Batteries-included standard library modules (`geno/std/`) tested across all
  three backends (interpreter, compiled Python, and compiled JavaScript):
  - `Args.geno`: typed CLI flag, option, subcommand, positional, `--`
    separator, default/required validation, and `--help` formatter
    (`FlagSpec`, `OptionSpec`, `ArgSpec`, `ParsedArgs`, `parse_args`,
    `has_flag`, `get_option`, `get_option_or`, `get_int_option`,
    `format_help`).
  - `Url.geno`: RFC 3986 URL parser/formatter (including IPv6 bracketed hosts
    and port validation), UTF-8 `percent_encode` / `percent_decode`, and
    `parse_query` / `build_query`.
  - `Crypto.geno`: pure-Geno FIPS 180-4 `sha256` / `sha256_hex`, RFC 2104
    `hmac_sha256` / `hmac_sha256_hex`, `constant_time_eq`,
    `format_uuid_v4_from_bytes`, and capability-gated `uuid_v4() -> String with random`.
  - `Log.geno`: structured leveled logging (`LogLevel`, `LogRecord`,
    `parse_level`, `should_log`, `format_text`, `format_json`, `log_event`,
    `log_json`).
- Compiled test trace tables (`geno test --backend python|js`): test-harness
  builds now embed proposal 0018 trace tables so runtime failures in examples
  and `test` blocks report exact Geno `file:line:col` locations and bounded
  call stacks (including `<example>` / `<test>` origins and cross-module
  frames) in both text and `--json` output, matching the interpreter.
- Conservative static copy elision (`geno/copy_elision.py`) in both the Python
  and JavaScript compilers:
  - Elides all defensive `_geno_deepcopy` / `_deepCopy` calls across whole
    programs and multi-module projects that contain zero value-container field
    writes (and no `extern` FFI boundaries).
  - Performs type-scoped mutation reachability when field writes exist:
    scalars, `Bytes`, functions, explicit reference collections (`Array`,
    `Vec`, `MutableMap`, `Set`), unrelated non-mutated records, fresh
    alias-free literals/constructors, non-mutated tuple/record destructured
    fields, and immutable `let` bindings inside pure non-escaping leaf
    functions all omit copies while preserving full Geno value semantics.
- Everyday ergonomics and module polish across all three backends (interpreter,
  compiled Python, and compiled JavaScript), formatter, and LSP:
  - Numeric literals: digit separators (`1_000_000`, `3.141_592`), radix
    integer literals (`0xFF_FF`, `0b1010_0101`, `0o755`), and scientific
    notation floats (`1e-6`, `1.5e20`, `1E+10`), preserved verbatim by
    `geno fmt`.
  - Record ergonomics: field shorthand (`host:` -> `host: host`) in constructor
    calls, function calls, `with` updates, and named constructor patterns, plus
    irrefutable single-constructor `let`/`var` record destructuring
    (`let Config(host, port) = cfg`, `let Config(host:, ..) = cfg`).
  - Module ergonomics: selective imports with item aliases
    (`import Math (sqrt as s, abs, Point as Pt)`) and re-exports
    (`export import Internal (parse)` / `export import Internal`) with chained
    re-export and JS generic specialization support.
  - Configurable `example` checking: `[checks] examples = "all" | "exported" | "off"`
    in `geno.toml` (default `"all"`) plus per-function `@no_example`.
- First-class `Bytes` type, binary I/O, and scoped streaming I/O across all
  three backends (interpreter, compiled Python, and compiled JavaScript):
  - Immutable `Bytes` value type (`bytes` in Python, `Uint8Array` in JS),
    bounded by `max_collection_size`, with `b[i] -> Int`, `b[a:b] -> Bytes`,
    `+`, `length(b)`, method syntax, `Ord`/`Hash` support (`sort`, `Map`, `Set`),
    property-check generation/shrinking, and `extern func` marshaling.
  - Pure builtins: `bytes_from_list`, `bytes_to_list`, `bytes_from_utf8`,
    `bytes_to_utf8`, `bytes_from_hex`, `bytes_to_hex`, `bytes_from_base64`,
    `bytes_to_base64`, `bytes_length`, `bytes_slice`, and `bytes_concat`.
  - Binary & streaming I/O builtins: `fs_read_bytes`, `fs_write_bytes`,
    `fs_each_line`, `fs_each_chunk` (`fs`), `http_fetch_bytes` (`http`), and
    `stdin_each_line` (`stdin`), with sound effect-polymorphic callback
    checking, guaranteed handle closure in `finally`, isolated-run root &
    write-quota enforcement, and bounded per-line/per-chunk streaming past
    `max_collection_size`.
- Real-world Typed JSON attributes and default record field values across all
  three backends (interpreter, compiled Python, and compiled JavaScript):
  - Type-level `@json(rename_all: ..., unknown: "ignore" | "reject")` supporting
    `camelCase`, `snake_case`, `kebab-case`, `PascalCase`, and
    `SCREAMING_SNAKE_CASE`, plus per-field and per-variant `@json(name: "...")`
    overrides (including reserved wire names such as `"type"` on records).
    Duplicate wire names and union discriminator collisions are rejected with
    E332 at typecheck time.
  - Pure, acyclic default field values on type variants (`host: String = "127.0.0.1"`),
    filling omitted fields cleanly in both constructor calls and `json_decode[T]`
    (evaluating fresh values per call/decode across module boundaries).
- FFI v2 extensions to `extern func` on all three backends (interpreter,
  compiled Python and compiled JavaScript):
  - Fallible externs: a top-level `Result[T, String]` return type turns host
    call exceptions and rejected Promises into `Err(detail)` (subject to
    collection/string limits), while binding-load failures, type mismatches,
    and resource limits still fail loudly.
  - `async extern func`: binds async Python coroutines/awaitables and
    JavaScript Promise-returning functions (also accepting plain synchronous
    returns), returning `Async[T]` with single-execution semantics.
  - Records, nullary enums, tagged unions, generic instantiations, recursive
    user types, and imported module ADTs cross the FFI boundary using typed
    JSON's wire representation, with full subclass-hook and size-limit guards.
- Extern functions (Experimental), from accepted
  [proposal 0025](docs/proposals/0025-extern-functions.md): `extern func
  name(params) -> Type with ffi`, followed by a `python "module:attribute"`
  binding, a `js "module#export"` or `js "Global.path"` binding, or both, and
  `end func`, gives a host function a Geno signature on the interpreter,
  compiled Python and compiled JavaScript. Parameter and result types are
  built from `Int`, `Float`, `String`, `Bool`, `Unit`, `List`, tuples,
  `Option`, `Map[String, V]` and `JsonValue`; any other is the new diagnostic
  E333. Every call needs the new `ffi` capability, and `ffi` is a new effect.
  The host's result is checked against the declared type; a mismatch, a host
  exception or a binding that does not load panics, naming the extern. With
  `--target`, a use of an extern with no binding for the target is rejected,
  as is any use on `browser` or `python-hosted`, which never grant `ffi`.
  The isolated `geno run` lane, `geno run --json` and `geno serve` refuse
  `ffi`, and `RunConfig` grants it only with the new `allow_ffi=True`.
  `extern`, `python` and `js` stay valid names.
- Typed JSON, from [proposal 0021](docs/proposals/0021-typed-json.md):
  `json_decode[T](text) -> Result[T, String]`, `json_encode(value)` and
  `json_encode_pretty(value, indent)` decode to and encode from a program's
  own types. The type is the one in brackets or the one the context gives
  (`let user: User = json_decode(body)?`). Records are objects, types whose
  constructors have no fields are strings, other types carry a `"type"`
  discriminator, and `Option`, `Result`, `Map[String, V]`, tuples and the
  collections map as expected. A mismatch is an `Err` with the path to the
  value (`$.items[2].age: expected Int, got String`), identical on every
  backend. A type with no JSON form is the new diagnostic E332.
- `geno test --backend interpreter|python|js|all` (Experimental), from accepted
  [proposal 0024](docs/proposals/0024-test-backends.md). `python` and `js`
  run every example and `test` block in compiled code, built the way `geno
  compile` builds it, in a subprocess with the test grant and a hard
  per-case timeout. `all` runs the three backends and reports every case
  whose outcome differs between them. The default is still the interpreter.
  A compiled run's `--json` output names its `backend`; a plain run's is
  unchanged. `--properties` stays interpreter only, and `js` needs `node`.
- Self tail calls run in constant stack on the interpreter, compiled Python
  and compiled JavaScript, from accepted
  [proposal 0022](docs/proposals/0022-self-tail-calls.md). A function that
  ends with a call to itself (`return go(rest, acc + 1)`, a branch of an `if`
  or `match` in return position, or the last statement of a `Unit` function)
  no longer reaches "maximum recursion depth exceeded" on a large input.
  Argument order, defaults, `requires`, `ensures` for every logical call and
  closure captures are kept. A runtime failure report shows one frame for the
  calls a tail call replaced. Calls whose result is still used, mutual
  recursion and `impl` methods nest as before.
- Four more forms models write, from accepted
  [proposal 0023](docs/proposals/0023-format-specs-slices-named-patterns-if-let.md).
  Each was a parse error before, so every accepted program keeps its meaning:
  - F-string format specs: `f"{price:.2f}"`, `f"{n:05d}"`, `f"{total:,}"`,
    `f"{name:>10}"`, `f"{ratio:.1%}"`. The spec is a subset of Python's, and
    every backend writes what Python's `format` writes, ties included. A spec
    that is malformed or does not fit its value is the new diagnostic E331.
  - Slices of a List or a String: `xs[1:3]`, `xs[:2]`, `xs[-2:]`, `s[1:-1]`.
    A negative bound counts from the end and a bound past either end is
    clamped, so a slice never fails.
  - Constructor patterns that name their fields: `Cfg(port: p, ..)`, in any
    order, with `..` for the fields that are not named.
  - `if let Some(x) = value then ... else ... end if`, as a statement or an
    expression, chaining with `else if let`.
- Forms models write from other languages' habits, from accepted
  [proposal 0026](docs/proposals/0026-cold-write-forms.md); every previously
  accepted program keeps its meaning:
  - Compound assignment: `total += x`, also `-=`, `*=`, `/=` and `%=`, on a
    variable, field or index. The target may not call a function.
  - Tuple patterns in loops and comprehensions:
    `for (i, word) in words.enumerate() do`, `[k for (k, v) in m.entries()]`.
  - String literals inside f-string interpolations, including ones that hold
    braces, quotes or another f-string: `f"{m.get("the", 0)}"`.
  - A trait or impl method's receiver written `self` alone.
- Fixes that `geno check --fix` applies: `match x` or `match x:` without
  `with`; a TypeScript record type `type P = { x: Int }`; a record update in
  braces (`{ p with x = 1 }`, `{ ...p, x: 1 }`); a Rust struct literal
  (`Point { x: 1, y }`); Python's `for i, x in pairs`; an assignment to a
  `let` binding (declare it with `var`); conversion names such as
  `int_to_string`, `string_of_int`, `parseInt` and `parseFloat`; and a missing
  return type, written as the type the function's `return` values have.
- `trait Name[T]` is one error explaining that traits take no type parameters.
  Indexing a `MutableMap` or `Vec`, or assigning by index to a `Map`, says how
  to read or update it instead.
- Seeded-mistake results add `match x` without `with` and a JavaScript `let`
  for a reassigned variable, and now repair the missing return type: 828 of
  907 mutants repaired, none misrepaired.

- Panic examples, from accepted
  [proposal 0017](docs/proposals/0017-panic-examples-and-property-checks.md):
  `example 1, 0 panics "division"` states that a call must panic, optionally
  with a substring of the panic's message (compared ignoring case), and
  `example () panics` covers a zero-argument function. `panics` is a
  contextual word, so it stays a legal name everywhere else. A panics example
  passes on `panic(...)` or any runtime error, including a failed `requires`
  or `ensures`; exhausting a resource limit (steps, time, recursion, memory,
  collection size, integer size, output) or a host refusal (E412, E413, E500)
  does not satisfy one and is reported by name. `geno run`, `geno test`, the
  harness runners, the embedding API's `check_examples` and the hosted server
  all check them; compiled Python documents them in docstrings and the
  documentation generator renders them.
- E330 (`TYPE_EXAMPLE_PANIC_FORM`): an example whose expected value is written
  as a panic (`-> panics`, `-> panics "m"`, `-> panic`, `-> panic("m")`) is an
  error with a machine-applicable fix that writes the `panics` form, which
  `geno check --fix`, `geno.fix()` and the language server's quick fix apply.
  `-> panics` stays legal when the program defines its own `panics`, and so
  do `-> panic(...)` forms that call the program's own `panic`. A zero-argument
  `example panics` is E201 with a fix that adds `()`, and an empty message,
  `panics ""`, is E202 with a fix that deletes it.
- The frozen 0.7 conformance corpus includes the 38 retained 0.6 cases
  and 44 new cases. `scripts/run_conformance.py --all-retained` checks the
  0.6 and 0.7 corpora. `spec.json` identifies 0.7 as the candidate series.
- `geno test --properties` (Experimental), from the same proposal
  ([spec v0.7](docs/spec/v0.7.md) section 5.4). It calls every function that
  has no effects but mutation on generated arguments (100 per function, or
  `--trials N` up to 10,000) and judges each call by the function's own
  contracts. An input its `requires` rejects is discarded. An `ensures`
  violation, a panic (unless the function has a panics example) or a resource
  limit fails it. A failing input is shrunk and printed in the form that
  follows `example`, with a reproduce command. Runs are deterministic: the
  default seed is 0, and `--seed S` and `--filter` reproduce a function's
  inputs from any directory. Work is counted in interpreter steps: 200,000
  per call, 5,000,000 per function for trials and 4,000,000 for shrinking.
  Wall time is only a safety stop, per call (`--timeout`, at most 5 s) and
  per function (2 × `--timeout`), and a function it stops is `incomplete`,
  never failed, so the same seed gives the same verdict on a busy machine.
  A call that uses up its full allowance is a `limit` failure; a function
  whose budget runs out first is `incomplete`.
  `gave_up`, `incomplete` and `skipped` are warnings, and only a failed
  property makes the run exit 1. `--json` gains a `properties` object. Single
  files, directories and projects are supported; in a project only its own
  modules are checked. Trials run in an interpreter of their own with no
  capabilities. Plain `geno test`, its JSON and its exit status are
  unchanged, and the property engine is imported only with `--properties`.
- `geno.values.ContractViolationError` carries structured fields: `clause`
  (`"requires"` or `"ensures"`), `reason` (`"false"` or `"propagate"`),
  `clause_index`, `call_depth` (now set on every violation) and
  `result_display`. Property checks, `geno test` and example verification
  read these instead of parsing the message. Also new for embedders and
  tools: `Interpreter.step_allowance(n)`, `geno.parser.parse_expression()` and
  `TypeChecker.check_project_graph(..., retain_module_checkers=True)`.
- Capability grants in the default process-isolated `geno run` lane, from
  accepted [proposal 0013](docs/proposals/0013-isolated-run-capabilities.md)
  ([spec v0.7](docs/spec/v0.7.md) section 9.11.1). `geno run --cap LIST`
  runs with exactly the listed capabilities, for examples and `main`, and
  keeps the hard wall-clock kill and the memory, CPU, file-size and process
  limits, instead of exiting with "--cap is not supported in the default
  process-isolated run mode". Without `--cap` the grant is unchanged
  (`clock`, `print`, `random`). Refused grants exit 1 before the program
  starts: `process` and `serve` with a message naming `--unsafe`, and a
  capability that is not available yet, or not on this platform, as "not
  yet available in the process-isolated run mode". The worker validates the
  grant and host policy from its parent-set configuration before reading
  any input, binds host access only for granted capabilities, and the
  runtime's private names for that channel (`_GENO_HOST`,
  `_GenoHostUnavailable`, `_geno_host_module`, `_geno_environ`) are
  reserved runtime names on both backends, for top-level definitions,
  references and local bindings alike. One milestone per capability:
  - **`regex`** (milestone 1): `geno run --cap print,regex lint.geno`.
    Examples get the same exact grant (`--cap regex` denies `print` in
    examples too), and `sleep_ms` works in examples when `clock` is granted.
  - **`env`** (milestone 2), which addresses
    [#68](https://github.com/davidiach/geno-lang/issues/68):
    `geno run --cap env,print main.geno -- hello world` gives `cli_args()`
    the program arguments. `--cap env` alone exposes no environment
    variable: the new repeatable `--allow-env NAME` lets
    `env_get`/`env_get_or` read one exact name from the caller's environment
    (case-insensitive on Windows, as `os.environ` is there), and only allowed
    variables the caller has are sent to the worker. Reading any other name,
    even one the caller does not have, fails with E412 "environment variable
    'NAME' is not allowed by the host env policy" and a hint naming
    `--allow-env`; the program never sees the worker's own environment.
    Examples and `main` read the same snapshot. `--allow-env` requires an
    explicit `--cap env` grant and is refused under `--unsafe` and `--json`,
    whose environment behaviour is unchanged.
  - **`stdin`** (milestone 3) is implemented but not enabled:
    `geno run --cap stdin ...` is still refused before launch on every
    platform. The proposal keeps it refused until its stdin gate (handle
    setup, inheritance, timeout and interruption cleanup) has passed on
    Linux, macOS and Windows; only Linux and macOS can be validated so far,
    and enabling it on those alone would deviate from that gate, which needs
    the project lead's sign-off. Until then, programs that read standard
    input keep using `geno run --unsafe --cap stdin,...` (trusted code
    only). In place for that step: only a `stdin` grant makes the parent
    duplicate its standard input for the worker alone, and nothing is read
    until `stdin_read_all` asks. Trusted worker code then reads 8 KiB at a
    time against the collection limit and decodes strict UTF-8 with the same
    `Err` text as standalone compiled output; an over-limit error reports
    the characters decoded when the limit was detected (at most 8,192 over
    it). Examples and `main` share one stream and one deadline, with no
    replay.
  - **`fs`** (milestone 4): `geno run --cap fs,print report.geno --
    data/input.csv`. The seven `fs_*` builtins go through a narrow trusted
    facade in the worker with exactly the roots of `--unsafe` (the working
    directory, the source's directory, the project root and the directories
    of path arguments after `--`, or `GENO_FS_ROOTS`), the same symlink and
    absolute-path rules (`GENO_FS_ALLOW_ABSOLUTE`) and the same
    `GENO_FS_READ_ONLY` policy, all read from the caller's environment only
    when `fs` is granted. A path argument widens the roots without `env`,
    while `cli_args()` itself still needs `env`. Writes get two portable
    limits, 64 MiB per file (`--max-file-size-bytes`, which also sets
    `RLIMIT_FSIZE` where available) and 64 MiB per run across examples and
    `main` (new `--max-total-write-bytes`). A write is counted in the UTF-8
    bytes it emits after newline translation, reserved before the file is
    opened, and never refunded, even for a rewrite of the same path or a
    write that then fails; a limit of 0 disables every write, including empty
    ones. Quota rejections return `Err` naming the limit and leave the file
    unchanged, so a program can recover; a read-only write and an
    `fs_exists` outside the roots still raise. Without `fs` both limits stay
    0, as before.
  - **`http`** (milestone 5, Linux and macOS): `geno run --cap http,print
    fetch.geno`. `http_fetch`, `http_post` and `http_request` go through the
    same validated client as `--unsafe`, now run in trusted worker code: only
    `http` and `https`; every connection and redirect hop resolves, validates
    and connects only to public addresses; at most ten redirects, with caller
    headers (`Authorization`, `Cookie`, ...) dropped across origins; proxy
    variables never reroute a request; TLS certificates and hostnames are
    verified against the caller's trust store (`SSL_CERT_FILE` and
    `SSL_CERT_DIR` reach the worker's TLS library only with an `http`
    grant); and response bodies count against the collection limit. Private
    and loopback destinations need `GENO_HTTP_ALLOW_PRIVATE` in the caller's
    environment, read only with an `http` grant and never through
    `--allow-env`. Each connection attempt waits at most 30 seconds and at
    most the time the run has left, examples and `main` alike, and the hard
    kill at `--timeout` still ends any request that cannot return in time.
    The HTTP client modules are loaded during the worker's trusted setup
    only with an `http` grant.
- Runtime failures report their Geno location and call stack, from accepted
  [proposal 0018](docs/proposals/0018-runtime-failure-diagnostics.md)
  ([spec v0.7](docs/spec/v0.7.md) section 6.9.1). A panic, runtime error,
  failed contract, capability denial or resource limit prints the Geno frames
  that led to it, most recent call last, each as `file:line:col in name`
  positioned inside its own function (at the call it was making, or at the
  failure for the last frame), then the source line with a caret where the
  host can read the source, then the `Runtime Error: <message>` line, which
  stays last so hints still follow it:

  ```text
  Stack trace (most recent call last):
    demo.geno:21:21 in main
    demo.geno:15:14 in safe_div
        requires b != 0
                 ^
  Runtime Error: Precondition failed: safe_div(a: 8, b: 0) requires b != 0
  ```

  This holds on every `geno run` lane (the default isolated lane maps its
  compiled `main` back to Geno source in the trusted worker), `--watch`,
  `geno test -v`, and standalone compiled Python and Node CommonJS and ESM
  entry builds, which map host frames through a compact `_GENO_TRACE` table
  the compiler embeds and reads only when a failure escapes `main`: no call
  does extra work and the artifact still runs without Geno installed. Frames
  are named Geno functions (`f`, `Type.method`, `Module.f`, `<example>`
  while an example is verified and `<test>` for a call a `test` block made);
  lambdas, builtins, runtime helpers and host
  frames never appear, and standard-library files show as `std/<Name>.geno`.
  A stack of more than 20 frames keeps its first 10 and last 10 and says how
  many it left out. Recursion, step and cooperative-timeout limits, callbacks
  started by builtins, default parameter values, calls through function
  values and `async` functions get stacks too. The location and stack never
  enter the message, so no file name, position or frame name can satisfy a
  `panics "substring"` example or a property check (contract failure
  messages themselves change; see Changed (breaking)).
- Contract failures name the function, the call's argument values and the
  clause as written (`Precondition failed: safe_div(a: 8, b: 0) requires
  b != 0`), and an `ensures` failure the result
  (`Postcondition failed: shout(s: "hi") ensures length(result) > 10 (result
  was "hi!")`), identically on the interpreter, compiled Python and compiled
  JavaScript. Values are quoted where they are strings and cut to 64 code
  points by bounded renderers that stop walking a large value early. The
  arguments are always the call's: when the body rebound a parameter the
  clause reads, the message adds `; n was 6 when checked`. The clause text is
  captured at parse time (`RequiresClause.source_text`,
  `EnsuresClause.source_text`, ignored by AST equality), which also fixes the
  truncated clause of a multi-line `ensures` in property-check reports.
  `ContractViolationError` and the compiled contract exceptions also carry
  `function`, `clause_text`, `arguments` and `checked_values`.
- `geno run --json`, `geno.api.run()`/`run_path()` and the hosted server's
  `/run` report a runtime failure's `location`, a `stack` list of
  `{"function", "location"}` objects, `stack_omitted` when frames were left
  out, and a `contract` object for a failed `requires`/`ensures` (`clause`,
  `reason`, `clause_index`, `function`, `clause_text`, `arguments`,
  `result`, and `checked_values` when present); `geno test --json`
  violations gain `location`, `stack` and `stack_omitted`. A
  standard-library file is named `std/<Name>.geno` in these fields, as in
  text reports, so a hosted client never sees the server's install path.
  `Diagnostic`
  gains `stack` (`GenoStack` of `StackFrame`s) and `contract`
  (`ContractDetails`). The keys are additive: existing keys keep their
  values, codes are unchanged (a contract failure stays E499), and the one
  value that is new where it was absent is `location` on panics and other
  builtin failures. One existing value changes: a `geno test` violation's
  `message` loses its location prefix (see Changed (breaking)).
- `GENO_TRACEBACK=host` also prints the host's own traceback after the Geno
  report, under `Host traceback (GENO_TRACEBACK=host):`, on `geno run`
  (the interpreter's or the isolated worker's), in standalone compiled
  Python and in Node entry builds, for debugging Geno itself. `--json`, the
  embedding API and the hosted server ignore it.
- `scripts/run_conformance.py` accepts an `expected_diagnostic` table on a
  schema 2 `cli-json` case, stating a failing envelope's `code`,
  `message_contains`, `location`, `stack` and `stack_omitted` as path-suffix
  matches, and `conformance/v0.7` adds six `runtime-*` cases (a panic three
  calls deep, an index error, `requires` arguments, an `ensures` result,
  recursion elision and a capability denial) on `cli-process`, `cli-direct`,
  `cli-json`, `python`, `js` and `js-esm`. The compiled lanes now compile
  with the case's file name.

### Changed (breaking)

- An example's expected value can no longer be a call of the builtin `panic`
  (E330). 0.6 accepted `example 1, 0 -> panic("division")`, because `panic`
  returns `Never`, although the example could never pass: its expected value
  panics before the call is made. Such a program still compiled and ran with
  `geno compile`, `geno build` and `geno run --no-check-examples`; it no longer
  checks. `geno check --fix` migrates it. Recorded in the
  [compatibility policy](docs/operations/compatibility-policy.md#07-an-examples-expected-value-cannot-be-a-panic-call).

  ```geno
  // before (0.6)
  example 1, 0 -> panic("division")
  // after (0.7)
  example 1, 0 panics "division"
  ```

  A message that is not a string literal (`-> panic(reason)`) has no automatic
  fix: write the text literally, or drop it (`example 1, 0 panics`).
- In the default process-isolated `geno run` lane, examples and `main` share
  one output budget and one deadline (proposal 0013), with or without `--cap`.
  Output printed by examples is still never shown, but it now counts against
  the same `--max-output-length` budget as `main`'s output instead of an
  allowance of its own, so a run whose examples print a lot reaches the limit
  earlier; the example phase also runs under the time left of `--timeout`
  rather than a fresh allowance. Timeout messages still name `--timeout`.
  Recorded in the
  [compatibility policy](docs/operations/compatibility-policy.md#07-examples-share-the-isolated-runs-grant-and-budgets).
  To migrate, skip examples in an operational run or raise the limit:

  ```bash
  geno run --no-check-examples --cap env,print main.geno -- hello
  geno run --max-output-length 200000 main.geno
  ```
- `--max-file-size-bytes` and the new `--max-total-write-bytes` default by
  grant (0 without `fs`, 64 MiB with it) and, like the other process sandbox
  limits, are refused under `--unsafe` and `--json` whenever they are given,
  so an explicit `--max-file-size-bytes 0` there, which 0.6 accepted, now
  exits 1. An empty `GENO_FS_ROOTS` stops an isolated run that grants `fs`
  before launch (`Error: GENO_FS_ROOTS must contain at least one filesystem
  root`); without `fs` the variable is not read.
- Contract failure messages change from `Precondition failed for safe_div:
  requires clause evaluated to false` to `Precondition failed:
  safe_div(a: 8, b: 0) requires b != 0` (proposal 0018), which changes what
  `panics "substring"` examples match in both directions. `panics
  "Precondition failed"` and `panics "Postcondition failed"` still match;
  substrings only the old wording had (`"Precondition failed for"`, `"for
  <name>:"`, `"requires clause"`, `"ensures clause"`, `"evaluated to
  false"`) no longer do, and a substring of an argument value or of the
  clause text (`"b != 0"`) can now match a contract failure. No corpus in the
  repository uses an old substring. Recorded in the
  [compatibility policy](docs/operations/compatibility-policy.md#07-runtime-failures-report-a-geno-stack-and-contract-failures-name-their-arguments).
  To migrate, match the new prefix, or read the structured fields:

  ```geno
  // before (0.6)
  example 1, 0 panics "Precondition failed for safe_div"
  // after (0.7)
  example 1, 0 panics "Precondition failed: safe_div("
  ```
- `geno test` violation messages no longer start with a location (proposal
  0018). In 0.6 a located runtime failure in a `test` block (an index, key,
  division or contract failure), or in a file that fails while loading, had
  the message `<file:line:col>: Runtime Error: <message>`, with the file's
  host path; it is now `Runtime Error: <message>`, the form unlocated
  failures such as panics already had, in text output and in `--json`'s
  `message`. The position moves to the violation's new `location` and
  `stack`. Recorded in the
  [compatibility policy](docs/operations/compatibility-policy.md#07-runtime-failures-report-a-geno-stack-and-contract-failures-name-their-arguments).
  To migrate, read the position from `--json`'s `location` rather than
  parsing it out of `message`:

  ```text
  0.6:  "message": "/abs/ti.geno:3:12: Runtime Error: Index 5 out of bounds for list of length 1"
  0.7:  "message": "Runtime Error: Index 5 out of bounds for list of length 1",
        "location": {"file": "/abs/ti.geno", "line": 3, "column": 12, ...}
  ```
- Where Geno requires two function types to be equal (assigning a `var`,
  redeclaring a name in the same block, reassigning an `Option` or list of
  functions through a `var`, binding a generic type parameter from an
  earlier argument), a function whose inferred type lost `mutation` under
  proposal 0019 (see Changed) no longer matches one that kept it. In 0.6
  both carried `mutation`, so they matched by accident. `var f = local_sum`
  followed by `f = shared_bump`, where `local_sum` writes only its own `var`
  and `shared_bump` writes an array through a copied reference, is now E300
  "Type mismatch in assignment: expected (Int) -> Int, got (Int) -> Int with
  mutation". No repository program or benchmark solution hits this, and
  no documentation snippet besides the ones showing the break. Recorded in
  the [compatibility policy](docs/operations/compatibility-policy.md#07-local-mutation-is-not-an-effect).
  To migrate, restore the 0.6 type on the function or on the binding:

  ```geno
  // before (0.6 inferred the effect)
  func local_sum(n: Int) -> Int
  // after (0.7)
  func local_sum(n: Int) -> Int with mutation
  ```

  or `var f: (Int) -> Int with mutation = local_sum`. No automatic fix is
  offered, because either site is a valid choice.

### Changed

- A tail recursion that never ends is now a loop that never ends: the step
  limit or the timeout stops it, where 0.6 reported "maximum recursion depth
  exceeded", and its failure reports show one frame for the function (see
  self tail calls under Added, and the
  [compatibility policy](docs/operations/compatibility-policy.md#07-a-self-tail-call-does-not-nest)).
  A recursion whose result is still used reaches the recursion limit as
  before.
- A capability denial in the default `geno run` lane, in `main` or in an
  example, now ends with the isolated command when the lane can grant the
  capability (`Hint: grant it with --cap; the program stays
  process-isolated:` and `geno run --cap clock,env,print,random main.geno --
  hello`) and an unlisted environment variable with an `--allow-env` hint.
  Only `process`, `serve` and the capabilities refused on the platform still
  get `--unsafe` advice. Hints are still derived only from the worker's
  structured denial, so a forged denial text gets none. The README, guides,
  capability, filesystem and execution-surface references, `SECURITY.md`,
  the reference-app READMEs and the website now show `geno run --cap ...`,
  keeping `--unsafe` for `process`, `serve`, `stdin` and trusted code.
- Platform notes for the isolated lane: `http` is refused before launch on
  Windows ("not yet available in the process-isolated run mode on Windows")
  until proposal 0013's HTTP gate has Windows evidence, so Windows programs
  that need it keep `--unsafe --cap http,...` (trusted code only); `stdin` is
  refused on every platform (see Added); `env` names are case-insensitive on
  Windows only; and the `fs` write quotas, which count `\r\n` as two bytes on
  Windows, are the only file-size limit there.
- The process sandbox worker's validator of compiled program code also
  rejects a runtime-internal name bound by a `def`, `class`, parameter,
  `global`, `except ... as` or match pattern, not only one referenced by name.
- Runtime errors raised where the interpreter and the builtins enforce a
  `SandboxConfig` limit (`max_collection_size`, `max_integer_bits`,
  `max_output_length`), and the interpreter's error for a `Float` power
  outside the host's range, are now `geno.values.RuntimeLimitError`, a
  subclass of `GenoRuntimeError`, so a limit is told from a panic by type.
  Their messages and error codes are unchanged.
- `geno test` reads whether a failure was a `requires` or an `ensures` from
  the violation's `clause` field, not its message. A program's own
  `panic("Precondition failed ...")` is therefore reported as an `example`
  failure, not a `requires` failure.
- Runtime failure stderr (proposal 0018): the first line is `Stack trace
  (most recent call last):` whenever a stack exists, and the `Runtime Error:`
  line is last, before any hint; read that line, or `--json`, rather than the
  first. `--unsafe` frames change from `  in <name>, <call site>` (with `main`
  at its definition) to `  <file:line:col> in <name>`, the snippet moves above
  the message, and the separate `at` line appears only when there is no
  stack. Scripts that scraped frame lines should read `--json`'s `stack`.
- Standalone compiled Python and Node entry builds print the Geno report
  instead of a Python traceback into the generated file or a V8 stack of
  generated JavaScript; the status stays 1. A Node entry build now exits as
  soon as the report is printed, for an async `main` too (0.6 let pending
  async work run after an async `main` rejected), and a rejected `Async` that
  nothing awaits is reported the same way, with status 1. The entry path makes
  stdout and stderr blocking before `main` runs, as they are in compiled
  Python, so that exit loses none of the output printed before the failure,
  even through a full or slow pipe (0.6's synchronous fatal path could drop a
  queued tail). `Error.stackTraceLimit`, the `unhandledRejection` listener
  and the blocking mode are set only when the file runs as the entry point,
  so importing an ESM build changes none of them, and a CommonJS build that a host `require()`s keeps
  0.6's behaviour: a failure of its `main` propagates to the requirer (an
  async `main`'s rejection is logged with `process.exitCode = 1`, as before)
  and nothing process-wide changes. A Geno name `module` is renamed in
  JavaScript output, like `require`, so it cannot hide CommonJS's own.
  Builtins that turn a host failure into `Err` or `None` (`json_parse`, the
  `fs_*` functions, `exec`) build that host error with stack capture off, so
  the entry path's unlimited trace limit costs nothing on their success
  paths. The table and its anchor are the first two lines of
  the program's code, so `--source-map` mappings move down by two lines; the
  map format is unchanged. Browser builds and programs without `main` are
  unchanged.
- `geno test` records a runtime failure in an example as `Runtime error:
  <message>`, without the doubled `Runtime Error:` and location prefix, and
  `-v` prints the failure's frames under it. A runtime failure in a `test`
  block is `Runtime Error: <message>` with no location prefix, now that every
  failure is located (see Changed (breaking) for the located failures whose
  0.6 message had one); its stack starts with a `<test>` frame at the test
  body's call.
- The REPL prints the same runtime report for a failing input: its frames,
  with the typed input itself shown as the `<repl>` frame, then the
  `Runtime Error: <message>` line last (0.6 printed the message, then an
  `at` line).
- A failure inside a builtin (`panic`, `unwrap`, `expect`, a denial) carries
  the builtin call's location on the error itself, which the interpreter now
  sets in place, keeping the error's type, code and trusted denial tags; its
  `str()` includes the location, while `.message`, which `panics` examples
  match, is unchanged.
- Local mutation is not an effect, from accepted
  [proposal 0019](docs/proposals/0019-local-mutation-is-not-an-effect.md)
  ([spec v0.7](docs/spec/v0.7.md) sections 3.5, 6.2, 6.3 and 7.6). A
  function or lambda that changes only state its own call created is pure:
  declaring a `var`, assigning one, writing a field or element of a value it
  holds (`var q = p; q.x = 1`), and writing elements of an `Array`, `Vec` or
  `MutableMap` it allocated and never let escape (`var counts =
  array_new(n, 0); counts[i] = counts[i] + 1`) no longer contribute
  `mutation`. A function with a local accumulator can now be passed where
  `(List[Int]) -> Int` is expected (`apply(total, xs)`, `xs.map(total)`),
  where 0.6 reported E300 "expected (List[Int]) -> Int, got (List[Int]) ->
  Int with mutation", and `main() -> Unit with io` may use local `var`s, where
  0.6 reported E310. Index and field writes a caller can observe keep
  `mutation`: through a parameter's collection or a copy of it, below a
  reference-typed field or element (every `array_new(h, array_new(w, 0))`
  table), through a collection that was stored, passed to a function or
  captured, and a lambda's write to a captured variable, which charges the
  lambda and not the function that creates it. A builtin that only uses an
  owned collection (`array_to_list(counts)`, also as a pipeline stage,
  `counts |> array_to_list`) is not an escape. Effects stay static: no
  backend, diagnostic code or syntax changes, a declared `with mutation`
  stays legal, and `geno test --properties` selects the same functions.
  Messages, local-binding hover and the REPL's `:type` print the new
  inferred types, and language-server hover on a function that declares no
  effects now names the ones the checker settled on, `(function, inferred
  `with mutation`)` or `(function, inferred pure)`, so a masked function can
  be told from one that keeps `mutation`. The checker still does not charge
  mutating builtins (`vec_push`, `array_set`, `set_add`, ...) on any
  receiver, as in 0.6; the spec now records that as a known limitation, and
  closing it awaits a decision on the proposal's Unresolved Question 1. As a
  result, a function that writes its caller's collection only through such
  builtins, and that 0.6 charged only because it also updates a local `var`
  such as a loop counter, is now inferred pure; declare `with mutation` on
  it to keep the 0.6 type. `lock_piece` and `clear_lines` in
  `examples/apps/tetris.geno` and `update` in `examples/apps/notetaker.geno`
  had this shape and now declare it. `conformance/v0.7` adds
  `local-mutation-is-pure` on all seven runtime lanes and two checker cases
  that stay E300.

### Fixed

- The isolated worker compiles the Python syntax tree it already validated.
  Removing the second parse lowers peak memory use when starting a program.
  [macOS worker investigation](https://github.com/davidiach/geno-lang/issues/286)
- The VS Code extension ships `minimatch` 11.0.10, which fixes the matcher
  cache issue in 11.0.9. [Advisory](https://github.com/advisories/GHSA-3924-r96c-gp9w)
- Passing a record by value now snapshots it on the interpreter, compiled
  Python, and compiled JavaScript. A closure over the parameter no longer
  sees later field writes to the original record. Explicit reference
  collections still share identity (#243).
- `bytes_to_utf8` returns the same `Err` on every backend for bytes that are
  not valid UTF-8: `bytes_to_utf8: invalid UTF-8 encoding`. The text used to
  be the host decoder's exception message, so it differed between the
  interpreter and compiled Python (`'utf-8' codec can't decode byte 0xff in
  position 0: invalid start byte`) and compiled JavaScript (`The encoded data
  was not valid for encoding utf-8`), and so did `percent_decode` in
  `Url.geno`, which returns it.
- `parse_int` and `parse_float` accept the same text on every backend: both
  trim what `string_trim` trims, then read ASCII digits only.
  - `parse_float` no longer accepts other Unicode decimal digits on the
    interpreter and in compiled Python: `parse_float("١.٥")` and
    `parse_float("１.５")` were `Some(1.5)` there and `None` in compiled
    JavaScript, and are now `None` everywhere, as `parse_int` already was.
  - Compiled JavaScript trimmed with `String.prototype.trim`, so text padded
    with U+001C-U+001F or U+0085 was `None` there and parsed on the Python
    backends, and text with a leading or trailing U+FEFF (a byte-order mark)
    parsed there and was `None` on the Python backends. JavaScript now
    matches the Python backends in both cases.
  - The interpreter's `parse_float` returned `None` for text padded with
    U+001C-U+001F, which compiled Python parsed; it now parses it too.
- Compiled JavaScript: a `Unit` function that ended without a `return`
  yielded a value that did not equal `()`, so `nothing() == ()` was `false`
  there and `true` on the interpreter and in compiled Python. Found by
  `geno test --backend all`.
- A tuple pattern matched against a value that is not a tuple is one error:
  the names it binds no longer add "Undefined variable" errors, one of which
  carried a rename fix to an unrelated variable.
- `geno add` no longer leaves `geno.toml` declaring a dependency that was not
  installed when its process is killed partway. The new manifest is now
  published inside the journaled install transaction, after the journal that
  can restore it, so the next package command puts the previous `geno.toml`
  back, byte for byte, unless the add had committed. If `geno.toml` is edited
  while the dependency is being fetched, the add stops and changes nothing
  (#251).

- Compiled JavaScript agrees with the interpreter and compiled Python in two
  more places. A `for` loop over an `Array` iterates a snapshot, so a write
  the body makes to a later element no longer shows up in the same loop
  (#241). A field write through an element or field (`ys[0].x = 5`,
  `b.p.x = 5`) no longer changes a value that was read from the same place
  earlier and passed to a function (#242).
- A nullary constructor of a generic ADT nested in another constructor call
  type-checks. With `type Tree[T] = Leaf | Node(left: Tree[T], value: T,
  right: Tree[T])`, `Node(Leaf, 1, Leaf)` was rejected ("expected Tree[T], got
  Tree[__ctor_arg0___fresh_T_2]") as an example input, in an annotated `let`,
  as a call argument and in a generic function's body. It is now a
  `Tree[Int]`, and mistyped values such as `Node(Leaf, "x", Node(Leaf, 1,
  Leaf))` are still rejected.
- A bare nullary constructor of a generic ADT type-checks as an example input
  or a call argument of a generic function. `example Leaf -> 0` for
  `size[T](t: Tree[T])` and `g(Leaf, x)` for `g[T](t: Tree[T], x: T)` were
  rejected ("expected Tree[T], got Tree[__fresh_T_1]").
- `run_harness_from_compiled` grants the same capabilities as
  `run_harness_from_source` (`print`, `clock`, `random`), and it treats a
  compiled capability denial as a refusal rather than a panic. A panics
  example of a function whose call is denied now fails in both runners, as it
  does under `geno test`. Compiled `panic`, `option_expect` and
  `result_expect` mark their exception as a panic, so a panic whose message
  reads like a resource limit (`panic("List size exceeds limit (1 > 0)")`)
  is a panic in the compiled harness too, not the collection size limit.
- A `?` that propagates `None` or `Err` inside a `requires` or `ensures`
  clause is a contract violation in compiled Python and JavaScript, as it is
  in the interpreter (the message ends in `('?' propagated None/Err)`).
  Compiled Python let its internal
  `_PropagateReturn` escape the function (and a caller that used `?` then
  returned the propagated value); compiled JavaScript returned from the
  function silently.
- A list or map literal whose first element has an open type completes it
  from the other elements. `let d: List[Tree[Int]] = [Leaf, Node(Leaf, "s",
  Leaf)]`, `let d: List[Option[Int]] = [None, Some("s")]` and `[Ok(1),
  Err("x")]` under `List[Result[Int, Int]]` passed `geno check` and failed at
  run time with a host error (`"s" + 1`); they are now type errors, and
  `let d = [None, Some(1), Some(2.5)]` infers `List[Option[Float]]` instead
  of asking for an annotation.
- A node parsed from an f-string interpolation carried a location relative
  to the interpolation (line 1), so a type error or a runtime failure inside
  `{...}` pointed at the file's first line. The parser now rebases the
  interpolation's tokens onto the source; parse errors inside an
  interpolation are located as before.
- Compiled Python showed an `ensures` failure's result with the host `str()`
  (`result was hi!`), where the interpreter and JavaScript showed `"hi!"`;
  all three now render it the same way (proposal 0018).
- `geno test --json` reported a runtime failure in an example as
  `"Runtime error: Runtime Error: boom"`; it is now `"Runtime error: boom"`.
- A step-limit or cooperative-timeout message raised inside a
  standard-library function ended in the library's installed host path
  (`... at /usr/lib/.../geno/std/List.geno:20:40`), which the hosted
  server passed on to clients; it now ends in `std/List.geno:20:40`, as
  every runtime report names the standard library (proposal 0018).
- Language-server hover on a local binding showed the type the checker
  recorded in its first pass, where every unannotated function still looks
  pure: `let g = bump` hovered as `g: (Int) -> Int` while the next use of
  `g` showed `with mutation`. A later record for the same binding now
  replaces the earlier one, so hover shows the final pass's type, and the
  first pass's type stays when the final pass stopped at an error.

Fixed in the 0.7 release review:

- `geno test --backend js` passed an `example ... panics` whose call threw
  a JavaScript `ReferenceError` because Node lacks the builtin
  (`sleep_ms`, `stdin_read_all`), with exit status 0, where the interpreter
  and `--backend python` failed it. A host's own error (a JavaScript
  `TypeError` or `ReferenceError`, a Python `NameError`) now fails a panics
  example instead of satisfying it. A browser program's examples still run
  on `--backend js|python`, where its canvas builtins have stubs.
- Under `geno test --backend js`, JavaScript's integer limits (`Exponent
  too large`, an operator's `... exceeds JavaScript safe integer range`)
  satisfied a panics example; they are resource limits, as on the other
  backends. A builtin's result past that range (`floor`, `float_to_int`)
  stays a panic, as on the interpreter and in compiled Python. The
  JavaScript runtime now marks its panics, as compiled Python does, so a
  panic worded like a limit stays a panic there too.
- Killing `geno test --backend python|js` with SIGTERM or SIGHUP left the
  running case's process behind, at full CPU and with no timeout, and its
  scratch directory; both are now cleaned up. A signal the process ignores
  (`nohup`) or an embedder handles is left as it is. A compiled case's
  capability denial no longer advises `pass '--cap env'`, which `geno test`
  does not take.
- Compiled JavaScript rejected a field write through a negative index
  (`arr[-1].x = 50`, "Index -1 out of bounds for assignment") that the
  interpreter and compiled Python accept; a regression from #259.
- A field write through a tuple element (`t.0.x = 5`, `arr[1].0.x = 99`)
  changed a value read from the same place earlier on the interpreter and
  in compiled Python, while compiled JavaScript, since #259, did not. Every
  backend now gives the write its own copy of the one element it goes
  through, as [runtime semantics](docs/reference/runtime-semantics.md)
  describes; a whole tuple variable passed as an argument therefore keeps
  what it held on every backend.
- Compiled JavaScript's `ceil`, `floor` and `float_to_int`, and an extern
  whose host returned `-0`, produced an Int negative zero, which a Float
  format spec or `int_to_float` showed as `-0.0`. An Int is never `-0`
  now.
- On compiled JavaScript, `json_decode` of an integer literal past the
  safe range (`9007199254740993`) failed even for a `Float`, which accepts
  any JSON number on the other backends; it now decodes as a Float. An
  `Int` or `JsonValue` target still gets the documented JavaScript error.
- An assignment or compound assignment whose target goes through a slice
  (`xs[1:] = ys`, `xs[1:][0].x = 50`, `ps[1:][0].x += 1`) is now an error at
  the slice (E202), even on a `let`. Before, the write was accepted and
  silently lost on every backend. `xs[1:][i].x += 1` and
  `a[xs[1:][0]] += 1` no longer say the target "cannot call a function",
  and an invalid assignment target is reported at its `=`, not on the next
  line.
- A loop or comprehension over something that is not a List reports one
  error, without a follow-on "Tuple pattern used with non-tuple type: Any".
- The E330 fix handles parentheses around the expected value:
  `example 1, 0 -> (panic("division"))` and `example 1 -> panic(("boom"))`
  become `example 1, 0 panics "division"` and `example 1 panics "boom"`,
  not a parse error.
- `geno check --fix` for Python-style loop names wraps the whole pattern
  list: `for i, _ in`, `for _, s in` and `for i, (x, y) in` become
  `for (i, _) in`, `for (_, s) in` and `for (i, (x, y)) in`, in loops and
  comprehensions.
- The interpreter walked every argument of every call against the
  collection and integer limits, even one that was the very value the
  calling function was bound with, so a self tail call threading a List or
  Vec cost the collection's size per iteration: summing a 20,000-element
  list by tail recursion timed out on `geno run --unsafe`, `geno test`, the
  embedding API and the hosted server. A value passed on unchanged, or
  handed to a builtin such as `length`, is no longer walked again (field
  assignment now checks what it writes, as index assignment and the
  mutating builtins do), and that sum takes 0.4 s.
- An Int too large for a Float under an `f`, `e` or `%` format spec raised
  a host `OverflowError` (a Python traceback on `geno run --unsafe`, an
  exception out of `geno.run()`); it is now the runtime error
  `int_to_float` reports, `int too large to convert to float`.
- An Int of more than 4,300 digits, which Geno allows up to
  `max_integer_bits`, could not be written as text on Python 3.11 and
  later: `to_string(2 ** 15000)` raised the host's `ValueError`, `geno
  test` logged an internal error for one in an f-string, and an `example
  ... panics` on such a conversion passed. Every Int-to-text path of the
  interpreter and compiled Python now writes any allowed Int, without
  changing the process-wide limit, including a Map key holding one and the
  shift and exponent limit messages, and `json_parse` reads one back.
- An extern's Python host could return an `int` or `str` subclass (an
  `IntEnum` or `StrEnum` member) that reached Geno unchanged, so
  `status(404) == 404` was false on the interpreter and true in compiled
  Python; extern results are now plain values, read without running a
  method the subclass overrides. Compiled Python applies
  `max_integer_bits` to extern Int results, as the interpreter does, and a
  JsonValue argument nested past 320 levels names the extern on every
  backend.
- In the process-isolated `geno run` lane, a denied extern call's hint no
  longer prints a ready-to-paste `geno run --unsafe --cap ...,ffi,...`
  command for an untrusted program; it says the lane never grants `ffi`
  and names `--unsafe --cap ffi` in words, for trusted code only.
- The hosted server refused to start with `ffi` allowed only when the name
  was written exactly; `" ffi"` or `"ffi "` slipped past the check (each
  `/run` asking for it still failed). The check now runs after
  normalization. The server also records a POST's metrics before writing
  its response, so `/metrics` read right after a response counts it.
- Typed JSON decode errors and `json_encode_pretty` /
  `json_stringify_pretty` wrote a lone surrogate raw on the interpreter and
  compiled Python and as `\ud800` in compiled JavaScript; every backend now
  writes `\ud800`, so the messages are identical.
- Compiled Python let a program bind `__builtins__` (`let __builtins__ =
  1`), which broke every later function; a Python `__x__` name is now a
  reserved runtime name there, so `geno check` rejects it. The isolated
  worker's validator also treats import aliases as binding forms.
- Compiled Python's `json_to_string` wrote `Some(5)` as
  `{"_tag":"Some","value":5}`; it writes `5`, as the other backends do.
- An index out of bounds names the index as written on every backend:
  `xs[-5]` on a three-element list is "Index -5", not "Index -2".
- Language-server rename, references and highlights returned duplicate,
  overlapping edits for a compound assignment's target (`total += x`,
  `arr[i] += x`, `p.x *= 2`); each use is now recorded once.
- The `geno` command no longer prints a `BrokenPipeError` traceback when the
  reader of its output goes away, as in `geno run --json app.geno | head`.
  It stops writing and exits with status 1.

## [0.6.0] - 2026-10-25

### Changed

- Promote the qualified 0.6.0-rc.5 feature set to a non-prerelease version
  under [accepted proposal 0014](docs/proposals/0014-0.6-stable-promotion.md)
  and its [RC.5 baseline amendment 0016](docs/proposals/0016-0.6-rc5-promotion-baseline.md).
  Promotion changes release metadata and documentation, with no additional
  language, runtime, dependency, or supported-target changes.
- Make [the 0.6 specification](docs/spec/v0.6.md) the normative pre-1.0 contract
  for its series. Keep older specifications and frozen conformance corpora.
- Retain the project's Preview maturity and Alpha package classifier. This
  release does not claim serious-beta or organizational production readiness.

### Fixed

- Include the RC.2 and RC.3 fixes for lambda capture, callback inference,
  floating-point argument semantics, JavaScript JSON formatting, Windows
  package cleanup, TypeScript Option declarations, and imported constructor
  collisions (#188, #189, #190, #191, #194, #195, #209).
- Retain RC.4's faster compiler startup: reuse generated prelude bindings only
  for the exact source hash, preserving the original parser and safety checks (#220).
- Include RC.5's patched Python build minimum and MSAL publishing-tool
  dependency override (#222).
- Make the worker startup-timeout regression test tolerate slow CI scheduling
  while preserving its assertions and production timeout behavior (#216).

### Migration and known limitations

- Users upgrading from 0.5 should follow the [0.6 migration notes](#migration-to-06).
- Pre-existing Git objects hardlinked outside a checkout remain protected and
  may require manual cleanup. New dependency clones avoid shared hardlinks.

## [0.6.0-rc.5] - 2026-10-25

Fifth release candidate for the frozen 0.6 language contract. It includes the
dependency and build security fixes merged after RC.4; stable promotion remains
held for fresh qualification and an explicit promotion-baseline amendment.

### Security

- Raise the isolated Python build requirement to setuptools 84.1.0, matching the
  existing release-tool pin and excluding vulnerable older build backends.
- Update VS Code publishing tooling to patched MSAL Node 7.1.1 with a scoped
  Azure Identity override. The override crosses Identity's declared major-version
  range; initialization, extension tests and packaging are validated, while live
  authenticated publishing is not claimed.

The Geno runtime, frozen language contract, capabilities, targets and performance
budgets are unchanged from RC.4. No new source migration is required.

## [0.6.0-rc.4] - 2026-10-24

Fourth release candidate for the frozen 0.6 language contract. Stable promotion
remains held until fresh qualification and an explicit promotion-baseline update.

### Fixed

- Avoid reparsing the compiler-owned Python runtime prelude during compiler
  startup. A generated binding inventory is used only when the exact source hash
  matches; modified sources retain the original parser and reserved-name checks.
  Backend validation, dependency versions, and performance budgets are unchanged.

## [0.6.0-rc.3] - 2026-10-24

Third release candidate for the 0.6 series, retaining the frozen 0.6 language
contract and the migration guidance below. This remains a prerelease for
evaluation.

### Fixed

- Remove Windows package transaction backups and replaced checkouts containing
  read-only Git object files. New clones keep Git objects private even with
  local URL rewrites; cleanup preserves path containment and reports unrelated
  failures (#190).
- Describe JavaScript `Option[T]` values in generated TypeScript declarations
  as the actual tagged `Some`/`None` union, including parameters and nested
  values (#195).
- Reject conflicting constructor names exposed by unaliased imports
  consistently in project and embedding API checks, before interpretation or
  compilation. Diagnostics retain the original type declaration location;
  repeated, diamond, private and aliased imports preserve their existing scopes
  (#209).

## [0.6.0-rc.2] - 2026-10-24

Second release candidate for the 0.6 series. This remains a prerelease for
evaluation under the same frozen 0.6 language contract and migration guidance
as 0.6.0-rc.1.

### Fixed

- Preserve floating-point argument semantics when an interpreter function is
  called through a contravariantly typed alias, matching both compiled
  backends (#191).
- Preserve lexical capture when nested block lambdas are compiled to Python
  and JavaScript (#188).
- Preserve valid object fields when JavaScript formats pretty JSON (#194).
- Use the expected callback return type when checking block-lambda returns,
  including branches that return `None` before `Some` (#189).

### Known limitations

- Generated TypeScript declarations describe `Option[T]` as `T | null`, while
  the JavaScript runtime returns tagged `Some` and `None` values. TypeScript
  consumers must handle the runtime representation explicitly until #195 is
  fixed.
- Projects importing same-named constructors from different modules can pass
  checking and interpretation but fail in generated Python or JavaScript.
  Keep constructor names distinct across imported modules until #209 is fixed.
- On Windows, package-update cleanup can leave transaction backups containing
  read-only Git object files. The installed dependency contents are unaffected
  (#190).

## [0.6.0-rc.1] - 2026-10-24

Release candidate for the first publication of the 0.6 series, which implements
the [Geno 0.6 upgrade roadmap](docs/proposals/0003-geno-0.6-language-upgrade.md)
and accepted proposals 0004-0012. It is a **prerelease**: it breaks source
compatibility with 0.5 (see "Changed (breaking)" and "Migration to 0.6"), so it
is published for evaluation first and taken to 0.6.0 by a promotion proposal,
as 0.5.0-rc.1 was. Its contract is [docs/spec/v0.6.md](docs/spec/v0.6.md),
which becomes normative at that promotion, and its frozen corpus is
`conformance/v0.6`; `docs/spec/v0.5.md` and `conformance/v0.5` are retained
unchanged.

### Added

- Generic functions ([proposal 0004](docs/proposals/0004-generic-functions.md)):
  `func first_or[T](xs: List[T], fallback: T) -> T`. Calls, example clauses and
  uses as a value each infer the type arguments. Inside the function a type
  parameter is opaque: values can be passed on, stored, compared with `==`,
  printed and converted with `to_string`, but arithmetic, ordering and use as a
  `Map` key or `Set` element are rejected. New diagnostics: E320 for an invalid
  type parameter list (duplicate, shadowing a type, unused, or on `main` or an
  impl method) and E321 for a generic function used as a value whose type
  arguments nothing determines. The JavaScript backend compiles a copy of a
  generic function for each way its type arguments contain `Float`, so a `Float`
  passed through a type parameter prints as `2.0` on every backend. TypeScript
  declarations declare the type parameters.
- Bounds on type parameters
  ([proposal 0005](docs/proposals/0005-type-parameter-bounds.md)):
  `func largest[T: Ord](xs: List[T], fallback: T) -> T`. `Num` permits
  arithmetic, `Ord` ordering and `Hash` use as a map key or set element; a trait
  name permits calling that trait's methods. `Num` implies `Ord`, which implies
  `Hash`. Errors about a missing bound name the bound to add. New diagnostics:
  E322 for an unknown bound and E323 for a type argument that misses one.
- Method-call syntax
  ([proposal 0006](docs/proposals/0006-method-call-syntax.md)):
  `xs.map(f).filter(g).length()`, `s.trim().to_upper()`, `opt.unwrap_or(0)`,
  `v.push(x)`. The receiver's type chooses among trait methods, the program's
  own functions, and builtins, including the prefixed ones (`opt.map` calls
  `option_map`). Fields of function type keep precedence. Unknown methods are
  reported with a suggestion instead of "Unknown field" followed by "Cannot
  call non-function type: Any".
- Types inferred from context
  ([proposal 0007](docs/proposals/0007-contextual-type-inference.md)): lambda
  parameters (`xs.map(fn(x) -> x * 2)`, `fn(acc, x) -> acc + x`), `for` and
  comprehension variables (`for x in xs do`, `[x * 2 for x in xs]`) and tuple
  destructuring (`let (a, b) = pair`) may omit their types. A lambda in a call
  is checked after the call's other arguments, so `apply(fn(x) -> x * 2, 21)`
  works. Function signatures still require annotations.
- If expressions, or-patterns, tuple fields and map literals
  ([proposal 0008](docs/proposals/0008-expression-ergonomics.md)):
  `if c then a else b end if` as a value, `| Red | Orange -> ...` arms,
  `pair.0`, and `{"a": 1}` / `{}`. The language tour documented `{}` for an
  empty map in 0.5, but it did not parse.
- `panic(message)` ends the program with `message` (E414 in the interpreter)
  and has type `Never`, so it fits in any branch and ends a path for
  return-path analysis ([proposal 0009](docs/proposals/0009-result-only-errors.md)).
- `main() -> Result[T, E]`: an `Err` is written to stderr as `Error: <error>`
  with exit status 1, and an `Ok(v)` behaves as a `main` returning `v`, so `?`
  works at the top level of a program. Embedding APIs return the raw `Result`;
  `geno run --json` reports it raw and exits 1 on `Err`
  ([proposal 0009](docs/proposals/0009-result-only-errors.md)).
- Total accessors `xs.get(i)`, `xs.first()` and `xs.last()` (`list_get`,
  `list_first`, `list_last`) return `Option`. `r.unwrap()`, `r.expect(message)`
  and `opt.expect(message)` (`result_unwrap`, `result_expect`, `option_expect`)
  turn a failure into a panic when it can only mean a bug.
- A coherent standard library
  ([proposal 0010](docs/proposals/0010-coherent-standard-library.md)):
  `length()` works on every collection; `Map` gains `contains_key`, `remove`,
  `keys`, `values` and `length`; `xs.sort()` needs no comparator; and a free
  call resolves like the method call it spells, so `map(opt, f)` calls
  `option_map`.
- `geno migrate [path] [--check | --diff]` rewrites 0.5 source for 0.6 wherever
  the rewrite preserves behavior (`throw "x"` to `panic("x")`, `.unwrap()` on
  the I/O builtins that now return `Result`, removed builtins to their
  replacements) and lists what needs a person, such as `try`/`catch`.
- Host names are Geno names
  ([proposal 0011](docs/proposals/0011-host-names-and-runtime-limits.md)): a
  program may name a function `len`, a local `list`, a parameter `console` or
  a constructor `Error`, and a top-level `func max` or `let min` shadows the
  builtin on every backend. The compilers emit such names with a `_g` suffix;
  values still print and match by their Geno names. Underscore-prefixed
  runtime internals stay reserved.
- Default limits that run ordinary programs: call depth 10,000 (was 500) and
  20,000,000 interpreter steps (was 1,000,000) on every local lane, including
  standalone compiled Python scripts and `geno test` examples. Before Python
  3.12 a deep run gets a thread with a large enough stack instead of crashing,
  except in the default process-isolated `geno run` on platforms other than
  Linux: its worker cannot start a thread, so it keeps the recursion limit
  within its stack and a very deep run stops with a recursion error. Use
  Python 3.12 or later, or `--unsafe` for trusted code, to run deeper there.
  The hosted server keeps call depth 500 (`GENO_MAX_RECURSION_DEPTH`).
- Diagnostics carry fixes when the correction is unambiguous: a rename for
  every "Did you mean" suggestion (names, methods, fields, types,
  constructors), argument names for an all-positional call to a function with
  three or more parameters, a missing `then`/`do`, and `let mut`, `True`/`False`,
  `++` and `elif` rewritten to Geno, each with a message that names the Geno
  form. `geno.check()` returns them (`Diagnostic.fixes`), `geno check` prints
  them, `geno check --fix` applies them, and the language server offers them
  as quick fixes over the exact text they replace. An unknown method or field
  is now reported at its name instead of at the receiver.
- Membership and list concatenation
  ([proposal 0012](docs/proposals/0012-what-models-reach-for.md)):
  `x in xs`, `c in "aeiou"`, `key in m`, `x in set` and `x not in xs` are
  comparison operators, and `xs + ys` concatenates two lists of one element
  type (a `List[Int]` joining a `List[Float]` as Floats). Both run through the
  builtins they spell (`contains`, `string_contains`, `map_contains_key`,
  `set_contains`, `concat`) with identical output on every backend.
- Everyday operations models reach for
  ([proposal 0012](docs/proposals/0012-what-models-reach-for.md)):
  `min(a, b)`; `xs.sum()` (Int, or Float for a `List[Float]`, `0.0` when
  empty), `xs.min()` and `xs.max()` (Option, also `min(xs)`, `max(xs)`),
  `xs.is_empty()` (also on strings, maps and sets), `xs.index_of(x)`,
  `xs.count(pred)`, `xs.unique()`; `s.reverse()`, `s.lines()`, `s.words()`
  and the ASCII tests `is_digit`, `is_alpha`, `is_alphanumeric`,
  `is_whitespace`, `is_upper`, `is_lower`; `range(n)`; and
  `m.get(key, default)`. A free call rejected by its argument count
  (`max(xs)`) resolves as the method call it spells, like one rejected by
  its argument type. `conformance/v0.6` adds `familiar-idioms`.
- A method call names its arguments only when it writes three or more: the
  receiver before the dot no longer counts, so `xs.fold(0, f)`,
  `s.replace("a", "b")`, `xs.slice(1, 3)` and `m.insert(k, v)` are accepted.
- `n.to_float()` and `f.to_int()`: `Int` and `Float` methods reach the
  `int_` and `float_` builtins.
- Another language's name for an operation is fixed to Geno's for the
  receiver: `s.chars()`, `ord(c)`, `chr(n)`, `xs.skip(n)`, `m.items()`,
  `m.has(k)`, `m.put(k, v)`, `opt.flat_map(f)`, `"3".to_int()` and others.
  `pow(a, b)`, `s * n` and `", ".join(parts)` get a hint naming the Geno
  form. An edit-distance fix is no longer attached when the names are
  different words (`set`/`get`, `is_upper`/`to_upper`), and a short name gets
  no far-fetched "Did you mean".
- More fixes for habits from other languages: `&&`, `||`, `!`, `=>`, `#`,
  `null`, `else:`, `if c:` and `lambda x: body` are each reported with the
  Geno form and fixed to it; `len`, `str`, `upper`, `strip`, `startswith` and
  similar names are renamed to Geno's builtin; a bare `end` gets its keyword;
  a function whose body ends with a value of its return type gets the missing
  `return`. A missing `then`/`do` is reported at the end of the line it
  belongs on, and a missing return type on the signature. A "Did you mean"
  fix is now attached only when the candidate is unique and one edit away (two
  for names of six letters or more), and a swap of adjacent letters counts as
  one edit, so `lenght` suggests `length` rather than `height`.
- `geno.fix(source)` applies the fixes `geno.check()` reports until none is
  left and returns the fixed source, the number applied and its check
  (`FixResult`).
- Seeded-mistake results (`docs/benchmark/seeded-mistakes.md`,
  `scripts/seeded_mistakes.py`): 27 mistakes models carry over from other
  languages, seeded into the 78 benchmark reference solutions. All 840
  mutants are rejected and reported on the mistake's line, and `geno.fix`
  repairs every mutant of the 25 mistakes that have a fix with no change in
  what the program computes. No model or API key is needed to reproduce it.
- The LLM benchmark speaks 0.6: the Geno prompt carries the rules from
  `docs/llm-prompting.md` (a test keeps them identical) and a reference
  program checked to pass its examples; repair prompts list Geno errors with
  code, line, column and fix; and every run records pass@1 after `geno.fix`
  ("autofix", no model call) beside pure pass@1. `scripts/publish_benchmark_results.py`
  publishes the repair conditions.
- The language server knows the checked program: hover shows the type of
  every local, parameter, inferred lambda and loop variable, pattern binding
  and tuple field, and for a method call the function it resolves to;
  completion after `.` lists the receiver's methods and fields (also while the
  line being typed does not parse); go-to-definition reaches a local's binding
  and a trait method's implementation; signature help works inside method
  calls. The formatter, language server, test runner and docs generator are
  Stable.
- `geno fmt` is Stable and canonical: it also normalizes spacing between
  tokens (one space around binary operators and `->`, after `,` and `:`, none
  inside brackets or before a call's `(`), indents a match arm's body under
  its `| pattern ->`, indents method-chain and operator continuation lines,
  and collapses runs of blank lines. Every Geno program in the repository is
  kept in this form, and a test enforces it.
- Arithmetic on an operand that already failed to type-check no longer adds a
  second "Cannot apply '+' to Any and Int" error.
- The standard library is generic throughout: `List`, `Option` and `Result`
  work at any element type, `Map` at any hashable key type and `Math.abs`,
  `min`, `max` and `clamp` at `Int` or `Float`, instead of `Int` or `String`
  only. The checker no longer substitutes builtin signatures for them.
- `geno check` warns when a `let` or `var` redeclares a mutable variable from
  the same or an enclosing block (W300), as in `var y = f(y)` inside a loop
  where `y = f(y)` was meant. The program still passes. The warning is
  printed to stderr, returned by `geno.check()` and `geno.check_path()` with
  `Severity.WARNING`, and published by the language server. It covers the
  project's own modules, not the standard library or installed dependencies.

### Changed (breaking)

- One error model ([proposal 0009](docs/proposals/0009-result-only-errors.md)):
  `throw`, `try`/`catch` and the `throw` effect are removed. Each is rejected
  with the new E205 and a message naming its replacement. A runtime error,
  failed contract or resource limit can no longer be caught by the program.
- `fs_read_text`, `fs_write_text`, `http_fetch` and `http_post` return
  `Result[T, String]` instead of raising on I/O, path-policy and network
  failures, like `fs_list_dir` and `http_request` already did. Embedding
  `host_callbacks` for them keep returning the plain value and raising on
  failure; the API wraps both.

- `string_index_of` and `string_last_index_of` (`s.index_of(t)`) return
  `Option[Int]` instead of `-1` for "not found".
- Removed builtins: `square`, `is_positive`, `is_sorted`, `is_permutation`,
  `is_numeric_string`, `repeat_string`, `contains_substring` and
  `sort_strings`. Calling one reports E302 with its replacement.
- A block closer's `end` and its keyword must be on the same line. `end` with
  `if` on the next line was read as `end if`, so a bare `end` (Ruby, Lua)
  silently swallowed the next `if`, `for` or `while` statement's keyword. It
  is E201 at the `end`, with a fix that adds the keyword.

### Migration to 0.6

Run `geno migrate` first; it performs every rewrite below that is mechanical
and lists the rest.

- An uncaught `throw "message"` becomes `panic("message")`; the diagnostic text
  is unchanged.
- A thrown and caught user error becomes `return Err(MyError(...))` from a
  function returning `Result[T, MyError]`, handled with `match` or `?`.
- A `try`/`catch` around a runtime error becomes a check (`xs.get(i)`,
  `if d != 0 then`) or is removed and left to panic.
- Delete `throw` from effect lists.
- `string_index_of(s, t)` becomes `s.index_of(t)` with a `match`, or
  `.unwrap_or(-1)` to keep the sentinel.
- `square(x)` becomes `x * x`, `repeat_string` becomes `s.repeat(n)`, and so on
  per the E302 message.
- `let text = fs_read_text(path)` becomes `fs_read_text(path)?` in a function
  returning `Result`, a `match`, or `fs_read_text(path).unwrap()` to keep 0.5's
  failure behavior. The same applies to `fs_write_text`, `http_fetch` and
  `http_post`.

### Fixed

- A lambda in a pipeline stage takes its parameter types from the piped
  value, as it does in a call: `xs |> filter(_, fn(x) -> x > 1)` and
  `xs |> fold(_, 0, fn(acc, x) -> acc + x)` type-check instead of asking for
  annotations.
- A failing `example` clause is reported with its own code, E409, instead of
  E499.
- `geno doc` renders tuple types as Geno writes them, `(A, B)`, instead of
  `Tuple[A, B]`.
- Building or walking a linked structure is linear again: the interpreter no
  longer re-walks a whole value at every call to enforce collection limits,
  and compiled Python no longer scans lists to track identity. A 9,000-node
  list took over 30 seconds to build in the interpreter.
- A JavaScript program's `func max` no longer replaces the runtime's own
  `max_`, and 28 builtin names that one backend accepted as user functions
  and the other rejected now compile on both.
- `import List` no longer makes `length("abc")` a type error, and `import
  Option` no longer breaks `map` on a list: an unqualified standard-library
  import leaves always-available builtins their meaning.
- `geno.run()` and `geno.check()` resolve an imported standard-library module
  (`import List`) as `geno run` does; they ignored it before.
- After a parse error, recovery no longer stops at the `func` of `end func`,
  which reported a spurious "Expected function name" and skipped the next
  definition.
- Imports are not transitive. 0.5 accepted a call to a function from module `A`
  in a program that imported only a module `B` which imports `A`; the program
  ran in the interpreter and failed with a name error in compiled Python and
  JavaScript. `geno check` now rejects the call and suggests `import A`.
- An imported module no longer sees the entry program's functions or imports in
  the interpreter. A module that called the builtin `length` ran another
  module's `length` instead whenever the entry program imported one, while
  compiled Python and JavaScript called the builtin.
- An exported function whose signature contains a tuple, such as
  `export func pair(x: Int) -> (Int, Int)`, is no longer rejected as exposing a
  non-exported type `Tuple`.
- `http_listen` dispatches `OPTIONS` and `PATCH` requests to routes registered
  for them in the interpreter and in generated Python. Before, both methods
  were answered with 501 Unsupported method, so CORS preflight handlers never
  ran. Unregistered paths still return 404.
- `json_stringify`, `json_stringify_pretty` and `json_to_string` check the
  collection size limit before building their output. Before, the whole string
  was built first, so a value that repeats one subtree or string many times,
  or a very large `indent`, could use far more memory than the limit and run
  past the timeout. In the interpreter, a value that repeats a subtree is now
  converted once instead of once per repeat.
- `json_stringify_pretty` treats an `indent` above 10 as 10 in the interpreter
  and in generated Python, as generated JavaScript already did.
- Generated JavaScript renames variables, parameters and functions named
  `eval` or `arguments`, which strict-mode JavaScript forbids. Before, such a
  program compiled but Node.js rejected it with a SyntaxError. A constructor
  field with either name is now a JavaScript compile error, as `class` already
  was.
- Reference apps:
  - geno-form stacks its fields and highlights the active tab.
  - tetris.geno draws all seven pieces correctly and fits the default canvas.
  - App READMEs use `geno run --unsafe --cap`.

## [0.5.0] - 2026-10-14

### Changed

- Promote the frozen 0.5.0-rc.1 feature set to a non-prerelease version under
  [accepted proposal 0002](docs/proposals/0002-0.5-stable-promotion.md) (#177).
  The project lead waived the waiting periods and external human review for
  this promotion; all technical release requirements remain in force.
- Retain the RC's module-level constants, named constructor arguments,
  single-execution async values, stricter type/import validation, and backend,
  formatting, hosted-runtime, and exact-integer JSON fixes described below.
  This promotion changes release metadata and documentation only.
- Geno remains a preview project with the existing pre-1.0 compatibility
  policy and Alpha package classifier. A non-prerelease version does not
  confer serious-beta qualification.

### Migration from 0.4

- A successful `main() -> Int` selects the process exit status modulo 256:
  `2` and `258` exit 2; `0 - 1` exits 255. Its value is no longer printed
  as `=> N`. Print a value and return `Unit` when output is intended.
- JSON mode retains the raw result while exiting with the normalized status.
  Allow intentional nonzero exits in `set -e` or `check=True` callers.
  Printed output requires `--cap print` in JSON mode and
  `RunConfig(capabilities={"print"})` when embedding.
- Embedding still returns the raw value without terminating the caller.
  Generated Python and Node ESM imports remain inert; browser artifacts keep
  their existing display behavior.
- Parameterized entrypoints, ambiguous bare imports, duplicate types or
  constructors, builtin type-name reuse, and duplicate impl methods are
  rejected. Async computations execute once even when awaited repeatedly.
  See the RC.1 migration notes below and [0.5 specification](docs/spec/v0.5.md).

## [0.5.0-rc.1] - 2026-10-14

Release candidate prepared for the first publication of the 0.5 series. It carries accepted
proposal 0001. It is a **prerelease**, because that proposal's Rollout section
permits the executable entrypoint change to be published only as a v0.5
prerelease with curated breaking-change notes; taking it stable needs a new
proposal amending that direction.

`0.5.0-rc.0` below opened the series and was never published, so everything
recorded under it ships here too: module-level constants, the normative
`docs/spec/v0.5.md`, and the `conformance/v0.5` corpus.

### Changed

- **`geno run` honors a `main() -> Int` result as its exit status.** The result
  is normalized modulo 256, so `return 2` exits 2, `return 258` exits 2 and
  `return 0 - 1` exits 255, and it is no longer printed as a `=> 2` line. All
  three lanes agree: the default process-isolated run, `--unsafe`, and `--json`.
  Output written before the result still arrives, and a normal nonzero status
  carries no traceback and no diagnostics. `main() -> Unit`, a missing `main`
  and any other declared return type keep exiting 0, and a non-`Int` result is
  still displayed. This implements section 4.1.1 of `docs/spec/v0.5.md` and is
  a breaking change for anything reading `=> N` from stdout or expecting 0 from
  a program whose `main` returns a nonzero `Int`. (proposal 0001, #105)
- `geno run --json` keeps reporting the **raw** value: `258` stays `258` in the
  envelope while the process exits `2`, with `ok` true and no diagnostics.
  Nothing that is not a process boundary gained a status: `geno.api.run()`,
  `compile_and_exec()`, the generic `ProcessSandbox` and the hosted server
  return the raw result and never terminate their caller. `RunResult` gained
  `entrypoint_kind` so a caller that *is* a boundary can derive a status
  without resolving the program again.
- The standalone compiled Python artifact, the standalone Node script and
  directly executed Node ESM report an `Int` `main` result as their exit status
  too, normalized the same way and no longer printed. The Python artifact applies
  it under `if __name__ == '__main__'` only, and Node sets `process.exitCode`
  rather than calling `process.exit`, so buffered output still flushes and
  importing either artifact remains inert.
- Browser-targeted JavaScript keeps displaying an `Int` result, because it has no
  process boundary. The compiler selects that from the target profile, so a
  bundler's `process` polyfill cannot turn a browser artifact's displayed result
  into an exit status.
- The self-hosted CLI in `selfhost/Main.geno` applies the same contract at its
  own boundary: an inner program's `Int` result becomes the status `cmd_run`
  returns, normalized once, and every other kind stays success with the value
  left unprinted, which is what that adapter has always done.
- `conformance/v0.5` now carries this contract rather than pytest alone. The
  corpus runner gained schema 2 -- `expected_exit_status`, `expected_stderr` and
  `expected_stderr_contains`, `expected_exit_class` and `expected_json_value` --
  and runs seven executable boundaries: the in-process embedding lane, the three
  `geno run` lanes, standalone compiled Python, the Node script and directly
  executed Node ESM. Ten cases carry the `Unit`, `Int` and no-`main` rows of the
  section 4.1.1 result table on every one of those boundaries, including a type
  alias for `Int`, an `async main` and a synchronous `main` that awaits, since
  classification reads the resolved return type. The table's remaining row stays
  in `geno/tests/test_exit_semantics.py`, because a `main` returning some other
  type displays a host's own repr rather than text a case can state; so does
  entry-module ownership, which needs a second module on disk. Schema 1 keeps
  loading, so the frozen `conformance/v0.4` corpus is untouched, and a run whose
  target selection matches no case is now an error instead of an empty pass.

### Migration

A `main() -> Int` whose integer was there to be *seen* prints it and returns
`Unit` instead:

```geno
func main() -> Int
    return double(21)
end func
```

becomes

```geno
func main() -> Unit
    print(double(21))
    return ()
end func
```

`print` takes an `Int` directly and emits the same digits the `=> 42` line used
to. `geno run` grants `print` by default, and so does `--unsafe`, so neither
form needs a new flag; the fail-closed lanes -- `geno run --json` and the
embedding API -- grant nothing, so a program migrated this way needs
`--cap print` there.

A program that meant its integer as a *status* keeps `main() -> Int` and stops
reading stdout for it: the value is what the shell reports as `$?`, modulo 256.

`geno run --json` needs the same attention, in the other direction. Its envelope
is unchanged -- `value` still carries the raw result, so 258 is still 258 -- but
the command now exits with the normalized status, 2 for that envelope.
Anything running it under `set -e`, or with `subprocess(..., check=True)`, now
has to read a perfectly valid envelope despite a nonzero exit.

### Added

- **Named arguments in constructor calls.** `Point(x: 10, y: 20)` parses, as
  sections 6.3 and 7.8 of the spec have always written it and as the grammar's
  `arg = (IDENT ":")? expr` allows for a `TYPE_IDENT` callee. The checker
  validates names against the variant's fields and reports unknown, repeated,
  missing and positional-after-named arguments; arguments are evaluated in
  source order on every backend. (#135)
- Two further rules in `docs/spec/v0.5.md`, so the 0.5 contract now differs from
  v0.4 in three places rather than only section 4.1.1:
  - Section 7.15: an `Async[T]` value runs its computation **at most once**.
    Awaiting it again, including while an earlier await of it is still in
    progress, produces that one run's result, and a run that threw throws the
    same error to every awaiter. `spec.json` carries the rule too. (#136)
  - Section 4.2: a type or type alias name may be defined once per module and may
    not reuse a built-in type name, and the constructors of one type must have
    distinct names. The section's own examples use fresh names instead of
    redefining `Option` and `List`. (#139)

  The document's own summary of how 0.5 differs from v0.4 now names all three
  sections; it had still said section 4.1.1 was the only one.
- Record fields may begin with a single underscore. The spec and `spec.json`
  only ever reserved keywords and dunder names on Python targets, but the
  compiled-Python prelude refused any `_`-prefixed field, so `r._x` passed
  `geno check` and crashed `geno run` and compiled Python. A single leading
  underscore is admitted for a declared field of a Geno record; other `_`
  attributes and dunders stay blocked. (#142)

### Fixed

This candidate includes the defects found by evaluating the 0.5 line. Three reject programs that
0.4.4 accepted, each of which already failed at run time on at least one
backend, and two change printed output; see Migration above for what that means
for an upgrade.

- **Large integer JSON results** remain exact numbers even beyond Python's
  default 4,300-digit conversion ceiling, including nested collections, map
  keys, and sets. `geno run --json` preserves the raw value and its normalized
  exit status without a traceback or a change to Python's global safety limit.
  The CLI and hosted server share the integer encoder; hosted response-size
  checks remain enforced. (#116)
- **Target validation imports only the selected compiler backend**, avoiding
  JavaScript compiler startup during Python checks (and vice versa) while
  preserving all lowering checks and diagnostics. Performance budgets are
  unchanged.
- **A method defined twice in one impl block is reported** as `E309` at the
  second definition, for the entrypoint and for imported modules alike. Every
  backend dispatched to the last definition, so the first body was dead code
  and `geno test` failed its own examples against the other body. Section 4.6
  of `docs/spec/v0.5.md` states the rule, a fourth place the 0.5 contract
  differs from v0.4. Extracted from #43 (#51).
- **`geno test` and the harness helpers compare example numbers one way.**
  `run_harness_from_source` and `run_harness_from_compiled` now use the same
  relative Float tolerance at every depth. Two `Int` values compare exactly,
  including values beyond Float range. (#111)

- **Checks that now reject what ran wrong before**: an entry `main` that
  declares parameters is reported as `E304`, since every host calls it as
  `main()` (#133); a bare name that two unaliased imports both export is
  reported at its use, naming the qualified forms, where the compilers had been
  dropping it as ambiguous and `--unsafe` silently ran the last import (#132);
  and a repeated type name, a repeated constructor within one type, or a user
  type reusing a built-in name is reported at the definition, in both checkers
  and for imported modules as well as the entrypoint, instead of silently
  replacing the earlier meaning (#139).
- **Float typing on the Python backends**: an `Int` held where a `Float` is
  expected stayed an `Int` in the interpreter and compiled Python whenever
  promotion was skipped -- inside a container, at a parameter, default, named or
  destructured argument, in a lambda or block lambda typed to return `Float`, an
  annotated `for` variable, or a mixed `max`/`min` -- so it printed `7` where
  JavaScript printed `7.0`. The checker records the Float positions per
  expression and both Python backends widen along that shape. (#137)
- **`geno run` keeps output printed before an uncaught runtime error**, on all
  three lanes and on a sandbox timeout, where the process-sandbox path returned
  on the worker's error before printing, `--unsafe` read the buffer only on
  success, and `--json` reported an empty `output`. Example-verification output
  is cleared even when verification fails. (#130)
- **Value semantics with aliased parts**: `var pair = Pair(p, p); pair.a.x = 50`
  no longer changes `pair.b.x`. A field write copies one level of each
  constructor, list or map on its target path before writing, so snapshots still
  share structure and a shared DAG does not expand exponentially. (#129)
- **A variant may share its type's name**: `type Shape = Shape(n: Int) | Other`
  no longer rebinds the constructor to a `typing.Union` in compiled Python, and
  annotations naming such a type spell out the union. (#128)
- **Cross-variant equality under the sandbox**: `Some(1) == None` crashed with
  `NameError: NotImplemented` on the sandboxed `geno run` path. (#127)
- **`match` arms that build different variants of a generic type unify**:
  `| 0 -> Err("zero") | _ -> Ok(n)` is accepted, and `Ok(1)`, `Err("x")`,
  `Ok(2.5)` gives `Result[Float, String]` whatever the arm order. Diagnostics no
  longer leak internal `__fresh_*` names. (#134)
- **An index, field or call after a pipeline stage applies to the stage's
  result**: `xs |> map(_, f)[0]` and `x |> make(_).handler()` no longer leave the
  postfix behind as a separate statement, in either parser. (#138)
- **`geno fmt` tracks blocks and brackets by token**, so a match expression not
  bound by `let`/`var`, a block lambda, an `else`/`if` chain, multi-line
  arguments, list literals and pipelines keep their structure. `format_source`
  re-parses its output and raises `FormatError` rather than writing a file whose
  meaning would change; `geno fmt` reports it and the LSP returns no edit. The
  repository's `.geno` files are reformatted to the new fixed point, whitespace
  only. (#131, #145)
- **`geno constrain --validate` treats `else if` and comprehension `for`/`if` as
  continuations**, so valid programs are no longer reported as having unclosed
  blocks, while statements in a `fn ... do` lambda still open a block. (#144)
- **The REPL** shows buffered output before each result, error, test result and
  failed `:load`, reports positions in the user's own input rather than at the
  hidden wrapper's line 4, and type-checks expressions before running them.
  (#143)
- **Compiled JavaScript prints built-in `JsonValue` and `HttpRequest`/
  `HttpResponse` values canonically** rather than as `JsonFloat(value: 5)` and
  header tuples as arrays, and `_deepCopy` carries a constructor's formatter
  over so a copied value keeps its rendering. (#141)
- **`path_parent`, `path_extension` and `path_is_absolute` agree across
  backends**: the JS runtime follows `posixpath` semantics for repeated
  separators and all-dot names, and the Python drive-letter check accepts only
  ASCII letters, as `docs/reference/capabilities.md` describes. (#146)
- **Self-hosted frontend parity**: transparent type aliases resolve in
  signatures, fields, examples and entrypoints (#118), and a match-expression
  arm evaluates to its expression rather than `()` (#140).
- The VS Code extension's transitive `brace-expansion` moves to 5.0.12. (#125)

## [0.5.0-rc.0] - 2026-09-24

Development pre-release opening the 0.5 series. Not published; the version is
dated because `scripts/check_version_alignment.py` requires a dated heading for
whatever version the tree currently declares, not only at tag time.

### Added

- **Module-level constants**: A `let` written outside any function now binds a constant every function in the file can read, replacing the duplicated literals and `@untested` helper functions the pattern used to need. The initializer is restricted to literal forms — a number, string or boolean, a negated number, or a list or tuple of those — so a module still executes nothing when it is imported; a call, an operator expression or a reference to another binding is rejected at parse time. `var` is rejected at module level, `export let` is not supported yet, and constants are private to the declaring module. Names follow the `snake_case` variable convention. (#72)
- `docs/spec/v0.5.md`, the normative 0.5 language contract. Its only change from
  v0.4 is section 4.1.1, which gives `main() -> Int` executable exit semantics
  per accepted proposal 0001. `docs/spec/v0.4.md` is frozen and untouched.
- `conformance/v0.5/`, a seed corpus so the current and retained previous-minor
  corpora both resolve. It carries forward core 0.4 cases that proposal 0001
  does not change, plus a module-constants case, which is a 0.5-only form that
  the frozen v0.4 corpus cannot carry. Exit-semantics cases follow with the
  runner work.

### Changed

- `spec.json`: `language_series` is now `0.5` and `human_spec` points at the
  0.5 document. `runtime_semantics.entrypoint_result` describes the accepted
  contract again -- an `Int` result normalized modulo 256, output preserved
  before exit, and no traceback for a normal nonzero status.

### Notes

The 0.5 specification scaffolding does not implement the executable entrypoint
change. At this pre-release `geno run` and both backends still display an `Int`
result and exit 0; the observable entrypoint change lands with the CLI and
backend work recorded under Unreleased above.

### Fixed

- **Binding and closure soundness**: Same-scope redeclarations retain their type and effect contract, while existing same-type closure rebinding remains observable. A later `let` clears prior `var` mutability. Local function values resolve their own call metadata, lambdas use an independent control-flow context, and duplicate constructor fields are rejected.
- **Effect inference**: Parameter defaults, assignment targets and indices, and normalized named trait arguments contribute their effects consistently to the checked function signature.
- **Backend value and scope parity**: Record reassignment and destructuring preserve snapshots while explicit mutable collections keep reference semantics. Module constants remain readable through local and parameter shadowing, and Python postconditions no longer break parameter rebinding.
- **Callback and numeric parity**: Compiler optimizations require the resolved builtin identity, preserving shadowed callbacks. Ordered comparisons involving NaN now agree across all three execution engines.
- **Project and editor workflows**: Generated libraries are consumable by the documented import, explicit-file checks retain manifest module mappings, bundles use canonical file discovery, and rename includes reverse importers and converts protocol positions for non-BMP text.
- **Quality gates**: Differential fuzzing grants its required print capability and fails on crashes, timeouts, missing required backends, or wrong results. CI explicitly requires Node. Runtime benchmark scoring checks correctness before timing and retains failed workloads in the denominator. Analysis and experiment reports share McNemar statistics and chi-square survival calculations; Student t tails and intervals now use the same distribution rather than inconsistent approximations.
- **JSON execution capabilities**: `geno run --json` now honors its documented fail-closed default. Programs that print must pass `--cap print`; JSON mode continues to use the in-process embedding API.
- **Hosted lifecycle**: Shutdown drains active handlers and workers within a bounded grace period. Readiness checks exercise the hosted worker and return HTTP 503 on failure; `/readyz` and `/livez` distinguish readiness from liveness, and container probes use readiness.

## [0.4.4] - 2026-09-20

### Compatibility

This release takes one deliberate exception to the rule in
`docs/operations/compatibility-policy.md` that a patch preserves documented
source behavior. The target-less check change below (#70) rejects programs that
0.4.3 accepted: with no declared target and an entry module that defines `main`,
`geno check` and `geno test` now validate lowering through the Python backend,
so a name that backend reserves is reported there instead of passing.

The exception is taken because the old behavior withheld a guarantee rather than
made one. 0.4.3 published target-less checks as a "permissive language check
with no backend-lowering guarantee", and the practical effect was that `geno
check` and `geno test` reported success for programs the default `geno run`
could not execute. Every program the new rule rejects was already failing at run
time with the same diagnostic; what changes is when the author is told. No
program that ran on 0.4.3 stops running on 0.4.4, and the frozen conformance
corpus is unchanged.

Migration: rename the binding or parameter that collides. The diagnostic names
the identifier — `'len' is a reserved runtime name and cannot be used as a
function parameter name`.

Rejected from 0.4.4:

```geno
func widen(len: Int) -> Int
    example 2 -> 4
    return len * 2
end func

func main() -> Int
    return widen(2)
end func
```

Accepted:

```geno
func widen(count: Int) -> Int
    example 2 -> 4
    return count * 2
end func

func main() -> Int
    return widen(2)
end func
```

Library modules that define no `main` are unaffected and stay permissive, as
does the `geno.check()` embedding API unless a target is selected explicitly.

### Added

- **Tuple patterns in `match` arms**: `| (a, b) -> ...` now parses, type checks, and runs on the interpreter and both backends, including nested forms such as `| Some((key, value)) ->`. Because every value of a tuple type has that type's arity, an arm whose elements are all variables or wildcards is exhaustive and needs no default arm; mismatched arity, non-tuple scrutinees, and single-element tuple patterns are rejected with targeted diagnostics. (#79)
- **Leading `|` before the first ADT variant**: Sum-type definitions may now begin their variant list with a bar, so idiomatic multiline domain models parse. This — not a one-physical-line requirement — was what rejected multiline sum types. (#78)
- **Bare-arrow zero-argument examples**: `example -> value` is now accepted alongside `example () -> value` and produces an identical AST; example inputs are still arity-checked against the parameter list. (#71)
- **CLI latency ratchets**: `benchmarks/cli_latency.py` times six frozen CLI scenarios and `make perf-ratchets` enforces them against `perf-budgets.toml` in the weekly scheduled-quality workflow. (#48)
- **Hosted header-read budget**: `GENO_HEADER_TIMEOUT_SECONDS` (default 5s) bounds reading a request head independently of the full request budget. (#61)

### Changed

- **Target-less checks validate the default run backend**: `geno check` and `geno test` on a program with no declared target now validate lowering through the backend the default `geno run` uses, so a suite can no longer pass for a program that cannot run. Library modules that define no `main` are never executed by `geno run` and stay exempt, since standalone lowering reserves more names than project lowering. (#70)
- **Interpreter collection caps are now interpreter-local**: Builtins installed on an `Interpreter` enforce only that interpreter's `SandboxConfig.max_collection_size`. The process-wide `geno.builtins.set_max_collection_size` cap no longer tightens (or is clobbered by) live interpreters; it now governs only direct module-level builtin calls. Embedders that relied on the global setter to constrain interpreters should pass the limit via `SandboxConfig` instead.
- **Entrypoint results render in Geno syntax**: Compiled Python and the `geno run` result line now format `main()`'s value through the Geno formatter instead of Python's `repr`, so a `Bool` displays as `true` and a `List[String]` as `["a", "b"]`, matching the JavaScript backend. (#61)
- **Non-finite float display**: `inf`, `-inf`, and `nan` now render identically in text output and `to_string` across the interpreter and both backends, including nested in collections. JSON serialization rules for non-finite numbers are unchanged. (#89)
- **Faster `geno run` startup**: The default isolated `geno run` no longer imports the lexer, parser, typechecker, and dependency graph in the parent process, which the worker owns; `run-hello` drops about 15% and `run-medium` about 7%. (#48)
- **VS Code extension build runtime**: Building and packaging the extension now requires Node.js 22–24, matching the VSCE 4 toolchain. The supported VS Code API remains unchanged. (#104)

### Fixed

- **Sandboxed compile diagnostics**: The default process-isolated `geno run` reported backend rejections as `Compiler Error: the isolated frontend failed safely (CompileError)`, hiding the only actionable text. Compile errors now surface the same message the `geno compile` path prints. (#69)
- **`geno-form` example runs again**: Two local bindings named `len` shadowed a reserved runtime name, so the shipped app failed the default `geno run`.
- **Silent truncation in `geno run`**: The entrypoint guard wrapped the whole `main()` call in `except NameError: pass`, so a `NameError` raised inside a program stopped execution mid-run while the CLI still exited 0. The guard now covers only the entrypoint name lookup, and the runtime prelude no longer names builtins the sandbox withholds. (#61)
- **Block scoping in the Python backend**: A `let` inside a nested block leaked into the enclosing scope, so a program whose `if` body rebound a name returned the inner value where the interpreter and the JavaScript backend returned the outer one — a silently wrong answer across `if`, `else`, `while`, `for`, `try`/`catch` and match arms. Block bindings that shadow an enclosing one are now renamed in the emitted Python. (#61)
- **Same-block rebinding on the JavaScript backend**: `let x = 1` followed by `let x = 2` in one block emitted two `const` declarations, a `SyntaxError`, so the program did not run at all while the other two backends treated it as a rebind. The later occurrences are now plain assignments. (#61)
- **`Int` literals in `Float` positions**: Call arguments, container elements, tuple slots, constructor fields, `Option` payloads and JSON values annotated `Float` rendered as `3` on the interpreter and compiled Python but `3.0` on JavaScript; `json_to_string(JsonFloat(3))` disagreed in machine-readable output. All three paths now use the widened type the typechecker already records. (#61)
- **Order-independent list inference**: Element inference anchored on the first element, so `[2.5, 1, 3]` inferred `List[Float]` while the same values as `[1, 2.5, 3]` were rejected with "expected Int, got Float", even under an explicit `List[Float]` annotation. Inference now widens to the type every element is compatible with; genuinely mixed lists still fail. (#61)
- **Top-level `String` results**: The interpreter's `=>` result line quoted a top-level `String` where both compiled runtimes print it bare, so `geno run` and `geno run --unsafe` disagreed on the same program. Diagnostics keep their quotes. (#61)
- **Call evaluation order and closure bindings**: Named-argument calls now evaluate their arguments in source order rather than parameter order, and a lambda that assigns to an enclosing `var` updates that binding, in compiled Python and JavaScript as in the interpreter. (#89)
- **Import resolution at scale**: Deep import chains resolve without rebuilding the graph, source snapshots and private import namespaces survive normalization, imported namespaces are scoped to their module environment, manifested package identities are preserved in direct imports, and LSP project caches refresh after watched-file changes without losing diagnostics. (#88)
- **Formatter and REPL**: The formatter preserves multiline string literals, and the REPL completes multi-line and nested definitions, including test definitions, instead of ending them at the first blank line. (#90)
- **VS Code diagnostics and launch reporting**: Stale fallback diagnostics are discarded, language-server launch failures are reported instead of failing silently, and startup is cancelled across deactivation. (#86)
- **VS Code API compatibility**: The extension keeps working against VS Code 1.91 after the `@types/vscode` bump. (#83)
- **Experiment analysis**: Statistical corrections, valid experiment pairings, unavailable comparisons, and strict significance cutoffs are preserved in the benchmark and experiment analysis tooling. (#85)
- **Coverage gate**: The 80% floor now measures production code only; `geno/tests/*` is omitted in both the run and report phases, and the coverage shards install the LSP extra so `geno/lsp_server.py` is actually exercised. (#61)
- **Documentation**: The guide and pitfalls reference now state that `parse_int` and `parse_float` return `Option`, not `Result`. (#93)
- **Await in synchronous entrypoints**: A `main` without an `async` modifier can now await in its body or executable contracts on both compiled backends and the process-isolated CLI, matching interpreter behavior for ordinary entrypoint execution. (#108)
- **Browser apps**: Single-file and directory builds share canvas initialization and responsive sizing without enlarging small canvases. Scaled pointer coordinates and input resets after focus or visibility loss prevent misplaced pointers and stuck controls. Builds create missing output parents, and package-lock setup failures produce actionable diagnostics. (#102)
- **Actionable diagnostics**: Missing standard-library and project imports, named arguments, function examples, and examples rejected by preconditions now explain the relevant correction. Import hints respect aliases and exported declarations. (#102, #107)
- **Authoring guidance**: Guides explain reserved `result` bindings, immutable list updates, preconditions, module imports, and preserving full precision in Float examples while comparison paths remain inconsistent. (#109)

### Security

- **Capability grants from untrusted arguments**: Both standalone compiled runtimes scanned the entire argv for `--cap`, including everything after `--`, so a program forwarding untrusted arguments could grant itself `env`, `fs`, `process`, or `http`. Both parsers now stop at the first `--`, matching `cli_args()`. This is a documented-behavior tightening permitted for a patch release because the previous behavior allowed a capability bypass. (#61)
- **Half-open connection exhaustion**: Reading a request head shared the full 30s request budget, so `MAX_CONNECTIONS` partially-sent headers made every endpoint, including `/healthz` and `/metrics`, unreachable with no log line or counter. Head reads now have their own shorter budget and refused connections are counted and warned about. (#61)
- **Hosted input validation and result bounds**: Workers enforce `GENO_MAX_RESPONSE_BODY_BYTES` before sending results over IPC and oversized `/run` and `/constrain` results return HTTP 413; request source, module source, and constraint prefixes must be valid Unicode, and unpaired JSON surrogate escapes and out-of-range timeouts return HTTP 400. (#87)
- **Dependency maintenance**: Updated `cryptography` in the release lock and the VS Code extension's transitive `js-yaml`, `qs`, and `undici` dependencies. (#42, #49, #52, #99, #100)

## [0.4.3] - 2026-08-01

### Changed

- **Toolchain and supply-chain maintenance**: Updated Ruff, pinned GitHub Actions, the PyPI publishing action, and VS Code extension transitive dependencies.
- **Release validation**: Release tags must now point to `main` and be newer than existing changelog and repository releases, with dated, non-empty release notes.

### Fixed

- **Direct Unit results**: `geno run --unsafe` now keeps `main() -> Unit` silent, matching process-sandboxed and standalone execution.

## [0.4.2] - 2026-07-22

### Added

- **Normative language contract**: Published the versioned v0.4 specification, machine-checked effects, diagnostics, integer bounds, compatibility metadata, and a frozen all-backend conformance corpus.
- **Language evolution process**: Added explicit governance, a design-proposal process, compatibility policy, and evidence-based serious-beta qualification criteria.
- **Scheduled quality**: Added a weekly all-backend conformance and 2,000-case differential-fuzz workflow with retained failure artifacts.
- **Editor formatting**: Added LSP whole-document formatting for saved, unsaved, and virtual Geno buffers.
- **Filesystem inspection**: Added capability-gated `fs_metadata`, `fs_symlink_metadata`, and `fs_canonicalize` with typed file kinds, portable millisecond timestamps, scoped symlink handling, and compiled Python/Node parity.

### Changed

- **Target-aware lowering contract**: Checks that name an execution target now validate the checked AST with its canonical compiler backend in memory; manifest compilation selects compatible execution profiles while preserving `compile --target python|js` and adding an explicit `--profile` override.
- **Stable diagnostic ownership**: Parser, type, and effect errors now emit granular E202 and E302-E311 codes at their owning compiler sites, including through the LSP exception bridge.
- **Release qualification**: The release gate and local release plan now require the frozen corpus on the interpreter, Python, and JavaScript backends.

### Fixed

- **Compiled Node HTTP**: Repaired CommonJS and ES-module HTTP with an `http`-only, stdin-based bridge; streamed bounded responses; enforced private-address and redirect policy; preserved duplicate headers and non-2xx bodies across Python and Node; and kept expected `http_request` failures trace-free.
- **Target/compiler parity**: Target-aware CLI and embedding checks now reject backend-invalid integer literals, record fields, runtime names, and project namespaces before artifact emission; invalid manifests cannot be bypassed by an explicit check target, and expected compiler/build failures no longer expose Python tracebacks or partial output paths.
- **VS Code packaging**: The release gate now verifies the transitive `vscode-jsonrpc` runtime is present in the VSIX.
- **Python 3.10 HTTP redirects**: Added explicit HTTP 308 dispatch for compiled Python and hosted callbacks while preserving redirect validation, limits, and method/body semantics.
- **Entrypoint ownership**: Only `main` declared in the selected entry module is invoked; an imported module that exports `main` no longer becomes an accidental entrypoint.
- **Generated ESM import safety**: Node ES modules invoke `main` only when run directly, while imports remain inert and browser-targeted ESM remains free of Node-only imports.
- **v0.4 result compatibility**: Kept `main() -> Int` as an ordinary displayed result with successful process status in primary `geno run` and standalone compiled artifacts; embedding calls return the value without terminating their host, while the legacy self-hosted command adapter remains unchanged.

## [0.4.1] - 2026-07-19

### Changed

- **Supply-chain maintenance**: Consolidated and pinned GitHub Actions, hash-locked release tooling, migrated development coverage to pytest-cov 7, and updated the VS Code TypeScript and language-client toolchain (#9, #13, #15, #16, #17, #20)
- **Extension dependencies**: Resolved known VS Code extension dependency vulnerabilities and refreshed the lockfile (#14)
- **Security support window**: The supported release line is now 0.4.x

### Fixed

- **VS Code packaging**: Packaged the Python language-server runtime in the VSIX and aligned the extension build and release gate (#13)
- **CI timeout stability**: Isolated timeout scheduler regressions and stabilized extension checks after the 0.4.0 release (#13)
- **macOS benchmark stability**: Gave research-only Python benchmark workers an explicit finite memory budget instead of relying on production defaults (#22)
- **macOS sandbox stability**: Raised Darwin's production address-space growth budget to 512 MiB, probed XNU's accepted boundary without architecture assumptions, and stabilized the cross-platform config-transport smoke test (#23, #24)

### Security

- **Untrusted process execution**: Hardened POSIX and Windows worker startup, supervision, cleanup, resource enforcement, compiled-runtime prelude handling, and regex limits (#17)
- **Package integrity**: Hardened source capture, lock and state files, symlink handling, crash recovery, content hashing, and release dependency validation (#17)
- **Hosted boundaries**: Enforced Host, forwarded-header, request-body, and module boundaries and corrected deployment health checks (#17)
- **Regression coverage**: Added security tests for the discovered vulnerability classes; the in-process embedding API remains cooperative and generated JavaScript remains for trusted environments (#17)

## [0.4.0] - 2026-07-13

### Added

- **Centralized builtin metadata**: New `geno/builtin_metadata.py` module provides a single source of truth for capability maps, param names, and completion lists — replaces duplicated data across API, server, REPL, LSP, and both compilers (#312, #313)
- **Backend parity tests**: Negative arithmetic and map tuple-pair test programs in the parity suite (#304, #305)
- **Match exhaustiveness**: Recursive exhaustiveness checking for nested pattern matching with constructor specialization (#306)
- **Package manager lockfile tests**: Coverage for commit pinning, shallow-to-full clone upgrade, and tag-based installs (#307)
- **Server wall-timeout tests**: Direct coverage for child-process execution, timeout termination, worker errors, and large output (#308)
- **Python support metadata test**: Regression test that keeps `pyproject.toml`, CI matrix, and classifiers aligned (#309)
- **Standard library expansions**: String module gains `split`, `join`, `replace`, `to_upper`, `to_lower`, `starts_with`, `ends_with`, `contains`, `split_once`; List module gains `length`, `map`, `filter`; Map module gains `get`, `insert` (#390)
- **LSP semantic symbols**: Trait/impl header resolution, top-level type aliases, cross-file semantic analysis (#352–#359)
- **Selfhost annotation parsing**: Parser can now parse `@untested(...)` annotations on functions (#403)
- **Selfhost structured diagnostics**: All compiler stages emit structured diagnostics with source locations (#451)
- **Selfhost CLI entrypoint**: Real CLI with host bridges for file I/O and process execution (#452)
- **Selfhost parity checks**: CI gates and drift checks between selfhost and Python implementation (#448)
- **Differential parity tests**: Property-based tests comparing interpreter, Python, and JS backends (#449)
- **Browser template smoke tests**: Game loop template validated in CI (#447)
- **CI spec validation**: `spec.json` validated against source metadata on every push (#445)
- **Noxfile**: Local multi-Python testing via `nox` sessions aligned with CI matrix (#503)
- **Dependency lock files**: `requirements-dev.lock` and `requirements.lock` for reproducible builds (#504)
- **Shared test fixtures**: `conftest.py` with reusable fixtures for the test suite (#505)
- **Sandbox tests**: Coverage for `breakpoint`, `memoryview`, and `bytearray` bypass vectors (#498)

### Changed

- **Public preview version**: Prepared `geno-lang` 0.4.0 as the first public package version; release metadata is aligned across Python, the language specification, and the VS Code extension
- **Canonical value semantics**: User-defined constructor values are snapshots when rebound; `with` returns an independent value, while `Array`, `Vec`, `Set`, and `MutableMap` remain explicit reference types
- **Portable integer contract**: JavaScript targets reject `Int` results outside `-(2^53 - 1)` through `2^53 - 1` instead of silently rounding; Python and interpreter execution retain the configurable `max_integer_bits` limit
- **Runtime prelude ownership**: Python and JavaScript runtime preludes are documented as hand-maintained, target-specific implementations guarded by differential parity tests
- **Server process isolation**: `/run` requests now execute in a `multiprocessing.Process` child (spawn context) instead of a thread pool, enabling hard kill on wall-clock timeout (#308)
- **Python support range**: support metadata and docs now align on `>=3.10,<3.14`; badge and public compatibility docs reflect `3.10-3.13` (#309, #416)
- **API parameter ordering**: `geno.run()` now standardizes on `filename` before `config` for new call sites while preserving `run(source, RunConfig(...))` backward compatibility (#380)
- **File extension**: Renamed `.gen` to `.geno` throughout project — CLI, tests, examples, docs, and VS Code extension (#454)
- **Parser modularization**: Split `parser.py` monolith into focused mixin components (#450)
- **Structured logging**: Library modules migrated from `print()` to Python `logging` (#500)
- **Expanded linting**: Ruff rule selection expanded with UP, B, C4, SIM, PT, RUF categories (#501)
- **Exception handling**: Broad `except` catches audited and narrowed with structured logging (#502)
- **Type checking**: mypy `check_untyped_defs` enabled globally; core library type errors fixed (#506)
- **CLI modularization**: Runtime callbacks extracted to `_serve.py`, formatting utilities to `_cli_format.py` (#507)
- **Legacy cleanup**: Legacy app template hidden from `geno init` CLI (#444)

### Fixed

- **Cross-backend semantics**: Interpreter, compiled Python, and compiled JavaScript now agree on mixed `Int`/`Float` equality, numeric `divide`, bare-string `print`, map-update insertion order, constructor copy behavior, and mutable `with` results
- **Example verdict parity**: `geno test` now applies the same mixed-numeric equality semantics as shipped compiled programs
- **Type soundness**: Required named parameters cannot be skipped, mutable generic record fields are invariant, and calls through indexed expressions propagate their effects
- **Parser and diagnostics**: Bare `return` no longer consumes the following line, malformed constructor patterns produce a typed diagnostic instead of an internal crash, duplicate top-level functions are rejected, numeric literal adjacency is diagnosed, and unsupported triple-quoted f-strings fail clearly
- **Runtime hardening**: Overlapping non-capturing regex alternations are rejected, deeply nested JSON returns `Err`, default CLI clock/random capabilities work in process mode, rounding is stable at half boundaries, and structural permutation checks avoid a quadratic fallback
- **Formatter stability**: Binding-position `match` expressions and their following statements retain canonical indentation
- **Arithmetic parity**: Integer division and modulo now use truncation-toward-zero semantics across all three backends (interpreter, compiled Python, compiled JS), matching C/JS behavior instead of Python's floor division (#304)
- **Map pair typing**: `map_from_list`, `map_entries`, and `map_from_entries` now use `List[(K, V)]` tuple pairs instead of `List[List[K]]` for type safety (#305)
- **Result type annotations**: Compiled Python output now emits `Union[Ok[T], Err[E]]` instead of dropping the generic parameters (#311)
- **Package manager lockfile**: `install()` now checks HEAD against locked commit and unshallows when needed; tag-based installs use the correct fetch strategy (#307)
- **Compiled selfhost forward references**: Variant field and function annotations are now quoted strings to avoid `NameError` on recursive ADTs (#404)
- **Sandbox dunder validation**: Thread sandbox now blocks `__getattribute__`/`__getattr__` in class definitions, matching the process sandbox (#365)
- **Runtime**: `list_find` crashes on no match — `None_` not callable (#499)
- **JS compiler**: Removed `Object.freeze` from constructors to allow field mutation (#485)
- **JS runtime**: Corrected `set_to_list` comparator sign (#486)
- **Builtins**: Corrected `list_group_by` return type (#484)
- **Manifest**: Preserve unknown TOML keys on round-trip save (#483)
- **Package manager**: Validate `content_hash` on install even when HEAD matches (#482)
- **Interpreter**: Removed duplicate `call_depth` increment in `_eval_function_call` (#479)
- **LSP**: Added size bounds and LRU eviction to caches to prevent unbounded memory growth (#488)
- **Server**: Startup checks now fail closed on error (#487)
- **CLI**: Escaped `build_error` in dev-server HTML response to prevent XSS (#477)
- **Dep graph**: Parser mixin modules included in compiler fingerprint (#480)
- **Type annotations**: Added annotations to interpreter builtins and typechecker init (#453)
- **Packaging**: Built wheels now include `_js_runtime_support.js`, `packages.json`, and `geno/std/*.geno` runtime assets; publish workflow smoke-tests exercise JS compile, stdlib import, and package index from the installed wheel (#751)

### Security

- **XFF header validation**: Server validates `X-Forwarded-For` headers
- **Module size limits**: Import resolver enforces size caps on module sources
- **Sandbox**: Blocked `io.open()` file access via module proxy (#476)
- **Sandbox**: Reconciled `re` import policy between thread and process modes (#475)
- **Sandbox**: Rejected `__getattr__` override in process sandbox worker (#474)
- **HTTP builtins**: Restricted `http_fetch`/`http_post`/`http_request` to http/https schemes — blocks `file://`, `ftp://`, `data:` URIs (#473)
- **Dep graph**: Replaced unsafe `pickle.loads` with `RestrictedUnpickler` (#481)
- **Server**: Unauthenticated non-loopback connections require explicit opt-in (#446)
- **Project graph**: Enforced path containment for manifest files and dependency entrypoints (#478)

### Performance

- **Lexer**: Regex-based number and identifier scanning replaces character-by-character loops; inlined tokenize loop with local state variables (#296, #300)
- **Parser**: Precedence-climbing expression parser replaces 6 per-level methods; cached current-token fields updated by `_advance()`/`_match()` (#295, #299, #301)
- **Compiler**: `type(x) is T` fast dispatch for statement and expression compilation with `isinstance` slowpath fallback (#298)
- **Typechecker**: Frozen `_BuiltinCheckerState` dataclass caches builtin init state for reuse across `TypeChecker` instances (#302)
- **Dependency cache**: Pickle-based AST isolation with versioned cache protocol; corrupt payloads caught and invalidated (#297, #303)
- **Token layout**: `__slots__`-based `Token` and `SourceLocation` classes replace dataclasses for lower memory and faster construction (#303)

## [0.3.1] - 2026-04-07

### Added

- **Semantic rename/references**: Rename and find-references via symbol table (#214)
- **JS artifact tests**: Pytest coverage for source maps, `.d.ts`, and ESM (#227)
- **Benchmark evidence**: Complete benchmark evidence and performance claims (#223)
- **Release-gate templates**: CI validation script for release-gate templates (#224)
- **Build single-file tests**: Validate `build` single-file `.html` inference (#209)
- **geno-pipe CLI IO**: CLI file input for `geno-pipe` (#212)
- **REPL type completion**: Tests for REPL type completion (#228)
- **`cli_args` builtin**: Access command-line arguments from Geno programs
- **DateTime module**: Typed `DateTime` module for date/time operations
- **`http_respond` builtin**: HTTP response support for `serve` capability

### Changed

- Clarified `geno-form` is a canvas-based demo, not a full form framework (#210, #211)

## [0.3.0] - 2026-04-06

### Added

- **CSV/TOML parsing builtins** (always available):
  - `csv_parse(text)` — parse CSV text into `List[List[String]]`
  - `csv_parse_with_headers(text)` — parse CSV with headers into `List[Map[String, String]]`
  - `toml_parse(text)` — parse TOML text into `Result[JsonValue, String]`
- **Process execution builtins** (capability-gated, `--cap process`):
  - `exec(command)` — run a shell command, returns `Result[ProcessResult, String]`
  - `exec_with_input(command, stdin)` — run a command with piped stdin
  - `ProcessResult` built-in type with `exit_code: Int`, `stdout: String`, `stderr: String`
- **Package manager**: Git-based dependency management
  - `geno install` — install dependencies declared in `geno.toml`
  - `geno add <name> <url> [--branch]` — add a dependency and install it
  - `geno update [name]` — update one or all dependencies to latest commits
  - `geno.lock` lockfile for reproducible builds
  - `geno_modules/` directory for installed dependencies
  - Module resolver fallback: `import Foo` searches `geno_modules/Foo/` if `Foo.geno` not in same directory
- **LSP server**: Full Language Server Protocol support
  - `geno lsp` command (stdio by default, `--tcp --port` for TCP)
  - Diagnostics on open/change/save via `geno.check()`
  - Hover shows type information for builtins
  - Go-to-definition for functions and types
  - Completion for keywords, builtins, and user-defined names
  - VS Code extension updated to use `vscode-languageclient` with fallback to `execFile`
  - Optional dependency: `pip install geno-lang[lsp]` (requires pygls)
- **Bitwise operators**: `&` (AND), `^` (XOR), `<<` (left shift), `>>` (right shift), `~` (NOT), and `bit_or()` builtin for bitwise OR
- **Exponentiation operator**: `**` (right-associative), e.g., `2 ** 10` evaluates to `1024`
- **`else if` chaining**: Flat conditional chains without extra nesting
- **Match guards**: `| pattern when condition -> body` for conditional pattern matching
- **Index assignment**: `arr[0] = value` for `Array`, `Vec`, and `MutableMap` types
- **Field assignment**: `obj.field = value` for constructor values
- **Negative indexing**: `list[-1]` returns the last element, `-2` the second-to-last, etc.
- **Rest/spread patterns**: `[head, ...tail]` in list pattern matching
- **`range()` with step**: `range(start, end, step)` with optional step parameter (supports negative step)
- **New string builtins**: `replace(str, old, new)`, `ends_with(str, suffix)`, `to_upper(str)`
- **Traits and interfaces**: Polymorphic dispatch with `trait` / `impl` blocks
  - `trait Describable ... end trait` defines method signatures with `Self` type
  - `impl Describable for Circle ... end impl` provides concrete implementations
  - Dispatch works across all three backends (interpreter, compiled Python, compiled JS)
  - Multi-constructor ADT dispatch (e.g., `type Shape = Circle(...) | Square(...)`)
  - Duplicate impl detection at type-check time
- **Try/catch error handling**: `try ... catch e: String ... end try` for structured error recovery
  - Catch clause binds the error message as a `String`
  - Works in loops and can be nested
- **F-string interpolation**: `f"Hello {name}, you are {age} years old"` syntax
  - Arbitrary expressions inside `{...}` braces
  - Escape sequences supported in text portions
- **Multi-line block lambdas**: `fn(params) do ... end fn` for multi-statement lambdas
  - Supports `if`, `while`, `for`, `match`, and other statements in the lambda body
  - Return type inferred from `return` statements
- **? propagation operator**: `expr?` for early return on `None`/`Err`
  - In `Option` context: returns `None` from enclosing function if value is `None`, unwraps `Some`
  - In `Result` context: returns `Err` from enclosing function if value is `Err`, unwraps `Ok`
- **Type aliases**: `type Coordinate = (Int, Int)` and `type Predicate = (Int) -> Bool`
  - Generic aliases: `type Pair[T] = (T, T)`
  - Arity validation for generic aliases
- **Tuple destructuring**: `let (x, y): (Int, Int) = expr` in `let`/`var` bindings
- **Set[T] type**: Immutable set with structural equality
  - `set_new`, `set_from_list`, `set_add`, `set_remove`, `set_contains`, `set_size`, `set_to_list`, `set_union`, `set_intersection`
- **Range and sort builtins**:
  - `range(start, end)` — returns `List[Int]` from start (inclusive) to end (exclusive)
  - `sort(list, comparator)` — sort with custom comparator function
  - `sort_by(list, key_fn)` — sort by key extraction function
- **Regex builtins** (capability-gated, `--cap regex`):
  - `regex_match(pattern, text)` — returns `Option[String]` for first match
  - `regex_find_all(pattern, text)` — returns `List[String]` of all matches
  - `regex_replace(pattern, replacement, text)` — returns `String` with replacements
  - Pattern length limit (1000 chars) for ReDoS mitigation
- **Clock/date builtins** (capability-gated, `--cap clock`):
  - `clock_now()` — current Unix timestamp as `Int`
  - `clock_format(timestamp, fmt)` — format timestamp with `%Y`, `%m`, `%d`, `%H`, `%M`, `%S`, `%%` directives
  - `clock_parse(text, fmt)` — parse formatted date string to timestamp
  - `clock_elapsed(start, end)` — compute elapsed seconds between timestamps
- **Expanded file I/O** (capability-gated, `--cap fs`):
  - `fs_list_dir(path)` — returns `List[String]` of directory entries
  - `fs_exists(path)` — returns `Bool` for path existence check
- **App mode**: Graphics, input, and game loop support for interactive applications
  - `geno build` command compiles Geno apps to self-contained HTML files with canvas rendering
  - Graphics builtins: `draw_rect`, `draw_rect_outline`, `draw_circle`, `draw_line`, `draw_text`, `clear_screen`
  - Screen builtins: `screen_width`, `screen_height`
  - Input builtins: `is_key_down`, `is_key_pressed`
  - `with` expression for functional record updates (e.g., `player with (x: new_x)`)
- **Self-hosted frontend + interpreter**: Geno frontend and tree-walking interpreter written in Geno itself (`selfhost/` directory)
  - 8 modules: Tokens, Lexer, Ast, Parser, Types, TypeChecker, Interpreter, Main
  - Host-side parity/drift checks and CLI smoke tests cover the current surface
- **Mutable Array[T]**: Fixed-size mutable array type for interactive and performance-critical programs
  - `array_new`, `array_from_list`, `array_get`, `array_set`, `array_length`, `array_to_list`, `array_copy`, `array_fill`
- **Vec[T]**: Growable mutable vector type
  - `vec_new`, `vec_from_list`, `vec_push`, `vec_pop`, `vec_get`, `vec_set`, `vec_length`, `vec_to_list`
- **MutableMap[K, V]**: Mutable hash map type
  - `mutable_map_new`, `mutable_map_set`, `mutable_map_get`, `mutable_map_contains`, `mutable_map_delete`, `mutable_map_keys`, `mutable_map_size`
- String builtins: `char_code`, `from_char_code`
- File I/O builtins for self-hosting support (capability-gated)
- **Default parameter values**: `func f(x: Int, y: Int = 10) -> Int` — optional params with defaults
  - Required parameters must come before optional parameters
  - Arity check uses range: `min_required <= args <= total_params`
  - Works across all three backends (interpreter, compiled Python, compiled JS)
- **List comprehensions**: `[expr for var: Type in list if cond]` — concise list transformations
  - Optional filter clause with `if`
  - Compiles to native comprehensions in Python, `.filter().map()` in JS
- **Structured error types (`throw`)**: `throw expr` for throwing typed values
  - `throw "message"` throws a string (caught by `catch e: String`)
  - `throw MyError("msg")` throws a user-defined type (caught by `catch e: MyError`)
  - Catch clauses now accept user-defined ADT types in addition to `String`
  - Unmatched types propagate to outer try/catch blocks
- **Async/await**: `async func` and `await expr` for asynchronous programming
  - `Async[T]` type wraps asynchronous return values
  - Interpreter uses lazy evaluation (single-threaded); compilers emit real `async`/`await`
  - `await` is allowed in `async func` and in `main()`
  - Async functions are exempt from `example` clause requirements

### Fixed

- Fix four interpreter bugs: error halting, `float_to_int`, value equality, immutable maps
- Fix array for-loops, duplicate params, empty match, and runtime parity
- Fix `is_numeric_string` JS parity
- Fix 12 review findings across traits, regex, clock, try/catch, type alias, and f-string features
- Prevent path traversal in `bundle_project()` file loading
- Fix 33 ruff lint errors and 16 mypy type errors across core modules
- Fix test collection for experiment/tooling tests in environments without pyyaml

### Security

- Validate dependency names in package manager to prevent `geno_modules/` path traversal
- Block `asyncio` from sandbox import allowlist (exposes subprocess/networking)
- Add f-string collection size limits in compiled output to prevent resource exhaustion
- Restore `re` module to sandbox allowlist (regression from prior security fix broke `clock_parse`)

## [0.2.1] - 2026-03-31

### Added

- **JavaScript compiler backend**: `geno compile --target js` compiles Geno source to standalone JavaScript runnable with Node.js
  - New `JSCompiler` class and `compile_to_js()` API
  - JS runtime prelude with structural equality, deep copy, safety limits, and all builtin functions
  - 126-test suite including parity tests against all 6 example programs
  - Compile-time float division detection (`_float_div`) to work around JS's `Number.isInteger(7.0) === true`
  - Fail-fast on unsupported AST nodes, `_tag` field name collision detection

### Security

- **Sandbox escape fixes**: Block `str.format()` C-level attribute traversal, restrict `type()` to single-arg form, remove `types` and `operator` from safe import allowlist, wrap imported modules in proxy to block C-level escapes
- **Builtin hardening**: Remove dangerous builtins (`id`, `pow`, `object`) from both sandbox modes, fix `hasattr`/`getattr` policy inconsistency, unify `SAFE_DUNDERS` into a single constant
- **Resource exhaustion prevention**: Add collection size limits to multiply operator, enforce collection size limits in compiled code path, pre-check collection size before allocation to prevent OOM, cap timeout and `max_steps` on `/run` endpoint
- **Bounds checking**: Add bounds checking to `set_at` in runtime prelude, add bounds checking to compiled index access via `_safe_index`
- **Parser hardening**: Add nesting depth limit to prevent stack overflow DoS, add nesting depth check to `_parse_not_expr`
- **Input validation**: Reject negative `Content-Length` to prevent unbounded read DoS, reject user-defined names that shadow security-critical prelude functions, detect class definitions in static safety validator
- **Step budget**: Count steps for builtin function calls, count steps in `_values_equal` and `_match_pattern` to prevent budget bypass
- **Server hardening**: Catch unexpected exceptions in `/run` handler to prevent info leak

### Fixed

- Fix process sandbox silently swallowing empty-message exceptions
- Fix interpreter stdout leak, helper name shadowing, server capability enforcement, and example verification parity
- Fix compiler string escaping: escape `\r`, `\t`, and `\0` in generated Python
- Fix exported `safe_hasattr` to allow `SAFE_DUNDERS` like `safe_getattr`
- Mangle Python keywords in compiled output to prevent `SyntaxError`
- Sanitize special float values (`NaN`/`Infinity`) for valid JSON output

### Changed

- Benchmark expanded from 55 to 77 problems across 5 difficulty levels (trivial, easy, medium, hard, expert) with coverage for ADTs, pattern matching, pipelines, Option/Result types, contracts, and new domains (trees, graphs, linked structures, systems)

## [0.2.0] - 2026-02-06

### Added

- **Embedding API**:
  - `geno.run()` and `geno.check()` for programmatic use
  - `RunConfig` with configurable capabilities, timeouts, step budgets, and modules
  - `RunResult` and `CheckResult` with structured diagnostics and timing info
  - `value_to_json()` for serializing Geno values to JSON-compatible Python objects

- **Capability-Based Security**:
  - Capability gating for all I/O and non-deterministic builtins
  - `RunConfig(capabilities={...})` to grant specific capabilities
  - `RUNTIME_CAPABILITY_DENIED` (E412) raised when calling a gated builtin without the capability
  - Capability map: `print`, `clock`, `random`, `fs`, `http`

- **New Builtins**:
  - `clock_now()` — current Unix timestamp as Int (gated by `clock`)
  - `random_int(min, max)` — random integer in range (gated by `random`)
  - `random_float()` — random float in [0, 1) (gated by `random`)
  - `fs_read_text(path)` — read file via host callback (gated by `fs`)
  - `http_fetch(url)` — fetch URL via host callback (gated by `http`)

- **Host Callbacks**:
  - `RunConfig(host_callbacks={...})` for host-provided implementations of `fs_read_text` and `http_fetch`
  - `RUNTIME_HOST_CALLBACK_MISSING` (E413) raised when capability is granted but no callback is provided

- **Step Budgets**:
  - `RunConfig(max_steps=...)` to limit computation (default: 10,000)
  - `RUNTIME_STEP_LIMIT` (E503) raised when step budget is exceeded

- **Error Codes and Diagnostics**:
  - `ErrorCode` enum with structured codes for all error categories
  - `Diagnostic` dataclass with severity, code, message, and location
  - Error code ranges: E1xx (lexer), E2xx (parser), E3xx (type), E4xx (runtime), E5xx (limits)

- **Modules**:
  - `import ModuleName` statement for in-memory module resolution
  - `RunConfig(modules={...})` to provide module sources as a dictionary
  - Transitive module imports with circular import detection
  - `geno bundle` CLI command for packaging multi-file projects

- **Constrained Decoding**:
  - `import` keyword support in the constraints module
  - `allow_type_identifier` field on `AllowedNext` for module name completion

- **Hardening**:
  - Security regression corpus with 8 parametrized test cases
  - Reference Docker configuration (`Dockerfile`, `docker-compose.yml`)
  - Enhanced fuzzing: import fuzzing, capability combo fuzzing, host callback fuzzing
  - Constraint golden tests for `import` keyword
  - Expanded SECURITY.md with capability threat model, host callback trust model, module security, and agent execution guidance

### Changed

- Version bumped from 0.1.1a1 to 0.2.0

## [0.1.1a1] - 2025-01-18 (Alpha Release)

This is an **alpha release** intended for early adopters and research use. The language design may evolve based on LLM code generation experiments.

**What works:**
- Complete language implementation (lexer, parser, type checker, interpreter, compiler)
- Secure sandbox with ProcessSandbox (hard timeouts, output limits)
- 351 tests passing
- Benchmark suite with 55 problems

**What may change:**
- Language syntax and semantics (based on LLM evaluation results)
- Spec details (currently marked as draft)
- API surface for programmatic use

### Security

- **CRITICAL**: Added `safe_getattr` and `safe_hasattr` wrappers to block reflection-based sandbox escapes
- **CRITICAL**: Added static validation enforcement before code execution in strict mode
- **CRITICAL**: Fixed `compile_and_exec()` to set up sandbox BEFORE exec(), preventing initialization attacks
- **CRITICAL**: `run_sandboxed()` now uses `ProcessSandbox` by default for hard timeouts (DoS mitigation)
- **CRITICAL**: `geno run` CLI now uses ProcessSandbox by default for hard timeouts
- Added `ProcessSandbox` class for subprocess-based execution with hard timeouts
- Added `ProcessSandboxConfig` with configurable resource limits (memory, CPU, file size, strict mode, output length)
- Added `max_output_length` enforcement in ProcessSandbox to prevent memory exhaustion
- Added `use_process` parameter to `run_sandboxed()` to opt-out to thread-based sandbox
- Added `--unsafe` flag to `geno run` to use direct interpreter (no process isolation)
- Added `--timeout` flag to `geno run` to configure execution timeout (default: 30s)
- Added safe `__import__` that only allows whitelisted modules (dataclasses, typing, math, copy, functools)
- Fixed `get_field()` in compiler to reject underscore-prefixed field names
- Added `__build_class__` to safe builtins for class definition support (both sandboxes)
- Added `BLOCKED_ATTRIBUTES` frozenset with comprehensive list of dangerous reflection attributes

### Added

- **Interpreter builtins**:
  - `reverse(list)` - Reverse a list
  - `substring(str, start, end)` - Extract substring
  - `is_some(opt)` - Check if Option is Some
  - `is_none(opt)` - Check if Option is None
  - `unwrap(opt)` - Extract value from Some (raises on None)
  - `unwrap_or(opt, default)` - Extract value or return default
  - `float_to_int(f)` - Convert float to int
  - `int_to_float(i)` - Convert int to float

- **Testing**:
  - `test_security.py` - Comprehensive security escape tests
  - `test_cli.py` - CLI command tests (`geno run`, `geno check`, `geno compile`)
  - `test_fuzzing.py` - Property-based fuzzing tests using Hypothesis
  - Runtime security escape tests (`TestRuntimeSecurityEscapes`)
  - ProcessSandbox tests (`TestProcessSandbox`)

- **CI/CD**:
  - Coverage enforcement (fail if < 80%)
  - mypy type checking job
  - bandit security scanning job
  - pytest-timeout for hanging test prevention

- **Documentation**:
  - Threat model section in SECURITY.md
  - Known escape vectors (mitigated) documentation
  - Security architecture documentation
  - Contribution guidelines in README.md

### Changed

- **Spec alignment**:
  - Type conversion functions now documented as `to_string()`, `parse_int()` (matching implementation)
  - Added documentation for 11 extra builtins (`take_while`, `all`, `split_once`, `is_sorted`, etc.)
  - Added documentation for typed holes (`?name: Type`)
  - Added documentation for statement labels

- `parse_int()` now returns `Option[Int]` (Some/None) instead of raising on invalid input
- `SandboxContext.execute()` now enforces validation before execution
- `run_sandboxed()` now enforces validation before execution

### Removed

- **BREAKING**: Removed `ref` parameter documentation from spec (not implemented)
  - `ref` parameters for pass-by-reference were documented but never implemented
  - Implementing them properly would require significant work
  - Removed from spec to maintain spec/implementation alignment

### Fixed

- Fixed import stripping in `compile_and_exec()` that was breaking docstrings
- Fixed `test_getattr_blocked` regex to match actual error messages
- Fixed sandbox to allow `__build_class__` for class definitions

## [0.1.0] - 2024-12-01

### Added

- Initial release of Geno programming language
- Lexer with support for keywords, operators, and literals
- Recursive descent parser
- Static type checker with generics support
- Tree-walking interpreter
- Python code generator/compiler
- Interactive REPL
- Sandbox for safe code execution
- 55-problem benchmark suite
- Experiment framework for LLM evaluation
- Analysis tools and report generation

### Language Features

- Explicit block delimiters (`end func`, `end if`, `end while`)
- Mandatory type annotations
- Specification-first design with `example` clauses
- Immutability by default (`let` vs `var`)
- Named parameters for functions with 3+ parameters
- Exhaustive pattern matching
- Pipeline expressions (`|>`)
- Generic types (`List[T]`, `Option[T]`, `Result[T, E]`)
- Lambda expressions
- Contracts (`requires`, `ensures`)
