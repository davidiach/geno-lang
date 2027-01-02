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
    # Each error as text and as a diagnostic. With a heading, they are a list.
    errors: list[tuple[str, Diagnostic]] = field(default_factory=list)
    heading: str | None = None
    warnings: list[Diagnostic] = field(default_factory=list)
    summary: list[str] = field(default_factory=list)
    applied: int | None = None

    @property
    def ok(self) -> bool:
        return not self.errors

    def fail(self, texts: Iterable[str], diagnostics: Iterable[Diagnostic]) -> None:
        self.errors.extend(zip(texts, diagnostics, strict=True))

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "path": self.path,
            "ok": self.ok,
            "errors": len(self.errors),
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
    applied = _apply_fixes(paths) if fix else {}
    if not json_output:
        for path, count in applied.items():
            noun = "fix" if count == 1 else "fixes"
            print(f"Applied {count} {noun} to {path}")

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
    errors = [(text, found) for text, found in report.errors if str(found) not in shown]
    if errors and report.heading:
        print(f"{report.heading} ({len(errors)} errors):", file=sys.stderr)
    for text, found in errors:
        shown.add(str(found))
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
        found = [diagnostic for _text, diagnostic in report.errors]
        for diagnostic in (*found, *report.warnings):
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

    def refuse(text: str, message: str) -> None:
        report.fail([text], [_make_config_diagnostic(message)])

    def refuse_project(label: str, error: Exception) -> None:
        refuse(f"{label}: {error}", describe_project_resolution_error(error))

    def refuse_syntax(label: str, error: LexerError | ParseError) -> None:
        report.fail([_format_error(label, error)], _project_parse_diagnostics(error))

    try:
        source = read_stdin_source() if from_stdin else None
        _check_program(report, entry_path, target, source)
    except FileNotFoundError:
        message = f"File not found: {shown_path}"
        refuse(f"Error: {message}", message)
    except OSError as e:
        text = format_unreadable_source(e)
        refuse(text, text.removeprefix("Error: "))
    except ProjectResolutionError as e:
        refuse_project("Error", e)
    except ProjectGraphError as e:
        refuse_project("Project Error", e)
    except CircularDependencyError as e:
        refuse_project("Circular Import", e)
    except NameCollisionError as e:
        refuse_project("Name Collision", e)
    except DependencyGraphError as e:
        refuse_project("Dependency Error", e)
    except ValueError as e:
        refuse_project("Manifest Error", e)
    except LexerError as e:
        refuse_syntax("Lexer Error", e)
    except ParseErrors as e:
        report.heading = "Parse Errors"
        report.fail(
            (
                f"  {err}{_format_source_snippet(getattr(err, 'location', None))}"
                f"{_fix_note(err, indent='    ')}"
                for err in e.errors
            ),
            _project_parse_diagnostics(e),
        )
    except ParseError as e:
        refuse_syntax("Parse Error", e)
    except TypeError as e:
        _fail_types(report, "Type Error", e)
    except RecursionError:
        message = deep_nesting_message(shown_path)
        refuse(f"Error: {message}", message)
    return report


def _fail_types(
    report: _PathReport, label: str, error: Exception, target: str | None = None
) -> None:
    """Add a type or target error, which may hold several, to *report*.

    The diagnostics name *target*, if there is one."""
    from ..api import _make_diagnostic, _prefix_diagnostics_for_target
    from ..diagnostics import ErrorCode

    errors = getattr(error, "errors", None) or [error]
    report.fail(
        (_format_error(label, getattr(each, "backend_error", each)) for each in errors),
        _prefix_diagnostics_for_target(
            [_make_diagnostic(each, ErrorCode.TYPE_MISMATCH) for each in errors],
            target or "",
            enabled=target is not None,
        ),
    )


def _check_program(
    report: _PathReport, path: str, target: str | None, source: str | None = None
) -> None:
    """Resolve and check the program at *path*, whose text may be *source*."""
    from ..project_resolution import resolve_project_context
    from ..target_profile import TargetProfile, resolve_manifest_targets
    from ..target_validation import (
        TargetValidationError,
        validate_default_run_lowering,
        validate_project_for_target,
    )
    from ..typechecker import TypeChecker, TypeError
    from ..var_shadowing import project_warnings

    resolved = resolve_project_context(
        path, source_override=source, allow_missing_imports=True
    )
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
            named = target_name if len(target_names) > 1 else None
            label = "Type Error"
            if isinstance(error, TargetValidationError):
                label = "Compile Error" if target_name is None else "Target Error"
            _fail_types(report, label + suffix, error, named)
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


def _apply_fixes(paths: Sequence[str]) -> dict[str, int]:
    """Apply the fixes for every path; return how many each of them got."""
    applied = dict.fromkeys(paths, 0)
    seen: set[tuple[Path, int]] = set()
    # An error in a file can hide those of the files that import it, which may
    # be earlier in the list; each pass settles at least one path.
    for _pass in paths:
        counts = {path: _apply_fixes_to(path, seen) for path in applied}
        for path, count in counts.items():
            applied[path] += count
        if not any(counts.values()):
            break
    return applied


def _apply_fixes_to(filename: str, seen: set[tuple[Path, int]]) -> int:
    """Apply every unambiguous fix the diagnostics of ``filename`` carry.

    A file is the only one edited; for a directory, the project's own files
    are. No file gets a text again that is in *seen*, which grows with each text
    replaced. Returns how many fixes were applied.
    """
    from ..diagnostics import apply_fixes, fix_round_limit
    from ..source_files import SOURCE_ENCODING, rewrite_source

    path = Path(filename)
    editable = _project_files(path) if path.is_dir() else {path.resolve()}
    applied = 0
    # A fix can expose the next error (a misspelled name in a call that also
    # lacks argument names), and the lexer and parser report one at a time.
    rounds = sum(fix_round_limit(_text(file_path)) for file_path in editable)
    for _round in range(rounds):
        applied_before = applied
        for file_path, fixes in _available_fixes(path, editable).items():
            source = file_path.read_text(encoding=SOURCE_ENCODING)
            seen.add((file_path, hash(source)))
            fixed, count = apply_fixes(source, fixes)
            if count > 0 and (file_path, hash(fixed)) not in seen:
                rewrite_source(file_path, fixed)
                applied += count
        if applied == applied_before:
            break
    return applied


def _text(path: Path) -> str:
    from ..source_files import SOURCE_ENCODING

    try:
        return path.read_text(encoding=SOURCE_ENCODING)
    except (OSError, ValueError):
        return ""  # the check reports it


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
    from ..diagnostics import applicable_fix
    from ..lexer import LexerError
    from ..parser import ParseError, ParseErrors
    from ..project_graph import ProjectGraphError
    from ..project_resolution import ProjectResolutionError, resolve_project_context
    from ..typechecker import TypeChecker, TypeError

    try:
        resolved = resolve_project_context(str(path), allow_missing_imports=True)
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
        fix = applicable_fix(getattr(err, "fixes", ()))
        if location is None or fix is None:
            continue
        try:
            file_path = Path(location.filename).resolve()
        except (OSError, ValueError):
            continue
        if file_path in editable:
            fixes.setdefault(file_path, []).append(fix)
    return fixes
