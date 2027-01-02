"""Walks over nested values that need no more host stack than a flat one does.

geno/_runtime_support.py holds the compiled Python copies.
"""

from __future__ import annotations

from typing import Any


def unwind(walk: Any) -> Any:
    """Run *walk*, a generator that yields a generator for each nested value.

    The ``yield`` gives what the nested generator returns. The generators that
    wait are kept in a list, so the walk of a linked value a hundred thousand
    nodes deep needs no more host stack than that of a flat one.
    """
    waiting: list[Any] = []
    result: Any = None
    while True:
        try:
            nested = walk.send(result)
        except StopIteration as done:
            result = done.value
            if not waiting:
                return result
            walk = waiting.pop()
        else:
            waiting.append(walk)
            walk, result = nested, None


def _nested_list(depth: int) -> list[Any]:
    nested: list[Any] = []
    for _ in range(depth):
        nested = [nested]
    return nested


_STACK_PROBE = _nested_list(200)


def need_stack() -> None:
    """Raise ``RecursionError`` with fewer than 200 host calls left.

    Called where the limit was met, so that a caller further out goes on
    instead. Close to its limit CPython 3.13 keeps every object that is
    dropped until the stack unwinds, which for a long walk is all its memory.
    """
    repr(_STACK_PROBE)
