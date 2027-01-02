"""Shared error-formatting utilities for CLI subcommands."""

from __future__ import annotations

import errno
import os
import shlex
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, TextIO

from ..execution_limits import deep_nesting_message
from ..stdin_source import STDIN_FILENAME, stdin_source_lines
from ..version_support import is_supported_python, unsupported_python_message

if TYPE_CHECKING:
    from ..diagnostics import Diagnostic
    from ..project_graph import SkippedFiles


def _format_source_snippet(location) -> str:
    """Return a source-line + caret snippet for an error location, or ''."""
    if location is None or not hasattr(location, "filename"):
        return ""
    try:
        if location.filename == STDIN_FILENAME:
            lines = stdin_source_lines()
        else:
            with open(location.filename, encoding="utf-8-sig") as f:
                lines = f.readlines()
        if location.line < 1 or location.line > len(lines):
            return ""
        source_line = lines[location.line - 1].rstrip("\n")
        col = max(location.column - 1, 0)
        caret = " " * col + "^"
        return f"\n  {source_line}\n  {caret}"
    except (OSError, UnicodeDecodeError):
        return ""


def _fix_note(error: Any, *, indent: str) -> str:
    """The line that offers the first fix of *error*, or "".

    It names the command for the file with the error, which need not be the one
    that the user passed. An installed package is not for the user to edit."""
    if not getattr(error, "fixes", ()):
        return ""
    from ..diagnostics import applicable_fix

    fix = applicable_fix(error.fixes)
    if fix is None:
        return ""
    note = f"\n{indent}fix: {fix.title}"
    path = Path(error.location.filename)
    if not path.is_file() or "geno_modules" in path.parts:
        return note
    if path.is_relative_to(Path.cwd()):
        path = path.relative_to(Path.cwd())
    # cmd.exe does not read the quotes that a backslash would need.
    return f"{note} (`geno check --fix {shlex.quote(path.as_posix())}` applies it)"


def _format_error(label: str, error) -> str:
    """Format an error under ``label`` with source snippets if available.

    The label appears exactly once per error: each line is built from the
    error's structured location and message, never its ``str()``, which may
    already carry a phase label of its own (type errors do).
    """
    from ..diagnostics import error_parts

    lines = []
    for err in getattr(error, "errors", None) or [error]:
        fix_notes = _fix_note(err, indent="  ")
        for location, message in error_parts(err):
            where = f"{location}: " if location is not None else ""
            snippet = _format_source_snippet(location)
            lines.append(f"{label}: {where}{message}{snippet}{fix_notes}")
    return "\n".join(lines)


def _print_error(label: str, error, file=sys.stderr):
    """Print an error under ``label`` with a source snippet if available."""
    print(_format_error(label, error), file=file)


def _print_warning(diagnostic: Diagnostic, file: TextIO | None = None) -> None:
    """Print a warning diagnostic with its code and a source snippet."""
    loc = diagnostic.location
    where = f"{loc.filename}:{loc.line}:{loc.column}: " if loc else ""
    snippet = _format_source_snippet(loc)
    print(
        f"Warning: {where}{diagnostic.message} [{diagnostic.code.value}]{snippet}",
        file=file or sys.stderr,
    )


def print_start_notice(notice: str | None) -> None:
    """Warn that a later release will not start the same module (proposal 0032)."""
    # Without a standard error, `print` would write to the program's output.
    if notice is not None and sys.stderr is not None:
        print(f"Warning: {notice}", file=sys.stderr)


def warn_about_manifest(path: str) -> None:
    """Warn about the keys of the project's geno.toml that Geno does not read.

    For a command whose worker process reads the manifest, where the warning of
    `parse_manifest` is lost. What else is wrong with it is the worker's to say."""
    from ..workspace_boundary import project_ancestors

    try:
        manifest = next(
            (
                root / "geno.toml"
                for root in project_ancestors(Path(path).resolve())
                if (root / "geno.toml").exists()
            ),
            None,
        )
        if manifest is not None:
            from ..manifest import parse_manifest

            parse_manifest(manifest)
    except (OSError, RuntimeError, ValueError):
        pass


def print_skipped_files(skipped: SkippedFiles, action: str) -> None:
    """Warn that files of the project were not *action*, and name them."""
    if not skipped.paths or sys.stderr is None:
        return
    here = Path.cwd().resolve()
    print(f"Warning: {skipped.notice(action)}", file=sys.stderr)
    for path in skipped.paths:
        shown = path.relative_to(here) if path.is_relative_to(here) else path
        print(f"  {shown}", file=sys.stderr)


def report_deep_nesting_error(filename: str) -> None:
    """Report a RecursionError from an extremely deeply-nested program cleanly.

    A valid but very deeply-nested expression (e.g. a long left-associative
    operator chain) can exceed Python's recursion limit while the toolchain
    walks/serializes the AST. Every CLI command that type-checks or serializes
    should report this uniformly instead of dumping a raw Python traceback
    (H-08). Callers invoke this from an ``except RecursionError`` handler.
    """
    print(f"Error: {deep_nesting_message(filename)}", file=sys.stderr)
    sys.exit(1)


def format_unreadable_source(error: OSError) -> str:
    """The one-line report of a source file that exists but cannot be read."""
    return f"Error: cannot read {error.filename}: {error.strerror}"


def report_unreadable_source(error: OSError) -> NoReturn:
    """Report a source file that cannot be read and exit 1.

    Callers invoke this from an ``except OSError`` handler. An error that names
    no file came from writing to stdout (a closed pipe, a full disk) and is
    raised again.
    """
    if error.filename is None:
        raise error
    print(format_unreadable_source(error), file=sys.stderr)
    sys.exit(1)


def refuse_to_overwrite_source(output: str | Path, requested: str | Path) -> None:
    """Exit 1 when the *output* path names an existing source or project file.

    No command that takes ``-o`` writes Geno source or a manifest, so an
    existing ``.geno`` file, ``geno.toml``, ``geno.lock`` or the *requested*
    input would be lost.
    """
    try:
        target = Path(output).resolve(strict=True)
        source = Path(requested).resolve()
    except (OSError, RuntimeError):
        return  # nothing there to lose, or the write itself reports it
    if (
        target == source
        or target.suffix.lower() == ".geno"
        or target.name.lower() in {"geno.toml", "geno.lock"}
    ) and target.is_file():
        print(
            f"Error: refusing to overwrite {output}: it is a Geno source or "
            "project file. Choose another output path",
            file=sys.stderr,
        )
        sys.exit(1)


def write_text_output(
    path: str | Path, content: str, *, create_parents: bool = False
) -> None:
    """Write generated output, reporting write failures clearly.

    A failure writing the *output* file (missing directory, permission denied,
    disk full) is reported as an output error and exits 1 — never as a raw
    traceback and never mislabeled as the input 'File not found' (M-08).

    ``create_parents`` opts a caller into creating the output file's missing
    parent directories first, the way directory-producing commands already do.
    It stays opt-in so commands that treat a missing directory as a user error
    keep reporting it. Parent creation failures (permission denied, a parent
    that is a regular file) are reported through the same output-error path.
    """
    if create_parents:
        parent = Path(path).parent
        try:
            if str(parent):
                parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            print(f"Error: cannot write output file {path}: {exc}", file=sys.stderr)
            sys.exit(1)
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(content)
    except OSError as exc:
        print(f"Error: cannot write output file {path}: {exc}", file=sys.stderr)
        sys.exit(1)


def _discard_stdout() -> None:
    """Point stdout at the null device so Python's exit-time flush cannot fail."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        return
    try:
        os.dup2(devnull, sys.stdout.fileno())
    except (AttributeError, OSError, ValueError):
        # stdout is closed, replaced or not backed by a file descriptor.
        pass
    finally:
        os.close(devnull)


def is_lost_output(error: OSError) -> bool:
    """True for a reader that went away, a full device or an exceeded quota."""
    return isinstance(error, BrokenPipeError) or error.errno in (
        errno.ENOSPC,
        errno.EDQUOT,
        errno.EFBIG,
    )


def end_without_stdout(error: OSError) -> int:
    """Say why stdout takes no more output, and return the exit status.

    When its reader went away (`geno run app | head`) there is nothing to say:
    the command ends quietly, as other Unix tools do.
    """
    _discard_stdout()
    if not isinstance(error, BrokenPipeError):
        reason = error.strerror or error
        print(f"Error: cannot write output: {reason}", file=sys.stderr)
    return 1


HOST_TRACEBACK_ENV = "GENO_TRACEBACK"


def host_traceback_requested() -> bool:
    """True when ``GENO_TRACEBACK=host`` asks for the raw host traceback.

    The escape hatch is for debugging the toolchain itself (proposal 0018):
    the CLI lanes print the host traceback after the Geno report. Envelopes,
    the embedding API and the hosted server never read it.
    """
    return os.environ.get(HOST_TRACEBACK_ENV) == "host"


def runtime_report_lines(
    error: BaseException, label: str = "Runtime Error"
) -> list[str]:
    """The lines of the Geno runtime report for *error* (proposal 0018).

    The Geno stack the interpreter captured (most recent call last), a
    snippet of the failing line when this process can read the program's
    source, then ``<label>: <message>`` last. The message is the error's own
    ``message`` (never its ``str()``, which may carry a location and a label
    of its own); with neither stack nor location this is exactly the single
    message line of 0.6.
    """
    from ..runtime_report import (
        read_snippet_line,
        report_lines,
        snippet_location,
        stack_of,
    )
    from ..tokens import SourceLocation

    message = getattr(error, "message", None)
    if not isinstance(message, str):
        message = str(error)
    location = getattr(error, "location", None)
    if not isinstance(location, SourceLocation):
        location = None
    stack = stack_of(error)
    where = snippet_location(stack, location)
    source_line = read_snippet_line(where) if where is not None else None
    return report_lines(
        label, message, stack=stack, location=location, source_line=source_line
    )


def _print_runtime_error(
    error,
    file=sys.stderr,
    *,
    label: str = "Runtime Error",
    host_traceback: bool = False,
):
    """Print the Geno runtime report for *error*.

    With *host_traceback* (``GENO_TRACEBACK=host``) the host traceback of
    the error follows the report.
    """
    print("\n".join(runtime_report_lines(error, label)), file=file)
    trace = getattr(error, "__traceback__", None)
    if host_traceback and trace is not None:
        import traceback

        print(f"Host traceback ({HOST_TRACEBACK_ENV}=host):", file=file)
        print(
            "".join(traceback.format_exception(type(error), error, trace)).rstrip(),
            file=file,
        )


def _emit_unsupported_python_error(
    command: str | None,
    *,
    json_output: bool = False,
    path: str | None = None,
) -> None:
    """Emit an unsupported-Python error in the command's native format."""
    message = unsupported_python_message()

    if json_output:
        import json as json_mod

        if command == "check":
            from ..diagnostics import ErrorCode

            diagnostic = {
                "code": ErrorCode.RUNTIME_UNKNOWN.value,
                "message": message,
                "severity": "error",
            }
            print(
                json_mod.dumps(
                    {"ok": False, "diagnostics": [diagnostic], "paths": []}, indent=2
                )
            )
        elif command == "run":
            from ..diagnostics import ErrorCode

            print(
                json_mod.dumps(
                    {
                        "ok": False,
                        "value": None,
                        "output": "",
                        "diagnostics": [
                            {
                                "code": ErrorCode.RUNTIME_UNKNOWN.value,
                                "message": message,
                                "severity": "error",
                            }
                        ],
                        "timing": {
                            "total_ms": 0.0,
                            "lex_ms": 0.0,
                            "parse_ms": 0.0,
                            "typecheck_ms": 0.0,
                            "run_ms": 0.0,
                        },
                        "steps_used": 0,
                    },
                    indent=2,
                    allow_nan=False,
                )
            )
        elif command == "constrain":
            print(
                json_mod.dumps(
                    {
                        "valid": False,
                        "error": message,
                        "unclosed_blocks": [],
                        "allowed_next": {
                            "keywords": [],
                            "allow_identifier": False,
                            "allow_type_identifier": False,
                            "allow_int": False,
                            "allow_float": False,
                            "allow_string": False,
                            "allow_bool": False,
                            "allow_punct": [],
                            "expected_end_stack": [],
                            "unfinished_token": False,
                        },
                    },
                    indent=2,
                    allow_nan=False,
                )
            )
        elif command == "test":
            print(
                json_mod.dumps(
                    {
                        "files": [
                            {
                                "path": path or ".",
                                "error": message,
                                "elapsed_ms": 0.0,
                            }
                        ],
                        "total": 0,
                        "passed": 0,
                        "failed": 0,
                        "errors": 1,
                        "success": False,
                    },
                    indent=2,
                    allow_nan=False,
                )
            )
        else:
            print(json_mod.dumps({"error": message}, indent=2, allow_nan=False))
    else:
        print(f"Error: {message}", file=sys.stderr)

    sys.exit(1)


def _check_python_version(
    command: str | None = None,
    *,
    json_output: bool = False,
    path: str | None = None,
) -> None:
    """Fail fast if running on an unsupported Python version."""
    if not is_supported_python():
        _emit_unsupported_python_error(command, json_output=json_output, path=path)
