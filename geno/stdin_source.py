"""A program that a command reads from standard input (``geno check -``).

The program stands in the current directory: its imports are resolved there, and
in the project around it. ``geno run`` imports this module in the parent of its
isolated worker, so it imports nothing of Geno itself up front.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# The argument that names standard input, and the file name that reports show.
STDIN_ARGUMENT = "-"
STDIN_FILENAME = "<stdin>"
# In lower case, so that no import can name it.
STDIN_MODULE = "stdin"

_text: str | None = None


def stdin_path() -> str:
    """The path that stands for the program on standard input."""
    return os.path.join(os.getcwd(), STDIN_FILENAME)


def is_stdin_path(path: str | Path) -> bool:
    return os.path.basename(path) == STDIN_FILENAME


def source_label(path: str | Path) -> str:
    """The file name that locations in the source at *path* carry."""
    return STDIN_FILENAME if is_stdin_path(path) else str(path)


def read_stdin_text() -> str:
    """The text of standard input, with its own byte order mark and line endings.

    Raises ``SourceDecodeError``, a ``ValueError``, when there is none."""
    problem: object = "it is closed"
    if sys.stdin is not None:  # None is Python's value for a closed stdin.
        try:
            return sys.stdin.buffer.read().decode("utf-8")
        except UnicodeDecodeError as exc:
            problem = exc
    from .source_files import SourceDecodeError

    raise SourceDecodeError(f"cannot read {STDIN_FILENAME}: {problem}")


def read_stdin_source() -> str:
    """The program on standard input. Only the first call reads it."""
    if _text is None:
        from .tokens import BYTE_ORDER_MARK

        remember_stdin_source(
            read_stdin_text()
            .removeprefix(BYTE_ORDER_MARK)
            .replace("\r\n", "\n")
            .replace("\r", "\n")
        )
    assert _text is not None
    return _text


def remember_stdin_source(text: str) -> None:
    """Keep the program that ``<stdin>`` stands for, to show its lines in reports."""
    global _text
    _text = text


def stdin_source_lines() -> list[str]:
    return (_text or "").split("\n")
