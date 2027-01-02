"""``geno test --backend python|js``: examples and test blocks in compiled code.

The file or project is compiled with the pipeline ``geno compile`` uses, in a
test-harness build (proposal 0024): every example and ``test`` block is
registered as callable thunks and ``main`` is not called. A small driver then
runs the selected cases one at a time in a subprocess and writes one JSON line
per case to a results file. This module decides, from those raw outcomes, what
passed and what failed, in the terms the interpreter's runner uses.

The subprocess is given the capabilities ``geno test`` grants and nothing
else (``geno.host_grant``). Each case has a hard timeout: the parent watches the results file, and a
case that runs past its allowance has its process killed and the remaining
cases continue in a new one. If this process is killed itself, the subprocess
ends with it (see ``_parent_death``).
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .ast_nodes import FunctionDef
from .base_compiler import TEST_REGISTRY_NAME, CompiledTestCase
from .diagnostics import GenoStack, StackFrame, format_labeled_error
from .harness import CaseOutcome, HarnessResult, SpecViolation
from .host_grant import HostGrant
from .panic_outcome import CallFailure, check_panics_example, compiled_limit
from .runtime_report import (
    EXAMPLE_ORIGIN,
    STACK_HEAD,
    TEST_ORIGIN,
    bound_frames,
)
from .tokens import SourceLocation

if TYPE_CHECKING:
    from .test_runner import FileTestResult

COMPILED_BACKENDS = ("python", "js")

# How much of a value a report shows; the same bound on every backend.
_DISPLAY_LIMIT = 10_000
# Loading the compiled program (the prelude, module constants, and on a busy
# machine the host's own start-up) is not a test: it gets its own allowance.
_STARTUP_TIMEOUT = 120.0
# Bound waiting on a host that has announced `ready` (between cases or after
# `done`, e.g. a lingering non-daemon thread or blocking exit hook).
_SHUTDOWN_TIMEOUT = 5.0
_POLL_SECONDS = 0.01
# Runs the host bound to this process's life (POSIX only).
_PARENT_DEATH_SCRIPT = Path(__file__).with_name("_parent_death.py")
_ERROR_LINE = re.compile(r"^[\w.]*(Error|Exception)\b[^:]*:")

# The Python launcher. It runs in its own namespace, so no name of the
# program can shadow what it uses, and it reaches the program only through
# the registry and the runtime's diagnostic formatter.
_PYTHON_LAUNCHER = f"""
import asyncio, dataclasses, inspect, json, math, os, runpy, sys, threading, time

def _main():
    with open(os.environ["GENO_TEST_PLAN"], encoding="utf-8") as handle:
        plan = json.load(handle)
    out = open(plan["results"], "a", encoding="utf-8")

    def emit(record):
        out.write(json.dumps(record) + "\\n")
        out.flush()

    host = None
    if plan["host"] is not None:
        sys.path.insert(0, plan["host"]["import_path"])
        from geno.host_grant import compiled_host

        del sys.path[0]
        host = compiled_host(plan["host"])

    # The grant is injected as the hosts inject it, not passed as --cap, so
    # a denial has the text it has in the interpreter.
    namespace = runpy.run_path(
        sys.argv[1],
        init_globals={{"_GENO_CAPS": plan["capabilities"], "_GENO_HOST": host}},
        run_name="__geno_test__",
    )
    tests = namespace[{TEST_REGISTRY_NAME!r}]
    render = namespace["_geno_format_bounded"]
    trace_table = namespace.get("_GENO_TRACE")
    trace_anchor = namespace.get("_geno_trace_anchor")
    failure_report = namespace.get("_geno_failure_report")

    def show(value):
        return render(value, {_DISPLAY_LIMIT})

    wrappers = {{
        "_GenoArray": "_elements",
        "_GenoVec": "_elements",
        "_GenoMutableMap": "_data",
        "_GenoSet": "_data",
    }}

    def numbers_match(a, b):
        if type(a) is int and type(b) is int:
            return a == b
        try:
            return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
        except OverflowError:
            return bool(a == b)

    def sets_match(a, b):
        if len(a) != len(b):
            return False
        left, right = list(a), list(b)
        owner = [-1] * len(right)
        paired = [-1] * len(left)
        for start in range(len(left)):
            # Find a free partner, moving earlier matches when their tolerances overlap.
            queue = [start]
            previous = {{}}
            free = -1
            for i in queue:
                for j, candidate in enumerate(right):
                    if j in previous or not equal(left[i], candidate):
                        continue
                    previous[j] = i
                    if owner[j] < 0:
                        free = j
                        break
                    queue.append(owner[j])
                if free >= 0:
                    break
            if free < 0:
                return False
            while free >= 0:
                i = previous[free]
                owner[free] = i
                paired[i], free = free, paired[i]
        return True

    def equal(a, b):
        if type(a) in (int, float) and type(b) in (int, float):
            return numbers_match(a, b)
        if isinstance(a, (list, tuple)) and type(a) is type(b):
            return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
        if dataclasses.is_dataclass(a) and not isinstance(a, type) and type(a) is type(b):
            return all(
                equal(getattr(a, f.name), getattr(b, f.name))
                for f in dataclasses.fields(a)
            )
        # The runtime's own collections: an Array or Vec holds a list, a
        # MutableMap a dict, a Set a set.
        if type(a) is type(b) and type(a).__name__ in wrappers:
            inner_a = getattr(a, wrappers[type(a).__name__])
            inner_b = getattr(b, wrappers[type(a).__name__])
            if isinstance(inner_a, (set, frozenset)):
                return sets_match(inner_a, inner_b)
            return equal(inner_a, inner_b)
        return bool(a == b)

    def describe(exc):
        clause = getattr(exc, "clause", None)
        denied = getattr(exc, "_geno_capability_denied", None)
        env_denied = getattr(exc, "_geno_env_policy_denied", None)
        frames = []
        omitted = 0
        location = None
        if (
            trace_table is not None
            and trace_anchor is not None
            and failure_report is not None
        ):
            try:
                raw_frames, omitted, raw_loc = failure_report(
                    exc, trace_table, trace_anchor
                )
                frames = [
                    [name, list(pos) if pos is not None else None]
                    for name, pos in raw_frames
                ]
                location = list(raw_loc) if raw_loc is not None else None
            except Exception:
                frames = []
                omitted = 0
                location = None
        return {{
            "type": type(exc).__name__,
            "message": str(exc) or type(exc).__name__,
            "panic": getattr(exc, "_geno_panic", None) is True,
            "denied": isinstance(denied, str) or isinstance(env_denied, str),
            "contract": clause if clause in ("requires", "ensures") else None,
            # The compiled runtime fails with these types; anything else (a
            # NameError, a TypeError) is the host's own error, not Geno's.
            "host": not isinstance(exc, _GENO_FAILURES),
            "frames": frames,
            "omitted": omitted,
            "location": location,
        }}

    def finish(value):
        # An async function's coroutine, or the Async a sync function returns.
        if not inspect.isawaitable(value):
            return value

        async def settle():
            return await value

        return asyncio.run(settle())

    _GENO_FAILURES = (
        RuntimeError, ArithmeticError, LookupError, ValueError, MemoryError
    )

    def run():
        emit({{"event": "ready"}})
        for index in plan["indices"]:
            emit({{"event": "start", "i": index}})
            arguments, function, expected = tests[index]
            record = {{"i": index}}
            phase = "body" if arguments is None else "input"
            started = time.perf_counter()
            try:
                if arguments is None:
                    finish(function())
                    record["outcome"] = "returned"
                else:
                    values = arguments()
                    wanted = None
                    if expected is not None:
                        phase = "expected"
                        wanted = finish(expected())
                    phase = "call"
                    actual = finish(function(*values))
                    phase = "compare"
                    if expected is None:
                        record["outcome"] = "returned"
                    else:
                        record["outcome"] = "equal" if equal(actual, wanted) else "different"
                        record["expected"] = show(wanted)
                    record["actual"] = show(actual)
            except (KeyboardInterrupt, SystemExit):
                raise
            except BaseException as exc:
                record["outcome"] = "threw"
                record["phase"] = phase
                record["error"] = describe(exc)
            record["ms"] = (time.perf_counter() - started) * 1000
            emit(record)
        emit({{"event": "done"}})

    # The depth a standalone compiled program runs with.
    sys.setrecursionlimit(60100)
    if sys.version_info >= (3, 12):
        run()
        return
    failure = []

    def target():
        try:
            run()
        except BaseException as exc:
            failure.append(exc)

    try:
        threading.stack_size(60100 * 2048)
    except (ValueError, RuntimeError):
        pass  # the host's default stack: deep recursion ends sooner
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join()
    if failure:
        raise failure[0]

_main()
"""

# The JavaScript driver, appended to the compiled program: its functions are
# not exported, so the driver shares their scope. It is one closure, and the
# only program names it reads are the registry and runtime helpers, which a
# program cannot redefine.
_JS_DRIVER = f"""
;(async () => {{
    Error.stackTraceLimit = Infinity;
    const _fs = require("fs");
    const _plan = JSON.parse(_fs.readFileSync(process.env.GENO_TEST_PLAN, "utf8"));
    const _emit = (record) => _fs.appendFileSync(_plan.results, JSON.stringify(record) + "\\n");
    const _show = (value, shape) => _formatValueBounded(value, {_DISPLAY_LIMIT}, shape);
    const _close = (a, b) => {{
        if (a === b) return true;
        if (!Number.isFinite(a) || !Number.isFinite(b)) return false;
        return Math.abs(a - b) <= Math.max(1e-9 * Math.max(Math.abs(a), Math.abs(b)), 1e-12);
    }};
    const _setsMatch = (a, b, inner) => {{
        if (a._data.size !== b._data.size) return false;
        const left = [...a._data.values()];
        const right = [...b._data.values()];
        const owner = Array(right.length).fill(-1);
        const paired = Array(left.length).fill(-1);
        for (let start = 0; start < left.length; start++) {{
            // Follow alternating matches until a free right-hand value is reached.
            const queue = [start];
            const previous = new Map();
            let free = -1;
            for (const i of queue) {{
                for (let j = 0; j < right.length; j++) {{
                    if (previous.has(j) || !_equal(left[i], right[j], inner)) continue;
                    previous.set(j, i);
                    if (owner[j] < 0) {{ free = j; break; }}
                    queue.push(owner[j]);
                }}
                if (free >= 0) break;
            }}
            if (free < 0) return false;
            while (free >= 0) {{
                const i = previous.get(free);
                owner[free] = i;
                const old = paired[i];
                paired[i] = free;
                free = old;
            }}
        }}
        return true;
    }};
    // Geno equality, with the tolerance an example gives a Float. A
    // JavaScript value does not say whether it is a Float, so the result's
    // static shape does.
    const _equal = (a, b, shape) => {{
        if (shape === "float") {{
            return typeof a === "number" && typeof b === "number" ? _close(a, b) : _valuesEqual(a, b);
        }}
        // The runtime's own collections hold their elements in a field.
        if (a instanceof GenoArray && b instanceof GenoArray) return _equal(a._elements, b._elements, shape);
        if (a instanceof GenoVec && b instanceof GenoVec) return _equal(a._elements, b._elements, shape);
        if (a instanceof GenoMutableMap && b instanceof GenoMutableMap) return _equal(a._data, b._data, shape);
        if (a instanceof GenoSet && b instanceof GenoSet) {{
            const inner = Array.isArray(shape) && shape[0] === "sequence" ? shape[1] : null;
            return _setsMatch(a, b, inner);
        }}
        if (Array.isArray(shape) && Array.isArray(a) && Array.isArray(b)) {{
            if (shape[0] === "sequence") {{
                return a.length === b.length && a.every((item, i) => _equal(item, b[i], shape[1]));
            }}
            if (shape[0] === "tuple") {{
                return a.length === b.length && a.every((item, i) => _equal(item, b[i], shape[1][i]));
            }}
        }}
        if (Array.isArray(shape) && shape[0] === "record" && a && b
            && typeof a === "object" && typeof b === "object" && a._tag === b._tag
            && Object.prototype.hasOwnProperty.call(shape[1], a._tag)) {{
            return shape[1][a._tag].every(([name, inner]) => _equal(a[name], b[name], inner));
        }}
        if (Array.isArray(shape) && shape[0] === "map" && a instanceof Map && b instanceof Map) {{
            if (a.size !== b.size) return false;
            for (const [key, value] of a) {{
                const found = _mapFindKey(b, key);
                if (found === _MAP_MISSING || !_equal(value, b.get(found), shape[2])) return false;
            }}
            return true;
        }}
        return _valuesEqual(a, b);
    }};
    // The runtime fails with a plain Error (or one of its own classes); a
    // native TypeError or ReferenceError is the host's own error, not Geno's.
    const _HOST_ERRORS = ["TypeError", "ReferenceError", "SyntaxError", "EvalError", "URIError"];
    const _describe = (error) => {{
        const isError = error instanceof Error;
        const contract = isError && error instanceof _GenoContractViolation ? error.clause : null;
        let frames = [];
        let omitted = 0;
        let location = null;
        if (typeof _GENO_TRACE !== "undefined" && typeof _genoTraceAnchor === "function") {{
            try {{
                [frames, omitted, location] = _genoFailureReport(error, _GENO_TRACE, _genoTraceAnchor);
            }} catch (_unused) {{
                frames = [];
                omitted = 0;
                location = null;
            }}
        }}
        return {{
            type: isError ? error.name : typeof error,
            message: isError ? (error.message || error.name) : String(error),
            panic: isError && error._genoPanic === true,
            denied: false,
            contract: contract === "requires" || contract === "ensures" ? contract : null,
            host: !isError || _HOST_ERRORS.includes(error.name),
            frames,
            omitted,
            location,
        }};
    }};
    _emit({{event: "ready"}});
    for (const index of _plan.indices) {{
        _emit({{event: "start", i: index}});
        const [args, fn, expected, shape] = {TEST_REGISTRY_NAME}[index];
        const record = {{i: index}};
        let phase = args === null ? "body" : "input";
        const started = Date.now();
        try {{
            if (args === null) {{
                await fn();
                record.outcome = "returned";
            }} else {{
                const values = args();
                let wanted = null;
                if (expected !== null) {{
                    phase = "expected";
                    wanted = await expected();
                }}
                phase = "call";
                const actual = await fn(...values);
                phase = "compare";
                if (expected === null) {{
                    record.outcome = "returned";
                }} else {{
                    record.outcome = _equal(actual, wanted, shape) ? "equal" : "different";
                    record.expected = _show(wanted, shape);
                }}
                record.actual = _show(actual, shape);
            }}
        }} catch (error) {{
            record.outcome = "threw";
            record.phase = phase;
            record.error = _describe(error);
        }}
        record.ms = Date.now() - started;
        _emit(record);
    }}
    _emit({{event: "done"}});
    process.exit(0);
}})().catch((error) => {{
    process.stderr.write(String(error && error.stack || error) + "\\n");
    process.exit(70);
}});
"""


class BackendUnavailable(Exception):
    """The host a compiled backend runs on is missing."""


def require_backend_host(backend: str) -> None:
    """Raise ``BackendUnavailable`` when *backend* cannot run here."""
    if backend == "js" and shutil.which("node") is None:
        raise BackendUnavailable(
            "--backend js runs the compiled tests with Node.js, and `node` was "
            "not found on PATH"
        )


@dataclass
class _Build:
    """A compiled test-harness artifact and what it registered."""

    code: str
    cases: list[CompiledTestCase]


def _build(dep_graph: Any, backend: str) -> _Build:
    """Compile *dep_graph* for *backend* as ``geno compile`` does, for tests."""
    multi = len(dep_graph.sorted_modules) > 1
    cases: list[CompiledTestCase] = []
    if backend == "python":
        from .compiler import Compiler

        compiler = Compiler()
        compiler.test_cases = cases
        compiler.trace_absolute_paths = True
        if multi:
            code = compiler.compile_project(dep_graph)
        else:
            code = compiler.compile(dep_graph.parsed[dep_graph.sorted_modules[0]])
        return _Build(code, cases)

    from .js_compiler import JSCompiler

    js_compiler = JSCompiler()
    js_compiler.test_cases = cases
    js_compiler.trace_absolute_paths = True
    # The driver uses runtime helpers the program may not: keep them all.
    if multi:
        code = js_compiler.compile_project(dep_graph, tree_shake=False)
    else:
        program = dep_graph.parsed[dep_graph.sorted_modules[0]]
        code = js_compiler.compile(program, tree_shake=False)
    return _Build(code + _JS_DRIVER, cases)


def _read_records(path: Path) -> list[dict[str, Any]]:
    """Every complete record the driver has written so far."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    records = []
    for line in text.split("\n")[:-1]:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def _stderr_tail(path: Path) -> str:
    """The line of a dead host's stderr that says what went wrong.

    Python ends a traceback with ``Type: message``. Node prints the error
    first and its own version last, with ``at ...`` frames between.
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip()
        and not line.startswith("Node.js v")
        and not line.lstrip().startswith("at ")
    ]
    named = [line for line in lines if _ERROR_LINE.match(line)]
    if named:
        return named[-1]
    return lines[-1] if lines else ""


class _LoadFailure(Exception):
    """The compiled program did not get as far as running a case."""


@contextlib.contextmanager
def _stop_on_termination() -> Iterator[None]:
    """Turn SIGTERM and SIGHUP into ``SystemExit`` while cases run.

    Their default action ends this process without unwinding, which would
    leave the case's host process running with nothing enforcing its
    timeout, and its scratch directory behind. Raising instead runs the
    ``finally`` that kills it. Signal handlers can only be set on the main
    thread; elsewhere (an embedder's worker thread) nothing changes.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous: dict[int, Any] = {}

    def stop(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    try:
        for name in ("SIGTERM", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is None:
                continue
            try:
                # Only the default action ends the process without unwinding.
                # An ignored signal (nohup), a handler of the embedding
                # application, or one set from C (None) is left as it is.
                if signal.getsignal(number) is not signal.SIG_DFL:
                    continue
                previous[number] = signal.signal(number, stop)
            except (OSError, ValueError):
                continue
        yield
    finally:
        for number, handler in previous.items():
            try:
                signal.signal(number, handler)
            except (OSError, TypeError, ValueError):
                continue


def _run_cases(
    backend: str,
    code: str,
    indices: list[int],
    timeout: float | None,
    grant: HostGrant | None = None,
    host_request: dict[str, Any] | None = None,
) -> dict[int, dict[str, Any]]:
    """Run the registered cases *indices*; return each one's raw record.

    *host_request* is the host access of a Python program (see
    ``HostGrant.compiled_host_request``); a Node program uses its own host.

    A case that outlives *timeout* is recorded as ``{"outcome": "timeout"}``
    and one whose process died as ``{"outcome": "crashed", ...}``; the cases
    after it run in a new process. Raises ``_LoadFailure`` when the program
    fails before its first case.
    """
    results: dict[int, dict[str, Any]] = {}
    if not indices:
        return results
    grant = grant or HostGrant.default()
    with (
        _stop_on_termination(),
        tempfile.TemporaryDirectory(prefix="geno-test-") as scratch,
    ):
        root = Path(scratch)
        plan_path = root / "plan.json"
        results_path = root / "results.jsonl"
        stderr_path = root / "stderr.txt"
        # The grant is injected as the hosts inject theirs, never read from
        # argv, so a denial has the text it has in the interpreter.
        caps = sorted(grant.capabilities)
        if backend == "python":
            artifact = root / "program.py"
            launcher = root / "launcher.py"
            launcher.write_text(_PYTHON_LAUNCHER, encoding="utf-8")
            command = [sys.executable, str(launcher), str(artifact)]
        else:
            artifact = root / "program.js"
            grant_script = root / "grant.js"
            grant_script.write_text(
                f"globalThis.__GENO_CAPS = {json.dumps(caps)};\n"
                f"globalThis.__GENO_ENV_NAMES = {json.dumps(list(grant.allow_env))};\n",
                encoding="utf-8",
            )
            command = ["node", "--require", str(grant_script), str(artifact)]
        guarded = os.name == "posix"
        if guarded:
            guard = [sys.executable, "-I", "-S", str(_PARENT_DEATH_SCRIPT)]
            command = [*guard, str(os.getpid()), *command]
        artifact.write_text(code, encoding="utf-8", newline="\n")
        environment = dict(os.environ, GENO_TEST_PLAN=str(plan_path))

        remaining = list(indices)
        while remaining:
            results_path.write_text("", encoding="utf-8")
            plan_path.write_text(
                json.dumps(
                    {
                        "results": str(results_path),
                        "indices": remaining,
                        "capabilities": caps,
                        "host": host_request,
                    }
                ),
                encoding="utf-8",
            )
            with open(stderr_path, "wb") as stderr:
                # The command is this interpreter or `node` on files this
                # module wrote; no shell and no user-supplied argument.
                process = subprocess.Popen(  # noqa: S603
                    command,
                    # For the guard: the host reads the null device either way.
                    stdin=subprocess.PIPE if guarded else subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=stderr,
                    env=environment,
                )
            launched = time.monotonic()
            seen = 0
            ready = False
            done = False
            current: int | None = None
            current_since = launched
            idle_since = launched
            timed_out = False
            try:
                while True:
                    exited = process.poll() is not None
                    records = _read_records(results_path)
                    for record in records[seen:]:
                        event = record.get("event")
                        if event == "ready":
                            ready = True
                            idle_since = time.monotonic()
                        elif event == "done":
                            done = True
                            idle_since = time.monotonic()
                        elif event == "start":
                            current = record["i"]
                            current_since = time.monotonic()
                        elif "i" in record:
                            results[record["i"]] = record
                            current = None
                            idle_since = time.monotonic()
                    seen = len(records)
                    if exited:
                        break
                    now = time.monotonic()
                    if current is None and not ready:
                        if now - launched > _STARTUP_TIMEOUT:
                            raise _LoadFailure(
                                f"the compiled {backend} program did not start "
                                f"within {_STARTUP_TIMEOUT:g} seconds"
                            )
                    elif current is None and done:
                        if now - idle_since > _SHUTDOWN_TIMEOUT:
                            break
                    elif current is None:
                        if now - idle_since > _SHUTDOWN_TIMEOUT:
                            raise _LoadFailure(
                                f"the compiled {backend} program stalled between "
                                f"tests for {_SHUTDOWN_TIMEOUT:g} seconds"
                            )
                    elif (
                        current is not None
                        and timeout is not None
                        and now - current_since > timeout
                    ):
                        timed_out = True
                        break
                    time.sleep(_POLL_SECONDS)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                if process.stdin is not None:
                    process.stdin.close()

            if timed_out and current is not None:
                results[current] = {"outcome": "timeout"}
            elif current is not None:
                results[current] = {
                    "outcome": "crashed",
                    "status": process.returncode,
                    "detail": _stderr_tail(stderr_path),
                }
            elif not ready:
                detail = _stderr_tail(stderr_path)
                raise _LoadFailure(
                    detail
                    or f"the compiled {backend} program exited with status "
                    f"{process.returncode} before running a test"
                )
            before = len(remaining)
            remaining = [index for index in remaining if index not in results]
            if remaining and len(remaining) == before:
                raise _LoadFailure(
                    f"the compiled {backend} program stopped without running "
                    "its remaining tests"
                )
    return results


def _reported_error(record: dict[str, Any]) -> dict[str, Any]:
    """The error of *record*; a full host stack reads as it does in Geno."""
    error = record.get("error") or {}
    kind, message = error.get("type"), str(error.get("message", ""))
    if (kind == "RecursionError" and message.startswith("maximum recursion")) or (
        kind == "RangeError" and "call stack" in message
    ):
        message = "Maximum recursion depth exceeded. Check for infinite recursion."
        return {**error, "type": "RecursionError", "message": message}
    return error


# Node's RangeErrors for a value too large to allocate.
_JS_MEMORY_ERRORS = (
    "Invalid string length",
    "Invalid array length",
    "Array buffer allocation failed",
)


def _classify(backend: str, error: dict[str, Any]) -> CallFailure | None:
    """How a compiled call that threw ended (see ``geno.panic_outcome``).

    Both runtimes mark their own panics (``panic``, ``option_expect``,
    ``result_expect`` and compiler-emitted panics). Compiled Python also
    marks its capability denials; JavaScript throws a plain ``Error`` for
    one, so a denial is recognized there by the runtime's fixed wording, and
    a program that panics with that wording without the mark reads as
    refused, which can fail a panics example but never pass one.

    Returns ``None`` for the host's own error (a JavaScript ``TypeError`` or
    ``ReferenceError``, a Python ``NameError``): it means the compiled
    program or its runtime is broken, never that the call panicked.
    """
    message = str(error.get("message", ""))
    kind = error.get("type")
    if kind == "RecursionError":
        return CallFailure("limit", message, "host recursion limit")
    if kind == "MemoryError" or (
        kind == "RangeError" and message.startswith(_JS_MEMORY_ERRORS)
    ):
        return CallFailure("limit", message, "memory limit")
    if kind == "RangeError" and message.startswith("Maximum BigInt size exceeded"):
        return CallFailure("limit", message, "integer size limit")
    if error.get("host") or kind == "RangeError":
        return None
    if kind == "_GenoOutputLimitError":
        return CallFailure("limit", message, "output limit")
    if error.get("panic"):
        return CallFailure("panic", message)
    if error.get("denied") or (
        backend == "js"
        and (
            message.startswith("Capability denied: ")
            or message.endswith(" is not allowed by the host env policy")
        )
    ):
        return CallFailure("refused", message)
    limit = compiled_limit(message, backend)
    if limit is not None:
        return CallFailure("limit", message, limit)
    return CallFailure("panic", message)


def _timeout_text(timeout: float | None) -> str:
    # As the interpreter words it: the allowance as a float (`2.0 seconds`).
    seconds = float(timeout) if timeout is not None else timeout
    return f"Execution timed out after {seconds} seconds"


def _parse_trace_location(raw: object) -> SourceLocation | None:
    """Decode one ``[filename, line, column]`` trace position."""
    if not isinstance(raw, list) or len(raw) != 3:
        return None
    filename, line, column = raw
    if (
        not isinstance(filename, str)
        or not isinstance(line, int)
        or not isinstance(column, int)
    ):
        return None
    return SourceLocation(line=line, column=column, filename=filename)


def _trace_from_error(
    case: CompiledTestCase, record: dict[str, Any], error: dict[str, Any]
) -> tuple[SourceLocation | None, GenoStack | None]:
    """Reconstruct ``(location, stack)`` from a compiled test case's trace payload."""
    if record.get("outcome") != "threw":
        return None, None
    raw_frames = error.get("frames")
    frames: list[StackFrame] = []
    if isinstance(raw_frames, list):
        for entry in raw_frames:
            if not isinstance(entry, list) or len(entry) != 2:
                continue
            name, raw_pos = entry
            if isinstance(name, str):
                frames.append(StackFrame(name, _parse_trace_location(raw_pos)))
    raw_omitted = error.get("omitted")
    omitted = raw_omitted if isinstance(raw_omitted, int) and raw_omitted > 0 else 0
    location = _parse_trace_location(error.get("location"))
    if location is None and frames:
        location = frames[-1].location

    if case.kind == "test":
        if not frames:
            return location, None
        if len(frames) == 1 and omitted == 0 and frames[0].function == case.function:
            # Failure happened directly in the `test` block body (proposal 0018).
            return frames[0].location or location, None
        if frames[0].function == case.function:
            frames[0] = StackFrame(TEST_ORIGIN, frames[0].location)
        return location, GenoStack(tuple(frames), omitted)

    # Example case: prepend the `<example>` origin pseudo-frame when a Geno
    # call stack was captured, matching `Interpreter.mark_example_origin`.
    if frames:
        origin_frame = StackFrame(EXAMPLE_ORIGIN, case.location)
        if omitted > 0:
            kept = (
                origin_frame,
                *frames[: max(STACK_HEAD - 1, 0)],
                *frames[STACK_HEAD:],
            )
            stack: GenoStack | None = GenoStack(kept, omitted + 1)
        else:
            stack = bound_frames([origin_frame, *frames])
        return location or case.location, stack
    return location or case.location, None


def _judge(
    backend: str, case: CompiledTestCase, record: dict[str, Any], timeout: float | None
) -> tuple[SpecViolation | None, CaseOutcome]:
    """What *record* means for *case*: its violation, if any, and outcome."""

    # As the interpreter's runner records them: a test block has no ordinal.
    ordinal = case.ordinal if case.kind == "example" else 0

    def failed(
        kind: str,
        message: str,
        actual: str | None = None,
        *,
        location: SourceLocation | None = None,
        stack: GenoStack | None = None,
    ) -> tuple[Any, Any]:
        violation = SpecViolation(
            kind=kind,
            function=case.function,
            message=message,
            location=location,
            stack=stack,
        )
        return violation, CaseOutcome(
            case.kind, case.function, ordinal, False, actual, message
        )

    passed = (None, CaseOutcome(case.kind, case.function, ordinal, True))
    outcome = record.get("outcome")
    error = _reported_error(record)
    trace_location, trace_stack = _trace_from_error(case, record, error)

    if outcome == "crashed":
        detail = record.get("detail") or f"exit status {record.get('status')}"
        text = f"the compiled {backend} process stopped: {detail}"
        if case.kind == "test":
            return failed("test", f"Runtime Error: {text}")
        return failed("example", f"Runtime error: {text}")

    if case.kind == "test":
        if outcome == "returned":
            return passed
        thrown = str(error.get("message"))
        text = _timeout_text(timeout) if outcome == "timeout" else thrown
        return failed(
            "test",
            f"Runtime Error: {text}",
            location=trace_location,
            stack=trace_stack,
        )

    if case.expects_panic:
        if outcome == "returned":
            reason = check_panics_example(
                None, case.panic_message, returned=record.get("actual")
            )
        elif outcome == "timeout":
            reason = check_panics_example(
                CallFailure("limit", _timeout_text(timeout), "timeout"),
                case.panic_message,
            )
        elif record.get("phase") != "call":
            # An input that panics is a broken example, not a satisfied one.
            return failed(
                "example",
                f"Runtime error: {error.get('message')}",
                location=trace_location,
                stack=trace_stack,
            )
        else:
            failure = _classify(backend, error)
            if failure is None:
                reason = (
                    "expected a panic, but the compiled program failed with a "
                    f"host error, not a panic: {error.get('type')}: "
                    f"{error.get('message')}"
                )
            else:
                reason = check_panics_example(failure, case.panic_message)
        return (
            passed
            if reason is None
            else failed(
                "example",
                reason,
                location=trace_location or case.location,
                stack=trace_stack,
            )
        )

    if outcome == "equal":
        return passed
    if outcome == "different":
        actual = record.get("actual")
        return failed(
            "example",
            f"expected {record.get('expected')}, got {actual}",
            actual,
            location=case.location,
        )
    if outcome == "timeout":
        return failed(
            "example",
            f"Runtime error: {_timeout_text(timeout)}",
            location=case.location,
        )
    return failed(
        error.get("contract") or "example",
        f"Runtime error: {error.get('message')}",
        location=trace_location,
        stack=trace_stack,
    )


def _selected(case: CompiledTestCase, filter_pattern: str | None) -> bool:
    if not filter_pattern:
        return True
    return any(
        fnmatch.fnmatch(name, filter_pattern) for name in (case.function, *case.aliases)
    )


def run_compiled_project(
    project_path: Path,
    backend: str,
    *,
    filter_pattern: str | None = None,
    target: str | None = None,
    timeout: float | None = None,
    entry_only: bool = False,
    grant: HostGrant | None = None,
) -> list[FileTestResult]:
    """Test *project_path* (a project, or one file) in compiled *backend*.

    Returns one result per module, as the interpreter's project runner does,
    or with *entry_only* just the file's own module, as its single-file
    runner does. A failure before any case runs is one result with ``error``.
    """
    from .compiler import CompileError
    from .dependency_graph import DependencyGraphError
    from .js_compiler import JSCompileError
    from .lexer import LexerError
    from .parser import ParseError, ParseErrors
    from .project_graph import ProjectGraphError
    from .project_resolution import (
        ProjectResolutionError,
        describe_project_resolution_error,
        resolve_project_context,
    )
    from .target_profile import (
        ManifestTargetError,
        TargetProfile,
        resolve_manifest_targets,
    )
    from .test_runner import FileTestResult, source_error_message
    from .typechecker import TypeChecker, TypeError

    started = time.monotonic()

    def error_result(message: str) -> list[FileTestResult]:
        return [
            FileTestResult(
                path=str(project_path),
                error=message,
                elapsed_ms=(time.monotonic() - started) * 1000,
            )
        ]

    try:
        require_backend_host(backend)
    except BackendUnavailable as exc:
        return error_result(f"Backend Error: {exc}")

    try:
        context = resolve_project_context(project_path)
    except (LexerError, ParseError, ParseErrors) as exc:
        return error_result(source_error_message(exc))
    except (
        OSError,
        DependencyGraphError,
        ProjectGraphError,
        ProjectResolutionError,
    ) as exc:
        # As the interpreter's runners label the same failure.
        graph_error = isinstance(exc, (DependencyGraphError, ProjectGraphError))
        label = "Project Error" if graph_error or not entry_only else "Module Error"
        return error_result(f"{label}: {describe_project_resolution_error(exc)}")
    except ValueError as exc:
        return error_result(source_error_message(exc))
    dep_graph = context.dependency_graph

    try:
        targets: list[str | None] = list(
            [target]
            if target is not None
            else resolve_manifest_targets(context.project.root)
        )
        for target_name in targets or [None]:
            profile = (
                TargetProfile.load(target_name) if target_name is not None else None
            )
            TypeChecker(target_profile=profile).check_project_graph(dep_graph)
    except (ValueError, ManifestTargetError) as exc:
        return error_result(f"Manifest Error: {exc}")
    except TypeError as exc:
        return error_result("\n".join(format_labeled_error("Type Error", exc)))

    try:
        build = _build(dep_graph, backend)
    except (CompileError, JSCompileError) as exc:
        return error_result("\n".join(format_labeled_error("Compile Error", exc)))

    entry = context.entrypoint
    modules = [entry] if entry_only else list(dep_graph.sorted_modules)
    # A single-module build does not name its module.
    by_module: dict[str, list[CompiledTestCase]] = {name: [] for name in modules}
    for case in build.cases:
        owner = case.module if case.module is not None else entry
        if owner in by_module and _selected(case, filter_pattern):
            by_module[owner].append(case)

    wanted = [case.index for cases in by_module.values() for case in cases]
    try:
        grant = grant or HostGrant.default()
        host_request = grant.compiled_host_request(project_path, context.project.root)
        records = _run_cases(backend, build.code, wanted, timeout, grant, host_request)
    except _LoadFailure as exc:
        return error_result(f"Runtime Error: {exc}")

    results = []
    for module in modules:
        resolved = dep_graph.file_map.get(module)
        path = str(resolved.path) if resolved else module
        if entry_only:
            path = str(project_path)
        harness = HarnessResult()
        elapsed = 0.0
        for case in by_module[module]:
            record = records.get(case.index, {"outcome": "crashed", "status": None})
            violation, outcome = _judge(backend, case, record, timeout)
            harness.total += 1
            harness.outcomes.append(outcome)
            if violation is None:
                harness.passed += 1
            else:
                harness.failed += 1
                harness.violations.append(violation)
            elapsed += float(record.get("ms") or 0.0)
        program = dep_graph.parsed[module]
        harness.untested = [
            (defn.name, defn.untested_reason)
            for defn in program.definitions
            if isinstance(defn, FunctionDef) and defn.untested_reason is not None
        ]
        results.append(
            FileTestResult(path=path, harness_result=harness, elapsed_ms=elapsed)
        )
    if results:
        # Compiling and starting the host is part of the first file's time.
        measured = sum(result.elapsed_ms for result in results)
        results[0].elapsed_ms += max(
            0.0, (time.monotonic() - started) * 1000 - measured
        )
    return results
