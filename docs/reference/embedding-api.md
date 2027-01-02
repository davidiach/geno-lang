# Embedding API

Geno can be embedded in Python applications as a library. Parse, type-check,
and execute Geno programs from Python with full control over capabilities,
timeouts, and host-provided builtins.

## Quick Start

```python
import geno

result = geno.run("""
func main() -> Int
    return 42
end func
""")

print(result.ok)  # True
print(result.value)  # 42
```

`geno.run()` is value-oriented: it returns `main()`'s value in `RunResult` and
never converts an integer result into `SystemExit` or otherwise terminates the
host process.

## Core Functions

### `geno.run(source, filename="<api>", config=None) -> RunResult`

Parse, type-check, and execute a Geno program.

```python
from geno import RunConfig

result = geno.run(
    source,
    config=RunConfig(
        timeout=10.0,
        capabilities={"print", "fs"},
    ),
)
```

### `geno.run_path(path, config=None) -> RunResult`

Resolve a Geno file or project from disk, then execute it. Discovers the
project graph and dependency modules automatically. A project directory without
a clear entry module issues a `DeprecationWarning` that names the module it
runs; set `entrypoint` in `geno.toml`.

```python
result = geno.run_path(
    "my_project/Main.geno",
    config=RunConfig(
        capabilities={"print", "http"},
    ),
)
```

### `geno.check(source, filename="<api>", modules=None) -> CheckResult`

Parse and type-check Geno source code without executing it.

```python
result = geno.check(source)
if not result.ok:
    for d in result.diagnostics:
        print(f"{d.code.value}: {d.message}")
```

### `geno.check_path(path, modules=None) -> CheckResult`

Resolve a Geno file or project from disk, then type-check it.

```python
result = geno.check_path("my_project/Main.geno")
```

### `geno.constrain_prefix(prefix) -> ConstraintResult`

Compute next-token constraints for a partial Geno source prefix. Used by LLM
runtimes to guide code generation.

```python
result = geno.constrain_prefix("func main() -> ")
print(result.valid)  # True
print(result.unclosed_blocks)  # ("func",)
print(result.allowed_next)
# AllowedNext(TYPE_IDENT, punct=['('], need_to_close=['func'])
```

`allowed_next` names the kinds of token that can follow the last token of the
prefix. It is approximate in one direction only: it may allow a token that
cannot follow, and it never leaves out one that can.

A prefix may end inside a string, a block comment, a number such as `1e5` or
the operator `!=`. It is still valid, and `allowed_next.unfinished_token` is true:
finish that token first, and then one of the named tokens can follow. An ending
that is a token by itself counts as complete: a word, the number `1`, or the
`-` of `->`.

```python
result = geno.constrain_prefix('func main() -> Unit\n    print("hel')
print(result.valid)  # True
print(result.allowed_next.unfinished_token)  # True
```

## Configuration: RunConfig

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `timeout` | `float \| None` | `5.0` | Cooperative deadline for the whole run, parsing and checking included. `None` = no limit. |
| `max_steps` | `int \| None` | `20_000_000` | Maximum interpreter steps. Explicit `None` disables the cooperative step limit. |
| `max_recursion_depth` | `int` | `10_000` | Maximum Geno call depth. A deep limit runs the program on a thread with a large enough stack before Python 3.12. |
| `max_output_length` | `int` | `100_000` | Maximum characters of print output. |
| `max_collection_size` | `int` | `10_000_000` | Maximum size for strings and collections. |
| `max_integer_bits` | `int` | `33_219` | Maximum bit length for integer arithmetic results. |
| `capabilities` | `set[str] \| None` | `None` | Capability grants. Omitted/`None` = deny all gated builtins. |
| `env_allowed_names` | `AbstractSet[str] \| None` | `None` | Environment variables the program may read once `env` is granted. `None` in both `env_allowed_*` fields allows every variable; an empty set allows none. |
| `env_allowed_prefixes` | `AbstractSet[str] \| None` | `None` | Name prefixes it may read. A name that looks like a secret must still be listed in `env_allowed_names`. |
| `allow_ffi` | `bool` | `False` | Second opt-in that granting `ffi` needs: extern functions run host code outside every limit here. |
| `host_callbacks` | `dict[str, Callable] \| None` | `None` | Host-provided builtin implementations. |
| `modules` | `dict[str, str] \| None` | `None` | In-memory module sources for `import` resolution. Standard modules resolve without an entry; an import found in neither place is an error. |
| `target` | `str \| None` | `None` | Check builtins against this target. `None` means the project's targets in `geno.run_path()` and no check in `geno.run()`. |
| `check_examples` | `bool` | `True` | Verify the example clauses of the program and of the modules it imports before `main` runs, except those of installed packages and the standard library. |
| `example_policy` | `str \| None` | `None` | Which functions need an example clause: `"all"`, `"exported"` or `"off"`. `None` means the project's `[checks] examples` in `geno.run_path()` and `"all"` in `geno.run()`. |
| `monitoring_hook` | `Callable \| None` | `None` | Receives `RunMetrics` after every run. |

Granting `env` without `env_allowed_names` or `env_allowed_prefixes` lets the
program read every variable of the host process, secrets included. Set one of
them for code you do not trust.

The JavaScript backend has the tighter portable `Int` range
`-(2^53 - 1)` through `2^53 - 1`; `max_integer_bits` governs interpreter and
compiled Python execution. See [Portable Runtime Semantics](runtime-semantics.md).

The timeout, step budget, and deadline checks are cooperative. A long-running
builtin cannot be forcibly interrupted while it holds control. Never use this
API as the sole isolation boundary for untrusted code.

`RunConfig` uses the in-process interpreter. OS-backed process limits
(`max_memory_bytes`, `max_cpu_time`, `max_file_size_bytes`, and
`max_processes`) are intentionally unavailable in this API because they cannot
be enforced inside the caller's process. Use `geno.sandbox.ProcessSandboxConfig`
with `run_in_process()` or `SandboxConfig` with `run_sandboxed()` when you need
those process-isolation limits.

## Result Types

### RunResult

```python
@dataclass
class RunResult:
    ok: bool  # True if execution succeeded
    value: Any  # Return value of main() (JSON-serializable)
    value_raw: Any  # Raw Python value before conversion
    output: str  # Captured print() output
    diagnostics: list[Diagnostic]  # Structured error/warning list
    timing: Timing  # Per-phase timing breakdown
    steps_used: int  # Interpreter steps consumed
    entrypoint_kind: EntrypointResultKind | None  # How a host would treat the result
```

`entrypoint_kind` classifies the entrypoint's declared result as `MISSING`,
`UNIT`, `INT` or `OTHER`. It describes the program rather than this call, so a
caller that *is* a process boundary can derive a status without resolving the
program a second time:

```python
from geno.entrypoint import EntrypointResultKind
from geno.exit_status import exit_status_for_int_result

result = geno.run(source)
if not result.ok:
    status = 1
elif result.entrypoint_kind is EntrypointResultKind.INT:
    status = exit_status_for_int_result(result.value_raw)
else:
    status = 0
```

Check `ok` first, as `geno run` does. A run that fails to parse, type-check or
execute returns `ok=False` with `entrypoint_kind` and `value_raw` both `None`,
so a host that reads the classification alone would report success for a program
that never produced a result.

Converting the result to `value` counts towards `timeout`. A part that the
result holds in several places is repeated in each, so a small value can have a
huge JSON form; a run whose result repeats its parts more than 1,000,000 times
fails.

`value` and `value_raw` stay the raw result whatever the classification says:
`258` is `258` here even where a process would exit `2`. Acting on the derived
status is the host's decision, and `geno.run()` never takes it.

### CheckResult

```python
@dataclass
class CheckResult:
    ok: bool  # True if type-checking passed
    diagnostics: list[Diagnostic]  # Structured error/warning list
    timing: Timing  # Per-phase timing breakdown
```

`ok` is true when the program type-checks. `diagnostics` can still hold
warnings with `Severity.WARNING`: W300 for a `let` or `var` that redeclares a
mutable variable, W301 for a plain string that interpolates nothing because it
lacks the `f` prefix, W302 for `a // b` written as division, W303 for a
statement after `return`, `break` or `continue` that never runs, W304 for a
line that computes a value, does nothing else and drops it, W305 for a call
whose `Result` is dropped, W306 for an async call that nothing awaits, W307 for
`Int / Int` whose whole result is then used as a Float, W308 for a `match` arm
that never runs, W309 for a regular expression in the source that the runtime
always refuses, and W310 for a typed hole that is not filled in. Most carry a
fix. Warnings are reported only for programs that
pass, and `check_path()` reports them for the project's own modules, not the
standard library or installed dependencies.

### ConstraintResult

```python
@dataclass
class ConstraintResult:
    allowed_next: AllowedNext  # Valid next tokens
    valid: bool  # Whether the prefix is valid so far
    error: str | None  # Error message if invalid
    unclosed_blocks: tuple[str, ...]  # Open block types
```

### Timing

```python
@dataclass
class Timing:
    total_ms: float  # Total wall-clock time
    lex_ms: float  # Lexing phase
    parse_ms: float  # Parsing phase
    typecheck_ms: float  # Type-checking phase
    run_ms: float  # Execution phase
```

### Diagnostic

```python
@dataclass
class Diagnostic:
    code: ErrorCode  # Machine-readable error code (e.g., E300)
    message: str  # Human-readable description
    severity: Severity  # ERROR, WARNING, or INFO
    location: SourceLocation | None
    fixes: tuple[Fix, ...] = ()  # Machine-applicable fixes (check diagnostics)
    stack: GenoStack | None = None  # Runtime failures (0.7 line)
    contract: ContractDetails | None = None  # Contract failures (0.7 line)
```

A `Fix` has a `title` and `edits`. One with `placeholder=True` writes text for
the author to fill in, such as `panic("todo")` as the body of a missing match
arm: `geno.fix()` and `geno check --fix` leave it alone, and `to_dict()` adds a
`"placeholder"` key only to such a fix.

In Geno 0.7 (accepted
[proposal 0018](../proposals/0018-runtime-failure-diagnostics.md)), a
runtime failure's diagnostic carries its failure `location` (the `panic` or
failing builtin call, the failing expression, or the failed clause) and a
`stack`: a `GenoStack` whose `frames` are `StackFrame(function, location)`
pairs, outermost first, each positioned inside its own function at the call
it was making (the last frame at the failure). A stack of more than 20 frames
keeps its first 10 and last 10, and `stack.omitted` counts the frames left
out between them. A failed `requires` or `ensures` also carries
`contract`, a `ContractDetails` with `clause`, `reason`, `clause_index`,
`function`, `clause_text`, `arguments` (the call's `(name, value)` pairs,
values rendered with strings quoted and cut to 64 code points), `result`
(`None` for `requires`) and `checked_values` (a rebound parameter's value at
the check, only when it differs). `message` never contains the location or
the stack. `Diagnostic.to_dict()` adds `"stack"`, `"stack_omitted"` (only
when frames were omitted) and `"contract"` keys only when they are set, so
existing keys and values are unchanged. In a multi-module program, frame
locations name each module's file, as `location` does; a standard-library
file is named `std/<Name>.geno`, never by its installed path.

## Host Callbacks

Provide custom implementations for capability-gated builtins:

```python
def my_fs_read(path):
    # Custom file reading logic
    return open(path).read()


result = geno.run(
    source,
    config=RunConfig(
        capabilities={"fs"},
        host_callbacks={
            "fs_read_text": my_fs_read,
        },
    ),
)
```

The same explicit-callback rule applies to `fs_metadata`,
`fs_symlink_metadata`, and `fs_canonicalize`; granting `fs` never installs
ambient filesystem access in `geno.run()`, so embedders retain full control over
path policy and reported metadata. The callback gets the path as the program wrote
it; [the Security Policy](../../SECURITY.md#host-callback-trust-model) has a
reader that stays inside one directory.

### What a callback returns

A callback returns the value that its builtin returns in Geno. For an `Option`,
a `Result` or a record such as `FileMetadata`, that is a `ConstructorValue` with
the fields of the Geno type:

| The builtin returns | The callback returns |
|---------------------|----------------------|
| `Result`: `fs_read_text`, `fs_write_text`, `http_fetch`, `http_post` | The plain success value. An `OSError`, `ValueError` or `RuntimeError` that it raises becomes `Err(message)`. An `Ok` or `Err` `ConstructorValue` also works. |
| `Result`: every other builtin, such as `fs_list_dir` or `stdin_read_all` | `ConstructorValue("Ok", {"value": value})` or `ConstructorValue("Err", {"error": "message"})` |
| `Option`: `env_get`, `clock_parse` | `ConstructorValue("Some", {"value": value})` or `ConstructorValue("None", {})` |
| `String`, `List`, `Bool` | `str`, `list` or `tuple`, `bool` |
| `Int`, `Float` | `int`, `float`. Every other Python number is accepted too, see below. |
| `Unit` | `None` |

```python
import os

from geno.values import ConstructorValue


def env_get(name):
    value = os.environ.get(name)
    if value is None:
        return ConstructorValue("None", {})
    return ConstructorValue("Some", {"value": value})
```

A subclass of `str`, `int` or `float`, such as a member of a `StrEnum` or
`HTTPStatus.OK`, becomes the plain value that it holds, also inside a list or a
`ConstructorValue`.

For an `Int` or a `Float` the program gets any other Python number unchanged. A
`clock_now` callback that returns `1.5` gives an `Int` that prints as `1.5` and
divides without rounding, an `int` for a `Float` prints without a fraction, and
`True` prints as `true` and is equal to no number. An operation that does not
take such a number fails later, with an error that does not name the callback:
a list index that is a `float`, or a `Decimal` added to a `Float`. Convert the
result with `int()` or `float()` where that matters.

A callback that returns another kind of value ends the run with an error that
names it: `The host callback for 'env_get' must return ConstructorValue Some or
None, not a Python str`. The value inside an `Ok` or a `Some` is not checked,
nor is that of a `Bool` or `Unit` builtin.
Except for the four builtins of the first row, an exception in a callback ends
the run too.

### Callbacks that get a function

The callbacks of `fs_each_line`, `fs_each_chunk`, `stdin_each_line` and
`http_route` get a Geno function as their last argument and can call it with
Geno values. Its `Result` is a `ConstructorValue`:

```python
def each_line(path, function):
    for line in ["first", "second"]:
        outcome = function(line)
        if outcome.constructor == "Err":
            return outcome
        if outcome.fields["value"] is False:
            break
    return ConstructorValue("Ok", {"value": None})
```

A handler given to `http_route` takes an `HttpRequest` `ConstructorValue` and
returns an `HttpResponse`. It can also be called after the run, and each call
has a time limit and a step budget of its own. Call a function only on the
thread that runs the program, or one call at a time after the run.

What the function prints during the run is part of `RunResult.output` and counts
towards `max_output_length`. The output of a call after the run is dropped. A
`print` callback receives each printed value instead, during the run and after
it.

### Trust

Host callbacks run as trusted code inside the interpreter. They are **not**
subject to the execution timeout. Implement your own timeouts for I/O
operations.

## Multi-Module Programs

Provide module sources in-memory for `import` resolution:

```python
math_module = """
func double(x: Int) -> Int
    example 3 -> 6
    return x * 2
end func
"""

main_source = """
import Math

func main() -> Int
    return Math.double(21)
end func
"""

result = geno.run(
    main_source,
    config=RunConfig(
        modules={"Math": math_module},
    ),
)
print(result.value)  # 42
```

## Error Handling

Check `result.ok` and inspect `result.diagnostics` for structured errors:

```python
result = geno.run(source)
if not result.ok:
    for d in result.diagnostics:
        loc = f"{d.location.line}:{d.location.column}" if d.location else "?"
        print(f"[{d.code.value}] {loc}: {d.message}")
```

A runtime failure's Geno stack is on the same diagnostic (0.7 line):

```python
for d in result.diagnostics:
    for frame in d.stack.frames if d.stack else ():
        where = (
            f"{frame.location.line}:{frame.location.column}" if frame.location else "?"
        )
        print(f"  {where} in {frame.function}")
```

`GENO_TRACEBACK=host` has no effect on the embedding API: a diagnostic never
carries a host traceback.

Error codes follow the pattern `E<phase><number>`:
- **E1xx**: Lexer errors (unexpected character, unterminated string)
- **E2xx**: Parse errors (unexpected token, invalid syntax)
- **E3xx**: Type errors (mismatch, undefined variable, wrong arity)
- **E4xx**: Runtime errors (division by zero, index out of bounds, capability denied)
- **E5xx**: Sandbox errors (timeout, recursion limit, resource limit)
