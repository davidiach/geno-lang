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

import re
from collections.abc import Iterator
from typing import Any

from .ast_nodes import (
    ASTNode,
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
    Program,
    ReturnStatement,
    Statement,
    StringLiteral,
    TestBlock,
    TupleDestructureStatement,
    TypeAnnotation,
    VariablePattern,
    VarStatement,
    _public_ast_field_names,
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
_PRIMITIVE_TYPES: frozenset[type] = frozenset(
    {str, int, float, bool, bytes, type(None), SourceLocation}
)
_LINE_SCAN_RE = re.compile(r'"""|"|/\*|//')
_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _walk_body(body: list[Any]) -> Iterator[Any]:
    """Every AST node under ``body``, skipping examples and type annotations."""
    stack: list[Any] = list(reversed(body))
    get_fields = _public_ast_field_names
    prims = _PRIMITIVE_TYPES
    while stack:
        current = stack.pop()
        ctype = type(current)
        if ctype in prims:
            continue
        if ctype is list or ctype is tuple:
            stack.extend(reversed(current))
            continue
        if ctype is dict:
            stack.extend(reversed(tuple(current.values())))
            continue
        if ctype is ExampleClause or isinstance(current, TypeAnnotation):
            continue
        if isinstance(current, ASTNode):
            yield current
        field_names = get_fields(ctype)
        if field_names:
            for name in reversed(field_names):
                val = getattr(current, name)
                if type(val) not in prims:
                    stack.append(val)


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


def _record_searched_call(node: FunctionCall, searched: set[int]) -> None:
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
        return
    for arg in node.arguments:
        if type(arg.value) is StringLiteral:
            searched.add(id(arg.value))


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
    if source is not None and "{" not in source:
        return []
    lines: list[str] | None = None
    diagnostics: list[Diagnostic] = []
    for params, body in _function_bodies(program):
        names = {param.name for param in params}
        searched: set[int] = set()
        candidates: list[StringLiteral] = []
        for node in _walk_body(body):
            ntype = type(node)
            if ntype is StringLiteral:
                val = node.value
                if "{" in val and "\n" not in val and node.location is not None:
                    candidates.append(node)
            elif ntype is LetStatement or ntype is VarStatement:
                names.add(node.name)
            elif ntype is FunctionCall:
                _record_searched_call(node, searched)
            elif ntype is VariablePattern:
                names.add(node.name)
            elif ntype is ForStatement:
                names.add(node.variable)
            elif ntype is TupleDestructureStatement:
                names.update(node.names)
            elif ntype is LambdaExpr:
                names.update(param.name for param in node.params)
        if not candidates or not names:
            continue
        for node in candidates:
            if id(node) in searched:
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
            if lines is None and source is not None:
                lines = source.split("\n")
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
    if "//" not in source:
        return []
    lines = source.split("\n")
    candidates: list[tuple[int, int, str]] = []
    trimmed_ends: dict[int, int] = {}
    in_block = False
    in_triple = False
    scan_search = _LINE_SCAN_RE.search
    for idx, line in enumerate(lines):
        line_len = len(line)
        code_end = line_len
        if in_block or in_triple or '"' in line or "/" in line:
            index = 0
            while index < line_len:
                if in_block:
                    close = line.find("*/", index)
                    if close == -1:
                        break
                    in_block = False
                    index = close + 2
                    continue
                if in_triple:
                    close = line.find('"""', index)
                    if close == -1:
                        break
                    in_triple = False
                    index = close + 3
                    continue
                found = scan_search(line, index)
                if found is None:
                    break
                tok = found.group(0)
                pos = found.start()
                if tok == '"""':
                    in_triple = True
                    index = pos + 3
                elif tok == '"':
                    index = string_literal_end(line, pos)
                elif tok == "/*":
                    in_block = True
                    index = pos + 2
                else:
                    code_end = pos
                    break
        if code_end == line_len:
            continue
        trimmed_ends[idx] = code_end
        code = line[:code_end]
        comment = line[code_end + 2 :]
        last = _LAST_OPERAND.search(code)
        if last is None:
            continue
        stripped_code = code.strip()
        if not stripped_code:
            continue
        operand = last.group(1)
        if operand in KEYWORDS or stripped_code.startswith(("end ", "else")):
            continue
        if not _DIVISOR.match(comment):
            continue
        candidates.append((idx + 1, code_end + 1, comment.strip()))

    if not candidates:
        return []

    code_words: set[str] | None = None
    diagnostics: list[Diagnostic] = []
    for number, column, divisor in candidates:
        if _WORD_RE.fullmatch(divisor) is not None:
            if code_words is None:
                code_words = set()
                for idx, line in enumerate(lines):
                    end = trimmed_ends.get(idx)
                    segment = line if end is None else line[:end]
                    if segment:
                        code_words.update(
                            _WORD_RE.findall(
                                _without_strings(segment) if '"' in segment else segment
                            )
                        )
            if divisor not in code_words:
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
    if '"' not in code:
        return code
    out: list[str] = []
    index = 0
    length = len(code)
    while index < length:
        quote = code.find('"', index)
        if quote == -1:
            out.append(code[index:])
            break
        if quote > index:
            out.append(code[index:quote])
        out.append(" ")
        index = string_literal_end(code, quote)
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
    get_fields = _public_ast_field_names
    prims = _PRIMITIVE_TYPES
    for _params, body in _function_bodies(program):
        blocks: list[list[Any]] = [body]
        stack: list[Any] = list(reversed(body))
        while stack:
            current = stack.pop()
            ctype = type(current)
            if ctype in prims:
                continue
            if ctype is list or ctype is tuple:
                stack.extend(reversed(current))
                continue
            if ctype is dict:
                stack.extend(reversed(tuple(current.values())))
                continue
            if ctype is ExampleClause or isinstance(current, TypeAnnotation):
                continue
            field_names = get_fields(ctype)
            if field_names:
                for name in field_names:
                    value = getattr(current, name)
                    if (
                        type(value) is list
                        and value
                        and isinstance(value[0], Statement)
                    ):
                        if all(isinstance(entry, Statement) for entry in value):
                            blocks.append(value)
                for name in reversed(field_names):
                    value = getattr(current, name)
                    if type(value) not in prims:
                        stack.append(value)
        for block in blocks:
            if len(block) < 2:
                continue
            block_id = id(block)
            if block_id in seen:
                continue
            seen.add(block_id)
            for index in range(len(block) - 1):
                word = _TERMINATORS.get(type(block[index]))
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
