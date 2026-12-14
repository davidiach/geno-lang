"""Warnings for code that checks but likely does not say what was meant.

Both habits come from other languages and are accepted silently, so a
program can pass ``geno check`` and its examples can fail without a word
about why:

- **W301**: a plain string that reads like an f-string, ``"Hello {name}"``
  where ``name`` is a binding of the function. Without the ``f`` prefix the
  braces are printed as written.
- **W302**: Python's floor division ``total // count``. ``//`` starts a
  comment in Geno, so the line computes ``total`` and ignores the rest.
- **W303**: a statement after ``return``, ``break`` or ``continue`` in the
  same block, which never runs.

The warnings are reported once a program passes the type checker, as W300
is, and only for a project's own modules.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterator
from typing import Any

from .ast_nodes import (
    BreakStatement,
    ContinueStatement,
    ExampleClause,
    FieldAccess,
    ForStatement,
    FunctionCall,
    FunctionDef,
    Identifier,
    ImplDef,
    LambdaExpr,
    LetStatement,
    Parameter,
    PatternDestructureStatement,
    Program,
    ReturnStatement,
    Statement,
    StringLiteral,
    TestBlock,
    TupleDestructureStatement,
    VariablePattern,
    VarStatement,
)
from .diagnostics import (
    Diagnostic,
    ErrorCode,
    Fix,
    Severity,
    TextEdit,
    insert_fix,
    replace_fix,
)
from .lexer import string_literal_end
from .tokens import KEYWORDS, SourceLocation

# `{name}`, `{name.field}` or `{name.method()}`: what an f-string interpolates
# most often. Braces holding anything else (`{}`, `{2}`, JSON) or doubled
# (`{{name}}`) never warn.
_INTERPOLATION = re.compile(
    r"(?<!\{)\{([a-z_][A-Za-z0-9_]*)(?:\.[a-z_][A-Za-z0-9_]*(?:\(\))?)*\}(?!\})"
)


def _children(node: Any) -> Iterator[Any]:
    from .var_shadowing import _field_values, _flatten

    for value in _field_values(node):
        yield from _flatten(value)


def _walk(node: Any) -> Iterator[Any]:
    """Every AST node under ``node``, ``node`` included, skipping examples."""
    stack = [node]
    while stack:
        current = stack.pop()
        if isinstance(current, ExampleClause):
            continue
        yield current
        stack.extend(_children(current))


def _bound_names(params: list[Parameter], body: list[Any]) -> set[str]:
    """The names a function body can refer to that it binds itself."""
    names = {param.name for param in params}
    for statement in body:
        for node in _walk(statement):
            if isinstance(node, (LetStatement, VarStatement)):
                names.add(node.name)
            elif isinstance(node, ForStatement):
                names.add(node.variable)
            elif isinstance(node, TupleDestructureStatement):
                names.update(node.names)
            elif isinstance(node, VariablePattern):
                names.add(node.name)
            elif isinstance(node, LambdaExpr):
                names.update(param.name for param in node.params)
            elif isinstance(node, PatternDestructureStatement):
                for inner in _walk(node.pattern):
                    if isinstance(inner, VariablePattern):
                        names.add(inner.name)
    return names


# Calls that search for or replace text: `template.replace("{name}", name)`
# fills a template, so its literal braces are meant.
_TEXT_SEARCH_CALLS = frozenset(
    {
        "replace",
        "replace_all",
        "replace_first",
        "contains",
        "starts_with",
        "ends_with",
        "split",
        "index_of",
        "last_index_of",
        "find",
        "count",
        "strip_prefix",
        "strip_suffix",
        "remove_prefix",
        "remove_suffix",
    }
)


def _searched_literals(body: list[Any]) -> set[int]:
    """The ids of string literals passed to a text-search call in ``body``."""
    searched: set[int] = set()
    for statement in body:
        for node in _walk(statement):
            if not isinstance(node, FunctionCall):
                continue
            callee = node.function
            name = node._method_call or (
                callee.field_name
                if isinstance(callee, FieldAccess)
                else callee.name
                if isinstance(callee, Identifier)
                else None
            )
            if name is not None and name.startswith("string_"):
                name = name.removeprefix("string_")
            if name not in _TEXT_SEARCH_CALLS:
                continue
            for arg in node.arguments:
                if isinstance(arg.value, StringLiteral):
                    searched.add(id(arg.value))
    return searched


def _function_bodies(program: Program) -> Iterator[tuple[list[Parameter], list[Any]]]:
    for defn in program.definitions:
        if isinstance(defn, FunctionDef):
            yield defn.params, defn.body
        elif isinstance(defn, ImplDef):
            for method in defn.methods:
                yield method.params, method.body
        elif isinstance(defn, TestBlock):
            yield [], defn.body


def find_missing_fstring_prefixes(
    program: Program, source: str | None = None
) -> list[Diagnostic]:
    """W301: plain strings that interpolate a binding of their function."""
    lines = source.split("\n") if source is not None else None
    diagnostics: list[Diagnostic] = []
    for params, body in _function_bodies(program):
        names = _bound_names(params, body)
        if not names:
            continue
        searched = _searched_literals(body)
        for statement in body:
            for node in _walk(statement):
                if not isinstance(node, StringLiteral) or node.location is None:
                    continue
                if id(node) in searched:
                    continue
                if "\n" in node.value:
                    continue
                match = next(
                    (
                        found
                        for found in _INTERPOLATION.finditer(node.value)
                        if found.group(1) in names
                    ),
                    None,
                )
                if match is None:
                    continue
                diagnostics.append(
                    Diagnostic(
                        code=ErrorCode.WARN_STRING_NOT_FSTRING,
                        message=(
                            f"This string is not an f-string, so '{match.group(0)}' "
                            "is kept as written. To insert the value, put f before "
                            'the quote: f"..."'
                        ),
                        severity=Severity.WARNING,
                        location=node.location,
                        fixes=_fstring_fix(node, lines),
                    )
                )
    return diagnostics


def _fstring_fix(node: StringLiteral, lines: list[str] | None) -> tuple[Fix, ...]:
    """Insert ``f`` before the quote; drop the ``$`` of a ``${name}`` too.

    A JavaScript template written in double quotes (``"Hi ${name}"``) would
    print the ``$`` once it is an f-string, so each ``${`` loses its ``$``.
    Without the source text, a string holding ``${`` gets no fix.
    """
    location = node.location
    if "${" not in node.value:
        return (insert_fix("Make it an f-string", [(location, "f")]),)
    if lines is None or not 0 < location.line <= len(lines):
        return ()
    line = lines[location.line - 1]
    start = location.column - 1
    if start >= len(line) or line[start] != '"':
        return ()
    end = string_literal_end(line, start)
    edits = [
        TextEdit(location.line, location.column, location.line, location.column, "f")
    ]
    index = line.find("${", start, end)
    while index != -1:
        column = index + 1
        edits.append(TextEdit(location.line, column, location.line, column + 1, ""))
        index = line.find("${", index + 2, end)
    return (Fix("Make it an f-string", tuple(edits)),)


# A comment that reads as the right operand of a division: a number, or a
# name, a call or a parenthesized expression, with more operators after it.
_OPERAND = r"(?:\d[\d_]*(?:\.\d+)?|[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*(?:\([^()]*\))?|\([^()]*\))"
# Operators need spaces around them, so `// 1-based` stays a comment.
_DIVISOR = re.compile(rf"^ ?{_OPERAND}(?:\s+[-+*/%]\s+{_OPERAND})*\s*$")
_LAST_OPERAND = re.compile(r"([A-Za-z_][A-Za-z0-9_]*|\d[\d_.]*|[)\]])\s*$")


def find_division_comments(source: str, filename: str) -> list[Diagnostic]:
    """W302: ``a // b`` written for division, which Geno reads as ``a``.

    A ``//`` warns when the code before it on the line ends with an operand
    and the comment after it is only a divisor: a number (``// 2``), an
    expression (``// (n + 1)``), or a name the file uses as code elsewhere
    (``// count``). A comment in words (``// seconds``, ``// the count``) is
    left alone.
    """
    lines = source.split("\n")
    candidates: list[tuple[int, int, str]] = []
    code_words: set[str] = set()
    in_block = False
    in_triple = False
    for number, line in enumerate(lines, start=1):
        index = 0
        code_end = len(line)
        while index < len(line):
            if in_block:
                close = line.find("*/", index)
                if close == -1:
                    index = len(line)
                    break
                in_block = False
                index = close + 2
                continue
            if in_triple:
                close = line.find('"""', index)
                if close == -1:
                    index = len(line)
                    break
                in_triple = False
                index = close + 3
                continue
            if line.startswith('"""', index):
                in_triple = True
                index += 3
                continue
            char = line[index]
            if char == '"':
                index = string_literal_end(line, index)
                continue
            if line.startswith("/*", index):
                in_block = True
                index += 2
                continue
            if line.startswith("//", index):
                code_end = index
                break
            index += 1
        code = line[:code_end]
        code_words.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", _without_strings(code)))
        if code_end == len(line):
            continue
        comment = line[code_end + 2 :]
        last = _LAST_OPERAND.search(code)
        if last is None or not code.strip():
            continue
        operand = last.group(1)
        if operand in KEYWORDS or code.strip().startswith(("end ", "else")):
            continue
        if not _DIVISOR.match(comment):
            continue
        candidates.append((number, code_end + 1, comment.strip()))

    diagnostics: list[Diagnostic] = []
    for number, column, divisor in candidates:
        is_name = re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", divisor) is not None
        if is_name and divisor not in code_words:
            continue
        location = SourceLocation(number, column, filename)
        diagnostics.append(
            Diagnostic(
                code=ErrorCode.WARN_DIVISION_COMMENT,
                message=(
                    f"'//' starts a comment in Geno, so '// {divisor}' is ignored. "
                    f"To divide, write '/': Int / Int rounds toward zero"
                ),
                severity=Severity.WARNING,
                location=location,
                fixes=(replace_fix(location, "//", "/", "Divide with '/'"),),
            )
        )
    return diagnostics


def _without_strings(code: str) -> str:
    """``code`` with its string literals blanked out."""
    out: list[str] = []
    index = 0
    while index < len(code):
        if code[index] == '"':
            end = string_literal_end(code, index)
            out.append(" ")
            index = end
            continue
        out.append(code[index])
        index += 1
    return "".join(out)


_TERMINATORS: dict[type, str] = {
    ReturnStatement: "return",
    BreakStatement: "break",
    ContinueStatement: "continue",
}


def find_unreachable_statements(program: Program) -> list[Diagnostic]:
    """W303: a statement after ``return``, ``break`` or ``continue`` in its block."""
    diagnostics: list[Diagnostic] = []
    seen: set[int] = set()
    for _params, body in _function_bodies(program):
        blocks: list[list[Any]] = [body]
        for statement in body:
            for node in _walk(statement):
                if not dataclasses.is_dataclass(node):
                    continue
                for item in dataclasses.fields(node):
                    value = getattr(node, item.name, None)
                    if (
                        isinstance(value, list)
                        and value
                        and all(isinstance(entry, Statement) for entry in value)
                    ):
                        blocks.append(value)
        for block in blocks:
            if id(block) in seen:
                continue
            seen.add(id(block))
            for index, statement in enumerate(block[:-1]):
                word = _TERMINATORS.get(type(statement))
                if word is None:
                    continue
                following = block[index + 1]
                if following.location is not None:
                    diagnostics.append(
                        Diagnostic(
                            code=ErrorCode.WARN_UNREACHABLE,
                            message=(
                                f"This statement never runs: it follows a '{word}' "
                                "in the same block"
                            ),
                            severity=Severity.WARNING,
                            location=following.location,
                        )
                    )
                break
    return diagnostics


def source_lint_warnings(program: Program, source: str | None) -> list[Diagnostic]:
    """W301, W303 and, when the source text is known, W302 for one module."""
    found = find_missing_fstring_prefixes(program, source)
    found.extend(find_unreachable_statements(program))
    if source is not None:
        filename = program.location.filename if program.location else "<unknown>"
        found.extend(find_division_comments(source, filename))
    return found
