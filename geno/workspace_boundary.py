"""Limit project discovery for integrations serving a specific workspace."""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_ROOT: ContextVar[Path | None] = ContextVar("workspace_root", default=None)


@contextmanager
def project_workspace(root: Path) -> Iterator[None]:
    """Apply a canonical workspace root for the current tool invocation."""
    token = _ROOT.set(root.resolve())
    try:
        yield
    finally:
        _ROOT.reset(token)


def project_ancestors(start: Path) -> Iterator[Path]:
    """Walk up to the active workspace, or to the filesystem root by default."""
    boundary = _ROOT.get()
    for parent in (start, *start.parents):
        if boundary is not None and not parent.resolve().is_relative_to(boundary):
            break
        yield parent
