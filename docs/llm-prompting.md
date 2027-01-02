# LLM Prompting Guide for Geno

Guidelines for using large language models to generate, edit, and reason
about Geno source code.

## System Prompt Essentials

When prompting an LLM to write Geno code, include these rules at minimum:

```
You are writing code in Geno, a statically typed, functional-first language.

Key syntax rules:
- Use `let` for immutable bindings: `let x: Int = 5` or `let x = 5`
- Use `var` for mutable bindings: `var count: Int = 0` or `var count = 0`
- Update a `var` by assigning to it: `count = count + 1` or `count += 1`, not
  `var count = count + 1`
- Function parameters and return values require type annotations
- Boolean literals are lowercase: `true`, `false`
- String concatenation uses `+` (same as arithmetic addition)
- Integer division truncates: `7 / 2 = 3`
- Blocks: `if c then ... else if c then ... else ... end if`,
  `for x in xs do ... end for`, `while c do ... end while`,
  `match v with | Some(x) -> ... | None -> ... end match`. `then` and `do` are
  required, and every block closes with `end` and its keyword (`end func`)
- Logical operators are words: `and`, `or`, `not`. There is no `&&`, `||`, `!`
  or `null`: an absent value is `None`
- Return values with `return`; a function's last expression is not returned
  implicitly
- Every function needs at least one `example` clause
- A call that writes 3+ arguments names them: `clamp(value: x, min: 0, max: 9)`.
  A method call's receiver is not counted, so `xs.fold(0, f)` and
  `s.replace("a", "b")` stay positional
- Use `Option[T]` instead of null, `Result[T, E]` for errors. There is no
  `throw`, `try` or `catch`: return `Err(...)`, propagate with `?` (also from
  `main() -> Result[Unit, String]`), and call `panic("...")` only for bugs.
  `fs_read_text`, `fs_write_text`, `http_fetch` and `http_post` return
  `Result[_, String]`. Use `xs.get(i)` / `xs.first()` for an `Option` instead of
  an index that may be out of range
- Generic functions declare type parameters in brackets after the name:
  `func first_or[T](xs: List[T], fallback: T) -> T`. Calls infer them; never
  write `first_or[Int](...)` or `<T>`. To use `<`, arithmetic, or a `T` as a map
  key, add a bound: `[T: Ord]`, `[T: Num]`, `[K: Hash]`, or a trait name
- Lambda parameters, `for` variables, comprehension variables and tuple
  destructuring may omit types when context fixes them: `xs.map(fn(x) -> x * 2)`,
  `for x in xs do`, `[x * 2 for x in xs]`, `let (a, b) = pair`. Loops unpack
  tuples: `for (i, x) in xs.enumerate() do`. Function parameters and return
  types are always annotated
- `if` is an expression when used as a value, with a required `else`:
  `let label = if x > 0 then "pos" else "neg" end if`. Match arms can share a
  body: `| Red | Orange -> ...`. Tuple fields: `pair.0`. Map literals:
  `{"a": 1, "b": 2}`, and `{}` for an empty map
- Method calls work on any value: `xs.map(f).filter(g).length()`,
  `s.trim().to_upper()`, `opt.unwrap_or(0)`, `n.to_float()`. The free form works
  too: `map(opt, f)` is `opt.map(f)`
- Membership: `x in xs`, `c in "aeiou"`, `key in m`, `x not in xs`. Lists
  concatenate with `+`: `xs + [4]`
- Every collection has `length()`, and all but `Vec` and `Array` have
  `is_empty()`. Maps: `m.get(k)` (Option),
  `m.get(k, default)`, `m.contains_key(k)`, `m.insert(k, v)`, `m.remove(k)`,
  `m.keys()`, `m.values()`. `xs.sort()` needs no comparator. Lists:
  `xs.sum()`, `xs.min()` and `xs.max()` (Option), `xs.index_of(x)` (Option),
  `xs.count(pred)`, `xs.unique()`. Strings: `s.index_of(t)` (Option),
  `s.reverse()`, `s.lines()`, `s.words()`, `c.is_digit()`, `c.is_alpha()`.
  `min(a, b)`, `max(a, b)`, `range(n)`, `n.to_float()`, `f.to_int()`
- Comments: `// line` or `/* block */`
- Doc comments: `/// text`
- Any ordinary name works, including host names such as `len`, `id`, `list`,
  `str`, `max` or a constructor `Error`; the compilers rename them. Only
  names beginning with `_` that the runtime uses are reserved
```

Four forms need no rule in the prompt, because they are what models already
write (0.7, proposal 0023): format specs in f-strings
(`f"{x:.2f}"`, `f"{n:05d}"`, `f"{total:,}"`, `f"{name:>10}"`), slices of a
List or a String (`xs[1:3]`, `xs[-2:]`, `s[1:-1]`), patterns that name fields
(`Cfg(port: p, ..)`) and `if let Some(x) = value then ... end if`.

Typed JSON (0.7, proposal 0021) replaces hand-written
`JsonValue` matching: `let user: User = json_decode(body)?` decodes to a
program's own type and `json_encode(user)` encodes it. Name the type in
brackets where the context does not give it: `json_decode[List[User]](text)`.

Extern functions (0.7, proposal 0025, Experimental) reach a
host function the builtins do not cover. Only suggest one when the program
will run as trusted code with `--cap ffi`:

```geno
extern func host_name() -> String with ffi
    python "socket:gethostname"
    js "node:os#hostname"
end func
```

The declaration has no body and no examples; it must say `with ffi`, and its
types are built from `Int`, `Float`, `String`, `Bool`, `Unit`, `List`,
tuples, `Option`, `Map[String, V]` and `JsonValue`. A function that calls it
infers `ffi` and needs `@untested("calls the host")` on the line above its
`func`, since `geno test` cannot grant `ffi`. For `regex`, `fs`, `env` and
`http`, keep the examples and run `geno test --cap regex` with the capabilities
they need.

## Common LLM Mistakes

### 1. Using `let mut` instead of `var`

Wrong:
```
let mut count: Int = 0
```

Correct:
```
var count: Int = 0
```

### 2. Using `True`/`False` (Python-style booleans)

Wrong:
```
return True
```

Correct:
```
return true
```

### 3. Using `++` for string concatenation

Wrong:
```
let greeting: String = "Hello, " ++ name
```

Correct:
```
let greeting: String = "Hello, " + name
```

### 4. Using `end` as a parameter name

`end` is a keyword. Use `stop` instead:

Wrong:
```
func substring(text: String, start: Int, end: Int) -> String
```

Correct:
```
func substring(text: String, start: Int, stop: Int) -> String
```

### 5. Forgetting named arguments for 3+ arguments

Wrong:
```
substring("hello world", 0, 5)
```

Correct:
```
substring(text: "hello world", start: 0, stop: 5)
"hello world".substring(0, 5)    // two arguments after the receiver
```

### 6. Forgetting `example` clauses

Wrong:
```
func double(n: Int) -> Int
  return n * 2
end func
```

Correct:
```
func double(n: Int) -> Int
  example (3) -> 6
  example (0) -> 0
  return n * 2
end func
```

A function that an example cannot run, because it reads a file, the network or
the clock, says so above its `func`. The reason is required:

```
@untested("reads a file")
func load(path: String) -> Result[String, String] with fs
  return fs_read_text(path)
end func
```

### 7. Zero-arg example syntax

Both forms are accepted for a function that takes no parameters:
```
example () -> 42
example -> 42
```

Do not write the input as a value the function never takes — the example input
must match the parameter list.

### 8. Using `get(list, index)` instead of bracket indexing

Wrong:
```
let first: Int = get(xs, 0)
```

Correct:
```
let first: Int = xs[0]
```

### 9. Missing `then` after `if`

Wrong:
```
if x > 0
  return x
end if
```

Correct:
```
if x > 0 then
  return x
end if
```

### 10. Missing `do` after `for`/`while`

Wrong:
```
for i: Int in range(0, 10)
  print(i)
end for
```

Correct:
```
for i: Int in range(0, 10) do
  print(i)
end for
```

### 11. Avoiding host names (no longer needed)

Geno 0.6 accepts any ordinary name: a parameter `len`, a local `list`, a
function `max` or a constructor `Error` all compile, because the backends
rename them. Only names starting with `_` that the runtime uses (`_safe_add`)
are reserved, and, for compiled Python, every name of the form `__x__`
(`__builtins__`). There is no need to steer a model away from Python builtins.

```
func trim_to(s: String, len: Int) -> String
```

### 12. Destructuring tuples in `match`

Tuple patterns are supported in match arms, so a pair does not need to be
let-destructured first:
```
match split_once(line, ":") with
    | Some((key, value)) -> return key
    | None -> return ""
end match
```

### 13. Multiline sum types

Variant lists may span lines, and a leading `|` is allowed:
```
type Tx =
    | Deposit(amount: Int)
    | Withdraw(amount: Int)
```

### 14. Matching `parse_int` / `parse_float` as `Result`

`parse_int` returns `Option[Int]` and `parse_float` returns `Option[Float]`.
They never produce `Ok`/`Err`, so a `Result`-style match fails to typecheck.

Wrong:
```
match parse_int(arg) with
  | Ok(n) -> return n
  | Err(e) -> return 0
end match
```

Correct:
```
match parse_int(arg) with
  | Some(n) -> return n
  | None -> return 0
end match
```

To surface a parse failure as a `Result`, wrap the branches yourself:
```
match parse_int(arg) with
  | Some(n) -> return Ok(n)
  | None -> return Err("not a number: " + arg)
end match
```

### 15. Naming a local `result` in a function with `ensures`

In a function with an `ensures` clause, `result` names the return value. A local
binding of the same name is rejected, because `ensures result` would be
ambiguous. Accumulators are the usual place this bites; name them `acc` or `out`.

Wrong:
```
func total(n: Int) -> Int
    ensures result >= 0
    example (3) -> 3

    var result: Int = 0
    var i: Int = 0
    while i < n do
        result = result + i
        i = i + 1
    end while
    return result
end func
```

```
Type Error: `result` is reserved in functions with ensures clauses; rename this
binding so `ensures result` unambiguously refers to the return value
```

Correct:
```
func total(n: Int) -> Int
    ensures result >= 0
    example (3) -> 3

    var acc: Int = 0
    var i: Int = 0
    while i < n do
        acc = acc + i
        i = i + 1
    end while
    return acc
end func
```

A function without `ensures` may use `result` as an ordinary name.

### 16. Updating one element of a list

Lists are immutable, but replacing an element does not mean rebuilding the list
by hand. `set_at` is a prelude builtin -- no import -- and returns a new list:

```
set_at(list: List[T], index: Int, value: T) -> List[T]
```

Wrong -- rebuilding around the index:
```
func swap(xs: List[Int], i: Int, j: Int) -> List[Int]
    example ([1, 2, 3], 0, 2) -> [3, 2, 1]
    var out: List[Int] = []
    var k: Int = 0
    while k < length(xs) do
        if k == i then
            out = append(out, xs[j])
        else
            if k == j then
                out = append(out, xs[i])
            else
                out = append(out, xs[k])
            end if
        end if
        k = k + 1
    end while
    return out
end func
```

Correct:
```
func swap(xs: List[Int], i: Int, j: Int) -> List[Int]
    example ([1, 2, 3], 0, 2) -> [3, 2, 1]
    let a: Int = xs[i]
    let b: Int = xs[j]
    return set_at(list: set_at(list: xs, index: i, value: b), index: j, value: a)
end func
```

`set_at` has three parameters, so its call sites need named arguments. It raises
if the index is out of range. For code that mutates in a loop rather than
threading a new list through each step, `Vec[T]` and `vec_set` are the better
fit.

### 17. Float `example` values and how close is close enough

`Float` examples allow small rounding differences, but a convenience rounding
can still fail. **Keep the full value printed by a real run.**

Wrong -- right to five digits, which is nowhere near close enough:
```
func ratio(a: Float, b: Float) -> Float
    example (160.0, 7.0) -> 22.857
    return a / b
end func
```

Correct:
```
func ratio(a: Float, b: Float) -> Float
    example (160.0, 7.0) -> 22.857142857142858
    return a / b
end func
```

`geno test` and the `run_harness_from_source` and `run_harness_from_compiled`
helpers compare the same way, including inside lists, tuples, maps and
constructors. Two `Int` values must be equal. When either side is a `Float`, the two must agree to a relative tolerance
of `1e-9`, with an absolute floor of `1e-12` near zero. An expectation rounded to
ten or more significant digits therefore passes at any magnitude: rounding
`16000000.0 / 7.0` to `2285714.28571` passes, while `22.857` above is off by about
six parts in a million and fails.

The reliable habit is not to compute the expected value mentally at all. Run the
function, take the value it prints, and keep it. Where the domain allows it,
prefer `Int` arithmetic instead and sidestep the question -- money is the common
case, since working in cents makes every expected value exact.

### 18. `requires` and `Err` examples on the same function

A `requires` clause is checked before the body runs, so a function cannot both
contract its happy path and example its rejection path. An `example` whose
expected value is `Err(...)` for an input the precondition excludes fails: the
precondition rejects the input before the body can return the `Err`.

Wrong -- `requires` and the `Err` example contradict each other:
```
func to_roman(n: Int) -> Result[String, String]
    requires n >= 1
    example (1) -> Ok("I")
    example (0) -> Err("out of range")

    if n < 1 then
        return Err("out of range")
    end if
    return Ok("I")
end func
```

Correct -- keep the public `Result` API free of preconditions and validate in
the body, and put `requires` on the in-range helper it calls:
```
func roman_digit(n: Int) -> String
    requires n >= 1
    example (1) -> "I"
    return "I"
end func

func to_roman(n: Int) -> Result[String, String]
    example (1) -> Ok("I")
    example (0) -> Err("out of range")

    if n < 1 then
        return Err("out of range")
    end if
    return Ok(roman_digit(n))
end func
```

The rule of thumb: a function that returns `Result` validates its own input, so
it takes no `requires`. A helper that assumes valid input takes the `requires`
and is never called with anything else. To state that the helper rejects an
input, write a panics example, `example (0) panics` (section 20).

### 19. Multi-file projects still need `import`

Listing a module in `geno.toml` makes it part of the project. It does not bring
its declarations into scope. Every module that uses another module's functions
imports it, and a missing import fails at the call site -- where the name is
used, not where the module is declared.

Given `files = ["Lib", "Main"]` in `geno.toml` and a `double` defined in
`Lib.geno`, this fails:
```
func main() -> Int
    return double(4)
end func
```

Correct:
```
import Lib

func main() -> Int
    return double(4)
end func
```

A plain `import Lib` puts the module's functions in scope unqualified, so
`double(4)` works. The qualified form `Lib.double(4)` is also valid and is worth
preferring when two modules define the same name.

### 20. Examples that expect a panic, and `requires` as the domain

*0.7 ([spec v0.7](spec/v0.7.md), section 5.3.1).* An example
can state that a call panics. Write `panics` after the inputs, with no arrow,
optionally followed by a string the panic's message must contain (compared
ignoring case). Models trained on Rust's `#[should_panic]` or pytest's
`raises` tend to write a panic as the expected value instead; that is an error.

Wrong -- a panic is not a value an example can expect (E330):
```
func safe_div(a: Int, b: Int) -> Int
    example 6, 3 -> 2
    example 1, 0 -> panic("division")
    example 1, 0 -> panics
    return a / b
end func
```

Correct:
```
func safe_div(a: Int, b: Int) -> Int
    example 6, 3 -> 2
    example 1, 0 panics "division"
    return a / b
end func

func usage() -> String
    example () panics "not implemented"
    panic("not implemented")
end func
```

`geno check --fix` rewrites every arrow form (`-> panics`, `-> panics "m"`,
`-> panic`, `-> panic("m")`) to the `panics` form. A zero-argument function
writes `example () panics`, never `example panics`.

`requires` states the function's domain: the inputs it is written for. Put a
`requires` on every precondition the body assumes, instead of leaving it to
callers, and document an input outside the domain with a panics example. Leave
out the message there: the text of a failed `requires` is not a stable
contract, while the text of the function's own `panic` is. The domain also
excludes inputs the body cannot finish in reasonable time: this `isqrt` counts
up to the root, so it bounds `n`.
```
func isqrt(n: Int) -> Int
    requires n >= 0
    requires n <= 1000000
    example 10 -> 3
    example 0 -> 0
    example -1 panics
    var r = 0
    while (r + 1) * (r + 1) <= n do
        r = r + 1
    end while
    return r
end func
```

A panics example passes on `panic(...)` or any runtime error, including a
failed `requires` or `ensures`. It fails when the call returns, panics with a
message that does not contain the text, or runs out of a resource limit (an
infinite loop hitting the step limit or the timeout, or a collection, integer
or output limit): a limit is not a panic.

`geno test --properties` (experimental; spec v0.7 section 5.4) relies on these
clauses. It calls each function that has no effects but mutation on generated
inputs and discards the inputs its `requires` rejects. It fails the function
when an `ensures` breaks, when the function panics without a panics example,
or when a call runs out of a resource limit. The failing input is shrunk and
printed in the form that follows `example` (`counterexample: -1`), with the
seed that reproduces it. Without `requires n <= 1000000`, `isqrt` fails it: a
generated `n` near `2^53` runs out of the step limit. So write every
precondition the body assumes as a `requires`, and a panics example for every
panic the function means to raise. Fix a reported counterexample by correcting
the body, adding the missing `requires`, or adding the panics example.

### 21. Declaring `with mutation` for a local accumulator

*0.7 ([spec v0.7](spec/v0.7.md), section 3.5).* Changing
state that only the function's own call can see is not an effect: a local
`var`, the fields of a record held in one, and an `Array`, `Vec` or
`MutableMap` the function allocates and keeps to itself. Do not declare
`with mutation` for them. A declared effect is part of the function's type,
so it stops the function from being passed where a pure function is
expected.

Wrong -- the declared effect makes `rows.map(total)` an error (E300):
```
func total(xs: List[Int]) -> Int with mutation
    example [1, 2, 3] -> 6
    var sum = 0
    for x in xs do
        sum = sum + x
    end for
    return sum
end func

func totals(rows: List[List[Int]]) -> List[Int]
    example [[1, 2], [3]] -> [3, 3]
    return rows.map(total)
end func
```

Correct -- leave the effect out, and keep a 1-D working array local:
```
func total(xs: List[Int]) -> Int
    example [1, 2, 3] -> 6
    var sum = 0
    for x in xs do
        sum = sum + x
    end for
    return sum
end func

func totals(rows: List[List[Int]]) -> List[Int]
    example [[1, 2], [3]] -> [3, 3]
    return rows.map(total)
end func

func histogram(xs: List[Int], buckets: Int) -> List[Int]
    example [0, 1, 1], 3 -> [1, 2, 0]
    var counts = array_new(buckets, 0)
    for x in xs do
        counts[x] = counts[x] + 1
    end for
    return array_to_list(counts)
end func
```

`main() -> Unit with io` likewise needs no `mutation` for its own `var`s.
These shapes still carry `mutation`, because a caller can observe the write,
so leave them inferred or declare it:

- writing through a parameter's `Array`, `Vec` or `MutableMap`, or through a
  `var` copied from one (`var a = param` copies the reference);
- a two-dimensional table written as `g[i][j] = v`, even with fresh rows:
  the write goes below a reference-typed element, and in
  `array_new(h, array_new(w, 0))` every row is the same array;
- a rolling buffer (`prev = cur` then `cur = array_new(n, 0)`), because
  `prev = cur` copies the reference;
- an accumulator updated through a user higher-order function, such as a
  lambda passed to your own `each` that does `total = total + x`: the lambda
  assigns a captured variable;
- a collection the function allocated and then passed to a helper function,
  stored in another value, or mentioned in a lambda, before writing it.
  Builtins that only read or fill it are fine, called directly or as a
  pipeline stage: `array_to_list(counts)`, `counts |> array_to_list`.

Mutating builtins (`vec_push`, `vec_set`, `vec_pop`, `array_set`,
`array_fill`, `set_add`, `set_remove`, `mutable_map_set`,
`mutable_map_delete`) follow the same rule, also as methods (`v.push(x)`): a
`let v: Vec[Int] = vec_new()` the function fills itself needs no effect, and
filling a parameter's collection carries `mutation`. So does every caller of
such a helper, including `main`: `func main() -> Unit with io, mutation`.

## Prompting Patterns

### Generate a function

```
Write a Geno function that [description].

Requirements:
- Include example clauses demonstrating edge cases
- Use named arguments for calls with 3+ parameters
- Prefer immutable `let` bindings over mutable `var`
- Use pattern matching (`match ... with`) over nested if/else chains
```

### Translate from Python

```
Translate this Python function to Geno:

[Python code]

Remember:
- `True`/`False` → `true`/`false`
- `def` → `func ... end func`
- `elif` → `else if ... then`
- `for x in range(n)` → `for x: Int in range(0, n) do ... end for`
- `None` → use `Option[T]` with `Some(value)` / `None`
- Add type annotations to all parameters and return types
- Add example clauses
```

### Fix Geno code

```
Fix this Geno code. Common issues to check:
- `var` not `let mut` for mutable bindings
- `true`/`false` not `True`/`False`
- `+` not `++` for string concatenation
- Named arguments for 3+ parameter calls
- `then` after `if`, `do` after `for`/`while`
- `end func`/`end if`/`end for`/`end while` block terminators
- `stop` not `end` as parameter name (keyword conflict)
```

### Repair loop with fixes

Diagnostics carry a fix when the correction is unambiguous: a misspelled name
("Did you mean 'length'?"), another language's name for a builtin (`len`,
`str`, `upper`, `strip`), positional arguments to a function with three or more
parameters, a missing `then`/`do` (or a Python `:` in its place), a bare `end`,
a missing `return`, and `let mut`, `True`, `++`, `elif`, `else:`, `&&`, `||`,
`!`, `=>`, `#`, `null` or `lambda x:`. In an agent loop, run
`geno check --fix file.geno` before asking the model to repair anything: it
applies those fixes and reports only what remains. Through the embedding API,
each `geno.check()` diagnostic lists them in `fixes`, and `geno.fix(source)`
applies them and returns the fixed source with its check.

Seeded into the benchmark's reference solutions, these mistakes are each
reported on the line they are on, and the fixes repair every mutant of every
mistake that has a fix, without changing what any program computes; see
`docs/benchmark/seeded-mistakes.md`. The experiment runner records the same
repair as its "autofix" metric beside pass@1.

### Reading runtime failures

*0.7 (accepted
[proposal 0018](proposals/0018-runtime-failure-diagnostics.md)).* When a
program checks but fails while running, the report says what failed, where,
how the program got there and with which values. Give the model the whole
report, not just its last line:

```text
Stack trace (most recent call last):
  demo.geno:21:21 in main
  demo.geno:15:14 in safe_div
      requires b != 0
               ^
Runtime Error: Precondition failed: safe_div(a: 8, b: 0) requires b != 0
```

Read it bottom-up for the cause and top-down for the path:

- The last line is the message: a panic's own text, a runtime error, a
  capability denial, or a contract failure naming the function, the argument
  values of the failing call and the clause as written. An `ensures` failure
  adds `(result was ...)`. A failed `assert` in a `test` block quotes its
  condition and, for a comparison, both sides:
  `Assertion failed: f(2) == 5 (left was 4, right was 5)`.
- Each frame is `file:line:col in function`, outermost first. The last frame
  is where the failure happened: the `panic` call, the failing index or
  division, or the failed clause. Every frame above it is positioned at the
  call it was making, so the frame just above a failed `requires` is the
  call that passed the bad arguments, which is usually the line to fix.
- `<example>` as the first frame means the failure happened while an
  `example` clause was being verified, at that clause's line; `<test>` means
  a call made by a `test` block, at that call.
- `... N frames omitted ...` stands for the middle of a deep stack; the
  first 10 and last 10 frames are kept.
- The source line and caret appear on the `geno run` lanes. Standalone
  compiled programs print the frames and the message without them, and the
  same positions.

For a repair loop, `geno run --json` gives the same facts as data: the
diagnostic's `code`, `message` and `location`, a `stack` list of
`{"function", "location"}` objects, `stack_omitted`, and, for a contract
failure, a `contract` object with `function`, `clause_text`, the call's
`arguments` as `{"name", "value"}` pairs and the `result`:

```text
{"code": "E499", "message": "Precondition failed: safe_div(a: 8, b: 0) requires b != 0",
 "location": {"line": 15, "column": 14, "filename": "/work/demo.geno"},
 "stack": [{"function": "main", "location": {"line": 21, "column": 21, ...}},
           {"function": "safe_div", "location": {"line": 15, "column": 14, ...}}],
 "contract": {"clause": "requires", "function": "safe_div", "clause_text": "b != 0",
              "arguments": [{"name": "a", "value": "8"}, {"name": "b", "value": "0"}], ...}}
```

A `panics "substring"` example matches only the message, never a file name,
position or frame name.

## Machine-Readable Specification

A complete machine-readable language specification is available at
`spec.json` in the repository root. It includes all keywords, types,
operators (with precedence), syntax templates, and built-in function
signatures. Feed this to LLMs as structured context for accurate code
generation.

## Providing Context for Code Generation

For best results, include in the LLM context:

1. **`spec.json`** — full language spec (keywords, types, builtins)
2. **Example code** — working Geno programs from `examples/`
3. **Standard library** — files in `geno/std/` for available functions
4. **This guide** — common pitfalls to avoid

## Compilation Targets

Geno compiles to Python and JavaScript. When asking an LLM to reason
about compiled output:

- **Python target**: uses type-directed optimization with safety wrappers
  where needed, resulting in ~1.1x median overhead vs hand-written Python
  on the 30 measured benchmark problems
- **JavaScript target**: used for browser apps with the init/update/render
  lifecycle
- **Hosted runtime**: executes Geno source via HTTP POST to `/run`

## Benchmark Reference

Compiled Geno Python runs at a median 1.09x overhead compared to
equivalent hand-written Python (mean 1.23x; 30 of 77 problems measured,
47 skipped as too noisy for stable timing ratios).
The compiler uses type-directed optimization to emit raw arithmetic for
typed operands and only inserts safety wrappers (`_safe_add`,
`_safe_index`) where types cannot be statically proven safe.

See `benchmarks/RESULTS.md` for detailed per-problem data.
