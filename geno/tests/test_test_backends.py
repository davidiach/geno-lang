"""``geno test --backend interpreter|python|js|all`` (proposal 0024).

The compiled backends run every example and test block in compiled code, in a
subprocess, and report them in the interpreter runner's terms. ``all`` runs
the three and reports the cases whose outcome differs.
"""

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from geno.cli.test import run_tests
from geno.compiler import compile_to_python
from geno.harness import CaseOutcome, HarnessResult
from geno.js_compiler import compile_to_js
from geno.test_runner import (
    BackendComparison,
    FileTestResult,
    SuiteResult,
    default_test_sandbox_config,
    find_divergences,
    run_project_test_suite,
    run_test_suite,
)
from geno.tests.test_backend_parity import (
    HAS_NODE,
    _compiled_js_output,
    _compiled_python_output,
    _interpreter_output,
)

needs_node = pytest.mark.skipif(not HAS_NODE, reason="Node.js not available")
needs_posix = pytest.mark.skipif(os.name != "posix", reason="POSIX processes")
BACKENDS = ["interpreter", "python", pytest.param("js", marks=needs_node)]
COMPILED = ["python", pytest.param("js", marks=needs_node)]

MIXED = """
type Shape = Circle(r: Float) | Square(side: Int)

trait Area
    func area(self: Self) -> Float
end trait

impl Area for Shape
    func area(self: Shape) -> Float
        example Circle(1.0) -> 3.14159
        example Square(2) -> 4.0
        match self with
            | Circle(r) -> return 3.14159 * r * r
            | Square(s) -> return s * s
        end match
    end func
end impl

func checked(n: Int) -> Int
    requires n >= 0
    ensures result != 7
    example 3 -> 3
    example -1 panics "Precondition"
    example 0 panics "zero"
    example 5 panics
    example 0 panics "other words"
    example -2 -> 0
    example 7 -> 7
    if n == 0 then
        panic("zero is not allowed")
    end if
    return n
end func

func third(xs: List[Int]) -> Int
    example [1, 2, 3] -> 3
    example [1] -> 0
    example [1, 2, 9] -> 3
    return xs[2]
end func

func average(xs: List[Float]) -> Float
    example [0.1, 0.2] -> 0.15
    example [1, 2] -> 1.5
    return sum(xs) / length(xs)
end func

func greet(name: String = "you") -> String
    example () -> "hi you"
    example "Al" -> "hi Al"
    return "hi " + name
end func

func pair(p: (Int, String)) -> String
    example (1, "a") -> "1a"
    return to_string(p[0]) + p[1]
end func

func add3(a: Int, b: Int, c: Float) -> Float
    example (1, 2, 3) -> 6.0
    return a + b + c
end func

func shout(s: String) -> Unit with io
    example "x" -> ()
    print(s)
end func

func describe(s: Shape) -> List[Option[String]]
    example Square(1) -> [Some("square"), None]
    example Circle(2) -> [None]
    match s with
        | Square(_) -> return [Some("square"), None]
        | Circle(_) -> return [Some("circle")]
    end match
end func

test "shapes"
    assert area(Square(3)) == 9.0
    assert checked(2) == 2
end test

test "fails"
    assert third([1, 2, 4]) == 3
end test
"""

# (kind, function, message) of each failure, in order. Messages the backends
# word differently are matched by the part they share.
MIXED_FAILURES = [
    ("example", "checked", "expected a panic, but it returned 5"),
    (
        "example",
        "checked",
        'expected a panic containing "other words", but it panicked with: '
        "zero is not allowed",
    ),
    ("requires", "checked", "Runtime error: Precondition failed: checked(n: -2)"),
    ("ensures", "checked", "Runtime error: Postcondition failed: checked(n: 7)"),
    ("example", "third", "Runtime error: Index 2 out of bounds"),
    ("example", "third", "expected 3, got 9"),
    ("example", "describe", 'expected [None], got [Some(value: "circle")]'),
    (
        "test",
        "fails",
        "Runtime Error: Assertion failed: third([1, 2, 4]) == 3 (left was 4, right was 3)",
    ),
]


def _write(tmp_path, source: str, name: str = "sample.geno"):
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    return path


def _suite(path, backend: str, **options) -> SuiteResult:
    return run_test_suite([path], backend=backend, **options)


@pytest.mark.parametrize("backend", BACKENDS)
def test_float_sets_require_a_one_to_one_match(tmp_path, backend):
    path = _write(
        tmp_path,
        """
func sample() -> Set[Float]
    example () -> set_from_list([0.000000000003, 0.0000000000039])
    example () -> set_from_list([0.000000000003, 1.0])
    return set_from_list([0.000000000003, 0.0000000000021])
end func
""",
    )
    harness = _suite(path, backend).file_results[0].harness_result
    assert [outcome.passed for outcome in harness.outcomes] == [True, False]


@pytest.mark.parametrize("backend", BACKENDS)
def test_example_inputs_are_widened_like_arguments(tmp_path, backend):
    """An Int in an example is the Float the parameter's type says (#137)."""
    path = _write(
        tmp_path,
        """
type W[T] = W(xs: List[T])

func ident(x: Int) -> Int
    example 1 -> 1
    return x
end func

func call(f: (Int) -> Float) -> Float
    example ident -> 1.5
    return f(3) / 2
end func

func first(w: W[Float], by: Float = 2) -> Float
    example W([3]) -> 1.5
    example (W([3]), 4) -> 0.75
    return w.xs[0] / by
end func

func ratio(p: (Float, Int)) -> Float
    example ((3, 2)) -> 1.5
    return p[0] / p[1]
end func
""",
    )
    harness = _suite(path, backend).file_results[0].harness_result
    assert [outcome.passed for outcome in harness.outcomes] == [True] * 5


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_assert_in_a_nested_block_is_checked(tmp_path, backend):
    path = _write(
        tmp_path,
        """
test "passes"
    for x in [1, 2] do
        if x > 1 then
            assert x == 2
        else
            assert x == 1
        end if
    end for
    let check = fn(x: Int) do
        assert x > 0
    end fn
    check(1)
end test

test "fails in a loop"
    for x in [1, -2] do
        assert x > 0
    end for
end test

test "fails in a lambda"
    let xs = [5].map(fn(x: Int) do
        assert x > 5
        return x
    end fn)
end test
""",
    )
    harness = _suite(path, backend).file_results[0].harness_result
    assert [outcome.passed for outcome in harness.outcomes] == [True, False, False]
    assert [(v.message, v.location.line) for v in harness.violations] == [
        ("Runtime Error: Assertion failed: x > 0 (left was -2, right was 0)", 18),
        ("Runtime Error: Assertion failed: x > 5 (left was 5, right was 5)", 24),
    ]


@pytest.mark.parametrize("backend", BACKENDS)
def test_every_backend_reports_the_same_passes_and_failures(tmp_path, backend):
    suite = _suite(_write(tmp_path, MIXED), backend)

    [result] = suite.file_results
    assert result.error is None
    harness = result.harness_result
    assert (harness.total, harness.passed, harness.failed) == (23, 15, 8)
    assert suite.backend == backend
    for violation, (kind, function, message) in zip(
        harness.violations, MIXED_FAILURES, strict=True
    ):
        assert (violation.kind, violation.function) == (kind, function)
        assert violation.message.startswith(message), violation.message


@needs_node
def test_all_backends_agree_on_the_mixed_file(tmp_path):
    path = _write(tmp_path, MIXED)
    suites = {name: _suite(path, name) for name in ("interpreter", "python", "js")}

    assert find_divergences(suites) == []
    outcomes = [
        [
            (outcome.kind, outcome.function, outcome.ordinal, outcome.passed)
            for outcome in suite.file_results[0].harness_result.outcomes
        ]
        for suite in suites.values()
    ]
    assert outcomes[0] == outcomes[1] == outcomes[2]


ASYNC = """
async func half(x: Int) -> Int
    example 1 -> 2
    example 0 panics "zero"
    example 1 panics
    return 2 / x
end func

async func twice(x: Int, y: Int = 3) -> Int
    requires x > 0
    ensures result != 4
    example 1 -> 6
    example (1, 5) -> 10
    example 0 panics "Precondition"
    example 0 -> 0
    example (1, 2) -> 4
    let base = await half(1)
    return base * x * y
end func

func start(x: Int) -> Async[Int]
    example 1 -> half(2)
    example 2 -> half(2)
    example 0 panics
    return half(x)
end func
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_example_awaits_an_async_result(tmp_path, backend):
    """An example states the value a call resolves to, not the ``Async``."""
    harness = _suite(_write(tmp_path, ASYNC), backend).file_results[0].harness_result

    assert [
        (violation.kind, violation.function, violation.message)
        for violation in harness.violations
        if violation.kind == "example"
    ] == [
        ("example", "half", "expected a panic, but it returned 2"),
        ("example", "start", "expected 1, got 2"),
    ]
    assert [v.function for v in harness.violations if v.kind == "requires"] == ["twice"]
    assert [v.function for v in harness.violations if v.kind == "ensures"] == ["twice"]
    assert (harness.total, harness.failed) == (11, 4)


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_awaited_float_is_compared_with_the_tolerance(tmp_path, backend):
    source = """
async func third() -> Float
    example () -> 0.333333333333
    return 1.0 / 3.0
end func

func start(x: Int) -> Async[Float]
    example 1 -> later(0.333333333333)
    example 2 -> later(2.0)
    return third()
end func

async func later(x: Float) -> Float
    example 1.0 -> 1.0
    return x
end func
"""
    harness = _suite(_write(tmp_path, source), backend).file_results[0].harness_result

    assert (harness.total, harness.failed) == (4, 1)
    assert harness.violations[0].message == "expected 2.0, got 0.3333333333333333"


SLOW = """
func stuck(n: Int) -> Int
    example 1 -> 1
    example 0 -> 0
    example 2 -> 2
    var i = n
    while i == 0 do
        i = 0
    end while
    return n
end func

func after(n: Int) -> Int
    example 4 -> 4
    return n
end func
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_case_past_its_timeout_is_stopped_and_the_rest_still_run(tmp_path, backend):
    suite = _suite(
        _write(tmp_path, SLOW),
        backend,
        sandbox_config=default_test_sandbox_config(timeout=1.0),
    )

    harness = suite.file_results[0].harness_result
    assert (harness.total, harness.passed, harness.failed) == (4, 3, 1)
    [violation] = harness.violations
    assert violation.function == "stuck"
    assert violation.message == "Runtime error: Execution timed out after 1.0 seconds"


LIMITS = """
func deep(n: Int) -> Int
    example 100000 panics
    if n == 0 then
        return 0
    end if
    return 1 + deep(n - 1)
end func

func secret(name: String) -> String with env
    example "HOME" panics
    return env_get_or(name, "none")
end func
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_limit_or_a_refusal_never_satisfies_a_panics_example(tmp_path, backend):
    """The compiled run is granted what `geno test` grants: no `env`."""
    harness = _suite(_write(tmp_path, LIMITS), backend).file_results[0].harness_result

    assert harness.failed == 2
    deep, secret = harness.violations
    assert "a resource limit is not a panic" in deep.message
    assert secret.message.startswith("expected a panic, but the call was refused")
    assert "env" in secret.message


INTEGER_LIMITS = """
func pow2(n: Int) -> Int
    example 100000 panics
    return 2 ** n
end func

func square_twice(n: Int) -> Int
    example 100000000000 panics
    let m = n * n
    return m * m
end func
"""


@pytest.mark.parametrize("backend", COMPILED)
def test_an_integer_limit_never_satisfies_a_panics_example(tmp_path, backend):
    """JavaScript's integer limits are limits, as the others' are (0.7 review)."""
    harness = _suite(_write(tmp_path, INTEGER_LIMITS), backend).file_results[0]
    assert harness.harness_result is not None
    violations = {v.function: v.message for v in harness.harness_result.violations}
    assert "a resource limit is not a panic" in violations["pow2"]
    if backend == "js":
        # Only JavaScript stops at the safe integer range; Python returns.
        assert "JavaScript safe integer limit" in violations["square_twice"]
    else:
        assert violations["square_twice"].startswith(
            "expected a panic, but it returned"
        )


LIMIT_WORDED_PANIC = """
func boom(n: Int) -> Int
    example 1 panics "List size exceeds limit"
    panic("List size exceeds limit (1 > 0)")
    return n
end func

func expect_none(n: Int) -> Int
    example 1 panics "Exponent too large"
    return option_expect(None, "Exponent too large (9 bits)")
end func
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_panic_worded_like_a_limit_stays_a_panic(tmp_path, backend):
    """Both compiled runtimes mark their panics, so the text cannot mislead."""
    harness = _suite(_write(tmp_path, LIMIT_WORDED_PANIC), backend).file_results[0]
    assert harness.harness_result is not None
    assert harness.harness_result.violations == []
    assert harness.harness_result.passed == 2


HOST_ONLY_BUILTIN = """
func nap(ms: Int) -> Int with clock
    example 1 panics
    sleep_ms(ms)
    return ms
end func
"""


@needs_node
def test_a_builtin_node_lacks_fails_a_panics_example(tmp_path):
    """A builtin Node lacks throws a host ReferenceError, which fails a
    panics example instead of satisfying it (0.7 review)."""
    result = _suite(_write(tmp_path, HOST_ONLY_BUILTIN), "js").file_results[0]
    assert result.error is None
    harness = result.harness_result
    assert harness is not None and harness.passed == 0
    assert "host error, not a panic" in harness.violations[0].message


@pytest.mark.parametrize("backend", COMPILED)
def test_a_browser_program_runs_its_examples_on_a_compiled_backend(backend):
    """A browser program is not type-checked against the backend's CLI host:
    its canvas builtins have headless stubs there (0.7 review)."""
    tetris = Path(__file__).resolve().parents[2] / "examples/apps/tetris.geno"
    result = _suite(tetris, backend).file_results[0]
    assert result.error is None
    assert result.harness_result is not None
    assert result.harness_result.violations == []
    assert result.harness_result.passed > 0


BUILTIN_RANGE_PANICS = """
func to_int(x: Float) -> Int
    example 1000000000000000000000.0 panics "safe integer"
    return float_to_int(x)
end func

func floored(x: Float) -> Int
    example 1000000000000000000000.0 panics
    return floor(x)
end func
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_builtin_result_past_the_safe_range_is_a_panic(tmp_path, backend):
    """floor and float_to_int past 2**53 panic on every backend; only an
    operator past the range is a JavaScript limit (0.7 review)."""
    harness = _suite(_write(tmp_path, BUILTIN_RANGE_PANICS), backend).file_results[0]
    assert harness.harness_result is not None
    assert harness.harness_result.violations == []
    assert harness.harness_result.passed == 2


NEGATIVE_INDEX = """
func pick(i: Int) -> Int
    example -5 panics "Index -5 out of bounds"
    example -1 -> 3
    let xs = [1, 2, 3]
    return xs[i]
end func

func letter(i: Int) -> String
    example -9 panics "Index -9 out of bounds"
    let s = "abc"
    return s[i]
end func

func slot(i: Int) -> Int with mutation
    example -4 panics "Index -4 out of bounds"
    let a = array_from_list([1, 2, 3])
    return a[i]
end func
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_an_index_out_of_bounds_is_named_as_written(tmp_path, backend):
    """`xs[-5]` reports index -5 on every backend, not the position it
    counted back to (0.7 review)."""
    harness = _suite(_write(tmp_path, NEGATIVE_INDEX), backend).file_results[0]
    assert harness.harness_result is not None
    assert harness.harness_result.violations == []
    assert harness.harness_result.passed == 4


def test_termination_handlers_leave_a_set_disposition_alone(monkeypatch):
    """nohup's ignored SIGHUP, an embedder's handler and a handler set from C
    (read as None) stay; only the default action is replaced (0.7 review)."""
    from geno.compiled_tests import _stop_on_termination

    def handler(signum, frame):
        pass

    previous = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP)}
    try:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, handler)
        with _stop_on_termination():
            assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
            assert signal.getsignal(signal.SIGTERM) is handler
        assert signal.getsignal(signal.SIGTERM) is handler

        signal.signal(signal.SIGHUP, signal.SIG_DFL)
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        real = signal.getsignal
        monkeypatch.setattr(
            signal,
            "getsignal",
            lambda number: None if number == signal.SIGTERM else real(number),
        )
        with _stop_on_termination():
            assert real(signal.SIGTERM) is signal.SIG_DFL
            assert real(signal.SIGHUP) is not signal.SIG_DFL
        assert real(signal.SIGHUP) is signal.SIG_DFL
    finally:
        for number, disposition in previous.items():
            if disposition is not None:
                signal.signal(number, disposition)


@pytest.mark.parametrize("backend", COMPILED)
def test_a_host_error_never_satisfies_a_panics_example(backend):
    """A TypeError or ReferenceError of the host is a broken build, not a panic."""
    from geno.compiled_tests import _classify

    for kind, message in (
        ("ReferenceError", "sleep_ms is not defined"),
        ("TypeError", "x is not a function"),
        ("NameError", "name 'x' is not defined"),
    ):
        assert (
            _classify(backend, {"type": kind, "message": message, "host": True}) is None
        )
    assert (
        _classify("js", {"type": "RangeError", "message": "Invalid count value"})
        is None
    )
    memory = _classify("js", {"type": "RangeError", "message": "Invalid string length"})
    assert memory is not None and memory.kind == "limit"
    panic = _classify(backend, {"type": "Error", "message": "boom", "panic": True})
    assert panic is not None and panic.kind == "panic"


@pytest.mark.parametrize("backend", COMPILED)
def test_a_compiled_denial_does_not_advise_a_cap_flag(tmp_path, backend):
    """A denial reads as in the interpreter, which does not suggest --cap."""
    harness = _suite(_write(tmp_path, LIMITS), backend).file_results[0].harness_result
    assert harness is not None
    secret = harness.violations[-1]
    assert "Capability denied" in secret.message
    assert "--cap" not in secret.message


SPIN = """
func spin(n: Int) -> Int
    example 1 -> 1
    var i = 0
    while true do
        i = i + 1
    end while
    return n
end func
"""


# Runs `geno`, with the parent-death guard of the case process replaced by
# *guard* when there is one.
GENO_WITH_GUARD = """
import sys
from pathlib import Path
import geno.compiled_tests as compiled
guard = sys.argv.pop(1)
if guard:
    compiled._PARENT_DEATH_SCRIPT = Path(guard)
from geno.__main__ import main
main()
"""


def _guard_without_kernel_request(tmp_path):
    """The parent-death guard as a system without PR_SET_PDEATHSIG runs it."""
    from geno.compiled_tests import _PARENT_DEATH_SCRIPT

    source = _PARENT_DEATH_SCRIPT.read_text(encoding="utf-8")
    portable = source.replace('sys.platform.startswith("linux")', "False")
    assert portable != source
    guard = tmp_path / "guard.py"
    guard.write_text(portable, encoding="utf-8")
    return guard


@contextlib.contextmanager
def _spinning_case(tmp_path, backend, guard=""):
    """`geno test` in the middle of a case that never ends; yields the process
    and the directory its scratch files are in."""
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    source = _write(tmp_path, SPIN)
    environment = dict(os.environ, TMPDIR=str(scratch))
    command = [sys.executable, "-c", GENO_WITH_GUARD, str(guard)]
    process = subprocess.Popen(
        [*command, "test", "--backend", backend, "--timeout", "60", str(source)],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        started = False
        while time.monotonic() < deadline and not started:
            for results in scratch.glob("geno-test-*/results.jsonl"):
                started = '"start"' in results.read_text(encoding="utf-8")
            time.sleep(0.05)
        assert started, "the case never started"
        yield process, scratch
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def _processes_naming(path):
    """The pid and command line of every process with *path* in its arguments."""
    processes = []
    if Path("/proc/self/cmdline").exists():  # `ps` need not be installed.
        for cmdline in Path("/proc").glob("[0-9]*/cmdline"):
            with contextlib.suppress(OSError):
                args = cmdline.read_bytes().decode("utf-8", "replace")
                processes.append((cmdline.parent.name, args.replace("\0", " ")))
    else:
        # One -o per column: POSIX reads all that follows a `=` as its header.
        listing = subprocess.run(
            ["ps", "-A", "-ww", "-o", "pid=", "-o", "args="],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        processes = [tuple(line.split(None, 1)) for line in listing.splitlines()]
    return [process for process in processes if str(path) in process[-1]]


def _survivors(scratch):
    """The case processes that are still there after a grace period."""
    deadline = time.monotonic() + 10
    while (left := _processes_naming(scratch)) and time.monotonic() < deadline:
        time.sleep(0.05)
    for pid, _args in left:
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid), signal.SIGKILL)
    return left


@pytest.mark.skipif(not Path("/proc/self/cmdline").exists(), reason="needs /proc")
@pytest.mark.parametrize("backend", COMPILED)
def test_sigterm_stops_the_case_process_and_removes_its_files(tmp_path, backend):
    """SIGTERM used to end `geno test` without killing the case's host
    process, which then ran on with no timeout (0.7 review)."""
    with _spinning_case(tmp_path, backend) as (process, scratch):
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30) == 128 + signal.SIGTERM

    assert list(scratch.iterdir()) == []
    assert _processes_naming(scratch) == []


@needs_posix
@pytest.mark.parametrize("kernel_request", [True, False])
@pytest.mark.parametrize("backend", COMPILED)
def test_sigkill_of_geno_test_ends_the_case_process(tmp_path, backend, kernel_request):
    """SIGKILL left the case's host process running with no timeout."""
    guard = "" if kernel_request else _guard_without_kernel_request(tmp_path)
    with _spinning_case(tmp_path, backend, guard) as (process, scratch):
        assert _processes_naming(scratch)
        process.kill()
        process.wait()
        assert _survivors(scratch) == []


@needs_posix
@pytest.mark.parametrize("kernel_request", [True, False])
@pytest.mark.parametrize("backend", COMPILED)
def test_a_finished_run_leaves_no_process(tmp_path, backend, kernel_request):
    """A case that passes, one that is killed at its timeout and one after it."""
    ok = "func {0}(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n"
    guard = "" if kernel_request else _guard_without_kernel_request(tmp_path)
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    source = _write(tmp_path, ok.format("before") + SPIN + ok.format("after"))
    command = [sys.executable, "-c", GENO_WITH_GUARD, str(guard)]
    result = subprocess.run(
        [*command, "test", "--backend", backend, "--timeout", "2", "--json", source],
        env=dict(os.environ, TMPDIR=str(scratch)),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert (report["passed"], report["failed"]) == (2, 1)
    assert "timed out" in result.stdout
    assert _survivors(scratch) == []
    assert list(scratch.iterdir()) == []


@needs_posix
@pytest.mark.parametrize("kernel_request", [True, False])
def test_the_guard_becomes_its_command(tmp_path, kernel_request):
    """Same pid, output and exit status, and none of the guard's own stdin."""
    from geno.compiled_tests import _PARENT_DEATH_SCRIPT

    guard = (
        _PARENT_DEATH_SCRIPT
        if kernel_request
        else _guard_without_kernel_request(tmp_path)
    )
    script = "cat; echo $$; echo err >&2; exit 7"
    with open(tmp_path / "out", "w+") as out, open(tmp_path / "err", "w+") as err:
        process = subprocess.Popen(
            [sys.executable, "-I", "-S", str(guard), str(os.getpid())]
            + ["sh", "-c", script],
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=err,
        )
        assert process.wait(timeout=60) == 7
        assert process.stdin is not None
        process.stdin.close()
        out.seek(0)
        err.seek(0)
        assert (out.read(), err.read()) == (f"{process.pid}\n", "err\n")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG")
def test_the_guard_watches_a_command_that_loses_the_kernel_request(tmp_path):
    """The kernel clears the request at the exec of a privileged file, such as
    a `node` with cap_net_bind_service. Here the command clears it itself."""
    from geno.compiled_tests import _PARENT_DEATH_SCRIPT

    command = tmp_path / "command"
    command.write_text(
        f"#!{sys.executable}\n"
        "import ctypes, time\n"
        "ctypes.CDLL(None).prctl(1, 0, 0, 0, 0)\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    command.chmod(0o2755)
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", str(_PARENT_DEATH_SCRIPT), str(os.getpid())]
        + [str(command)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert process.stdin is not None and process.stdout is not None
    try:
        assert process.stdout.readline() == "ready\n"
        process.stdin.close()  # as the end of the parent does
        assert process.wait(timeout=10) == -signal.SIGKILL
    finally:
        process.kill()
        process.wait()
        process.stdout.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG")
def test_the_guard_ends_when_the_parent_is_already_gone():
    from geno.compiled_tests import _PARENT_DEATH_SCRIPT

    result = subprocess.run(
        [sys.executable, "-I", "-S", str(_PARENT_DEATH_SCRIPT), "0", "echo", "ran"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert (result.returncode, result.stdout) == (1, "")


FILTERED = """
type Box = Box(n: Int)

trait Size
    func size(self: Self) -> Int
end trait

impl Size for Box
    func size(self: Box) -> Int
        example Box(2) -> 2
        return self.n
    end func
end impl

func one(n: Int) -> Int
    example 1 -> 1
    return n
end func

func two(n: Int) -> Int
    example 2 -> 2
    example 3 -> 3
    return n
end func

test "one works"
    assert one(1) == 1
end test
"""


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize(
    ("pattern", "total"),
    [
        ("two", 2),
        ("o*", 2),
        ("size", 1),
        ("Box.size", 1),
        ("Box.Size.size", 1),
        ("z", 0),
    ],
)
def test_filter_selects_the_same_cases_on_every_backend(
    tmp_path, backend, pattern, total
):
    suite = _suite(_write(tmp_path, FILTERED), backend, filter_pattern=pattern)

    assert suite.total == total
    assert suite.passed == total


def _project(tmp_path):
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "Main"\nfiles = ["Maths", "Main"]\n', encoding="utf-8"
    )
    _write(
        tmp_path,
        """
func hidden(n: Int) -> Int
    example 2 -> 4
    return n * 2
end func

export func double(n: Int) -> Int
    example 3 -> 6
    example 4 -> 9
    return hidden(n)
end func

test "private helper"
    assert hidden(5) == 10
end test
""",
        "Maths.geno",
    )
    _write(
        tmp_path,
        """
import Maths

func twice(n: Int) -> Int
    example 1 -> 4
    return Maths.double(Maths.double(n))
end func

func main() -> Unit with io
    print("main ran")
    panic("main must not run under geno test")
end func
""",
        "Main.geno",
    )
    return tmp_path


@pytest.mark.parametrize("backend", BACKENDS)
def test_a_project_is_tested_module_by_module_and_main_does_not_run(tmp_path, backend):
    suite = run_project_test_suite(_project(tmp_path), backend=backend)

    assert [result.error for result in suite.file_results] == [None, None]
    by_name = {
        Path(result.path).name: result.harness_result for result in suite.file_results
    }
    maths, main = by_name["Maths.geno"], by_name["Main.geno"]
    assert (maths.total, maths.passed) == (4, 3)
    assert [v.message for v in maths.violations] == ["expected 9, got 8"]
    assert (main.total, main.passed) == (1, 1)


@needs_node
def test_all_reports_an_example_that_only_some_backends_pass(tmp_path, capsys):
    """Stack depth is the host's: 20,000 nested calls pass the interpreter's
    limit and Node's stack but fit compiled Python's."""
    path = _write(
        tmp_path,
        """
func depth(n: Int) -> Int
    example 3 -> 3
    example 20000 -> 20000
    if n == 0 then
        return 0
    end if
    return 1 + depth(n - 1)
end func
""",
    )

    with pytest.raises(SystemExit) as exit_info:
        run_tests(str(path), backend="all", json_output=True)

    payload = json.loads(capsys.readouterr().out)
    assert exit_info.value.code == 1
    assert payload["backend"] == "all"
    assert list(payload["backends"]) == ["interpreter", "python", "js"]
    assert [suite["backend"] for suite in payload["backends"].values()] == [
        "interpreter",
        "python",
        "js",
    ]
    assert payload["backends"]["python"]["files"][0]["backend"] == "python"
    assert payload["success"] is False
    [divergence] = payload["divergences"]
    assert (divergence["function"], divergence["ordinal"]) == ("depth", 1)
    assert divergence["outcomes"]["python"] == "passed"
    assert divergence["outcomes"]["interpreter"].startswith("failed: Runtime error:")
    assert divergence["outcomes"]["js"].startswith("failed: Runtime error:")


def _suite_of(backend: str, *outcomes: CaseOutcome) -> SuiteResult:
    harness = HarnessResult(outcomes=list(outcomes))
    return SuiteResult(
        backend=backend,
        file_results=[FileTestResult(path="m.geno", harness_result=harness)],
    )


def test_divergences_are_differing_verdicts_or_differing_wrong_values():
    passed = CaseOutcome("example", "f", 0, True)
    wrong_4 = CaseOutcome("example", "f", 0, False, "4", "expected 3, got 4")
    wrong_5 = CaseOutcome("example", "f", 0, False, "5", "expected 3, got 5")
    threw_a = CaseOutcome("example", "f", 0, False, None, "Runtime error: Index 2")
    threw_b = CaseOutcome("example", "f", 0, False, None, "Runtime error: index two")

    def differ(a: CaseOutcome, b: CaseOutcome) -> bool:
        suites = {"interpreter": _suite_of("interpreter", a), "js": _suite_of("js", b)}
        return bool(find_divergences(suites))

    assert differ(passed, wrong_4)
    assert differ(wrong_4, wrong_5)
    assert not differ(passed, passed)
    assert not differ(wrong_4, wrong_4)
    # The backends word some runtime errors differently: both still failed.
    assert not differ(threw_a, threw_b)


def test_same_named_test_blocks_are_compared_in_order():
    first = CaseOutcome("test", "t", 0, True)
    second = CaseOutcome("test", "t", 0, False, None, "Runtime Error: Assertion failed")
    suites = {
        "interpreter": _suite_of("interpreter", first, second),
        "python": _suite_of("python", first, first),
    }

    [divergence] = find_divergences(suites)
    assert (divergence.kind, divergence.function, divergence.ordinal) == (
        "test",
        "t",
        1,
    )


def test_a_file_one_backend_could_not_load_is_an_error_not_a_divergence():
    loaded = _suite_of("interpreter", CaseOutcome("example", "f", 0, True))
    broken = SuiteResult(
        backend="js",
        file_results=[FileTestResult(path="m.geno", error="Compile Error")],
    )
    comparison = BackendComparison(
        {"interpreter": loaded, "js": broken},
        find_divergences({"interpreter": loaded, "js": broken}),
    )

    assert comparison.divergences == []
    assert comparison.errors == 1
    assert comparison.success is False


def test_js_without_node_is_a_clear_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    path = _write(tmp_path, FILTERED)

    with pytest.raises(SystemExit) as exit_info:
        run_tests(str(path), backend="js")

    assert exit_info.value.code == 1
    output = capsys.readouterr().out
    assert "Backend Error: --backend js runs the compiled tests with Node.js" in output
    assert "`node` was not found on PATH" in output


@pytest.mark.parametrize("backend", ["python", "js", "all"])
def test_properties_run_on_the_interpreter_only(tmp_path, backend, capsys):
    path = _write(tmp_path, FILTERED)

    with pytest.raises(SystemExit) as exit_info:
        run_tests(str(path), backend=backend, properties=True)

    assert exit_info.value.code == 1
    assert "--properties runs on the interpreter only" in capsys.readouterr().err


def test_text_report_labels_a_compiled_backend(tmp_path, capsys):
    path = _write(tmp_path, FILTERED)

    with pytest.raises(SystemExit) as exit_info:
        run_tests(str(path), backend="python")

    lines = capsys.readouterr().out.splitlines()
    assert exit_info.value.code == 0
    assert lines[0] == "Backend: python"
    assert "(5/5)" in lines[1]


def test_a_plain_run_keeps_its_payload_and_a_compiled_one_names_its_backend(
    tmp_path, capsys
):
    path = _write(tmp_path, FILTERED)

    with pytest.raises(SystemExit):
        run_tests(str(path), json_output=True)
    plain = json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit):
        run_tests(str(path), json_output=True, backend="python")
    compiled = json.loads(capsys.readouterr().out)

    assert "backend" not in plain and "backend" not in plain["files"][0]
    assert (plain["total"], plain["passed"]) == (5, 5)
    assert compiled["backend"] == "python"
    assert compiled["files"][0]["backend"] == "python"
    assert (compiled["total"], compiled["passed"]) == (5, 5)


@pytest.mark.parametrize("backend", COMPILED)
def test_a_compile_error_is_reported_for_the_file(tmp_path, backend):
    """A local named after a runtime helper is refused before any case runs."""
    path = _write(
        tmp_path,
        "func f(n: Int) -> Int\n    example 1 -> 1\n    let _safe_index = n\n"
        "    return _safe_index\nend func\n",
    )

    [result] = _suite(path, backend).file_results

    assert result.harness_result is None
    assert result.error is not None and result.error.startswith(
        ("Compile Error:", "Type Error")
    )


GOOD = "func f(n: Int) -> Int\n    example 1 -> 1\n    return n\nend func\n"


@pytest.mark.parametrize("project", [False, True], ids=["file", "project"])
@pytest.mark.parametrize(
    ("files", "error"),
    [
        ({"Main.geno": "let x = 'a\n"}, "Lexer Error: "),
        ({"Main.geno": "func f(\n"}, "Parse Error: "),
        ({"Main.geno": "import Bad\n" + GOOD, "Bad.geno": "let\n"}, "Parse Error: "),
        ({"Main.geno": GOOD, "geno.toml": "entrypoint =\n"}, "Manifest Error: "),
    ],
    ids=["lexer", "parser", "imported", "manifest"],
)
def test_every_backend_reports_a_load_failure_alike(
    tmp_path, capsys, files, error, project
):
    """One ERROR result, with the label the other backends give it."""
    if project:
        (tmp_path / "geno.toml").write_text('entrypoint = "Main"\n')
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    target = tmp_path if project else tmp_path / "Main.geno"
    reports = []
    for backend in ("interpreter", "python"):
        with pytest.raises(SystemExit) as exit_info:
            run_tests(str(target), json_output=True, backend=backend)
        assert exit_info.value.code == 1
        payload = json.loads(capsys.readouterr().out)
        reports.append([entry["error"] for entry in payload["files"]])

    assert reports[0] == reports[1]
    [message] = reports[0]
    assert message.startswith(error), message


@pytest.mark.parametrize("backend", COMPILED)
def test_a_program_that_fails_while_loading_is_one_error(
    tmp_path, backend, monkeypatch
):
    """A module constant is a literal, so a program cannot fail this way
    itself; the runner still has to say so if the host does."""
    from geno import compiled_tests

    real_build = compiled_tests._build
    broken = {
        "python": "raise RuntimeError('broke while loading')\n",
        "js": "throw new Error('broke while loading');\n",
    }

    def build(dep_graph, name):
        built = real_build(dep_graph, name)
        return compiled_tests._Build(broken[name] + built.code, built.cases)

    monkeypatch.setattr(compiled_tests, "_build", build)

    [result] = _suite(_write(tmp_path, FILTERED), backend).file_results

    assert result.harness_result is None
    assert result.error is not None and result.error.startswith("Runtime Error:")
    assert "broke while loading" in result.error


WITH_TEST_BLOCK = """
func one(n: Int) -> Int
    example 1 -> 1
    return n
end func

test "one works"
    assert one(1) == 1
end test

func main() -> Unit with io
    print(one(1))
end func
"""


def test_an_ordinary_build_carries_no_test_harness():
    """Examples and test blocks are compiled only for `geno test`."""
    python = compile_to_python(WITH_TEST_BLOCK)
    javascript = compile_to_js(WITH_TEST_BLOCK)

    assert "_geno_tests" not in python.split("# Generated Code Follows")[-1]
    assert "_geno_tests" not in javascript
    assert "Assertion failed" not in python.split("# Generated Code Follows")[-1]
    assert "Assertion failed" not in javascript
    assert _compiled_python_output(WITH_TEST_BLOCK) == "1\n"


UNIT = """
func nothing(n: Int) -> Unit
    example 0 -> ()
    if n > 0 then
        return ()
    end if
end func

func main() -> Unit with io
    let fell_off = nothing(0)
    let returned = nothing(1)
    print(fell_off == ())
    print(fell_off == returned)
    print([fell_off] == [returned])
end func
"""


@pytest.mark.parametrize(
    "backend",
    [
        _interpreter_output,
        _compiled_python_output,
        pytest.param(_compiled_js_output, marks=needs_node),
    ],
)
def test_unit_is_one_value_however_the_function_ended(backend):
    """Found by `--backend all`: on JavaScript a function that ended without a
    `return` yielded `undefined`, which did not equal `()`."""
    assert backend(UNIT) == "true\ntrue\ntrue\n"


REVIEWED = """
func show[T](x: T) -> String
    example 1 -> "1"
    example "a" -> "a"
    example 2.0 -> "2.0"
    example [1.0, 2.5] -> "[1.0, 2.5]"
    return to_string(x)
end func

func twice[T: Num](x: T) -> T
    example 2 -> 4
    example 1.5 -> 3.0
    return x + x
end func

func inputs() -> (Int, Int)
    example () -> (1, 2)
    return (1, 2)
end func

func add(a: Int, b: Int) -> Int
    example inputs() -> 3
    return a + b
end func

func as_array(n: Int) -> Array[Float]
    example 1 -> array_from_list([0.3])
    return array_from_list([0.1 + 0.2])
end func

func as_vec(n: Int) -> Vec[Float]
    example 1 -> vec_from_list([0.3])
    example 2 -> vec_from_list([0.4])
    return vec_from_list([0.1 + 0.2])
end func

func as_set(n: Int) -> Set[Float]
    example 1 -> set_from_list([0.3, 1.0])
    return set_from_list([1.0, 0.1 + 0.2])
end func

func main() -> Unit with io
    print(show(2.0))
    print(show(3))
end func
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_generic_copies_tuple_valued_inputs_and_float_collections(tmp_path, backend):
    """Three things a review of the first version found.

    An example of a generic function runs once, on the copy its inputs
    choose: JavaScript emits a Float copy of `show`, which used to register
    every example again. An input that is one tuple-valued expression is the
    argument list. A Float inside an Array, Vec or Set gets an example's
    tolerance, as it does inside a List.
    """
    harness = _suite(_write(tmp_path, REVIEWED), backend).file_results[0].harness_result

    assert (harness.total, harness.passed) == (12, 11)
    [violation] = harness.violations
    assert violation.function == "as_vec"
    assert violation.message.startswith("expected Vec([0.4]), got Vec([0.3")


def test_lingering_process_after_done_is_reaped_without_losing_results(
    monkeypatch,
) -> None:
    """A compiled Python test process that leaves a non-daemon thread alive
    after emitting `done` is bounded by `_SHUTDOWN_TIMEOUT` and reaped without
    dropping completed case results."""
    from geno import compiled_tests
    from geno.base_compiler import TEST_REGISTRY_NAME

    monkeypatch.setattr(compiled_tests, "_SHUTDOWN_TIMEOUT", 0.2)
    program = f"""
import threading, time

def _geno_format_bounded(value, limit):
    return str(value)

def _case():
    threading.Thread(target=time.sleep, args=(30.0,), daemon=False).start()
    return 42

{TEST_REGISTRY_NAME} = [(lambda: (), _case, lambda: 42)]
"""
    results = compiled_tests._run_cases("python", program, [0], timeout=5.0)
    assert results[0]["outcome"] == "equal"
    assert results[0]["actual"] == "42"


def test_process_stalled_between_cases_fails_with_load_failure(monkeypatch) -> None:
    """A host that announces `ready` and then stalls without starting a case or
    emitting `done` fails bounded by `_SHUTDOWN_TIMEOUT` instead of hanging."""
    from geno import compiled_tests

    monkeypatch.setattr(compiled_tests, "_SHUTDOWN_TIMEOUT", 0.2)
    stalling_launcher = """
import json, os, time
with open(os.environ["GENO_TEST_PLAN"], encoding="utf-8") as handle:
    plan = json.load(handle)
with open(plan["results"], "a", encoding="utf-8") as out:
    out.write(json.dumps({"event": "ready"}) + "\\n")
    out.flush()
time.sleep(30.0)
"""
    monkeypatch.setattr(compiled_tests, "_PYTHON_LAUNCHER", stalling_launcher)
    with pytest.raises(compiled_tests._LoadFailure, match="stalled between tests"):
        compiled_tests._run_cases("python", "", [0], timeout=5.0)


TRACE_SOURCE = """func inner(x: Int) -> Int
    example 1 -> 1
    if x < 0 then
        panic("negative")
    end if
    return x
end func

func outer(x: Int) -> Int
    example -1 -> 0
    return inner(x)
end func

func recurse(n: Int) -> Int
    example 25 -> 0
    if n == 0 then
        panic("bottom")
    end if
    return 1 + recurse(n - 1)
end func

test "direct assert"
    assert 1 == 2
end test

test "nested panic"
    let y = outer(-5)
    assert y == 0
end test
"""


@pytest.mark.parametrize("backend", BACKENDS)
def test_compiled_backends_report_exact_locations_and_stacks(
    tmp_path: Path, backend: str
) -> None:
    """Compiled Python and JS test runs match the interpreter's file:line:col
    locations and Geno call stacks (including bounded omission)."""
    path = _write(tmp_path, TRACE_SOURCE, "trace_sample.geno")
    harness = _suite(path, backend).file_results[0].harness_result
    assert harness is not None
    by_fn = {(v.kind, v.function): v for v in harness.violations}

    # Example panic through outer -> inner
    v_outer = by_fn[("example", "outer")]
    assert v_outer.location is not None
    assert (
        Path(v_outer.location.filename).name,
        v_outer.location.line,
        v_outer.location.column,
    ) == (
        "trace_sample.geno",
        4,
        9,
    )
    assert v_outer.stack is not None
    assert v_outer.stack.omitted == 0
    assert [
        (
            f.function,
            Path(f.location.filename).name if f.location else None,
            f.location.line if f.location else None,
            f.location.column if f.location else None,
        )
        for f in v_outer.stack.frames
    ] == [
        ("<example>", "trace_sample.geno", 10, 5),
        ("outer", "trace_sample.geno", 11, 12),
        ("inner", "trace_sample.geno", 4, 9),
    ]

    # Deep recursive panic bounds the stack to 10 head + 10 tail frames with omitted count
    v_rec = by_fn[("example", "recurse")]
    assert v_rec.location is not None
    assert (
        Path(v_rec.location.filename).name,
        v_rec.location.line,
        v_rec.location.column,
    ) == (
        "trace_sample.geno",
        17,
        9,
    )
    assert v_rec.stack is not None
    assert len(v_rec.stack.frames) == 20
    assert v_rec.stack.omitted == 7
    assert v_rec.stack.frames[0].function == "<example>"
    assert v_rec.stack.frames[-1].function == "recurse"

    # Direct assert inside a test block reports location with no call stack
    v_direct = by_fn[("test", "direct assert")]
    assert v_direct.location is not None
    assert (
        Path(v_direct.location.filename).name,
        v_direct.location.line,
        v_direct.location.column,
    ) == (
        "trace_sample.geno",
        23,
        5,
    )
    assert v_direct.stack is None

    # Nested panic from a test block starts with <test> at the call site
    v_nested = by_fn[("test", "nested panic")]
    assert v_nested.location is not None
    assert (
        Path(v_nested.location.filename).name,
        v_nested.location.line,
        v_nested.location.column,
    ) == (
        "trace_sample.geno",
        4,
        9,
    )
    assert v_nested.stack is not None
    assert [
        (
            f.function,
            Path(f.location.filename).name if f.location else None,
            f.location.line if f.location else None,
            f.location.column if f.location else None,
        )
        for f in v_nested.stack.frames
    ] == [
        ("<test>", "trace_sample.geno", 27, 13),
        ("outer", "trace_sample.geno", 11, 12),
        ("inner", "trace_sample.geno", 4, 9),
    ]


@pytest.mark.parametrize("backend", BACKENDS)
def test_compiled_project_tests_report_cross_module_locations_and_stacks(
    tmp_path: Path, backend: str
) -> None:
    """Multi-module compiled test failures name the dependency file and module."""
    (tmp_path / "geno.toml").write_text(
        'entrypoint = "Main"\nfiles = ["Lib", "Main"]\n', encoding="utf-8"
    )
    (tmp_path / "Lib.geno").write_text(
        """export func boom(n: Int) -> Int
    example 1 -> 1
    if n < 0 then
        panic("lib boom")
    end if
    return n
end func
""",
        encoding="utf-8",
    )
    (tmp_path / "Main.geno").write_text(
        """import Lib

test "calls lib"
    let x = Lib.boom(-1)
    assert x == 0
end test
""",
        encoding="utf-8",
    )
    suite = run_project_test_suite(tmp_path, backend=backend)
    main_res = next(r for r in suite.file_results if Path(r.path).name == "Main.geno")
    assert main_res.harness_result is not None
    [violation] = main_res.harness_result.violations
    assert violation.location is not None
    assert (
        Path(violation.location.filename).name,
        violation.location.line,
        violation.location.column,
    ) == ("Lib.geno", 4, 9)
    assert violation.stack is not None
    assert [
        (
            f.function,
            Path(f.location.filename).name if f.location else None,
            f.location.line if f.location else None,
        )
        for f in violation.stack.frames
    ] == [
        ("<test>", "Main.geno", 4),
        ("Lib.boom", "Lib.geno", 4),
    ]


@pytest.mark.parametrize("backend", COMPILED)
def test_compiled_json_report_includes_location_and_stack(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], backend: str
) -> None:
    """`geno test --backend python|js --json` emits structured location and stack."""
    path = _write(tmp_path, TRACE_SOURCE, "trace_json.geno")
    with pytest.raises(SystemExit) as exc:
        run_tests(str(path), json_output=True, backend=backend)
    assert exc.value.code == 1
    payload = json.loads(capsys.readouterr().out)
    violations = payload["files"][0]["violations"]
    nested = next(v for v in violations if v["function"] == "nested panic")
    assert nested["location"]["line"] == 4
    assert nested["location"]["column"] == 9
    assert Path(nested["location"]["filename"]).name == "trace_json.geno"
    assert [frame["function"] for frame in nested["stack"]] == [
        "<test>",
        "outer",
        "inner",
    ]
    rec = next(v for v in violations if v["function"] == "recurse")
    assert rec["stack_omitted"] == 7
