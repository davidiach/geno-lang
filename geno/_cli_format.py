"""
CLI formatting utilities and code formatter command.

Provides ANSI color helpers for terminal output and the ``geno fmt``
command implementation.

Extracted from ``__main__.py`` to keep the CLI module focused on
argument parsing and dispatch.
"""

import os
import re
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

from .stdin_source import STDIN_ARGUMENT, STDIN_FILENAME, read_stdin_text
from .tokens import BYTE_ORDER_MARK

# =============================================================================
# Terminal color helpers
# =============================================================================


def supports_color() -> bool:
    """Check if the terminal supports ANSI color codes."""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return hasattr(sys.stdout, "isatty") and sys.stdout.isatty()


def color(text: str, code: str) -> str:
    """Wrap text in ANSI color codes if supported."""
    if not supports_color():
        return text
    return f"\033[{code}m{text}\033[0m"


def green(text: str) -> str:
    return color(text, "32")


def red(text: str) -> str:
    return color(text, "31")


def yellow(text: str) -> str:
    return color(text, "33")


def dim(text: str) -> str:
    return color(text, "2")


# =============================================================================
# Code formatter command
# =============================================================================


# The lines `patch` counts: str.splitlines also breaks at form feeds and U+2028.
_LINE_RE = re.compile(r"[^\n]*\n|[^\n]+")


def text_patch(original: str, rewritten: str, label: str) -> str:
    """The change from *original* to *rewritten* as a patch, or ""."""
    import difflib

    return "".join(
        line if line.endswith("\n") else f"{line}\n\\ No newline at end of file\n"
        for line in difflib.unified_diff(
            _LINE_RE.findall(original),
            _LINE_RE.findall(rewritten),
            fromfile=label,
            tofile=label,
        )
    )


def rewrite_patch(path: Path, rewritten: str, label: str) -> str:
    """The change from the file at *path* to *rewritten* as a patch.

    The patch applies to the file's exact bytes: it keeps CRLF line endings,
    which a rewrite keeps too, and marks a last line without a newline.
    """
    with path.open(encoding="utf-8", newline="") as handle:
        original = handle.read()
    return text_patch(original, _in_the_form_of(original, rewritten), label)


def _in_the_form_of(original: str, rewritten: str) -> str:
    """*rewritten* as ``rewrite_source`` writes it over *original*.

    It keeps a byte order mark, and the line endings that most lines have."""
    if original.startswith(BYTE_ORDER_MARK):
        rewritten = BYTE_ORDER_MARK + rewritten.removeprefix(BYTE_ORDER_MARK)
    if original.count("\r\n") * 2 > original.count("\n"):
        return rewritten.replace("\n", "\r\n")
    return rewritten


def print_rewrite_diff(path: Path, rewritten: str) -> None:
    """Print the change from the file at *path* to *rewritten* as a patch."""
    _print_exact(rewrite_patch(path, rewritten, str(path)))


def _print_exact(text: str) -> None:
    """Print *text* with the line endings that it has."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(newline="\n")  # Windows would write \r\r\n
    print(text, end="")


def _format_stdin(*, check: bool, diff: bool) -> None:
    """Write the formatted program of standard input to standard output."""
    from .formatter import FormatError, format_source

    try:
        original = read_stdin_text()
        source = original.replace("\r\n", "\n").replace("\r", "\n")
        formatted = format_source(source)
    except FormatError as exc:
        print(f"Error: cannot format {STDIN_FILENAME}: {exc}", file=sys.stderr)
        sys.exit(1)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if check:
        if formatted != source:
            print(f"Would reformat: {STDIN_FILENAME}")
            sys.exit(1)
        return
    formatted = _in_the_form_of(original, formatted)
    if diff:
        _print_exact(text_patch(original, formatted, STDIN_FILENAME))
        return
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # as the source itself is
    _print_exact(formatted)


def _files_to_format(paths: Sequence[str]) -> Iterator[Path | str]:
    """The files at and below *paths*, each once, or why a path has none."""
    from .test_runner import discover_own_files

    found: set[Path] = set()
    for path in paths:
        target = Path(path)
        if not target.exists():
            yield f"Error: '{path}' not found"
            continue
        files = [target] if target.is_file() else discover_own_files(target)
        if not files:
            yield f"No .geno files found in '{path}'"
        for filepath in sorted(files):
            resolved = filepath.resolve()
            if resolved not in found:
                found.add(resolved)
                yield filepath


def format_files(
    paths: str | Sequence[str], check: bool = False, diff: bool = False
) -> None:
    """Format the Geno source files at and below *paths*.

    ``-`` formats standard input to standard output.
    """
    from .formatter import FormatError, format_source
    from .source_files import SOURCE_ENCODING, rewrite_source

    paths = [paths] if isinstance(paths, str) else paths
    if list(paths) == [STDIN_ARGUMENT]:
        _format_stdin(check=check, diff=diff)
        return

    any_changed = False
    had_error = False
    for filepath in _files_to_format(paths):
        if isinstance(filepath, str):
            print(filepath, file=sys.stderr)
            had_error = True
            continue

        # Per-file error boundary: a single unreadable/non-UTF-8/unwritable file
        # must not abort the whole run and skip every file after it. Report it and
        # carry on, then exit non-zero so the failure is not silent.
        try:
            source = filepath.read_text(encoding=SOURCE_ENCODING)
        except (OSError, UnicodeDecodeError) as exc:
            print(f"Error: cannot read {filepath}: {exc}", file=sys.stderr)
            had_error = True
            continue

        try:
            formatted = format_source(source)
        except FormatError as exc:
            print(f"Error: cannot format {filepath}: {exc}", file=sys.stderr)
            had_error = True
            continue

        if source == formatted:
            continue

        any_changed = True

        if check:
            print(f"Would reformat: {filepath}")
        elif diff:
            print_rewrite_diff(filepath, formatted)
        else:
            try:
                rewrite_source(filepath, formatted)
            except OSError as exc:
                print(f"Error: cannot write {filepath}: {exc}", file=sys.stderr)
                had_error = True
                continue
            print(f"Formatted: {filepath}")

    if check and any_changed:
        print("\nSome files need formatting. Run `geno fmt` to fix.")
    elif not any_changed and not had_error:
        print("All files are properly formatted.")

    if had_error or (check and any_changed):
        sys.exit(1)
