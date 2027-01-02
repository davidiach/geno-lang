"""``geno run`` — run a Geno source file."""

from __future__ import annotations

import os
import re
import shlex
import signal
import sys
import threading
import time
import warnings
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from .._serve import (
    explicit_fs_roots as _explicit_fs_roots_for_run,
)
from .._serve import (
    install_clock_callbacks as _install_clock_callbacks,
)
from .._serve import (
    install_fs_callbacks as _install_fs_callbacks,
)
from .._serve import (
    install_http_callbacks as _install_http_callbacks,
)
from .._serve import (
    install_process_callbacks as _install_process_callbacks,
)
from .._serve import (
    install_serve_callbacks as _install_serve_callbacks,
)
from .._serve import (
    install_stdin_callbacks as _install_stdin_callbacks,
)
from ..capabilities import (
    DEFAULT_ALLOWED_CAPABILITIES,
    FFI_CAPABILITY,
    ISOLATED_RUN_FS_WRITE_LIMIT_BYTES,
    KNOWN_CAPABILITIES,
    isolated_env_name_error,
    isolated_run_capabilities,
    isolated_run_refusals,
)
from ..execution_limits import (
    DEFAULT_MAX_RECURSION_DEPTH,
    DEFAULT_PROCESS_MAX_MEMORY_BYTES,
    FrontEndTimeout,
    deep_nesting_message,
    front_end_deadline,
)

# A leaf module by design: the parent side of the process-isolated lane needs
# the modulo, and `geno.entrypoint` would drag `ast_nodes` and `types` into a
# process that exists to spawn the worker. Classification is imported lazily,
# inside the two paths that already hold the frontend.
from ..exit_status import exit_status_for_int_result
from ..stdin_source import (
    STDIN_ARGUMENT,
    read_stdin_source,
    remember_stdin_source,
    stdin_path,
)
from ._util import (
    _format_error,
    _format_source_snippet,
    _print_error,
    _print_runtime_error,
    end_without_stdout,
    format_unreadable_source,
    host_traceback_requested,
    print_start_notice,
    report_deep_nesting_error,
    report_unreadable_source,
    runtime_report_lines,
    warn_about_manifest,
)

if TYPE_CHECKING:
    from ..isolated_host import IsolatedRunClock, IsolatedRunPolicy

RunMode = Literal["json", "unsafe", "process"]


@dataclass(frozen=True)
class ResolvedRunProgram:
    """Resolved source graph and target plan for ``geno run``."""

    dependency_graph: Any
    program: Any
    parsed_modules: dict[str, Any] | None
    check_targets: list[str | None]
    project_root: Any
    start_notice: str | None


def _write_program_output(text: str) -> None:
    """Write what an `--unsafe` program prints, as it prints it."""
    if sys.stdout is None:
        return  # Python's value for a closed stdout, which print() accepts too.
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except OSError as exc:
        # The reader left (`geno run app | head`) or the device is full, which
        # is not an error of the program's: end the command as `main` in
        # __main__.py does.
        sys.exit(end_without_stdout(exc))


def _select_run_mode(*, unsafe: bool, json_output: bool) -> RunMode:
    if json_output:
        return "json"
    if unsafe:
        return "unsafe"
    return "process"


def _program_has_example_clauses(
    program: Any,
    parsed_modules: dict[str, Any] | None,
    dependencies: Collection[str],
) -> bool:
    """True when the program or one of its own modules has examples to verify.

    Gates the interpreter example pre-pass: with nothing to verify, the
    pre-pass is pure re-registration of definitions the typechecker has
    already validated, and skipping it keeps the interpreter (and the
    builtin registry behind it) entirely unimported for the common
    example-free ``geno run``.
    """
    from ..ast_nodes import FunctionDef, ImplDef, TestBlock

    own_modules = [
        module
        for name, module in (parsed_modules or {}).items()
        if name not in dependencies
    ]
    for prog in (program, *own_modules):
        for defn in prog.definitions:
            if isinstance(defn, TestBlock):
                return True
            if isinstance(defn, FunctionDef):
                if defn.specs and defn.specs.examples:
                    return True
            elif isinstance(defn, ImplDef):
                for method in defn.methods:
                    if method.specs and method.specs.examples:
                        return True
    return False


def _resolve_run_program(
    filename: str, target: str | None, source: str | None = None
) -> ResolvedRunProgram:
    """Resolve source files and target checks for ``geno run``.

    *source* is the program from standard input, where *filename* stands for it.
    """
    from ..project_resolution import resolve_project_context
    from ..target_profile import resolve_manifest_targets

    resolved = resolve_project_context(filename, source_override=source)
    dependency_graph = resolved.dependency_graph
    target_names: list[str] = (
        [target]
        if target is not None
        else resolve_manifest_targets(resolved.project.root)
    )
    check_targets: list[str | None] = list(target_names) if target_names else [None]
    return ResolvedRunProgram(
        dependency_graph=dependency_graph,
        program=dependency_graph.parsed[resolved.entrypoint],
        parsed_modules=resolved.parsed_modules or None,
        check_targets=check_targets,
        project_root=resolved.project.root,
        start_notice=resolved.start_notice,
    )


def _typecheck_run_graph(
    dependency_graph: Any, check_targets: list[str | None]
) -> None:
    """Type-check the resolved run graph for each requested target."""
    from ..target_profile import TargetProfile
    from ..typechecker import TypeChecker

    for target_name in check_targets:
        target_profile = (
            TargetProfile.load(target_name) if target_name is not None else None
        )
        checker = TypeChecker(target_profile=target_profile)
        checker.check_project_graph(dependency_graph)


def _format_json_run_output(result: Any) -> str:
    """Serialize embedding API run output for ``geno run --json``."""
    import json as json_mod

    from ..json_encoding import GenoJSONEncoder, write_json

    output = {
        "ok": result.ok,
        "value": result.value,
        "output": result.output,
        "diagnostics": [d.to_dict() for d in result.diagnostics],
        "timing": {
            "total_ms": round(result.timing.total_ms, 2),
            "lex_ms": round(result.timing.lex_ms, 2),
            "parse_ms": round(result.timing.parse_ms, 2),
            "typecheck_ms": round(result.timing.typecheck_ms, 2),
            "run_ms": round(result.timing.run_ms, 2),
        },
        "steps_used": result.steps_used,
    }
    try:
        return json_mod.dumps(output, cls=GenoJSONEncoder, indent=2, allow_nan=False)
    except RecursionError:
        # A result nested too deeply for the json module. It is not indented:
        # the blanks would take far more room than the value.
        parts: list[str] = []
        write_json(output, parts.append)
        return "".join(parts)


def _is_unit_main_result(value: Any) -> bool:
    """Return whether *value* is either a compiled or interpreted Unit."""
    return value is None or (type(value) is tuple and not value)


def _main_result_exit_status(value: Any, kind: Any) -> int | None:
    """Return the status ``geno run`` must exit with, or ``None`` for zero.

    Only a declared ``Int`` entrypoint sets a status; ``Unit``, a missing
    ``main`` and any other declared type leave the process to exit normally.
    ``None`` therefore means "nothing to say", not "exit 0 explicitly", which
    is what lets the callers below return it straight up to ``SystemExit``.

    The value is only ever read here, never rewritten: what crosses an
    embedding boundary or appears in ``--json`` stays the raw result.
    """
    from ..entrypoint import EntrypointResultKind

    if kind.is_result:
        # `--json` reports an `Err` from `main` in its envelope; the status is
        # all that is left to say about it here.
        if _main_err_value(value) is not _NO_MAIN_ERR:
            return 1
        value = _main_ok_value(value)
        kind = kind.ok_kind
    if kind is not EntrypointResultKind.INT:
        return None
    # A checked `Int` is a Python int, and `bool` is excluded because
    # `isinstance(True, int)` holds while `Bool` is its own Geno type.
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return exit_status_for_int_result(value)


_NO_MAIN_ERR = object()


def _main_err_value(value: Any) -> Any:
    """The error of an interpreter `Err` returned by `main`, or ``_NO_MAIN_ERR``."""
    from ..values import ConstructorValue

    if isinstance(value, ConstructorValue) and value.constructor == "Err":
        return value.fields["error"]
    return _NO_MAIN_ERR


def _main_ok_value(value: Any) -> Any:
    """The value of an interpreter `Ok` returned by `main`."""
    from ..values import ConstructorValue

    if isinstance(value, ConstructorValue) and value.constructor == "Ok":
        return value.fields["value"]
    return value


def _process_run_result_envelope(kind: Any) -> str:
    """Emit the worker tail reporting display text and exit status together.

    The isolated worker owns this lane's whole frontend, so the parent cannot
    classify ``main`` itself and the classification is baked in here, where it
    is already known. Both halves the specification requires cross the channel:
    the display string, formatted while values still carry their Geno types,
    and the exit status, already reduced into range.

    ``__result__`` is unbound when the program has no ``main``, so a branch that
    reads it tests ``_geno_entry_fn`` first; the silent branch overwrites
    ``__result__`` outright and never reads it.
    """
    from ..entrypoint import EntrypointResultKind

    if kind.is_result:
        # An `Err` from `main` crosses as its display text and status 1; an
        # `Ok` is unwrapped and then reported as its own kind would be.
        ok_envelope = _process_run_result_envelope(kind.ok_kind)
        return (
            "\nif _geno_entry_fn is not None and isinstance(__result__, Err):\n"
            "    __result__ = {'status': 1, 'display': None, "
            "'error': _geno_format(__result__.error)}\n"
            "else:\n"
            "    if _geno_entry_fn is not None:\n"
            "        __result__ = __result__.value\n"
            + "".join(f"    {line}\n" for line in ok_envelope.strip().splitlines())
        )
    if kind is EntrypointResultKind.INT:
        # An `Int` result is the status and is never displayed, so it needs no
        # formatting -- but it does need reducing before it crosses. The channel
        # is JSON, and `max_integer_bits` admits an `Int` of roughly 10_000
        # digits while CPython refuses to render one wider than 4_300, so a
        # valid program returning a large result would die in the transport
        # rather than exiting with a status. Reducing here keeps every integer
        # the language accepts on the contract; the parent still applies
        # `exit_status_for_int_result`, which agrees with this and stays the one
        # definition of the modulo.
        return (
            "\nif _geno_entry_fn is None:\n"
            "    __result__ = {'status': None, 'display': None}\n"
            "else:\n"
            "    __result__ = {'status': __result__ % 256, 'display': None}\n"
        )
    if kind is EntrypointResultKind.OTHER:
        # JSON transport turns tuples into lists and map keys into strings, and
        # its fallback renders constructors and mutable containers with Python
        # repr, so the display string is built here rather than in the parent.
        return (
            "\nif _geno_entry_fn is None or __result__ is None:\n"
            "    __result__ = {'status': None, 'display': None}\n"
            "else:\n"
            "    __result__ = {'status': None, 'display': _geno_format(__result__)}\n"
        )
    # `Unit` and a missing `main` are silent and exit 0.
    return "\n__result__ = {'status': None, 'display': None}\n"


def _read_process_run_envelope(
    result: Any,
) -> tuple[int | None, str | None, str | None]:
    """Read the worker envelope written by :func:`_process_run_result_envelope`.

    Returns the status, the display line and the text of an `Err` returned by
    `main`. Anything else is treated as having none of them: the worker cannot
    reach that state, and inventing a status from a shape this lane did not
    emit would be the one failure mode worth avoiding here.
    """
    if not isinstance(result, dict):
        return None, None, None
    status_value = result.get("status")
    display = result.get("display")
    error = result.get("error")
    status = (
        exit_status_for_int_result(status_value)
        if isinstance(status_value, int) and not isinstance(status_value, bool)
        else None
    )
    return (
        status,
        display if isinstance(display, str) else None,
        error if isinstance(error, str) else None,
    )


_GENO_FRONTEND_ERROR_PREFIX = "\x1eGENO_FRONTEND\x1e"


_PROCESS_RUN_SUPPORT_MODULES = (
    "geno.api",
    "geno.ast_nodes",
    "geno.builtin_registry",
    "geno.compiler",
    "geno.constraints",
    "geno.dependency_graph",
    "geno.diagnostics",
    "geno.interpreter",
    "geno.isolated_host",
    "geno.lexer",
    "geno.manifest",
    "geno.module_resolver",
    "geno.monitoring",
    "geno.package_manager",
    "geno.parser",
    "geno.project_graph",
    "geno.project_resolution",
    "geno.sandbox",
    "geno.target_profile",
    "geno.typechecker",
    "geno.types",
    "geno.values",
)


def _preload_process_run_support() -> None:
    """Load trusted frontend modules before Darwin freezes its VM baseline.

    The default-run path intentionally uses lazy imports during normal CLI
    startup. The isolated worker calls this before reading its parent-framed
    request so only repository-controlled modules become part of the trusted
    bootstrap footprint; source resolution and compilation remain limited.
    """
    import importlib

    for module_name in _PROCESS_RUN_SUPPORT_MODULES:
        importlib.import_module(module_name)


def _prepare_process_run(
    request: dict[str, Any],
    policy: IsolatedRunPolicy | None = None,
    clock: IsolatedRunClock | None = None,
    *,
    max_file_size_bytes: int = 0,
) -> dict[str, Any]:
    """Compile a validated default-run request inside the sandbox worker.

    *policy* is the trusted grant the worker validated from its parent-set
    configuration (the default grant when omitted) and *clock* the run's one
    deadline. Examples run with exactly that grant, under that deadline, and
    the output they use is returned so ``main`` cannot get a fresh allowance.
    *max_file_size_bytes* is the per-file write limit from that configuration
    (the worker's ``RLIMIT_FSIZE``), which an ``fs`` grant's facade enforces
    on every platform.
    """
    from ..isolated_host import (
        IsolatedRunClock,
        IsolatedRunPolicy,
        build_example_interpreter,
        build_host_table,
    )

    if policy is None:
        policy = IsolatedRunPolicy.default()
    if not isinstance(policy, IsolatedRunPolicy):
        raise TypeError("invalid process-run policy")
    if clock is None:
        clock = IsolatedRunClock(policy.deadline_seconds)
    if (
        not isinstance(max_file_size_bytes, int)
        or isinstance(max_file_size_bytes, bool)
        or max_file_size_bytes < 0
    ):
        raise TypeError("invalid process-run file size limit")

    expected_keys = {
        "filename",
        "target",
        "check_examples",
        "timeout",
        "max_recursion_depth",
        "max_output_length",
        "max_collection_size",
        "max_integer_bits",
    }
    optional_keys = {
        "render_result",
        "program_args",
        "env_snapshot",
        "source",
        "entry",
    }
    if set(request) - optional_keys != expected_keys:
        raise ValueError("invalid process-run request fields")

    filename = request["filename"]
    target = request["target"]
    check_examples = request["check_examples"]
    render_result = request.get("render_result", False)
    program_args = request.get("program_args", [])
    env_snapshot = request.get("env_snapshot")
    source = request.get("source")
    entry = request.get("entry")
    if not isinstance(filename, str) or not filename or "\x00" in filename:
        raise ValueError("invalid process-run filename")
    if target is not None and not isinstance(target, str):
        raise ValueError("invalid process-run target")
    if not isinstance(check_examples, bool):
        raise ValueError("invalid process-run example setting")
    if not isinstance(render_result, bool):
        raise ValueError("invalid process-run result rendering setting")
    if not isinstance(program_args, list) or any(
        not isinstance(arg, str) for arg in program_args
    ):
        raise ValueError("invalid process-run program arguments")
    if source is not None:
        if not isinstance(source, str):
            raise ValueError("invalid process-run source")
        remember_stdin_source(source)
    if entry is not None and not isinstance(entry, str):
        raise ValueError("invalid process-run entry function")
    # The snapshot holds only the caller's allowed, present variables, and
    # crosses only with an `env` grant; the trusted policy decides both.
    if env_snapshot is not None:
        if "env" not in policy.capabilities:
            raise ValueError("invalid process-run environment snapshot")
        if not isinstance(env_snapshot, dict) or any(
            not isinstance(key, str)
            or not isinstance(value, str)
            or key not in policy.env_allowed_names
            for key, value in env_snapshot.items()
        ):
            raise ValueError("invalid process-run environment snapshot")

    from ..compiler import (
        Compiler,
        _compiled_main_result_capture,
        _strip_runtime_prelude_imports,
        _trusted_runtime_prelude_line_count,
    )
    from ..entrypoint import (
        classify_entrypoint_result,
        find_entrypoint_main,
        is_async_execution_form,
        require_entrypoint,
    )
    from ..sandbox import SandboxConfig

    resolved_run = _resolve_run_program(filename, target, source)
    dependency_graph = resolved_run.dependency_graph
    program = resolved_run.program
    parsed_modules = resolved_run.parsed_modules
    _typecheck_run_graph(dependency_graph, resolved_run.check_targets)
    if entry is None:
        entry = "main"
    else:
        require_entrypoint(program, entry)

    # The fs roots are computed here, in trusted setup, exactly as --unsafe
    # computes them, but from the parent's GENO_FS_ROOTS in the policy. The
    # program arguments count even when `cli_args` itself is not granted.
    fs_roots = (
        _explicit_fs_roots_for_run(
            filename,
            resolved_run.project_root,
            program_args,
            configured_roots=policy.fs_configured_roots,
        )
        if "fs" in policy.capabilities
        else None
    )
    host_table = build_host_table(
        policy,
        program_args=program_args,
        env_snapshot=env_snapshot,
        fs_roots=fs_roots,
        max_file_size_bytes=max_file_size_bytes,
        clock=clock,
    )
    example_output_length = 0
    dependencies = dependency_graph.dependencies
    if check_examples and _program_has_example_clauses(
        program, parsed_modules, dependencies
    ):
        # The displayed timeout stays the run's --timeout; the time already
        # spent is charged through the outer deadline below, which the
        # interpreter's own deadline nests inside (it takes the minimum).
        example_config = SandboxConfig(
            timeout=request["timeout"],
            max_recursion_depth=request["max_recursion_depth"],
            max_output_length=request["max_output_length"],
            max_collection_size=request["max_collection_size"],
            max_integer_bits=request["max_integer_bits"],
        )
        interpreter = build_example_interpreter(policy, example_config, host_table)
        remaining = clock.remaining()
        with interpreter._execution_deadline(
            None if remaining is None else max(remaining, 0.001)
        ):
            interpreter.run(
                program,
                modules=parsed_modules,
                execute_main=False,
                dependencies=dependencies,
            )
        # Example output is never shown, but it is counted: the run has one
        # output budget across examples and `main`.
        example_output_length = interpreter.example_output_length

    compiler = Compiler()
    # The parent prints the worker's mapped stack with the frontend's paths,
    # exactly as `--unsafe` prints them (proposal 0018).
    compiler.trace_absolute_paths = True
    compiler.entry_name = entry
    if parsed_modules:
        python_code = compiler.compile_project(dependency_graph)
    else:
        python_code = compiler.compile(program)
    python_code = _strip_runtime_prelude_imports(python_code)
    trusted_prelude_line_count = _trusted_runtime_prelude_line_count(python_code)
    main_defn = find_entrypoint_main(program, entry)
    python_code += _compiled_main_result_capture(
        bool(main_defn is not None and is_async_execution_form(main_defn)),
        main_name=(
            "_geno_entry_main" if parsed_modules else compiler._mangle_name(entry)
        ),
        allow_missing_main=True,
    )
    if render_result:
        python_code += _process_run_result_envelope(
            classify_entrypoint_result(program, parsed_modules, entry)
        )
        python_code += f"__result__['notice'] = {resolved_run.start_notice!r}\n"
    return {
        "python_code": python_code,
        "runtime_capabilities": sorted(policy.capabilities),
        "trusted_prelude_line_count": trusted_prelude_line_count,
        "host_table": host_table,
        "example_output_length": example_output_length,
    }


# A variable name the environment-policy hint may echo. The name is chosen by
# the program, so anything but a short plain identifier gets no hint at all
# rather than a terminal or shell injection.
_ENV_HINT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")


def _default_lane_capability_hint(
    capability: str | None,
    filename: str,
    program_args: list[str] | None = None,
    *,
    grant: Collection[str] | None = None,
    allow_env: Collection[str] = (),
    env_name: str | None = None,
    os_name: str | None = None,
    entry: str | None = None,
) -> str | None:
    """Explain how to grant a capability the default process lane denied.

    ``capability`` must come from the worker's structured denial tag
    (``ProcessSandbox.last_capability_denied``), never from the error text: a
    program can panic with any message, and the hint for a capability the
    isolated lane cannot grant recommends leaving process isolation.

    ``grant`` is the run's grant (``None`` for the default one); the hinted
    command grants it plus the missing capability, because ``--cap`` is exact.
    A capability the isolated lane supports keeps the program isolated.

    ``env_name`` comes from the worker's environment-policy tag
    (``ProcessSandbox.last_env_policy_denied``): ``env`` was granted but the
    variable is not in the ``--allow-env`` allowlist, so the hint names that
    option instead of ``--cap env``. ``allow_env`` holds the names the run
    already allowed and ``entry`` its ``--entry``, repeated so that the hinted
    command is complete. A hint never includes a variable's value.
    """
    granted = frozenset(DEFAULT_ALLOWED_CAPABILITIES if grant is None else grant)
    target = shlex.quote(filename)
    if entry is not None:
        target = f"--entry {shlex.quote(entry)} {target}"
    if program_args:
        target += " -- " + " ".join(shlex.quote(arg) for arg in program_args)
    env_flags = "".join(
        f" --allow-env {shlex.quote(name)}" for name in dict.fromkeys(allow_env)
    )
    if capability is None:
        if (
            env_name is None
            or "env" not in granted
            or _ENV_HINT_NAME.fullmatch(env_name) is None
        ):
            return None
        return (
            f"Hint: '{env_name}' is not in this run's environment allowlist; "
            "allow it with --allow-env (the program can then read its value):\n"
            f"  geno run --cap {','.join(sorted(granted))}{env_flags} "
            f"--allow-env {env_name} {target}"
        )
    if capability not in KNOWN_CAPABILITIES or capability in granted:
        return None
    if capability == FFI_CAPABILITY:
        # An extern runs host code outside every sandbox and limit, so the
        # hint explains that and names the flags in words, with no command
        # line to paste for a program that may not be trusted.
        return (
            "Hint: the process-isolated 'geno run' lane never grants 'ffi': "
            "extern functions run host code with the full authority of the "
            "process.\n"
            "  Only for code you trust, run it without process isolation, with "
            "--unsafe and ffi added to its --cap list (--unsafe --cap ffi)."
        )
    caps = ",".join(sorted(granted | {capability}))
    if capability in isolated_run_capabilities(os_name):
        return (
            "Hint: grant it with --cap; the program stays process-isolated:\n"
            f"  geno run --cap {caps}{env_flags} {target}"
        )
    return (
        f"Hint: the process-isolated 'geno run' lane cannot grant '{capability}'.\n"
        "  To grant it, rerun without process isolation (trusted code only):\n"
        f"  geno run --unsafe --cap {caps} {target}"
    )


def _limit_hint(
    limit: str | None, max_output_length: int, max_memory_bytes: int | None = None
) -> str | None:
    """Name the flag that raises the *limit* a run ended at.

    *limit* comes from the runtime's own tag, never from the error text, which
    a program can choose.
    """
    if limit == "output":
        return (
            f"Hint: the limit is {max_output_length} characters; raise it with "
            "--max-output-length N."
        )
    if limit == "memory" and max_memory_bytes is not None:
        return (
            f"Hint: the limit is {max_memory_bytes} bytes; raise it with "
            "--max-memory-bytes N (0 removes it)."
        )
    return None


def _snippet_roots(filename: str) -> list[str]:
    """Where the default lane's parent may read a snippet from: the program.

    The worker's locations are untrusted, so the parent reads only regular
    ``.geno`` files inside the entry file's directory tree (or the project
    directory) and the installed standard library
    (``runtime_report.read_snippet_line``).
    """
    path = os.path.abspath(filename)
    return [path if os.path.isdir(path) else os.path.dirname(path)]


def _print_default_lane_runtime_error(
    error: str, process_sandbox: Any, filename: str
) -> None:
    """Print a failure in the default lane's compiled ``main`` (proposal 0018).

    The worker mapped the failure through the program's trace table and the
    sandbox validated what it sent; without that, the report is the message
    line alone, as in 0.6. The message line is last, so a capability hint
    printed after it still follows ``Runtime Error: <message>`` directly.
    """
    from ..runtime_report import read_snippet_line, report_lines, snippet_location

    stack = getattr(process_sandbox, "last_failure_stack", None)
    location = getattr(process_sandbox, "last_failure_location", None)
    where = snippet_location(stack, location)
    source_line = (
        read_snippet_line(where, allowed_roots=_snippet_roots(filename))
        if where is not None
        else None
    )
    lines = report_lines(
        "Runtime Error",
        error,
        stack=stack,
        location=location,
        source_line=source_line,
        omitted_at=getattr(process_sandbox, "last_failure_omitted_at", None),
    )
    print("\n".join(lines), file=sys.stderr)


def _format_process_frontend_error(
    filename: str, error: BaseException, *, limit: int | None = None
) -> str:
    """Format a frontend failure without leaking a worker traceback.

    A runtime failure (an example's panic, contract failure, denial or
    limit) is formatted as the Geno runtime report. With *limit* that report
    is fitted into *limit* characters by ``runtime_report.fit_report_text``,
    which keeps its final ``<Label>: <message>`` line; other text is returned
    whole, for the caller to truncate.
    """
    from ..compiler import CompileError
    from ..dependency_graph import (
        CircularDependencyError,
        DependencyGraphError,
        NameCollisionError,
    )
    from ..entrypoint import EntrypointError
    from ..js_compiler import JSCompileError
    from ..lexer import LexerError
    from ..parser import ParseError, ParseErrors
    from ..project_graph import ProjectGraphError
    from ..project_resolution import ProjectResolutionError
    from ..sandbox import (
        SandboxError,
        SecurityViolation,
        StepLimitExceeded,
        TimeoutError,
    )
    from ..typechecker import TypeError as GenoTypeError
    from ..values import RuntimeError as GenoRuntimeError

    if isinstance(error, FileNotFoundError):
        return f"Error: File not found: {filename}"
    if isinstance(error, OSError) and error.filename is not None:
        return format_unreadable_source(error)
    if isinstance(error, (ProjectResolutionError, EntrypointError)):
        return f"Error: {error}"
    if isinstance(error, ProjectGraphError):
        return f"Project Error: {error}"
    if isinstance(error, CircularDependencyError):
        return f"Circular Import: {error}"
    if isinstance(error, NameCollisionError):
        return f"Name Collision: {error}"
    if isinstance(error, DependencyGraphError):
        return f"Dependency Error: {error}"
    if isinstance(error, ValueError):
        return f"Manifest Error: {error}"
    if isinstance(error, LexerError):
        return _format_error("Lexer Error", error)
    if isinstance(error, ParseErrors):
        lines = [f"Parse Errors ({len(error.errors)} errors):"]
        lines.extend(
            f"  {item}{_format_source_snippet(getattr(item, 'location', None))}"
            for item in error.errors
        )
        return "\n".join(lines)
    if isinstance(error, ParseError):
        return _format_error("Parse Error", error)
    if isinstance(error, GenoTypeError):
        return _format_error("Type Error", error)
    if isinstance(error, (CompileError, JSCompileError)):
        # Backend rejections (reserved runtime names, unsupported constructs)
        # carry the only actionable text, so surface the same message the
        # `geno compile` path prints instead of the opaque frontend fallback.
        return _format_error("Compile Error", error)
    if isinstance(error, SecurityViolation):
        return f"Security Error: {error}"
    if isinstance(error, RecursionError):
        return f"Error: {deep_nesting_message(filename)}"
    if isinstance(error, (TimeoutError, StepLimitExceeded)):
        label = "Limit Error"
    elif isinstance(error, SandboxError):
        label = "Sandbox Error"
    elif isinstance(error, (GenoRuntimeError, RuntimeError)):
        label = "Runtime Error"
    else:
        return (
            "Compiler Error: the isolated frontend failed safely "
            f"({type(error).__name__})"
        )
    lines = runtime_report_lines(error, label)
    if limit is None:
        return "\n".join(lines)
    from ..runtime_report import fit_report_text

    return fit_report_text(lines, limit)


class _TerminationSignal(BaseException):
    """SIGTERM or SIGHUP, raised so that the sandbox ends its worker first."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@contextmanager
def _worker_ends_with_termination() -> Iterator[None]:
    """End a sandbox worker before SIGTERM or SIGHUP ends this process.

    The worker has its own session, so the signals never reach it. The process
    still ends by the signal it got. A caller's own disposition is kept: one
    that ignores SIGHUP (``nohup``) keeps the run going.
    """
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(signum: int, _frame: Any) -> None:
        raise _TerminationSignal(signum)

    replaced: list[int] = []
    received: int | None = None
    try:
        for name in ("SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is not None and signal.getsignal(signum) == signal.SIG_DFL:
                replaced.append(signum)
                signal.signal(signum, stop)
        yield
    except _TerminationSignal as exc:
        received = exc.signum
    finally:
        for signum in replaced:
            signal.signal(signum, signal.SIG_DFL)
    if received is not None:
        os.kill(os.getpid(), received)
        # A container's PID 1 survives a default-action signal.
        sys.exit(128 + received)


def run_file(
    filename: str,
    check_examples: bool = True,
    unsafe: bool = False,
    timeout: float = 30.0,
    max_steps: int | None = None,
    max_recursion_depth: int = DEFAULT_MAX_RECURSION_DEPTH,
    max_output_length: int = 100_000,
    max_collection_size: int = 10_000_000,
    max_integer_bits: int = 33_219,
    max_memory_bytes: int | None = DEFAULT_PROCESS_MAX_MEMORY_BYTES,
    max_cpu_time: float | None = None,
    max_file_size_bytes: int | None = None,
    max_processes: int = 1,
    capabilities: set[str] | None = None,
    target: str | None = None,
    json_output: bool = False,
    program_args: list[str] | None = None,
    allow_env: Collection[str] | None = None,
    max_total_write_bytes: int | None = None,
    entry: str | None = None,
) -> int | None:
    """Run a Geno source file, or the program on standard input for ``-``.

    By default, compiles to Python and runs in ProcessSandbox for hard timeouts.
    Use --unsafe to run with the direct interpreter (no process isolation).
    Use --json to get structured JSON output via the embedding API.

    ``allow_env`` holds the ``--allow-env`` names: the environment variables
    an isolated run granted ``env`` may read. Only that lane accepts them.

    ``max_file_size_bytes`` and ``max_total_write_bytes`` are the isolated
    lane's per-file and total write limits; ``None`` means the lane default:
    0 without an ``fs`` grant, 64 MiB with one. Only that lane accepts them.

    ``entry`` names the function of the entry module to run instead of
    ``main``; what follows about ``main`` is then true of that function.

    Returns the process exit status a declared ``Int`` ``main`` asks for, or
    ``None`` when there is nothing to say and the process should exit 0. A
    normal nonzero result is returned rather than raised, so the caller exits
    without a traceback and buffered output is already on its way out. Errors
    keep exiting 1 through ``sys.exit`` as they always have.
    """
    import json as json_mod

    run_mode = _select_run_mode(unsafe=unsafe, json_output=json_output)
    previous_cli_args = os.environ.get("GENO_CLI_ARGS")

    def _set_cli_args_env() -> None:
        if program_args is not None:
            os.environ["GENO_CLI_ARGS"] = json_mod.dumps(program_args)

    def _restore_cli_args_env() -> None:
        if program_args is None:
            return
        if previous_cli_args is None:
            os.environ.pop("GENO_CLI_ARGS", None)
        else:
            os.environ["GENO_CLI_ARGS"] = previous_cli_args

    # The isolated lane grants exactly --cap (proposal 0013), but only the
    # capabilities it implements. Anything else fails here, before a worker
    # starts, so a grant can never silently downgrade process isolation.
    if run_mode == "process" and capabilities is not None:
        refusals = isolated_run_refusals(capabilities)
        if refusals:
            for message in refusals:
                print(f"Error: {message}", file=sys.stderr)
            sys.exit(1)

    # `--allow-env` names variables an isolated `env` grant may read. It never
    # grants `env` itself, and the other lanes do not take it: failing here
    # beats ignoring a policy the user thinks is in force.
    allowed_env = tuple(dict.fromkeys(allow_env or ()))
    if allowed_env:
        if run_mode != "process":
            print(
                "Error: --allow-env only applies to the default process-isolated "
                "run mode.",
                file=sys.stderr,
            )
            sys.exit(1)
        for name in allowed_env:
            problem = isolated_env_name_error(name)
            if problem is not None:
                print(f"Error: --allow-env {name!r} {problem}", file=sys.stderr)
                sys.exit(1)
        if capabilities is None or "env" not in capabilities:
            print(
                "Error: --allow-env requires an explicit --cap env grant in the "
                "process-isolated run mode",
                file=sys.stderr,
            )
            sys.exit(1)

    process_only_overrides = []
    if max_memory_bytes not in (DEFAULT_PROCESS_MAX_MEMORY_BYTES,):
        process_only_overrides.append("--max-memory-bytes")
    if max_cpu_time is not None:
        process_only_overrides.append("--max-cpu-time")
    if max_file_size_bytes is not None:
        process_only_overrides.append("--max-file-size-bytes")
    if max_total_write_bytes is not None:
        process_only_overrides.append("--max-total-write-bytes")
    if max_processes != 1:
        process_only_overrides.append("--max-processes")
    if run_mode != "process" and process_only_overrides:
        print(
            "Error: "
            + ", ".join(process_only_overrides)
            + " only apply to the default process-isolated run mode.",
            file=sys.stderr,
        )
        sys.exit(1)

    # --max-steps only applies to interpreter mode (--unsafe or --json).
    if run_mode == "process":
        if max_steps is not None:
            print(
                "Warning: --max-steps is ignored in compiled mode. "
                "Use --unsafe or --json for step limiting.",
                file=sys.stderr,
            )

    # The hints keep *filename*, the argument to repeat.
    source: str | None = None
    entry_path = filename
    if filename == STDIN_ARGUMENT:
        entry_path = stdin_path()
        try:
            source = read_stdin_source()
        except ValueError as exc:
            if run_mode == "json":
                from ..api import RunResult, _make_config_diagnostic

                failure = [_make_config_diagnostic(str(exc))]
                print(_format_json_run_output(RunResult(False, diagnostics=failure)))
            else:
                print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)

    # --json mode uses the embedding API for structured output
    if run_mode == "json":
        from ..api import RunConfig, RunResult
        from ..api import run_path as api_run_path
        from ..diagnostics import Diagnostic, ErrorCode, Severity

        try:
            if capabilities is not None and "ffi" in capabilities:
                raise ValueError(
                    "--cap ffi is not available with --json: the embedding API "
                    "would run extern functions' host code in-process. Use "
                    "--unsafe --cap ffi for trusted code."
                )
            cfg_kwargs: dict[str, Any] = {
                "timeout": timeout,
                "max_recursion_depth": max_recursion_depth,
                "max_output_length": max_output_length,
                "max_collection_size": max_collection_size,
                "max_integer_bits": max_integer_bits,
                "capabilities": capabilities,
                "target": target,
                "check_examples": check_examples,
            }
            if max_steps is not None:
                cfg_kwargs["max_steps"] = max_steps
            cfg = RunConfig(**cfg_kwargs)
        except ValueError as exc:
            result = RunResult(
                ok=False,
                diagnostics=[
                    Diagnostic(
                        code=ErrorCode.RUNTIME_UNKNOWN,
                        message=str(exc),
                        severity=Severity.ERROR,
                    )
                ],
            )
            print(_format_json_run_output(result))
            sys.exit(1)

        _set_cli_args_env()
        try:
            with warnings.catch_warnings(record=True) as notices:
                warnings.simplefilter("always")
                result = api_run_path(entry_path, cfg, _source=source, _entry=entry)
        finally:
            _restore_cli_args_env()
        for notice in notices:
            print_start_notice(str(notice.message))
        # The envelope keeps the raw result: 258 stays 258 in `value` while the
        # process exits 2, and a normal nonzero result leaves `ok` true with an
        # empty stderr and no diagnostics.
        print(_format_json_run_output(result))
        if not result.ok:
            sys.exit(1)
        return _main_result_exit_status(result.value_raw, result.entrypoint_kind)

    if run_mode == "process":
        # The isolated worker owns this path's entire frontend: it resolves,
        # typechecks and compiles the program, and reports every frontend
        # failure back as pre-formatted text behind
        # ``_GENO_FRONTEND_ERROR_PREFIX`` (see the ``geno_cli`` branch of the
        # sandbox worker, which catches ``BaseException`` around
        # ``_prepare_process_run``). Importing the frontend here would load
        # lexer/parser/typechecker/dependency-graph in the parent purely to
        # bind exception names this path cannot raise, duplicating imports the
        # worker pays for again in the child. So this branch stays above the
        # frontend import block and imports the sandbox alone.
        from ..isolated_host import (
            IsolatedRunPolicyError,
            isolated_env_snapshot,
            isolated_run_policy_for,
            with_program_stdin,
        )
        from ..sandbox import (
            ProcessSandbox,
            ProcessSandboxConfig,
            SandboxError,
            SecurityViolation,
            StepLimitExceeded,
            TimeoutError,
        )

        # Both write limits default by grant: nothing can be written without
        # `fs`, and 64 MiB per file and per run with it. An explicit value
        # never grants `fs` or lifts read-only mode.
        fs_granted = capabilities is not None and "fs" in capabilities
        for flag, value in (
            ("--max-file-size-bytes", max_file_size_bytes),
            ("--max-total-write-bytes", max_total_write_bytes),
        ):
            if value is not None and (
                not isinstance(value, int) or isinstance(value, bool) or value < 0
            ):
                print(f"Error: {flag} must be a non-negative integer", file=sys.stderr)
                sys.exit(1)
        file_size_limit = (
            max_file_size_bytes
            if max_file_size_bytes is not None
            else (ISOLATED_RUN_FS_WRITE_LIMIT_BYTES if fs_granted else 0)
        )
        try:
            # Host policy is read here only for the capability it configures:
            # GENO_FS_* for an `fs` grant, GENO_HTTP_ALLOW_PRIVATE for `http`
            # (never through the program's own --allow-env names).
            run_policy = isolated_run_policy_for(
                capabilities,
                timeout=timeout,
                allow_env=allowed_env,
                max_total_write_bytes=max_total_write_bytes,
            )
        except IsolatedRunPolicyError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        # Only the allowed variables the caller actually has cross to the
        # worker, read before GENO_CLI_ARGS is set below, and only with `env`.
        env_snapshot = (
            isolated_env_snapshot(allowed_env)
            if "env" in run_policy.capabilities
            else None
        )
        try:
            request: dict[str, Any] = {
                "filename": entry_path,
                "target": target,
                "check_examples": check_examples,
                "render_result": True,
                "timeout": timeout,
                "max_recursion_depth": max_recursion_depth,
                "max_output_length": max_output_length,
                "max_collection_size": max_collection_size,
                "max_integer_bits": max_integer_bits,
                # Trusted setup always receives the program arguments; only
                # the program-visible `cli_args` binding is gated (by `env`).
                "program_args": list(program_args or []),
            }
            if env_snapshot is not None:
                request["env_snapshot"] = env_snapshot
            if source is not None:
                request["source"] = source
            if entry is not None:
                request["entry"] = entry
            process_config = ProcessSandboxConfig(
                timeout=timeout,
                max_memory_bytes=max_memory_bytes,
                max_cpu_time=max_cpu_time,
                max_file_size_bytes=file_size_limit,
                max_processes=max_processes,
                max_recursion_depth=max_recursion_depth,
                max_output_length=max_output_length,
                max_collection_size=max_collection_size,
                max_integer_bits=max_integer_bits,
                strict=False,
                compiled_runtime_prelude=True,
                trusted_prelude_line_count=0,
            )
            warn_about_manifest(filename)
            _set_cli_args_env()
            try:
                process_sandbox = ProcessSandbox(process_config)
                # Only a `stdin` grant duplicates this process's standard
                # input, for the worker alone to inherit; nothing reads it
                # until the program asks, and execute_geno_request owns and
                # closes this copy, so nothing may come between the two.
                host_traceback = host_traceback_requested()
                # Asked for only under GENO_TRACEBACK=host (proposal 0018).
                debug_options = {"host_traceback": True} if host_traceback else {}
                with _worker_ends_with_termination():
                    result, run_output, error = process_sandbox.execute_geno_request(
                        request, with_program_stdin(run_policy), **debug_options
                    )
            finally:
                _restore_cli_args_env()

            if error is not None:
                # Output the program produced before it failed is part of
                # what it did; flush it before the error, as compiled
                # backends do (#130).
                if run_output:
                    print(run_output, end="", flush=True)
                if error.startswith(_GENO_FRONTEND_ERROR_PREFIX):
                    print(
                        error.removeprefix(_GENO_FRONTEND_ERROR_PREFIX),
                        file=sys.stderr,
                    )
                else:
                    _print_default_lane_runtime_error(error, process_sandbox, filename)
                worker_traceback = getattr(
                    process_sandbox, "last_worker_traceback", None
                )
                if host_traceback and isinstance(worker_traceback, str):
                    print("Host traceback (GENO_TRACEBACK=host):", file=sys.stderr)
                    print(worker_traceback.rstrip(), file=sys.stderr)
                # A denial in an example (frontend phase) is as actionable as
                # one in `main`; both come with the worker's structured tag.
                hint = _default_lane_capability_hint(
                    process_sandbox.last_capability_denied,
                    filename,
                    program_args,
                    grant=run_policy.capabilities,
                    allow_env=allowed_env,
                    env_name=process_sandbox.last_env_policy_denied,
                    entry=entry,
                ) or _limit_hint(
                    process_sandbox.last_limit, max_output_length, max_memory_bytes
                )
                if hint:
                    print(hint, file=sys.stderr)
                sys.exit(1)
            if isinstance(result, dict) and isinstance(result.get("notice"), str):
                print_start_notice(result["notice"])
            # Captured output is printed before the status is returned, so a
            # nonzero exit never costs the program its output.
            if run_output:
                print(run_output, end="")
            status, display, main_error = _read_process_run_envelope(result)
            if main_error is not None:
                if sys.stdout is not None:  # Python's value for a closed stdout.
                    sys.stdout.flush()
                print(f"Error: {main_error}", file=sys.stderr)
            if display is not None:
                print(f"=> {display}")
            return status
        except FileNotFoundError:
            print(f"Error: File not found: {filename}", file=sys.stderr)
            sys.exit(1)
        except UnicodeEncodeError as e:
            print(f"Error: cannot write the program's output: {e}", file=sys.stderr)
            sys.exit(1)
        except ValueError as e:
            # Not a manifest error: the worker reports those behind the prefix.
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        except SecurityViolation as e:
            print(f"Security Error: {e}", file=sys.stderr)
            sys.exit(1)
        except (TimeoutError, StepLimitExceeded) as e:
            partial_output = getattr(e, "partial_output", "")
            if partial_output:
                print(partial_output, end="", flush=True)
            print(f"Limit Error: {e}", file=sys.stderr)
            sys.exit(1)
        except SandboxError as e:
            # Infrastructure failure inside the process sandbox (e.g. the
            # worker's result channel was lost) — not a user-program error.
            print(f"Sandbox Error: {e}", file=sys.stderr)
            sys.exit(1)
        except RecursionError:
            report_deep_nesting_error(entry_path)
            # Unreachable today (the reporter exits), but this branch now sits
            # above the interpreter path rather than inside its try block, so
            # falling through would run the program unsandboxed.
            return None
        except RuntimeError as e:
            _print_runtime_error(e)
            sys.exit(1)

    from ..dependency_graph import (
        CircularDependencyError,
        DependencyGraphError,
        NameCollisionError,
    )
    from ..lexer import LexerError
    from ..parser import ParseError, ParseErrors
    from ..project_graph import ProjectGraphError
    from ..project_resolution import ProjectResolutionError
    from ..sandbox import (
        SandboxConfig,
        SandboxError,
        SecurityViolation,
        StepLimitExceeded,
        TimeoutError,
    )
    from ..typechecker import TypeError
    from ..values import RuntimeError as GenoRuntimeError

    resolved_run = None
    try:
        from ..entrypoint import classify_entrypoint_result, require_entrypoint

        # A timeout that is not positive is refused below.
        with front_end_deadline(time.perf_counter() + timeout if timeout > 0 else None):
            try:
                resolved_run = _resolve_run_program(entry_path, target, source)
            except FileNotFoundError:
                raise
            except OSError as e:
                report_unreadable_source(e)
            dg = resolved_run.dependency_graph
            program = resolved_run.program
            parsed_modules = resolved_run.parsed_modules

            # Type check all modules (not just the entrypoint)
            _typecheck_run_graph(dg, resolved_run.check_targets)

            if entry is not None:
                require_entrypoint(program, entry)

        if run_mode == "unsafe":
            print_start_notice(resolved_run.start_notice)
            # Direct interpreter (no process isolation)
            from ..api import _apply_capabilities
            from ..interpreter import Interpreter

            sandbox_kwargs: dict[str, Any] = {
                "timeout": timeout,
                "max_recursion_depth": max_recursion_depth,
                "max_output_length": max_output_length,
                "max_collection_size": max_collection_size,
                "max_integer_bits": max_integer_bits,
            }
            if max_steps is not None:
                sandbox_kwargs["max_steps"] = max_steps
            sandbox_config = SandboxConfig(**sandbox_kwargs)
            if capabilities is not None:
                interpreter = Interpreter(
                    check_examples=check_examples,
                    sandbox_config=sandbox_config,
                    capabilities=capabilities,
                )
            else:
                interpreter = Interpreter(
                    check_examples=check_examples,
                    sandbox_config=sandbox_config,
                )
            if capabilities is not None:
                _apply_capabilities(interpreter, capabilities)

            # Provide real file I/O only when fs capability is explicitly granted
            if capabilities is not None and "fs" in capabilities:
                _install_fs_callbacks(
                    interpreter,
                    roots=_explicit_fs_roots_for_run(
                        entry_path, resolved_run.project_root, program_args
                    ),
                    allow_absolute_paths=(
                        None
                        if "GENO_FS_ROOTS" in os.environ
                        or "GENO_FS_ALLOW_ABSOLUTE" in os.environ
                        else True
                    ),
                )
            if capabilities is not None and "http" in capabilities:
                _install_http_callbacks(interpreter)
            if capabilities is not None and "process" in capabilities:
                _install_process_callbacks(
                    interpreter, inherit_env="env" in capabilities
                )
            if capabilities is not None and "serve" in capabilities:
                _install_serve_callbacks(interpreter)
            if capabilities is None or "clock" in capabilities:
                # Without --cap the interpreter's default grant includes it.
                _install_clock_callbacks(interpreter)
            if capabilities is not None and "stdin" in capabilities:
                _install_stdin_callbacks(interpreter)

            interpreter.output_sink = _write_program_output
            _set_cli_args_env()
            error_text = result_text = None
            try:
                with interpreter.run_deadline():
                    result = interpreter.run(
                        program,
                        modules=parsed_modules,
                        dependencies=resolved_run.dependency_graph.dependencies,
                        entry=entry or "main",
                    )
                    kind = classify_entrypoint_result(
                        program, parsed_modules, entry or "main"
                    )
                    status = _main_result_exit_status(result, kind)
                    returned_error = _NO_MAIN_ERR
                    if kind.is_result:
                        returned_error = _main_err_value(result)
                        result = _main_ok_value(result)
                    # An `Int` result is the status, so displaying it too would
                    # print the number the process is about to exit with.
                    if returned_error is not _NO_MAIN_ERR:
                        error_text = interpreter.format_result(returned_error)
                    elif status is None and not _is_unit_main_result(result):
                        result_text = interpreter.format_result(result)
            finally:
                _restore_cli_args_env()
            if error_text is not None:
                print(f"Error: {error_text}", file=sys.stderr)
            elif result_text is not None:
                print(f"=> {result_text}")
            return status

    except FileNotFoundError:
        print(f"Error: File not found: {filename}", file=sys.stderr)
        sys.exit(1)
    except ProjectResolutionError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except ProjectGraphError as e:
        print(f"Project Error: {e}", file=sys.stderr)
        sys.exit(1)
    except CircularDependencyError as e:
        print(f"Circular Import: {e}", file=sys.stderr)
        sys.exit(1)
    except NameCollisionError as e:
        print(f"Name Collision: {e}", file=sys.stderr)
        sys.exit(1)
    except DependencyGraphError as e:
        print(f"Dependency Error: {e}", file=sys.stderr)
        sys.exit(1)
    except UnicodeEncodeError as e:
        print(f"Error: cannot write the program's output: {e}", file=sys.stderr)
        sys.exit(1)
    except ValueError as e:
        # The manifest is read while the program is resolved, not later.
        label = "Manifest Error" if resolved_run is None else "Error"
        print(f"{label}: {e}", file=sys.stderr)
        sys.exit(1)
    except LexerError as e:
        _print_error("Lexer Error", e)
        sys.exit(1)
    except ParseErrors as e:
        print(f"Parse Errors ({len(e.errors)} errors):", file=sys.stderr)
        for err in e.errors:
            snippet = _format_source_snippet(getattr(err, "location", None))
            print(f"  {err}{snippet}", file=sys.stderr)
        sys.exit(1)
    except ParseError as e:
        _print_error("Parse Error", e)
        sys.exit(1)
    except TypeError as e:
        _print_error("Type Error", e)
        sys.exit(1)
    except SecurityViolation as e:
        print(f"Security Error: {e}", file=sys.stderr)
        sys.exit(1)
    except FrontEndTimeout:
        print(
            f"Limit Error: Execution timed out after {timeout} seconds, while the "
            "program was being parsed and checked",
            file=sys.stderr,
        )
        sys.exit(1)
    except (TimeoutError, StepLimitExceeded) as e:
        # Interpreter limits carry the Geno stack they unwound (proposal 0018).
        _print_runtime_error(
            e, label="Limit Error", host_traceback=host_traceback_requested()
        )
        sys.exit(1)
    except SandboxError as e:
        # A recursion limit or another sandbox refusal of the interpreter.
        _print_runtime_error(
            e, label="Sandbox Error", host_traceback=host_traceback_requested()
        )
        sys.exit(1)
    except RecursionError:
        report_deep_nesting_error(entry_path)
    except GenoRuntimeError as e:
        # Must precede builtin RuntimeError since GenoRuntimeError
        # (geno.values.RuntimeError) extends Exception, not builtin RuntimeError.
        # The report prints e.message, never str(e), which already carries a
        # location and the "Runtime Error:" label.
        _print_runtime_error(e, host_traceback=host_traceback_requested())
        hint = _limit_hint(getattr(e, "limit", None), max_output_length)
        if hint:
            print(hint, file=sys.stderr)
        sys.exit(1)
    except RuntimeError as e:
        _print_runtime_error(e, host_traceback=host_traceback_requested())
        sys.exit(1)

    # Only `report_deep_nesting_error` reaches here without returning, and it
    # exits; every other path above returns its own status.
    return None
