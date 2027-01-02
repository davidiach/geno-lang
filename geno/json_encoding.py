"""Exact JSON integers without changing Python's global decimal safety limit."""

from __future__ import annotations

import json
import math
from typing import Any, Callable, Iterator, cast

from .nested_walk import unwind


def int_to_decimal(value: int) -> str:
    """Render an already resource-checked integer in small decimal chunks.

    Callers own size limits: the interpreter checks integer bits, and the
    hosted encoder checks its response budget before invoking this helper.
    No conversion here exceeds Python's minimum configurable digit limit.
    """
    if value.bit_length() < 2_000:
        return int.__repr__(value)
    negative = value < 0
    magnitude = -value if negative else value
    chunks: list[int] = []
    while magnitude:
        magnitude, remainder = divmod(magnitude, 1_000_000_000)
        chunks.append(remainder)
    return (
        ("-" if negative else "")
        + str(chunks[-1])
        + "".join(f"{chunk:09d}" for chunk in reversed(chunks[:-1]))
    )


def safe_repr(value: Any) -> str:
    """Keep Python's existing key/sort representation for large integers too."""
    return cast(str, unwind(_safe_repr(value, set())))


def _safe_repr(value: Any, active: set[int]) -> Any:
    """``safe_repr`` as a walk for ``unwind``."""
    if id(value) in active:
        if isinstance(value, list):
            return "[...]"
        return "(...)" if isinstance(value, tuple) else "{...}"
    try:
        return repr(value)
    except (ValueError, RecursionError):
        # Python's decimal ceiling can be reached at any depth of a map key
        # or the JSON-normalized objects used to sort a Geno Set, which can
        # also be nested too deeply for the host.
        if isinstance(value, int):
            return int_to_decimal(value)
        if not isinstance(value, (list, tuple, dict)):
            raise
    active.add(id(value))
    try:
        contents: list[str] = []
        if isinstance(value, dict):
            for key, item in value.items():
                key_text = yield _safe_repr(key, active)
                item_text = yield _safe_repr(item, active)
                contents.append(f"{key_text}: {item_text}")
            return "{" + ", ".join(contents) + "}"
        for item in value:
            contents.append((yield _safe_repr(item, active)))
        if isinstance(value, tuple):
            return "(" + ", ".join(contents) + ("," if len(value) == 1 else "") + ")"
        return "[" + ", ".join(contents) + "]"
    finally:
        active.remove(id(value))


class GenoJSONEncoder(json.JSONEncoder):
    """Use the standard JSON traversal with a local integer renderer.

    The server previously owned this implementation. Sharing it keeps CLI and
    hosted numeric tokens identical without loosening process-global limits.
    """

    _intstr = staticmethod(int_to_decimal)

    def iterencode(self, value: Any, _one_shot: bool = False) -> Iterator[str]:
        markers: dict[int, Any] | None = {} if self.check_circular else None
        string_encoder = (
            json.encoder.encode_basestring_ascii
            if self.ensure_ascii
            else json.encoder.encode_basestring
        )

        def float_text(number: float) -> str:
            if math.isfinite(number):
                return float.__repr__(number)
            if not self.allow_nan:
                raise ValueError(
                    "Out of range float values are not JSON compliant: " + repr(number)
                )
            if math.isnan(number):
                return "NaN"
            return "Infinity" if number > 0 else "-Infinity"

        # Python 3.13 moved this normalization out of _make_iterencode.
        # Passing its normalized form also preserves earlier Python behavior.
        indent = self.indent
        if indent is not None and not isinstance(indent, str):
            indent = " " * indent
        make_iterencode = json.encoder.__dict__["_make_iterencode"]
        iterator = make_iterencode(
            markers,
            self.default,
            string_encoder,
            indent,
            float_text,
            self.key_separator,
            self.item_separator,
            self.sort_keys,
            self.skipkeys,
            _one_shot,
            _intstr=self._intstr,
        )
        return cast(Iterator[str], iterator(value, 0))


def write_json(
    value: Any,
    write: Callable[[str], None],
    *,
    indent: int | None = None,
    ensure_ascii: bool = True,
) -> None:
    """Pass *write* the pieces of *value* as JSON, with no limit to the nesting.

    The json module recurses in the host. This is for the rare value nested
    too deeply for it, and writes what ``GenoJSONEncoder`` would.
    """
    encode = json.JSONEncoder(ensure_ascii=ensure_ascii, allow_nan=False).encode

    def write_leaf(leaf: Any) -> None:
        write(int_to_decimal(leaf) if type(leaf) is int else encode(leaf))

    if isinstance(value, (list, tuple, dict)):
        unit = None if indent is None else " " * indent
        unwind(_write_json_container(value, unit, 0, write, write_leaf))
    else:
        write_leaf(value)


def _write_json_container(
    value: Any, indent: str | None, level: int, write: Any, write_leaf: Any
) -> Any:
    is_object = isinstance(value, dict)
    if not value:
        write("{}" if is_object else "[]")
        return
    write("{" if is_object else "[")
    inner = "" if indent is None else "\n" + indent * (level + 1)
    separator = inner
    for item in value.items() if is_object else value:
        if separator:
            write(separator)
        separator = "," + inner
        if is_object:
            key, item = item
            # A key that is not a str is written as the json module writes it.
            if isinstance(key, str):
                write_leaf(key)
            else:
                write('"')
                write_leaf(key)
                write('"')
            write(":" if indent is None else ": ")
        if isinstance(item, (list, tuple, dict)):
            yield _write_json_container(item, indent, level + 1, write, write_leaf)
        else:
            write_leaf(item)
    if indent is not None:
        write("\n" + indent * level)
    write("}" if is_object else "]")
