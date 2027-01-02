"""Reading Geno source files, and rewriting them in place.

A file may start with a UTF-8 byte order mark. Reading drops it, so that it
shifts no location, and a rewrite keeps it, as it keeps the line endings.
"""

from __future__ import annotations

import codecs
from pathlib import Path

from .project_graph import ProjectResolutionError


class SourceDecodeError(ProjectResolutionError, UnicodeError):
    """A source file is not UTF-8; the message names the file."""


# The codec to read Geno source with.
SOURCE_ENCODING = "utf-8-sig"


def read_source(path: Path) -> str:
    """The text of the source file at *path*."""
    try:
        return path.read_text(encoding=SOURCE_ENCODING)
    except UnicodeDecodeError as exc:
        raise SourceDecodeError(f"cannot read {path}: {exc}") from exc


def rewrite_source(path: Path, text: str) -> None:
    """Replace the text of the source file at *path*, keeping its line endings.

    A file that mixes line endings gets the one most of its lines have.
    """
    with path.open("rb") as handle:
        original = handle.read()
    crlf = original.count(b"\r\n") * 2 > original.count(b"\n")
    encoding = SOURCE_ENCODING if original.startswith(codecs.BOM_UTF8) else "utf-8"
    with path.open("w", encoding=encoding, newline="\r\n" if crlf else "\n") as output:
        output.write(text)
