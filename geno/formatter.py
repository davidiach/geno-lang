"""
Line-based auto-formatter for Geno source files.

Uses keyword-based indentation tracking rather than AST parsing,
so comments and blank lines are preserved.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, fields, is_dataclass
from itertools import pairwise

from .lexer import Lexer, LexerError, string_literal_end
from .tokens import BYTE_ORDER_MARK, KEYWORDS, SourceLocation, TokenType


class FormatError(ValueError):
    """Raised when formatting would change what the program means."""


def format_source(source: str) -> str:
    """Format Geno source code. Returns the formatted string.

    Raises:
        FormatError: if ``source`` parses but the formatted text would not
            parse to the same program.  Formatting only changes whitespace,
            so this guard catches indentation-sensitive constructs the
            formatter misjudged instead of writing a broken file (#131).
    """
    if source.startswith(BYTE_ORDER_MARK):
        return BYTE_ORDER_MARK + format_source(source.removeprefix(BYTE_ORDER_MARK))
    formatted = _format_source_text(source)
    if formatted == source or _same_program(source, formatted):
        return formatted
    # Spacing is normalized from the lexer's tokens; should that ever misread
    # a line, indentation alone is still worth applying.
    indented = _format_source_text(source, normalize_spacing=False)
    if indented == source or _same_program(source, indented):
        return indented
    raise FormatError(
        "formatting would change the meaning of this file; it was left unchanged"
    )


def _same_program(source: str, formatted: str) -> bool:
    """Return whether ``formatted`` parses to the same program as ``source``.

    A ``source`` that does not parse (an editor buffer mid-edit) has nothing
    to compare, so formatting it stays best effort.  Lines starting with
    ``#`` (the security corpus's ``# EXPECT:`` headers) are blanked on both
    sides first, as the corpus runner drops them before running the body.
    """
    from .parser import ParseError, ParseErrors, parse

    unparsable = (LexerError, ParseError, ParseErrors, RecursionError)
    try:
        original = parse(_without_hash_lines(source))
    except unparsable:
        return True
    try:
        reformatted = parse(_without_hash_lines(formatted))
    except unparsable:
        return False
    return _ast_key(original) == _ast_key(reformatted)


def _without_hash_lines(text: str) -> str:
    return "".join(
        "\n" if line.lstrip().startswith("#") else line
        for line in text.splitlines(keepends=True)
    )


def _ast_key(node: object) -> list[object]:
    """Structural key of an AST that ignores source locations.

    The key is the preorder walk, each inner node with its child count, so a
    long operator chain nests neither this function nor the comparison.
    """
    key: list[object] = []
    pending = [node]
    while pending:
        item = pending.pop()
        children: list[object]
        if isinstance(item, SourceLocation):
            key.append(None)
            continue
        if isinstance(item, list | tuple):
            children = list(item)
            key.append(("list", len(children)))
        elif isinstance(item, dict):
            children = list(item.values())
            key.append(("dict", list(item)))
        elif is_dataclass(item) and not isinstance(item, type):
            children = [
                getattr(item, spec.name)
                for spec in fields(item)
                if spec.compare and spec.name != "location"
            ]
            key.append((type(item).__name__, len(children)))
        else:
            key.append(item)
            continue
        pending.extend(reversed(children))
    return key


def _may_wrap_fstring(source: str) -> bool:
    """Whether some f-string's interpolation may continue on the next line."""
    return 'f"' in source and any(
        'f"' in line and line.count("{") != line.count("}")
        for line in source.split("\n")
    )


def _format_source_text(source: str, *, normalize_spacing: bool = True) -> str:
    """Format ``source`` without the parse-preservation guard."""
    if '"""' not in source and not _may_wrap_fstring(source):
        return _format_lines(source, normalize_spacing=normalize_spacing)
    try:
        tokens = Lexer(source).tokenize()
    except LexerError:
        if '"""' not in source:
            return _format_lines(source, normalize_spacing=normalize_spacing)
        # An incomplete literal has no safe closing span. Keep editor buffers
        # unchanged until the lexer can identify their contents unambiguously.
        return source

    line_offsets = [0]
    for line in source.split("\n"):
        line_offsets.append(line_offsets[-1] + len(line) + 1)
    prefix = "__geno_format_literal_"
    while prefix in source:
        prefix += "_"
    literals: list[tuple[str, str]] = []
    parts: list[str] = []
    cursor = 0
    for token in tokens:
        if token.type not in (TokenType.STRING, TokenType.FSTRING):
            continue
        start = line_offsets[token.location.line - 1] + token.location.column - 1
        if token.type is TokenType.FSTRING:
            # An interpolation may span lines; the text after its ``f`` is
            # kept as a whole.
            end = string_literal_end(source, start)
            if "\n" not in source[start:end]:
                continue
        elif source.startswith('"""', start):
            # Triple strings contain raw text: the token value has exactly the
            # source length between the opening and closing three-quote
            # delimiters.
            end = start + len(token.value) + 6
        else:
            continue
        placeholder = f'"{prefix}{len(literals)}__"'
        parts.extend((source[cursor:start], placeholder))
        literals.append((placeholder, source[start:end]))
        cursor = end
    parts.append(source[cursor:])
    formatted = _format_lines("".join(parts), normalize_spacing=normalize_spacing)
    if len(literals) == 1:
        placeholder, literal = literals[0]
        return formatted.replace(placeholder, literal)
    if literals:
        literal_map = dict(literals)
        pattern = re.compile("|".join(re.escape(ph) for ph, _ in literals))
        return pattern.sub(lambda m: literal_map[m.group(0)], formatted)
    return formatted


_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\|>|->|\S")
_SCAN_RE = re.compile(r'"|//|/\*')
_OPEN_BRACKETS = {"(": ")", "[": "]", "{": "}"}
_CLOSE_BRACKETS = {")", "]", "}"}
# Keywords that always open a block closed by ``end <kw>``.
_ALWAYS_OPENS = {"while", "match", "trait", "impl", "test"}
# A line ending in one of these continues on the next line, which is
# indented one step further.
_CONTINUES_LINE = {"=", "+", "-", "*", "/", "%", "<", ">", "&", "^", "|>", "->"}
_CONTINUES_LINE_WORDS = {"and", "or", "not"}
# A line starting with one of these continues the line above. So does ``==``,
# ``!=``, ``not in``, and a ``-`` that is not a sign.
_STARTS_WITH_OPERATOR = {"+", "*", "/", "%", "<", ">", "&", "^", "and", "or", "in"}
# After one of these, an ``if`` or ``match`` is an expression. After ``then``,
# ``else`` or ``->`` it can also be a statement.
_TAKES_OPERAND = (
    (_CONTINUES_LINE - {"->"})
    | _CONTINUES_LINE_WORDS
    | _OPEN_BRACKETS.keys()
    | {",", ":", "return", "in"}
)
# The keyword that ends the condition, subject or loop header of a block.
_ENDS_HEADER = {"if": "then", "while": "do", "for": "do", "match": "with"}
# A frame for the body of a match arm written below its ``| pattern ->``.
_ARM = "arm"
# A frame for a type definition's lines below ``type``; no ``end`` closes it.
_TYPE = "type"
# Frames that end with the block around them.
_IMPLIED_CLOSE = _CLOSE_BRACKETS | {_ARM, _TYPE}


@dataclass(slots=True)
class _Frame:
    """One open block or bracket and the indent its contents use."""

    kind: str
    inner: int
    is_lambda_params: bool = False
    # An ``if`` or ``match`` written where an operand is expected.
    is_operand: bool = False
    # The keyword that ends the block's header, until it was read.
    header_end: str = ""


@dataclass(slots=True)
class _Blocks:
    """The open frames, and what the last token read was."""

    stack: list[_Frame] = field(default_factory=list)
    previous: str = ""
    # The last token closed a lambda's parameters: ``do`` or ``->`` follows,
    # on this line or a later one.
    after_lambda_params: bool = False


@dataclass(slots=True)
class _ScannedLine:
    """One line's code, told apart from its strings and comments."""

    # The stripped line without a trailing comment. Each string is reduced to
    # its quotes and each block comment to spaces, so columns are kept.
    code: str
    starts_in_comment: bool = False
    has_block_comment: bool = False
    ends_in_comment: bool = False


def _format_lines(source: str, *, normalize_spacing: bool = True) -> str:
    """Apply indentation with multiline literal contents protected by the caller.

    Indentation follows the code's tokens: a stack holds every open block
    (``func`` ... ``end func``, ``fn(...) do`` ... ``end fn``, a match
    expression, ...) and every open bracket.  A line is indented one step past
    the line that opened the innermost frame, so match expressions, block
    lambdas and multi-line call arguments keep their structure (#131, #145).
    """
    lines = source.split("\n")
    scanned = _scan_lines(lines)
    token_findall = _TOKEN_RE.findall
    line_tokens = [token_findall(scan.code) if scan.code else [] for scan in scanned]
    next_tokens = _next_line_tokens(line_tokens)
    else_if_lines = _else_if_continuation_lines(lines, scanned, line_tokens)
    result: list[str] = []
    blocks = _Blocks()
    stack = blocks.stack
    comment_shift: int | None = None
    continues = False

    for index, line in enumerate(lines):
        stripped = line.strip()
        scan = scanned[index]
        tokens = line_tokens[index]

        # A run of blank lines, or one at the start of the file, keeps at most
        # one. A comment keeps its own.
        if not stripped:
            if scan.starts_in_comment or (result and result[-1]):
                result.append("")
            continue
        if scan.starts_in_comment and not tokens:
            result.append(_shift_line(line, comment_shift))
            continue

        first_token = tokens[0] if tokens else ""
        if first_token == "export" and len(tokens) > 1:  # noqa: S105
            first_token = tokens[1]
        # A comment is laid out with the code below it.
        lead_tokens = tokens or next_tokens[index]
        leads = first_token or (lead_tokens[0] if lead_tokens else "")
        if (
            stack
            and stack[-1].kind == _TYPE
            and _ends_type_definition(leads, blocks.previous)
        ):
            stack.pop()
        depth = stack[-1].inner if stack else 0
        if leads == "|" and stack and stack[-1].kind == _ARM:
            # The next arm ends the body of the one above.
            depth -= 1
            if tokens:
                stack.pop()

        line_depth = depth
        if index in else_if_lines:
            # ``if`` wrapped onto the line after ``else`` at the same column
            # continues the chain; it must stay level with ``else``.
            line_depth = max(0, depth - 1)
        elif first_token == "end" and stack:  # noqa: S105
            line_depth = _closing_depth(stack, _end_kind(tokens, 0))
        elif first_token in _CLOSE_BRACKETS and stack:
            line_depth = _closing_depth(stack, first_token)
        elif first_token == "else":  # noqa: S105
            line_depth = max(0, depth - 1)
        elif leads in ("|>", ".") and lead_tokens[1:2] != ["."]:
            # Pipelines and method chains continue the line above.
            line_depth = depth + 1
        elif continues and lead_tokens and leads != "|":
            line_depth = depth + 1
        elif _starts_with_operator(lead_tokens, blocks.previous):
            # An open bracket or block header already indents what follows.
            top = stack[-1] if stack else None
            if top is None or not (top.header_end or top.kind in _CLOSE_BRACKETS):
                line_depth = depth + 1

        if scan.starts_in_comment:
            result.append(_shift_line(line, comment_shift))
        else:
            if normalize_spacing and tokens:
                if _normalize_spacing is _DEFAULT_NORMALIZE_SPACING:
                    stripped = _normalize_spacing(
                        stripped,
                        scan=scan,
                        after_operand=_starts_with_operator(tokens, blocks.previous),
                    )
                else:
                    stripped = _normalize_spacing(stripped)
            result.append(_indent(line_depth) + stripped)
            if index + 1 < len(lines) and scanned[index + 1].starts_in_comment:
                comment_shift = _comment_shift(lines, scanned, index, line_depth)

        frames_before = len(stack)
        _apply_line_tokens(
            blocks, tokens, line_depth + 1, skip_first_if=index in else_if_lines
        )
        if not tokens:
            continue
        # A bracket this line left open already indents what follows, as does
        # the ``=`` of a type definition.
        opened_frame = len(stack) > frames_before or (
            bool(stack) and stack[-1].kind == _TYPE and stack[-1].inner > line_depth
        )
        # An arm's pattern may span lines, so this need not be its ``|`` line.
        opens_arm = tokens[-1] == "->" and bool(stack) and stack[-1].kind == "match"
        if opens_arm:
            stack.append(_Frame(_ARM, stack[-1].inner + 1))
        continues = (
            not opens_arm
            and not opened_frame
            and (
                tokens[-1] in _CONTINUES_LINE
                or tokens[-1] in _CONTINUES_LINE_WORDS
                or blocks.after_lambda_params
            )
        )

    # Ensure file ends with a single newline
    text = "\n".join(result)
    if not text or text.isspace():
        return "\n"
    if not text.endswith("\n"):
        text += "\n"
    while text.endswith("\n\n"):
        text = text[:-1]
    return text


_T = TokenType
# Tokens after which ``(`` or ``[`` is a call, an index or type arguments.
_OPERAND_ENDS = {
    _T.IDENTIFIER,
    _T.TYPE_IDENTIFIER,
    _T.INTEGER,
    _T.FLOAT,
    _T.STRING,
    _T.FSTRING,
    _T.TRUE,
    _T.FALSE,
    _T.UNDERSCORE,
    _T.RPAREN,
    _T.RBRACKET,
    _T.RBRACE,
}
_NO_SPACE_BEFORE = {
    _T.RPAREN,
    _T.RBRACKET,
    _T.RBRACE,
    _T.COMMA,
    _T.COLON,
    _T.SEMICOLON,
    _T.DOT,
}
_NO_SPACE_AFTER = {_T.LPAREN, _T.LBRACKET, _T.LBRACE, _T.DOT, _T.AT, _T.TILDE}
_SIGNS = {_T.PLUS, _T.MINUS}
_ELLIPSIS = "..."
_REST_OF_FIELDS = ".."  # ends a named-field pattern: Cfg(port: p, ..)


@dataclass(slots=True)
class _Piece:
    """One token of a line: its type and its exact source text."""

    kind: TokenType | str
    text: str
    start: int
    prefix: bool = False  # a sign, ``?`` hole or ``...`` written before its operand
    tight: bool = False  # the ``:`` of a slice, written without spaces: ``xs[1:3]``


def _normalize_spacing(
    stripped: str, *, scan: _ScannedLine | None = None, after_operand: bool = False
) -> str:
    """Put canonical spaces between the tokens of one stripped source line.

    One space around binary operators and ``->``, after ``,`` and ``:``, none
    inside brackets, before a call's ``(``, after a sign or around a slice's
    ``:``. Token text,
    strings and comments are copied exactly; a line the lexer cannot read on
    its own is left as it is. *after_operand* tells that a leading ``+`` or
    ``-`` is a binary operator whose left operand ends the line above.
    """
    if scan is None:
        scan = _scan_line(stripped)
    if stripped.startswith("#") or scan.has_block_comment:
        return stripped
    code = stripped[: len(scan.code)]
    comment = stripped[len(code) :]
    try:
        tokens = [
            token
            for token in Lexer(code).tokenize()
            if token.type not in (_T.EOF, _T.NEWLINE, _T.COMMENT)
        ]
    except LexerError:
        return stripped
    if not tokens or any(token.location.line != 1 for token in tokens):
        return stripped

    starts = [token.location.column - 1 for token in tokens] + [len(code)]
    for position, token in enumerate(tokens):
        # An f-string's location is its opening quote, after the ``f``.
        if (
            token.type is _T.FSTRING
            and code[starts[position] - 1 : starts[position]] == "f"
        ):
            starts[position] -= 1
    pieces: list[_Piece] = []
    # Open brackets, innermost last; True for the ``[`` of an index or slice.
    open_brackets: list[bool] = []
    for position, token in enumerate(tokens):
        start = starts[position]
        text = code[start : starts[position + 1]].rstrip()
        previous = pieces[-1] if pieces else None
        if (
            token.type is _T.DOT
            and previous is not None
            and previous.kind in (_T.DOT, _REST_OF_FIELDS, _ELLIPSIS)
            and start == previous.start + len(previous.text)
            and len(previous.text) < 3
        ):
            previous.text += text
            if previous.text == _REST_OF_FIELDS:
                previous.kind = _REST_OF_FIELDS
            if previous.text == _ELLIPSIS:
                previous.kind = _ELLIPSIS
                previous.prefix = True
            continue
        operand_before = previous is not None and (
            previous.kind in _OPERAND_ENDS
            or (previous.kind is _T.QUESTION and not previous.prefix)
        )
        prefix = (token.type in _SIGNS or token.type is _T.QUESTION) and (
            not operand_before and not (after_operand and previous is None)
        )
        if token.type in (_T.LPAREN, _T.LBRACKET, _T.LBRACE):
            # `func name[T: Bound]` declares type parameters; its `:` is a
            # bound, spaced like an annotation.
            declares = len(pieces) >= 2 and pieces[-2].kind in (_T.FUNC, _T.TYPE)
            open_brackets.append(
                token.type is _T.LBRACKET and operand_before and not declares
            )
        elif token.type in (_T.RPAREN, _T.RBRACKET, _T.RBRACE) and open_brackets:
            open_brackets.pop()
        tight = token.type is _T.COLON and bool(open_brackets) and open_brackets[-1]
        pieces.append(_Piece(token.type, text, start, prefix, tight))

    is_import_line = pieces[0].kind is _T.IMPORT or (
        len(pieces) >= 2 and pieces[0].kind is _T.EXPORT and pieces[1].kind is _T.IMPORT
    )
    parts = [pieces[0].text]
    for previous, piece in pairwise(pieces):
        parts.append(_space_between(previous, piece, is_import_line=is_import_line))
        parts.append(piece.text)
    line = "".join(parts)
    if comment:
        line += comment if comment[0].isspace() else " " + comment
    return line


def _space_between(
    previous: _Piece, piece: _Piece, *, is_import_line: bool = False
) -> str:
    kind = piece.kind
    if kind in _NO_SPACE_BEFORE and kind is not _ELLIPSIS:
        return ""
    if previous.kind in _NO_SPACE_AFTER or previous.prefix or previous.tight:
        return ""
    if kind is _T.QUESTION and not piece.prefix:
        return ""  # ``f(x)?`` propagates
    if is_import_line and kind is _T.LPAREN and previous.kind is _T.TYPE_IDENTIFIER:
        return " "  # ``import Math (sqrt, abs)``
    if kind in (_T.LPAREN, _T.LBRACKET) and (
        previous.kind in _OPERAND_ENDS
        or previous.kind is _T.FN
        or (previous.kind is _T.QUESTION and not previous.prefix)
    ):
        return ""  # a call, an index or type arguments
    if kind is _T.ASSIGN and previous.kind not in _OPERAND_ENDS:
        return ""  # keep a mistyped ``+=`` in one piece
    return " "


def _scan_line(stripped: str, in_comment: bool = False) -> _ScannedLine:
    """Scan one stripped line, which may start inside a block comment."""
    scan = _ScannedLine(stripped, in_comment, in_comment)
    if not in_comment and '"' not in stripped and "/" not in stripped:
        return scan
    parts: list[str] = []
    position = 0
    comment_body = 0
    while True:
        if in_comment:
            scan.has_block_comment = True
            close = stripped.find("*/", comment_body)
            if close == -1:
                break
            parts.append(" " * (close + 2 - position))
            position = close + 2
            in_comment = False
        match = _SCAN_RE.search(stripped, position)
        start = match.start() if match else len(stripped)
        parts.append(stripped[position:start])
        position = start
        if match is None or match.group() == "//":
            break
        if match.group() == "/*":
            in_comment = True
            comment_body = start + 2
            continue
        position = string_literal_end(stripped, start)
        parts.append('"'.ljust(position - start - 1) + '"')
    scan.code = "".join(parts).rstrip()
    scan.ends_in_comment = in_comment
    return scan


def _scan_lines(lines: list[str]) -> list[_ScannedLine]:
    """Scan every line, carrying block comments from one to the next."""
    scanned: list[_ScannedLine] = []
    in_comment = False
    for line in lines:
        stripped = line.strip()
        if not in_comment and stripped.startswith("#"):
            # Corpus headers such as ``# EXPECT: E502`` are prose, not code.
            scanned.append(_ScannedLine(""))
            continue
        scan = _scan_line(stripped, in_comment)
        scanned.append(scan)
        in_comment = scan.ends_in_comment
    return scanned


def _next_line_tokens(line_tokens: list[list[str]]) -> list[list[str]]:
    """For each line, the tokens of the next line below it that has code."""
    following: list[str] = []
    result = [following] * len(line_tokens)
    for index in range(len(line_tokens) - 1, -1, -1):
        result[index] = following
        following = line_tokens[index] or following
    return result


def _ends_type_definition(token: str, previous: str) -> bool:
    """Whether a line starting with ``token`` ends the type definition above.

    The lines of a type start with ``|``, ``=``, a bracket or a type name. An
    annotation belongs to a variant only when ``previous``, the last token
    above, introduces one.
    """
    if token == "@":  # noqa: S105
        return previous not in ("=", "|")
    return not token or token[0].islower()


def _comment_shift(
    lines: list[str], scanned: list[_ScannedLine], opening: int, depth: int
) -> int | None:
    """Columns to move the later lines of the comment line ``opening`` leaves
    open, so that they follow that line; ``None`` when it does not move.

    They move as one block, and stop at column 0, so text laid out with spaces
    keeps its shape.
    """
    line = lines[opening]
    if line[: len(line) - len(line.lstrip())] == _indent(depth):
        return None
    shift = 4 * depth - _leading_width(line)
    for index in range(opening + 1, len(lines)):
        if not scanned[index].starts_in_comment:
            break
        if lines[index].strip():
            shift = max(shift, -_leading_width(lines[index]))
    return shift


def _leading_width(line: str) -> int:
    return len(line[: len(line) - len(line.lstrip())].expandtabs(4))


def _shift_line(line: str, shift: int | None) -> str:
    """A comment line moved by ``shift`` columns."""
    if shift is None:
        return line.rstrip()
    return " " * (_leading_width(line) + shift) + line.strip()


def _end_kind(tokens: list[str], index: int) -> str:
    """Return the block keyword named after the ``end`` at ``index``."""
    return tokens[index + 1] if index + 1 < len(tokens) else ""


def _closing_depth(stack: list[_Frame], kind: str) -> int:
    """Indent for a line that starts by closing the frame named ``kind``."""
    for frame in reversed(stack):
        if frame.kind == kind:
            return max(0, frame.inner - 1)
    return max(0, stack[-1].inner - 1)


def _apply_line_tokens(
    blocks: _Blocks, tokens: list[str], inner: int, *, skip_first_if: bool
) -> None:
    """Push and pop the frames one line's tokens open and close."""
    stack = blocks.stack
    lead = tokens[1:2] if tokens[:1] == ["export"] else tokens[:1]
    starts_with_impl = lead == ["impl"]
    index = 0
    while index < len(tokens):
        token = tokens[index]
        previous = blocks.previous
        after_lambda_params = blocks.after_lambda_params
        blocks.previous = token
        blocks.after_lambda_params = False
        top = stack[-1] if stack else None
        in_bracket = top is not None and top.kind in _CLOSE_BRACKETS
        if token == "end":  # noqa: S105
            frame = _pop_block(stack, _end_kind(tokens, index))
            if frame is not None and frame.is_operand:
                blocks.previous = ")"  # an operand ends here, as with a bracket
            index += 2
            continue
        if token in _OPEN_BRACKETS:
            stack.append(
                _Frame(
                    _OPEN_BRACKETS[token],
                    inner,
                    is_lambda_params=token == "(" and previous == "fn",  # noqa: S105
                )
            )
        elif token in _CLOSE_BRACKETS:
            if top is not None and top.kind == token:
                blocks.after_lambda_params = top.is_lambda_params
                stack.pop()
        elif token in _ALWAYS_OPENS:
            stack.append(_block_frame(token, inner, previous))
        elif token == "func":  # noqa: S105
            # Trait bodies hold signatures only; they never get ``end func``.
            if top is None or top.kind != "trait":
                stack.append(_Frame(token, inner))
        elif token == "type":  # noqa: S105
            # Variants sit level with ``type`` until its ``=`` is seen.
            if not in_bracket:
                stack.append(_Frame(_TYPE, inner - 1))
        elif token == "=":  # noqa: S105
            # ``type T =`` indents its variants; an ``=`` that starts its own
            # line stays level with them.
            if top is not None and top.kind == _TYPE and index > 0:
                top.inner = inner
        elif token == "if":  # noqa: S105
            # An ``if`` on the line after ``else`` is chained only at its column.
            chained = skip_first_if if index == 0 else previous == "else"
            # A comprehension's ``if`` filter has no ``end if``. It follows an
            # operand, where an ``if`` expression cannot stand.
            is_filter = in_bracket and (previous == "end" or _ends_operand(previous))
            if chained and top is not None and top.kind == token:
                top.header_end = _ENDS_HEADER[token]
            elif not chained and not is_filter:
                stack.append(_block_frame(token, inner, previous))
        elif token == "for":  # noqa: S105
            # Neither a comprehension's ``for`` nor ``impl T for U`` opens a block.
            if not in_bracket and not starts_with_impl:
                stack.append(_block_frame(token, inner, previous))
        elif token == "do" and after_lambda_params:  # noqa: S105
            stack.append(_Frame("fn", inner))
        elif top is not None and token == top.header_end:
            top.header_end = ""
        index += 1


def _block_frame(kind: str, inner: int, previous: str) -> _Frame:
    """The frame of a block whose keyword follows the token ``previous``."""
    return _Frame(
        kind,
        inner,
        is_operand=previous in _TAKES_OPERAND,
        header_end=_ENDS_HEADER.get(kind, ""),
    )


def _starts_with_operator(tokens: list[str], previous: str) -> bool:
    """Whether a line of ``tokens`` below ``previous`` starts with an operator
    that takes the line above as its left operand."""
    if not tokens:
        return False
    if tokens[0] == "-":
        return _ends_operand(previous)
    return tokens[0] in _STARTS_WITH_OPERATOR or tokens[:2] in (
        ["=", "="],
        ["!", "="],
        ["not", "in"],
    )


def _ends_operand(token: str) -> bool:
    """Whether ``token`` can be the last one of an expression."""
    if token in _CLOSE_BRACKETS or token in ('"', "?", "true", "false"):
        return True
    return (token[:1].isalnum() or token[:1] == "_") and token not in KEYWORDS


def _pop_block(stack: list[_Frame], kind: str) -> _Frame | None:
    """Close the innermost block named ``kind`` and any brackets left inside it.

    Return the block's frame, if one was open.
    """
    for position in range(len(stack) - 1, -1, -1):
        if stack[position].kind == kind:
            frame = stack[position]
            del stack[position:]
            return frame
        if stack[position].kind not in _IMPLIED_CLOSE:
            break
    # A misspelled ``end`` still closes a block, but a lambda the tracker did
    # not see open must not close the function around it.
    if stack and kind != "fn":
        stack.pop()
    return None


def _else_if_continuation_lines(
    lines: list[str], scanned: list[_ScannedLine], line_tokens: list[list[str]]
) -> set[int]:
    """Lines whose leading ``if`` continues the chain of the ``else`` above.

    The parser treats an ``if`` on a later line as ``else if`` when it sits at
    or left of the ``else`` column, so the formatter must keep both level.
    """
    chained: set[int] = set()
    for index, tokens in enumerate(line_tokens):
        if not tokens or tokens[-1] != "else":
            continue
        else_column = _token_column(lines[index], scanned[index].code, len(tokens) - 1)
        for next_index in range(index + 1, len(line_tokens)):
            next_tokens = line_tokens[next_index]
            if not next_tokens:
                continue
            if next_tokens[0] == "if":
                if_column = _token_column(
                    lines[next_index], scanned[next_index].code, 0
                )
                if if_column <= else_column:
                    chained.add(next_index)
            break
    return chained


def _token_column(line: str, code: str, token_index: int) -> int:
    """Zero-based column of the ``token_index``-th token of ``line``."""
    leading = len(line) - len(line.lstrip())
    matches = list(_TOKEN_RE.finditer(code))
    return leading + matches[token_index].start()


def _indent(depth: int) -> str:
    """Return indentation string for the given depth."""
    return "    " * depth


def _strip_strings_and_line_comments(line: str) -> str:
    """One source line's code, as long as the line up to a trailing comment."""
    return _scan_line(line).code


_DEFAULT_NORMALIZE_SPACING = _normalize_spacing
