"""
Geno Lexer
==============

Lexical analyzer that converts source code into a stream of tokens.
"""

import re
from collections.abc import Sequence
from typing import Iterator

from .diagnostics import ErrorCode, Fix, TextEdit, replace_fix
from .execution_limits import check_front_end_deadline
from .tokens import (
    BYTE_ORDER_MARK,
    KEYWORDS,
    SourceLocation,
    Token,
    TokenType,
    _make_location,
    _make_token,
)

_WHITESPACE = " \t\r\n"
_WS_RE = re.compile(r"[ \t\r\n]+")
_PLAIN_STRING_RE = re.compile(r'[^"\\\n\x00]*')
_DEC_DIGITS_RE = re.compile(r"[0-9]+")
_STRING_ESCAPE_MAP = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}
_NUMBER_RE = re.compile(
    r"0[xX][0-9A-Fa-f_]+|0[bB][01_]+|0[oO][0-7_]+|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9_]+)?"
)
_IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TWO_CHAR_TOKENS: dict[str, TokenType] = {
    "->": TokenType.ARROW,
    "|>": TokenType.PIPE,
    "==": TokenType.EQ,
    "!=": TokenType.NEQ,
    "**": TokenType.DOUBLESTAR,
    "<<": TokenType.LSHIFT,
    "<=": TokenType.LTE,
    ">>": TokenType.RSHIFT,
    ">=": TokenType.GTE,
}
_RADIX_SPECS: dict[str, tuple[int, str, str]] = {
    "x": (16, "0123456789abcdefABCDEF", "hexadecimal"),
    "b": (2, "01", "binary"),
    "o": (8, "01234567", "octal"),
}
_SINGLE_CHAR_TOKENS = {
    "+": TokenType.PLUS,
    "-": TokenType.MINUS,
    "*": TokenType.STAR,
    "/": TokenType.SLASH,
    "%": TokenType.PERCENT,
    "<": TokenType.LT,
    ">": TokenType.GT,
    "=": TokenType.ASSIGN,
    "|": TokenType.BAR,
    "&": TokenType.AMPERSAND,
    "^": TokenType.CARET,
    "~": TokenType.TILDE,
    "(": TokenType.LPAREN,
    ")": TokenType.RPAREN,
    "[": TokenType.LBRACKET,
    "]": TokenType.RBRACKET,
    "{": TokenType.LBRACE,
    "}": TokenType.RBRACE,
    ",": TokenType.COMMA,
    ":": TokenType.COLON,
    ";": TokenType.SEMICOLON,
    ".": TokenType.DOT,
    "_": TokenType.UNDERSCORE,
    "?": TokenType.QUESTION,
    "@": TokenType.AT,
}


def _is_ascii_digit(ch: str) -> bool:
    return "0" <= ch <= "9"


def _is_ascii_alpha(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_ascii_alnum(ch: str) -> bool:
    return _is_ascii_digit(ch) or _is_ascii_alpha(ch)


def _more_digits_may_follow(digits: str) -> bool:
    """Whether a malformed run of digits is only unfinished, as ``1_`` is."""
    return not digits.startswith("_") and "__" not in digits


def _scan_numeric_literal(
    source: str,
    source_len: int,
    start_pos: int,
    line: int,
    column: int,
    filename: str,
    *,
    follows_import: bool,
) -> tuple[Token, int]:
    """Scan an integer or floating-point literal starting at ``start_pos``.

    Supports:
    - Decimal integers with optional digit separators: ``1_000_000``
    - Radix integers: ``0xff``, ``0xFF_FF``, ``0b1010_0101``, ``0o755``
    - Floating-point literals with optional separators and scientific notation:
      ``3.141_592``, ``1e-6``, ``1.5e20``, ``1E+10``
    """
    start_loc = SourceLocation(line, column, filename)
    pos = start_pos

    # Radix-prefixed integers: 0x..., 0b..., 0o...
    if (
        not follows_import
        and source[pos] == "0"
        and pos + 1 < source_len
        and source[pos + 1].lower() in _RADIX_SPECS
    ):
        prefix_char = source[pos + 1]
        base, valid_digits, label = _RADIX_SPECS[prefix_char.lower()]
        digits_start = pos + 2
        pos = digits_start
        while pos < source_len and (source[pos] in valid_digits or source[pos] == "_"):
            pos += 1
        raw_digits = source[digits_start:pos]
        if pos < source_len and (_is_ascii_alnum(source[pos]) or source[pos] == "_"):
            raise LexerError(
                f"Invalid digit '{source[pos]}' in {label} integer literal",
                SourceLocation(line, column + pos - start_pos, filename),
            )
        if not raw_digits:
            raise LexerError(
                f"Expected digits after '0{prefix_char}' in {label} integer literal",
                start_loc,
                at_end=pos == source_len,
            )
        if raw_digits.startswith("_") or raw_digits.endswith("_") or "__" in raw_digits:
            raise LexerError(
                f"Invalid underscore placement in {label} integer literal",
                start_loc,
                at_end=pos == source_len and _more_digits_may_follow(raw_digits),
            )
        clean_digits = raw_digits.replace("_", "")
        if len(clean_digits) > 1000:
            raise LexerError(
                "Integer literal too long (max 1000 digits)",
                start_loc,
            )
        return Token(TokenType.INTEGER, int(clean_digits, base), start_loc), pos

    # Decimal integer part
    while pos < source_len and (
        _is_ascii_digit(source[pos]) or (not follows_import and source[pos] == "_")
    ):
        pos += 1
    int_part = source[start_pos:pos]
    if int_part.endswith("_") or "__" in int_part:
        raise LexerError(
            "Invalid underscore placement in numeric literal",
            start_loc,
            at_end=pos == source_len and _more_digits_may_follow(int_part),
        )

    is_float = False
    frac_part = ""
    if pos + 1 < source_len and source[pos] == "." and _is_ascii_digit(source[pos + 1]):
        is_float = True
        pos += 1  # consume '.'
        frac_start = pos
        while pos < source_len and (
            _is_ascii_digit(source[pos]) or (not follows_import and source[pos] == "_")
        ):
            pos += 1
        frac_part = source[frac_start:pos]
        if frac_part.endswith("_") or "__" in frac_part:
            raise LexerError(
                "Invalid underscore placement in float literal",
                start_loc,
                at_end=pos == source_len and _more_digits_may_follow(frac_part),
            )

    exp_part = ""
    if not follows_import and pos < source_len and source[pos] in ("e", "E"):
        is_float = True
        pos += 1  # consume 'e'/'E'
        if pos < source_len and source[pos] in ("+", "-"):
            pos += 1
        exp_start = pos
        while pos < source_len and (_is_ascii_digit(source[pos]) or source[pos] == "_"):
            pos += 1
        exp_part = source[exp_start:pos]
        if (
            not exp_part
            or exp_part.startswith("_")
            or exp_part.endswith("_")
            or "__" in exp_part
        ):
            raise LexerError(
                "Invalid exponent in float literal",
                start_loc,
                at_end=pos == source_len and _more_digits_may_follow(exp_part),
            )

    # A numeric literal cannot run directly into an identifier.
    # Treating ``123abc`` as two independent tokens lets the parser silently
    # reinterpret a typo as a different program. Keep malformed import names
    # tokenized separately so the parser can synchronize and report later
    # definitions too.
    adjacent_identifier = pos < source_len and (
        _is_ascii_alpha(source[pos]) or source[pos] == "_"
    )
    if adjacent_identifier and not follows_import:
        raise LexerError(
            "Expected a separator between numeric literal and identifier",
            SourceLocation(line, column + pos - start_pos, filename),
        )

    if not is_float:
        clean_int = int_part.replace("_", "")
        if len(clean_int) > 1000:
            raise LexerError("Integer literal too long (max 1000 digits)", start_loc)
        return Token(TokenType.INTEGER, int(clean_int), start_loc), pos

    clean_int = int_part.replace("_", "")
    clean_frac = frac_part.replace("_", "")
    clean_exp = exp_part.replace("_", "")
    if len(clean_int) > 1000 or len(clean_frac) > 1000 or len(clean_exp) > 1000:
        raise LexerError(
            "Float literal too long (max 1000 digits per part)",
            start_loc,
        )
    raw_clean = source[start_pos:pos].replace("_", "")
    return Token(TokenType.FLOAT, float(raw_clean), start_loc), pos


# How deeply string literals may nest inside f-string interpolations, as in
# f"{f"{f"..."}"}": deeper nesting is an error rather than a recursion limit.
MAX_FSTRING_NESTING = 50


def _starts_fstring(chars: list[str]) -> bool:
    """Whether a quote written after ``chars`` opens an f-string (``f"``)."""
    if not chars or chars[-1] != "f":
        return False
    return len(chars) < 2 or not (chars[-2].isalnum() or chars[-2] == "_")


def string_literal_end(text: str, start: int) -> int:
    """The index just past the string literal whose opening quote is
    ``text[start]``, or ``len(text)`` when it does not close in ``text``.

    The quote opens an f-string when an ``f`` starting a token precedes it;
    a string literal inside one of its interpolations does not close it.
    Triple-quoted strings are not recognized.
    """
    fstring = _starts_fstring(list(text[max(0, start - 2) : start]))
    index = start + 1
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
        elif char == '"':
            return index + 1
        elif fstring and char == "{":
            index += 1
            while index < length and text[index] != "}":
                if text[index] == '"':
                    index = string_literal_end(text, index)
                else:
                    index += 1
            index += 1
        else:
            index += 1
    return length


class LexerError(Exception):
    """Exception raised for lexical analysis errors.

    ``at_end`` marks an error that is there only because the source ends inside
    a token or a comment: more text could still complete it.
    """

    def __init__(
        self,
        message: str,
        location: SourceLocation,
        error_code=None,
        fixes: Sequence[Fix] = (),
        *,
        at_end: bool = False,
    ):
        self.message = message
        self.location = location
        self.at_end = at_end
        self.fixes = tuple(fixes)
        if error_code is None:
            if message.startswith("Unterminated block comment"):
                error_code = ErrorCode.LEX_UNTERMINATED_COMMENT
            elif message.startswith("Unterminated"):
                error_code = ErrorCode.LEX_UNTERMINATED_STRING
            elif message.startswith("Invalid escape sequence"):
                error_code = ErrorCode.LEX_INVALID_ESCAPE
        self.error_code = error_code
        super().__init__(f"{location}: {message}")


# Other languages' spellings of an operator, arrow or comment: what was
# written, and how Geno writes it.
_FOREIGN_OPERATORS = {
    "&&": ("&&", "and"),
    "||": ("||", "or"),
    "!": ("!", "not "),
    "=>": ("=>", "->"),
    "#": ("#", "//"),
}


# Tokens a value can end with; after any other token an operand is expected.
_VALUE_ENDS = frozenset(
    {
        TokenType.IDENTIFIER,
        TokenType.TYPE_IDENTIFIER,
        TokenType.INTEGER,
        TokenType.FLOAT,
        TokenType.STRING,
        TokenType.FSTRING,
        TokenType.TRUE,
        TokenType.FALSE,
        TokenType.RPAREN,
        TokenType.RBRACKET,
        TokenType.RBRACE,
        TokenType.QUESTION,
    }
)

# Tokens after which a lambda can start.
LAMBDA_CONTEXTS = frozenset(
    {
        TokenType.ARROW,
        TokenType.ASSIGN,
        TokenType.COLON,
        TokenType.COMMA,
        TokenType.LBRACKET,
        TokenType.LPAREN,
        TokenType.RETURN,
    }
)

# Operators whose operand cannot start with `not` or be a lambda.
_TIGHT_OPERATORS = frozenset(
    {
        TokenType.EQ,
        TokenType.NEQ,
        TokenType.LT,
        TokenType.GT,
        TokenType.LTE,
        TokenType.GTE,
        TokenType.IN,
        TokenType.CARET,
        TokenType.AMPERSAND,
        TokenType.LSHIFT,
        TokenType.RSHIFT,
        TokenType.PLUS,
        TokenType.MINUS,
        TokenType.STAR,
        TokenType.SLASH,
        TokenType.PERCENT,
        TokenType.DOUBLESTAR,
        TokenType.TILDE,
        TokenType.PIPE,
    }
)

# `!` and its operand, when that is a name with fields and calls without
# arguments, `!xs.is_empty()`, and no other postfix follows it.
_SIMPLE_OPERAND_RE = re.compile(
    r"![ \t]*([A-Za-z_]\w*(?:\(\))?(?:\.[A-Za-z_]\w*(?:\(\))?)*)(?!\w|\s*[(\[.?])"
)


def _arrow_lambda_start(tokens: list[Token]) -> int | None:
    """Where the parameters of ``x => body`` or ``(x, y) => body`` start.

    ``tokens`` are those before the ``=>``; None where it ends a pattern.
    """
    start = len(tokens) - 1
    if start >= 0 and tokens[start].type is TokenType.RPAREN:
        depth = 1
        while depth and start > 0:
            start -= 1
            depth += {TokenType.RPAREN: 1, TokenType.LPAREN: -1}.get(
                tokens[start].type, 0
            )
    elif start < 0 or tokens[start].type is not TokenType.IDENTIFIER:
        return None
    if start == 0 or tokens[start - 1].type not in LAMBDA_CONTEXTS:
        return None
    return start


def _arrow_lambda_error(
    source: str, pos: int, location: SourceLocation, tokens: list[Token], start: int
) -> LexerError:
    """``(x) => x + 1`` (JavaScript, C#): Geno writes ``fn(x) -> x + 1``."""
    message = "Geno writes a lambda as fn(x) -> body, not (x) => body"
    first = tokens[start]
    fixes: tuple[Fix, ...] = ()
    if source[pos + 2 :].lstrip().startswith("{"):
        message += "; one with statements is fn(x) do ... end fn"
    else:
        line, column = first.location.line, first.location.column
        edits = [TextEdit(line, column, line, column, "fn")]
        if first.type is TokenType.IDENTIFIER:
            end = column + len(first.value)
            edits = [TextEdit(line, column, line, end, f"fn({first.value})")]
        arrow = location.column
        edits.append(TextEdit(location.line, arrow, location.line, arrow + 2, "->"))
        fixes = (Fix("Write 'fn(...) ->'", tuple(edits)),)
    return LexerError(message, location, ErrorCode.LEX_UNEXPECTED_CHAR, fixes)


def _foreign_operator_error(
    source: str,
    pos: int,
    location: SourceLocation,
    foreign: tuple[str, str],
    tokens: list[Token],
) -> LexerError:
    """``&&``, ``||``, ``!``, ``=>`` or ``#`` at ``pos``, after ``tokens``.

    What stands before a logical operator decides what it means: ``a || b`` is
    ``or``, but ``f(|| b)`` is a Rust closure and ``println!(x)`` a macro call.
    """
    written, word = foreign
    if written == "=>":
        lambda_start = _arrow_lambda_start(tokens)
        if lambda_start is not None:
            return _arrow_lambda_error(source, pos, location, tokens, lambda_start)
    message = f"Geno writes '{word.strip()}', not '{written}'"
    title = f"Change '{written}' to '{word.strip()}'"
    before = source[pos - 1] if pos else " "
    after = source[pos + len(written) : pos + len(written) + 1]
    if word.strip().isalpha():
        # `a&&b` needs spaces around the word, and `if!b` one before it.
        if before.isalnum() or before == "_" or (written != "!" and before in ")]"):
            word = " " + word
        if written != "!" and not after.isspace():
            word += " "
    previous = tokens[-1].type if tokens else None
    # `end if` and `end match` close a value too.
    follows_value = previous in _VALUE_ENDS or (
        len(tokens) > 1 and tokens[-2].type is TokenType.END
    )
    fixes: tuple[Fix, ...] = ()
    if written == "!":
        operand = _SIMPLE_OPERAND_RE.match(source, pos)
        if follows_value and not before.isspace():
            message = "Geno has no '!' after a name or a value"
            if after == "(":
                message += ": a call is written name(...)"
                fixes = (replace_fix(location, "!", "", "Remove '!'"),)
        elif previous in _TIGHT_OPERATORS:
            message += "; after an operator it takes parentheses, as in a == (not b)"
            if operand is not None:
                fixes = (
                    replace_fix(location, operand.group(), f"(not {operand.group(1)})"),
                )
        else:
            fixes = (replace_fix(location, written, word, title),)
    elif written == "||" and not follows_value:
        message = "Geno writes a lambda as fn() -> body, not || body"
        opens_block = source[pos + 2 :].lstrip().startswith("{")
        if previous not in _TIGHT_OPERATORS and not opens_block:
            text = "fn() ->" if after.isspace() else "fn() -> "
            fixes = (replace_fix(location, written, text, "Write 'fn() ->'"),)
    elif written != "&&" or follows_value:
        fixes = (replace_fix(location, written, word, title),)
    return LexerError(
        message,
        location,
        ErrorCode.LEX_UNEXPECTED_CHAR,
        fixes,
        # `!=` starts the same way.
        at_end=written == "!" and pos + 1 == len(source),
    )


def _foreign_quote_error(source: str, pos: int, location: SourceLocation) -> LexerError:
    """``'text'`` (Python, JavaScript) or a JavaScript backtick template.

    Geno strings use double quotes and interpolate in f-strings. The fix
    rewrites a literal closed on the same line. Its text is re-escaped, and
    the expressions it interpolates (``f'{x}'``, ``${x}``) are copied.
    """
    quote = source[pos]
    line_end = source.find("\n", pos)
    if line_end == -1:
        line_end = len(source)
    close = pos + 1
    while close < line_end and source[close] != quote:
        close += 2 if source[close] == "\\" else 1
    closed = close < line_end
    body = source[pos + 1 : close] if closed else ""
    text: str | None
    prefix = ""
    if quote == "'":
        message = "Geno strings use double quotes, as in \"text\", not 'text'"
        title = "Use double quotes"
        if _starts_fstring(list(source[max(0, pos - 2) : pos])):
            text = _fstring_body(body, "{")
        elif "\\'" in body:
            text = None
        else:
            text = _escape_bare_double_quotes(body)
    else:
        message = (
            'Geno interpolates with an f-string, as in f"total: {n}", '
            "not a backtick template"
        )
        title = "Write an f-string"
        prefix = "f"
        # The `f` would join the name of a tagged template.
        tagged = pos > 0 and (source[pos - 1].isalnum() or source[pos - 1] in "_$")
        text = None if tagged else _fstring_body(body, "${")
    fixes: tuple[Fix, ...] = ()
    if closed and text is not None:
        fixes = (
            Fix(
                title,
                (
                    TextEdit(
                        location.line,
                        location.column,
                        location.line,
                        location.column + (close - pos) + 1,
                        f'{prefix}"{text}"',
                    ),
                ),
            ),
        )
    return LexerError(message, location, ErrorCode.LEX_UNEXPECTED_CHAR, fixes)


def _fstring_body(body: str, opening: str) -> str | None:
    """The text of a Geno f-string for another language's template ``body``,
    whose interpolations open with ``opening``: ``${`` or Python's ``{``.

    A ``{`` that is text becomes ``{"{"}``, as Geno has no escape for it.
    ``None`` when an interpolation does not end in ``body`` or holds a brace,
    or when the text has an escape that Geno has not.
    """
    out: list[str] = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\":
            if body[index + 1 : index + 2] not in _STRING_ESCAPE_MAP:
                return None
            out.append(body[index : index + 2])
            index += 2
        elif opening == "{" and body.startswith(("{{", "}}"), index):
            out.append('{"{"}' if char == "{" else "}")
            index += 2
        elif body.startswith(opening, index):
            start = index = index + len(opening)
            while index < len(body) and body[index] not in "{}":
                quoted = body[index] == '"'
                index = string_literal_end(body, index) if quoted else index + 1
            if body[index : index + 1] != "}":
                return None
            index += 1
            out.append("{" + body[start:index])
        else:
            out.append({'"': '\\"', "{": '{"{"}'}.get(char, char))
            index += 1
    return "".join(out)


def _escape_bare_double_quotes(text: str) -> str:
    """Escape each ``"`` in *text* that is not already escaped."""
    out: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            out.append(text[index : index + 2])
            index += 2
            continue
        out.append('\\"' if char == '"' else char)
        index += 1
    return "".join(out)


class Lexer:
    """
    Lexical analyzer for Geno source code.

    Converts a string of source code into a sequence of tokens.
    Handles all Geno lexical elements including:
    - Keywords and identifiers
    - Integer and float literals
    - String literals (single and multi-line)
    - Operators and delimiters
    - Comments (single-line // and multi-line /* */)

    Example:
        lexer = Lexer("let x: Int = 5")
        tokens = list(lexer.tokenize())
    """

    def __init__(self, source: str, filename: str = "<stdin>"):
        """
        Initialize the lexer.

        Args:
            source: The source code to tokenize
            filename: Name of the source file (for error messages)
        """
        self.source = source
        self.filename = filename
        self.pos = 1 if source.startswith(BYTE_ORDER_MARK) else 0
        self.line = 1
        self.column = 1
        self._source_len = len(source)
        self.tokens: list[Token] = []

    def _current_location(self) -> SourceLocation:
        """Get the current source location."""
        return _make_location(self.line, self.column, self.filename)

    def _at_end(self) -> bool:
        """Whether the whole source is read."""
        return self.pos >= self._source_len

    def _peek(self, offset: int = 0) -> str:
        """Look at a character without consuming it."""
        pos = self.pos + offset
        if pos >= self._source_len:
            return "\0"
        return self.source[pos]

    def _advance(self) -> str:
        """Consume and return the current character."""
        if self.pos >= self._source_len:
            return "\0"
        char = self.source[self.pos]
        self.pos += 1
        if char == "\n":
            self.line += 1
            self.column = 1
        else:
            self.column += 1
        return char

    def _read_string(self) -> Token:
        """Read a string literal."""
        source = self.source
        source_len = self._source_len
        start_pos = self.pos
        line = self.line
        column = self.column
        start_loc = _make_location(line, column, self.filename)
        body_start = start_pos + 1

        # Check for multi-line string """
        if (
            body_start + 1 < source_len
            and source[body_start] == '"'
            and source[body_start + 1] == '"'
        ):
            self.pos = body_start + 2
            self.column = column + 3
            return self._read_multiline_string(start_loc)

        # Fast path for single-line strings without escape sequences.
        plain = _PLAIN_STRING_RE.match(source, body_start)
        assert plain is not None
        end = plain.end()
        if end < source_len and source[end] == '"':
            self.pos = end + 1
            self.column = column + (end + 1 - start_pos)
            return _make_token(TokenType.STRING, source[body_start:end], start_loc)

        self.pos = end
        self.column = column + (end - start_pos)
        chars: list[str] = [source[body_start:end]] if end > body_start else []
        while True:
            char = self._peek()
            if char == "\0" or char == "\n":
                raise LexerError(
                    "Unterminated string literal: a string ends on its line. "
                    'Write \\n for a line break, or use a """triple-quoted""" '
                    "string for text over several lines",
                    start_loc,
                    at_end=self._at_end(),
                )
            if char == '"':
                self._advance()
                break
            if char == "\\":
                self._advance()
                at_end = self._at_end()
                escaped = self._advance()
                if escaped in _STRING_ESCAPE_MAP:
                    chars.append(_STRING_ESCAPE_MAP[escaped])
                else:
                    raise LexerError(
                        f"Invalid escape sequence: \\{escaped}",
                        self._current_location(),
                        at_end=at_end,
                    )
            else:
                chars.append(self._advance())

        return _make_token(TokenType.STRING, "".join(chars), start_loc)

    def _read_multiline_string(self, start_loc: SourceLocation) -> Token:
        """Read a multi-line string literal enclosed in triple quotes."""
        source = self.source
        body_start = self.pos
        end = source.find('"""', body_start)
        nul = source.find("\0", body_start, None if end == -1 else end)
        if end == -1 or nul != -1:
            raise LexerError(
                "Unterminated multi-line string", start_loc, at_end=nul == -1
            )
        value = source[body_start:end]
        newlines = value.count("\n")
        if newlines:
            self.line += newlines
            self.column = (end - (body_start + value.rfind("\n"))) + 3
        else:
            self.column += (end - body_start) + 3
        self.pos = end + 3
        return _make_token(TokenType.STRING, value, start_loc)

    def _read_fstring(self) -> Token:
        """Read an f-string literal: f"text {expr} text".

        The token's value is ``(text, locations, spans)``: the text with its
        escapes decoded and each interpolation's source copied unchanged,
        where each interpolation starts in the source, and the
        ``(start, end)`` of each interpolation's expression within the text.
        """
        start_loc = self._current_location()
        self._advance()  # consume opening "

        chars: list[str] = []
        interp_locations: list[SourceLocation] = []
        interp_spans: list[tuple[int, int]] = []
        in_expr = False
        expr_start = 0
        while True:
            char = self._peek()
            if char == "\0":
                if in_expr:
                    location = interp_locations[-1] if interp_locations else start_loc
                    raise LexerError(
                        "Unterminated f-string expression",
                        location,
                        at_end=self._at_end(),
                    )
                raise LexerError(
                    "Unterminated f-string literal", start_loc, at_end=self._at_end()
                )
            if char == "\n" and not in_expr:
                raise LexerError("Unterminated f-string literal", start_loc)
            if char == "{" and not in_expr:
                in_expr = True
                chars.append(self._advance())
                expr_start = len(chars)
                # Record the absolute source location of the first character of
                # the interpolation so the parser can report errors inside it at
                # their true offset rather than at the f-string's start.
                interp_locations.append(self._current_location())
                continue
            if char == "}" and in_expr:
                in_expr = False
                interp_spans.append((expr_start, len(chars)))
                chars.append(self._advance())
                continue
            if char == "{" and in_expr:
                if len(chars) == expr_start:
                    raise LexerError(
                        "An f-string has no '{{' escape: write a literal brace "
                        'as {"{"}',
                        self._current_location(),
                    )
                raise LexerError(
                    "Nested braces are not allowed in f-string expressions",
                    self._current_location(),
                )
            if char == '"':
                if in_expr:
                    # A string literal in the interpolation, copied unchanged
                    # for the parser to read with the rest of the expression.
                    chars.extend(
                        self._read_string_source(
                            fstring=_starts_fstring(chars), depth=1
                        )
                    )
                    continue
                self._advance()  # consume closing "
                break
            if char == "\\" and not in_expr:
                self._advance()
                at_end = self._at_end()
                escaped = self._advance()
                if escaped in _STRING_ESCAPE_MAP:
                    chars.append(_STRING_ESCAPE_MAP[escaped])
                else:
                    raise LexerError(
                        f"Invalid escape sequence: \\{escaped}",
                        self._current_location(),
                        at_end=at_end,
                    )
                continue
            chars.append(self._advance())

        return Token(
            TokenType.FSTRING,
            ("".join(chars), tuple(interp_locations), tuple(interp_spans)),
            start_loc,
        )

    def _read_string_source(self, *, fstring: bool, depth: int) -> str:
        """Read a one-line string literal inside an f-string interpolation and
        return its source text unchanged, quotes included.

        A nested f-string's own interpolations may hold string literals too;
        ``depth`` counts how many interpolations this one is inside.
        """
        start_loc = self._current_location()
        if depth > MAX_FSTRING_NESTING:
            raise LexerError(
                f"F-strings are nested too deeply (more than {MAX_FSTRING_NESTING} "
                "levels); build the inner strings with let first",
                start_loc,
            )
        chars = [self._advance()]  # opening quote
        in_expr = False
        while True:
            char = self._peek()
            if char == "\0" or char == "\n":
                raise LexerError(
                    "Unterminated string literal", start_loc, at_end=self._at_end()
                )
            if char == "\\" and not in_expr:
                chars.append(self._advance())
                if self._peek() in ("\0", "\n"):
                    raise LexerError(
                        "Unterminated string literal", start_loc, at_end=self._at_end()
                    )
                chars.append(self._advance())
                continue
            if fstring and char == "{" and not in_expr:
                in_expr = True
            elif fstring and char == "}" and in_expr:
                in_expr = False
            elif char == '"':
                if not in_expr:
                    chars.append(self._advance())
                    return "".join(chars)
                chars.extend(
                    self._read_string_source(
                        fstring=_starts_fstring(chars), depth=depth + 1
                    )
                )
                continue
            chars.append(self._advance())

    def tokenize(self) -> list[Token]:
        """
        Tokenize the entire source code.

        Returns:
            List of tokens, ending with EOF token.

        Raises:
            LexerError: If an invalid token is encountered. ``self.tokens``
                then holds the tokens before it.
        """
        tokens: list[Token] = []
        self.tokens = tokens
        append_token = tokens.append

        source = self.source
        source_len = self._source_len
        filename = self.filename
        ws_match = _WS_RE.match
        identifier_match = _IDENTIFIER_RE.match
        dec_digits_match = _DEC_DIGITS_RE.match
        keyword_get = KEYWORDS.get
        single_char_get = _SINGLE_CHAR_TOKENS.get
        two_char_get = _TWO_CHAR_TOKENS.get
        foreign_get = _FOREIGN_OPERATORS.get
        make_token = _make_token
        make_location = _make_location
        tt_ident = TokenType.IDENTIFIER
        tt_type_ident = TokenType.TYPE_IDENTIFIER
        tt_underscore = TokenType.UNDERSCORE
        tt_integer = TokenType.INTEGER
        tt_import = TokenType.IMPORT
        tt_eof = TokenType.EOF
        pos = self.pos
        line = self.line
        column = self.column

        read_fstring = self._read_fstring
        read_string = self._read_string

        while pos < source_len:
            char = source[pos]
            if char == " " or char == "\n" or char == "\t" or char == "\r":
                ws = ws_match(source, pos)
                assert ws is not None
                end = ws.end()
                newlines = source.count("\n", pos, end)
                if newlines:
                    check_front_end_deadline()
                    line += newlines
                    column = end - source.rfind("\n", pos, end)
                else:
                    column += end - pos
                pos = end
                if pos >= source_len:
                    break
                char = source[pos]

            # Identifiers and keywords (most common token kind).
            if ("a" <= char <= "z") or ("A" <= char <= "Z") or char == "_":
                if char == "f" and pos + 1 < source_len and source[pos + 1] == '"':
                    if source.startswith('f"""', pos):
                        raise LexerError(
                            "Triple-quoted f-strings are not supported",
                            make_location(line, column, filename),
                        )
                    self.pos = pos + 1
                    self.line = line
                    self.column = column + 1
                    append_token(read_fstring())
                    pos = self.pos
                    line = self.line
                    column = self.column
                    continue
                match = identifier_match(source, pos)
                assert match is not None
                name = match.group(0)
                start_loc = make_location(line, column, filename)
                end = match.end()
                column += end - pos
                pos = end

                keyword_type = keyword_get(name)
                if keyword_type is not None:
                    append_token(make_token(keyword_type, name, start_loc))
                elif "a" <= char <= "z":
                    append_token(make_token(tt_ident, name, start_loc))
                elif name == "_":
                    append_token(make_token(tt_underscore, name, start_loc))
                elif "A" <= char <= "Z":
                    append_token(make_token(tt_type_ident, name, start_loc))
                else:
                    append_token(make_token(tt_ident, name, start_loc))
                continue

            # String literals.
            if char == '"':
                self.pos = pos
                self.line = line
                self.column = column
                append_token(read_string())
                pos = self.pos
                line = self.line
                column = self.column
                continue

            # Numbers.
            if "0" <= char <= "9":
                dmatch = dec_digits_match(source, pos)
                assert dmatch is not None
                dend = dmatch.end()
                nlen = dend - pos
                nxt = source[dend] if dend < source_len else ""
                if (
                    nlen <= 1000
                    and nxt != "."
                    and nxt != "_"
                    and not ("a" <= nxt <= "z" or "A" <= nxt <= "Z")
                ):
                    append_token(
                        make_token(
                            tt_integer,
                            int(source[pos:dend]),
                            make_location(line, column, filename),
                        )
                    )
                    column += nlen
                    pos = dend
                    continue
                start_pos = pos
                follows_import = bool(tokens) and tokens[-1].type is tt_import
                num_token, pos = _scan_numeric_literal(
                    source,
                    source_len,
                    start_pos,
                    line,
                    column,
                    filename,
                    follows_import=follows_import,
                )
                append_token(num_token)
                column += pos - start_pos
                continue

            next_pos = pos + 1
            # Comments.
            if char == "/" and next_pos < source_len:
                next_char = source[next_pos]
                if next_char == "/":
                    newline_pos = source.find("\n", next_pos + 1)
                    if newline_pos == -1:
                        column += source_len - pos
                        pos = source_len
                        break
                    column += newline_pos - pos
                    pos = newline_pos
                    continue
                if next_char == "*":
                    start_loc = make_location(line, column, filename)
                    close = source.find("*/", pos + 2)
                    if close == -1:
                        raise LexerError(
                            "Unterminated block comment", start_loc, at_end=True
                        )
                    newlines = source.count("\n", pos + 2, close)
                    if newlines:
                        line += newlines
                        column = (close - source.rfind("\n", pos + 2, close)) + 2
                    else:
                        column += (close - pos) + 2
                    pos = close + 2
                    continue

            # Two-character operators and delimiters.
            if next_pos < source_len:
                two_text = source[pos : pos + 2]
                two_type = two_char_get(two_text)
                if two_type is not None:
                    append_token(
                        make_token(
                            two_type, two_text, make_location(line, column, filename)
                        )
                    )
                    pos += 2
                    column += 2
                    continue

            if char in "&|!=#":
                next_char = source[next_pos] if next_pos < source_len else "\0"
                foreign = foreign_get(char + next_char) or foreign_get(char)
                if foreign is not None:
                    raise _foreign_operator_error(
                        source,
                        pos,
                        make_location(line, column, filename),
                        foreign,
                        tokens,
                    )

            token_type = single_char_get(char)
            if token_type is not None:
                append_token(
                    make_token(token_type, char, make_location(line, column, filename))
                )
                pos += 1
                column += 1
                continue

            start_loc = make_location(line, column, filename)
            if char == "'" or char == "`":
                raise _foreign_quote_error(source, pos, start_loc)
            raise LexerError(f"Unexpected character: {char!r}", start_loc)

        self.pos = pos
        self.line = line
        self.column = column
        append_token(make_token(tt_eof, None, make_location(line, column, filename)))
        return tokens

    def tokenize_iter(self) -> Iterator[Token]:
        """
        Iterate over tokens from a cached tokenize() call.

        .. note::
            This is **not** lazy — it materializes all tokens first via
            ``tokenize()`` then yields them.  Retained for backward
            compatibility; prefer ``tokenize()`` directly.

        Yields:
            Tokens one at a time.
        """
        yield from self.tokenize()


def tokenize(source: str, filename: str = "<stdin>") -> list[Token]:
    """
    Convenience function to tokenize source code.

    Args:
        source: Source code string
        filename: Filename for error messages

    Returns:
        List of tokens
    """
    return Lexer(source, filename).tokenize()
