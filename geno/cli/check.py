"""``geno check`` — check types and target lowering compatibility."""

from __future__ import annotations

import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..diagnostics import Diagnostic, Fix
    from ..project_graph import SkippedFiles

from ..execution_limits import deep_nesting_message
from ..stdin_source import (
    STDIN_ARGUMENT,
    STDIN_FILENAME,
    read_stdin_source,
    stdin_path,
)
from ._util import (
    _fix_note,
    _format_error,
    _format_source_snippet,
    _print_warning,
    format_unreadable_source,
    print_skipped_files,
)


@dataclass
class _PathReport:
    """What checking one path found, for the text and the JSON report alike."""

    path: str
    skipped: SkippedFiles
    errors: list[str] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
    warnings: list[Diagnostic] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)
    applied: int | None = None

    @property
    def ok(self) -> bool:
        return not self.errors

    def fail(self, text: str, diagnostics: Iterable[Diagnostic]) -> None:
        self.errors.append(text)
        self.diagnostics.extend(diagnostics)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "path": self.path,
            "ok": self.ok,
            "errors": len(self.diagnostics),
            "warnings": len(self.warnings),
        }
        if self.applied is not None:
            result["applied"] = self.applied
        if self.skipped.paths:
            result["skipped_files"] = [str(path) for path in self.skipped.paths]
        return result


def check_file(filename: str, target: str | None = None) -> None:
    """Check types and any selected target backend for a file or project."""
    check_paths([filename], target=target)


def fix_file(filename: str, target: str | None = None) -> None:
    """Apply the fixes for a file or project, then check it."""
    check_paths([filename], target=target, fix=True)


def check_paths(
    paths: Sequence[str],
    target: str | None = None,
    *,
    fix: bool = False,
    json_output: bool = False,
) -> None:
    """Check each of *paths*, and exit 1 when any of them has an error.

    ``-`` is the program on standard input. With *fix*, the unambiguous fixes of
    every path are applied before the first check.
    """
    applied: dict[str, int] = {}
    if fix:
        for path in paths:
            applied[path] = _apply_fixes_to(path)
            if not json_output:
                noun = "fix" if applied[path] == 1 else "fixes"
                print(f"Applied {applied[path]} {noun} to {path}")

    reports = []
    shown: set[str] = set()
    for path in paths:
        report = _check_path(path, target)
        report.applied = applied.get(path)
        reports.append(report)
        if not json_output:
            _print_report(report, shown)

    failed = [report.path for report in reports if not report.ok]
    if json_output:
        _print_json(reports)
    elif failed and len(reports) > 1:
        have = "has" if len(failed) == 1 else "have"
        print(
            f"{len(failed)} of {len(reports)} paths {have} errors: {', '.join(failed)}",
            file=sys.stderr,
        )
    if failed:
        sys.exit(1)


def _print_report(report: _PathReport, shown: set[str]) -> None:
    """Print *report*, without the errors and warnings that are in *shown*.

    Two paths can reach the same module, whose errors are then the same."""
    print_skipped_files(report.skipped, "checked")
    for text in report.errors:
        if text not in shown:
            shown.add(text)
            print(text, file=sys.stderr)
    for warning in report.warnings:
        if str(warning) not in shown:
            shown.add(str(warning))
            _print_warning(warning)
    for line in report.summary:
        print(line)


def _print_json(reports: list[_PathReport]) -> None:
    import json as json_mod

    diagnostics: list[dict[str, Any]] = []
    for report in reports:
        for diagnostic in (*report.diagnostics, *report.warnings):
            entry = diagnostic.to_dict()
            if entry not in diagnostics:
                diagnostics.append(entry)
    payload = {
        "ok": all(report.ok for report in reports),
        "diagnostics": diagnostics,
        "paths": [report.to_dict() for report in reports],
    }
    print(json_mod.dumps(payload, indent=2, allow_nan=False))


def _check_path(path: str, target: str | None) -> _PathReport:
    """Check the file or project at *path*, or standard input for ``-``."""
    from ..api import _make_config_diagnostic, _project_parse_diagnostics
    from ..dependency_graph import (
        CircularDependencyError,
        DependencyGraphError,
        NameCollisionError,
    )
    from ..lexer import LexerError
    from ..parser import ParseError, ParseErrors
    from ..project_graph import ProjectGraphError, find_skipped_files
    from ..project_resolution import (
        ProjectResolutionError,
        describe_project_resolution_error,
    )
    from ..typechecker import TypeError

    from_stdin = path == STDIN_ARGUMENT
    shown_path = STDIN_FILENAME if from_stdin else path
    entry_path = stdin_path() if from_stdin else path
    report = _PathReport(shown_path, find_skipped_files(Path(entry_path)))

    def refuse(label: str, error: Exception) -> None:
        message = describe_project_resolution_error(error)
        report.fail(f"{label}: {error}", [_make_config_diagnostic(message)])

    try:
        source = read_stdin_source() if from_stdin else None
        _check_program(report, entry_path, target, source)
    except FileNotFoundError:
        message = f"File not found: {shown_path}"
        report.fail(f"Error: {message}", [_make_config_diagnostic(message)])
    except OSError as e:
        text = format_unreadable_source(e)
        report.fail(text, [_make_config_diagnostic(text.removeprefix("Error: "))])
    except ProjectResolutionError as e:
        refuse("Error", e)
    except ProjectGraphError as e:
        refuse("Project Error", e)
    except CircularDependencyError as e:
        refuse("Circular Import", e)
    except NameCollisionError as e:
        refuse("Name Collision", e)
    except DependencyGraphError as e:
        refuse("Dependency Error", e)
    except ValueError as e:
        refuse("Manifest Error", e)
    except LexerError as e:
        report.fail(_format_error("Lexer Error", e), _project_parse_diagnostics(e, {}))
    except ParseErrors as e:
        lines = [f"Parse Errors ({len(e.errors)} errors):"]
        for err in e.errors:
            snippet = _format_source_snippet(getattr(err, "location", None))
            lines.append(f"  {err}{snippet}{_fix_note(err, indent='    ')}")
        report.fail("\n".join(lines), _project_parse_diagnostics(e, {}))
    except ParseError as e:
        report.fail(_format_error("Parse Error", e), _project_parse_diagnostics(e, {}))
    except TypeError as e:
        report.fail(_format_error("Type Error", e), _type_diagnostics(e))
    except RecursionError:
        message = deep_nesting_message(shown_path)
        report.fail(f"Error: {message}", [_make_config_diagnostic(message)])
    return report


def _type_diagnostics(error: Exception) -> list[Diagnostic]:
    """The diagnostics of a type or target error, which may hold several."""
    from ..api import _make_diagnostic
    from ..diagnostics import ErrorCode

    return [
        _make_diagnostic(each, ErrorCode.TYPE_MISMATCH)
        for each in getattr(error, "errors", None) or [error]
    ]


def _check_program(
    report: _PathReport, path: str, target: str | None, source: str | None = None
) -> None:
    """Resolve and check the program at *path*, whose text may be *source*."""
    from ..api import _prefix_diagnostics_for_target
    from ..project_resolution import resolve_project_context
    from ..target_profile import TargetProfile, resolve_manifest_targets
    from ..target_validation import (
        TargetValidationError,
        validate_default_run_lowering,
        validate_project_for_target,
    )
    from ..typechecker import TypeChecker, TypeError
    from ..var_shadowing import project_warnings

    resolved = resolve_project_context(path, source_override=source)
    dg = resolved.dependency_graph

    # Resolve targets: CLI flag checks one target; manifest checks all declared targets.
    manifest_targets = resolve_manifest_targets(resolved.project.root)
    target_names: list[str] = [target] if target is not None else manifest_targets
    check_targets: list[str | None] = list(target_names) if target_names else [None]

    checked = None
    for target_name in check_targets:
        target_profile = (
            TargetProfile.load(target_name) if target_name is not None else None
        )
        checker = TypeChecker(target_profile=target_profile)
        try:
            checked = checker.check_project_graph(dg)
            if target_profile is not None:
                validate_project_for_target(dg, target_profile)
            else:
                # No declared target: the default `geno run` still lowers
                # through the Python backend, so validate against it rather
                # than reporting success for a program that cannot run.
                validate_default_run_lowering(dg)
        except (TypeError, TargetValidationError) as error:
            suffix = "" if target_name is None else f" (target: {target_name})"
            if isinstance(error, TargetValidationError):
                label = "Compile Error" if target_name is None else "Target Error"
                text = _format_error(label + suffix, error.backend_error)
            else:
                text = _format_error("Type Error" + suffix, error)
            report.fail(
                text,
                _prefix_diagnostics_for_target(
                    _type_diagnostics(error),
                    target_name or "",
                    enabled=len(target_names) > 1,
                ),
            )
    if not report.ok:
        return

    assert checked is not None
    # Warnings do not depend on the target, so report them once.
    report.warnings = project_warnings(dg)

    total_defs = sum(len(prog.definitions) for prog in checked.values())
    if len(target_names) > 1:
        target_info = f" (targets: {', '.join(target_names)})"
    elif len(target_names) == 1:
        target_info = f" (target: {target_names[0]})"
    else:
        target_info = ""
    report.summary = [f"Type check passed: {report.path}{target_info}"]
    if len(target_names) > 1:
        report.summary += [f"  {target_name}: passed" for target_name in target_names]
    def_noun = "definition" if total_defs == 1 else "definitions"
    mod_noun = "module" if len(checked) == 1 else "modules"
    report.summary.append(f"  {total_defs} {def_noun}, {len(checked)} {mod_noun}")
    if report.warnings:
        plural = "" if len(report.warnings) == 1 else "s"
        report.summary.append(f"  {len(report.warnings)} warning{plural}")


# A fix can expose the next error (a misspelled name in a call that also lacks
# argument names); a few rounds settle any realistic file. The type checker
# stops at the first module of a project that has errors.
_MAX_FIX_ROUNDS = 10


def _apply_fixes_to(filename: str) -> int:
    """Apply every unambiguous fix the diagnostics of ``filename`` carry.

    A file is the only one edited; for a directory, the project's own files
    are. Returns how many fixes were applied.
    """
    from ..diagnostics import apply_fixes
    from ..source_files import SOURCE_ENCODING, rewrite_source

    path = Path(filename)
    editable = _project_files(path) if path.is_dir() else {path.resolve()}
    applied = 0
    for _round in range(_MAX_FIX_ROUNDS * len(editable)):
        applied_before = applied
        for file_path, fixes in _available_fixes(path, editable).items():
            source = file_path.read_text(encoding=SOURCE_ENCODING)
            fixed, count = apply_fixes(source, fixes)
            if count > 0 and fixed != source:
                rewrite_source(file_path, fixed)
                applied += count
        if applied == applied_before:
            break
    return applied


def _project_files(directory: Path) -> set[Path]:
    """The files of the project at ``directory``, without installed packages."""
    from ..project_graph import ProjectGraph, ProjectGraphError

    try:
        files = ProjectGraph.discover(directory).files
    except (ProjectGraphError, OSError, ValueError):
        return set()  # the check reports it
    return {file.path.resolve() for file in files if not file.is_dependency}


def _available_fixes(path: Path, editable: set[Path]) -> dict[Path, list[Fix]]:
    """The first fix of each error in an ``editable`` file, by file."""
    from ..dependency_graph import DependencyGraphError
    from ..lexer import LexerError
    from ..parser import ParseError, ParseErrors
    from ..project_graph import ProjectGraphError
    from ..project_resolution import ProjectResolutionError, resolve_project_context
    from ..typechecker import TypeChecker, TypeError

    try:
        resolved = resolve_project_context(str(path))
        TypeChecker().check_project_graph(resolved.dependency_graph)
        return {}
    except (LexerError, ParseError, ParseErrors, TypeError) as error:
        # A lexer error carries fixes too (`&&` -> `and`, `'a'` -> `"a"`).
        errors = getattr(error, "errors", None) or [error]
    except (
        DependencyGraphError,
        ProjectGraphError,
        ProjectResolutionError,
        OSError,
        ValueError,
        RecursionError,
    ):
        return {}

    fixes: dict[Path, list[Fix]] = {}
    for err in errors:
        location = getattr(err, "location", None)
        if location is None or not getattr(err, "fixes", ()):
            continue
        try:
            file_path = Path(location.filename).resolve()
        except (OSError, ValueError):
            continue
        if file_path in editable:
            fixes.setdefault(file_path, []).append(err.fixes[0])
    return fixes
