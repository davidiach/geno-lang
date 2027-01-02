"""
Changes to geno.toml that keep the rest of its text
===================================================

``geno add`` and ``geno remove`` change the text of one dependency. Comments,
order and spacing elsewhere are the author's and stay as they are.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass

from .manifest import (
    Dependency,
    _serialize_toml_key,
    _serialize_toml_value,
    tomllib,
)

_BARE_KEY_RE = re.compile(r"[A-Za-z0-9_-]+")
# Comments right below an entry that no table header follows.
_OWN_COMMENTS_RE = re.compile(r"(?:[ \t]*#[^\n]*(?:\n|\Z))+(?=\s*\n|\Z)")
_BLANK_LINES_RE = re.compile(r"\A(?:[ \t]*\r?\n)*")
_QUOTES = ('"""', "'''", '"', "'")


@dataclass
class _Key:
    """A dotted key: its parts, its span and where its last part starts."""

    parts: tuple[str, ...]
    start: int
    end: int
    last: int


@dataclass
class _Statement:
    """A table header or a ``key = value``, with the lines it takes."""

    path: tuple[str, ...]  # from the root of the document
    key: _Key
    line_start: int
    line_end: int  # after the line's newline
    value: tuple[int, int] | None  # None for a header


def _skip_string(text: str, start: int) -> int:
    """The end of the TOML string that opens at *start*."""
    quote = next(quote for quote in _QUOTES if text.startswith(quote, start))
    position = start + len(quote)
    while not text.startswith(quote, position):
        position += 2 if quote[0] == '"' and text[position] == "\\" else 1
    position += len(quote)
    # A multi-line string may end in up to two quotes of its own.
    while len(quote) == 3 and text.startswith(quote[0], position):
        position += 1
    return position


def _skip_blank(text: str, position: int) -> int:
    while position < len(text) and text[position] in " \t":
        position += 1
    return position


def _line_end(text: str, position: int) -> int:
    newline = text.find("\n", position)
    return len(text) if newline < 0 else newline + 1


def _read_key(text: str, position: int) -> _Key:
    parts: list[str] = []
    start = position
    while True:
        last = position
        if text[position] in "\"'":
            position = _skip_string(text, position)
            parts.append(tomllib.loads(f"k = {text[last:position]}")["k"])
        else:
            bare = _BARE_KEY_RE.match(text, position)
            if bare is None:
                raise ValueError(f"no TOML key at character {position}")
            position = bare.end()
            parts.append(bare[0])
        end = position
        position = _skip_blank(text, position)
        if not text.startswith(".", position):
            return _Key(tuple(parts), start, end, last)
        position = _skip_blank(text, position + 1)


def _value_end(text: str, position: int) -> int:
    """The end of the value at *position*, without what follows it."""
    depth = 0
    end = position
    while position < len(text):
        char = text[position]
        if char in "\"'":
            position = end = _skip_string(text, position)
            continue
        if char == "\n" and not depth:
            break
        if char == "#":
            if not depth:
                break
            position = _line_end(text, position)
            continue
        depth += (char in "[{") - (char in "]}")
        position += 1
        if not char.isspace():
            end = position
    return end


def _statements(text: str) -> list[_Statement]:
    """The headers and entries of *text*, which is valid TOML."""
    found: list[_Statement] = []
    table: tuple[str, ...] = ()
    position = 0
    while position < len(text):
        line_start = position
        position = _skip_blank(text, position)
        if position == len(text) or text[position] in "#\r\n":
            position = _line_end(text, position)
            continue
        value = None
        if text[position] == "[":
            while text[position] == "[":
                position += 1
            key = _read_key(text, _skip_blank(text, position))
            path = table = key.parts
            position = key.end
        else:
            key = _read_key(text, position)
            path = table + key.parts
            start = _skip_blank(text, text.index("=", key.end) + 1)
            position = _value_end(text, start)
            value = (start, position)
        position = _line_end(text, position)
        found.append(_Statement(path, key, line_start, position, value))
    return found


def _dependency_fields(dep: Dependency) -> dict[str, str]:
    fields = {"git": dep.git}
    if dep.tag:
        fields["tag"] = dep.tag
    if dep.branch != "main":
        fields["branch"] = dep.branch
    return fields


def _replace(text: str, edits: list[tuple[int, int, str]]) -> str:
    """Replace each (start, end) of *text*, which do not overlap."""
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def _with_dependency(text: str, dep: Dependency) -> str:
    fields = _dependency_fields(dep)
    newline = "\r\n" if "\r\n" in text[: _line_end(text, 0)] else "\n"
    statements = _statements(text)
    entries = [
        item
        for item in statements
        if item.value is not None and item.path[:1] == ("dependencies",)
    ]
    own = [item for item in entries if item.path[:2] == ("dependencies", dep.name)]

    def line(key: _Key, last_part: str, value: str) -> str:
        """A line that looks like the one of *key*, with another last part."""
        indent = text[text.rfind("\n", 0, key.start) + 1 : key.start]
        return f"{indent}{text[key.start : key.last]}{last_part} = {value}{newline}"

    def insert(position: int, new: str) -> tuple[int, int, str]:
        """Insert the lines *new* at *position*, where a line ends."""
        if not text.endswith("\n", 0, position):
            new = newline + new.removesuffix(newline)
        return position, position, new

    for item in own:
        if len(item.path) == 2 and item.value is not None:
            return _replace(text, [(*item.value, _serialize_toml_value(fields))])
    if own:
        edits = []
        present = {item.path[2]: item for item in own}
        for name, item in present.items():
            if name not in fields:
                edits.append((item.line_start, item.line_end, ""))
            elif item.value is not None:
                old = text[slice(*item.value)]
                if tomllib.loads(f"v = {old}")["v"] != fields[name]:
                    edits.append((*item.value, _serialize_toml_value(fields[name])))
        added = "".join(
            line(present["git"].key, name, _serialize_toml_value(value))
            for name, value in fields.items()
            if name not in present
        )
        if added:
            edits.append(insert(present["git"].line_end, added))
        return _replace(text, edits)

    table = "".join(
        f"{name} = {_serialize_toml_value(value)}{newline}"
        for name, value in fields.items()
    )
    table = f"[dependencies.{_serialize_toml_key(dep.name)}]{newline}{table}"
    # Beside the other dependencies, in the form the last of them has.
    if entries and len(entries[-1].path) == 2:
        new = line(
            entries[-1].key,
            _serialize_toml_key(dep.name),
            _serialize_toml_value(fields),
        )
        return _replace(text, [insert(entries[-1].line_end, new)])
    if entries and len(entries[-1].path) > len(entries[-1].key.parts):
        end = entries[-1].line_end
        comments = _OWN_COMMENTS_RE.match(text, end)
        end = comments.end() if comments else end
        return _replace(text, [insert(end, newline + table)])
    if text and not text.endswith("\n"):
        text += newline
    return text + (newline + table if text.strip() else table)


def _without_dependency(text: str, name: str) -> str:
    own = [
        item for item in _statements(text) if item.path[:2] == ("dependencies", name)
    ]
    header = next((item for item in own if item.value is None), None)
    if header is None:
        return _replace(text, [(item.line_start, item.line_end, "") for item in own])
    # The table, with its comments up to the last entry and the blank lines
    # after it. A comment below that usually heads the next table.
    before, rest = text[: header.line_start], text[own[-1].line_end :]
    rest = _BLANK_LINES_RE.sub("", rest, count=1)
    if not rest and before.strip():
        before = before[: _line_end(before, len(before.rstrip()))]
    return before + rest


def _edit(text: str, name: str, dep: Dependency | None) -> str:
    """Change dependency *name* in *text* to *dep*, or remove it for ``None``.

    The result is read again: everything but this dependency must be what it
    was, or the text has a form that is left for its author to change."""
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    text = text.removeprefix(bom)
    intended = copy.deepcopy(tomllib.loads(text))
    dependencies = intended.setdefault("dependencies", {})
    try:
        if dep is not None:
            dependencies[name] = _dependency_fields(dep)
            edited = _with_dependency(text, dep)
        else:
            dependencies.pop(name)
            edited = _without_dependency(text, name)
        result = tomllib.loads(edited)
        result.setdefault("dependencies", {})
        as_intended = result == intended
    except (ValueError, IndexError):
        as_intended = False
    if not as_intended:
        raise ValueError(_by_hand_message(name, dep))
    return bom + edited


def _by_hand_message(name: str, dep: Dependency | None) -> str:
    change = (
        f"remove '{name}' from the dependencies"
        if dep is None
        else f"declare '{name}' as {_serialize_toml_value(_dependency_fields(dep))}"
    )
    return (
        "geno.toml writes its dependencies in a form that Geno cannot change "
        f"without touching the rest of the file. To finish, {change} in "
        "geno.toml and run 'geno install'"
    )


def set_dependency(text: str, dep: Dependency) -> str:
    """The text of geno.toml with *dep* added, or changed if it is there."""
    return _edit(text, dep.name, dep)


def remove_dependency(text: str, name: str) -> str:
    """The text of geno.toml without the dependency *name*, which it declares."""
    return _edit(text, name, None)
