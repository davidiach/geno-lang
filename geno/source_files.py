"""Reading Geno source files, and rewriting them in place."""

from __future__ import annotations

from pathlib import Path

from .project_graph import ProjectResolutionError


class SourceDecodeError(ProjectResolutionError, UnicodeError):
    """A source file is not UTF-8; the message names the file."""


def read_source(path: Path) -> str:
    """The text of the source file at *path*."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise SourceDecodeError(f"cannot read {path}: {exc}") from exc


def rewrite_source(path: Path, text: str) -> None:
    """Replace the text of the source file at *path*, keeping its line endings.

    A file that mixes line endings gets the one most of its lines have.
    """
    with path.open("rb") as handle:
        original = handle.read()
    crlf = original.count(b"\r\n") * 2 > original.count(b"\n")
    with path.open("w", encoding="utf-8", newline="\r\n" if crlf else "\n") as output:
        output.write(text)
