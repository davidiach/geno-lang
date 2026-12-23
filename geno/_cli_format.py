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
from pathlib import Path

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


def print_rewrite_diff(path: Path, rewritten: str) -> None:
    """Print the change from the file at *path* to *rewritten* as a patch.

    The patch applies to the file's exact bytes: it keeps CRLF line endings,
    which a rewrite keeps too, and marks a last line without a newline.
    """
    import difflib

    with path.open(encoding="utf-8", newline="") as handle:
        original = handle.read()
    if original.count("\r\n") * 2 > original.count("\n"):
        rewritten = rewritten.replace("\n", "\r\n")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(newline="\n")  # Windows would write \r\r\n
    for line in difflib.unified_diff(
        _LINE_RE.findall(original),
        _LINE_RE.findall(rewritten),
        fromfile=str(path),
        tofile=str(path),
    ):
        print(
            line, end="" if line.endswith("\n") else "\n\\ No newline at end of file\n"
        )


def format_files(path: str, check: bool = False, diff: bool = False):
    """Format Geno source files."""
    from .formatter import FormatError, format_source
    from .source_files import rewrite_source
    from .test_runner import discover_own_files

    target = Path(path)
    if not target.exists():
        print(f"Error: '{path}' not found", file=sys.stderr)
        sys.exit(1)

    if target.is_file():
        files = [target]
    else:
        files = discover_own_files(target)

    if not files:
        print(f"No .geno files found in '{path}'", file=sys.stderr)
        sys.exit(1)

    any_changed = False
    had_error = False
    for filepath in sorted(files):
        # Per-file error boundary: a single unreadable/non-UTF-8/unwritable file
        # must not abort the whole run and skip every file after it. Report it and
        # carry on, then exit non-zero so the failure is not silent.
        try:
            source = filepath.read_text(encoding="utf-8")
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
